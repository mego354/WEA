"""
Safe, idempotent, dry-run-by-default management command to repair historical
balanced-zero orphan VendorPayment + PurchaseOrder pairs where NEITHER the
purchase credit NOR the payment debit was ever posted to VendorTransaction
(e.g., VP #10000 + PO #3 for مصنع البطل للبخاخات دمياط).

Matching conditions (all strictly required):
  - VendorPayment: debit_transaction IS NULL, purchase_order IS NULL, is_reversed=False
  - Supplier VendorAccount: current_balance == 0.00 and 0 existing VendorTransactions
  - Exactly 1 non-cancelled/non-rejected PurchaseOrder for that supplier with:
      grand_total == vp.amount, order_date == vp.payment_date, financial_posted=False,
      and 0 existing VendorTransactions for that PO

On --apply (inside @transaction.atomic + select_for_update):
  1. Posts credit VendorTransaction(reason='purchase', purchase_order=po, credit=amount).
  2. Marks po.financial_posted = True.
  3. Posts debit VendorTransaction(reason='purchase_payments', purchase_order=po, debit=amount,
     description='purchase_payments #<serial_num>').
  4. Links vp.purchase_order = po and vp.debit_transaction = debit_vt.
  5. Recalculates ledger & verifies VendorAccount.current_balance == 0.00 and ALL Vault
     balances are 100% unchanged.
  6. Writes SecurityAuditLog (VENDOR_ORPHAN_PAYMENT_PO_REPAIRED).
"""

from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.services import AuditLogService
from purchases.models import PurchaseOrder
from treasury.models import Vault, VendorAccount, VendorPayment, VendorTransaction
from treasury.services import TreasuryService


def _find_balanced_orphan_pairs(*, lock=False):
    vp_qs = VendorPayment.objects.filter(
        debit_transaction__isnull=True,
        purchase_order__isnull=True,
        is_reversed=False,
    ).select_related('supplier').order_by('serial_num')
    if lock:
        vp_qs = vp_qs.select_for_update()

    pairs = []
    skipped = []

    for vp in vp_qs:
        acc_qs = VendorAccount.objects.filter(supplier_id=vp.supplier_id)
        if lock:
            acc_qs = acc_qs.select_for_update()
        account = acc_qs.first()
        if not account:
            skipped.append((vp, "no VendorAccount found"))
            continue

        if account.current_balance != Decimal('0.00'):
            skipped.append((vp, f"account balance is non-zero ({account.current_balance})"))
            continue

        if VendorTransaction.objects.filter(account=account).exists():
            skipped.append((vp, "supplier already has VendorTransaction rows"))
            continue

        po_qs = PurchaseOrder.objects.filter(
            supplier_id=vp.supplier_id,
            grand_total=vp.amount,
            order_date=vp.payment_date,
            financial_posted=False,
        ).exclude(status__in=['cancelled', 'rejected']).order_by('id')
        if lock:
            po_qs = po_qs.select_for_update()

        pos = list(po_qs)
        if len(pos) != 1:
            skipped.append((vp, f"expected 1 matching unposted PO, found {len(pos)}"))
            continue

        po = pos[0]
        if VendorTransaction.objects.filter(purchase_order=po).exists():
            skipped.append((vp, f"PO {po.order_number} already has VendorTransaction rows"))
            continue

        pairs.append((vp, po, account))

    return pairs, skipped


class Command(BaseCommand):
    help = (
        "Safely post balanced historical purchase credit + payment debit VendorTransactions "
        "for orphan VendorPayment + unposted PurchaseOrder pairs on zero-balance empty ledgers. "
        "Dry-run by default; pass --apply to persist."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply',
            action='store_true',
            default=False,
            help='Persist balanced VendorTransaction pair and link VendorPayment -> PurchaseOrder.',
        )

    def handle(self, *args, **options):
        apply_mode = bool(options.get('apply'))
        mode_label = 'APPLY' if apply_mode else 'DRY-RUN (read-only)'
        self.stdout.write(self.style.MIGRATE_HEADING(
            f"=== Balanced Orphan VendorPayment + PO Repair [{mode_label}] ==="
        ))

        before_vaults = dict(Vault.objects.order_by('id').values_list('id', 'current_balance'))
        before_accounts = dict(VendorAccount.objects.order_by('id').values_list('id', 'current_balance'))

        if not apply_mode:
            pairs, skipped = _find_balanced_orphan_pairs(lock=False)
            self._print_report(pairs, skipped)
            self.stdout.write(self.style.WARNING(
                "\nDry-run complete. Zero database records were modified. Re-run with --apply to persist."
            ))
            return

        with transaction.atomic():
            pairs, skipped = _find_balanced_orphan_pairs(lock=True)
            repaired = []

            for vp, po, account in pairs:
                # 1. Post purchase credit VendorTransaction (+amount)
                credit_vt = VendorTransaction.objects.create(
                    account=account,
                    purchase_order=po,
                    transaction_type='credit',
                    reason='purchase',
                    transaction_date=po.order_date,
                    due_date=po.due_date or po.order_date,
                    credit=po.grand_total,
                    debit=Decimal('0.00'),
                    running_balance=po.grand_total,
                    description=f"purchase {po.order_number}",
                    created_by=po.created_by or vp.created_by,
                )
                po.financial_posted = True
                po.save(update_fields=['financial_posted'])

                # 2. Post payment debit VendorTransaction (-amount)
                debit_vt = VendorTransaction.objects.create(
                    account=account,
                    purchase_order=po,
                    transaction_type='debit',
                    reason='purchase_payments',
                    transaction_date=vp.payment_date,
                    due_date=vp.payment_date,
                    credit=Decimal('0.00'),
                    debit=vp.amount,
                    running_balance=Decimal('0.00'),
                    description=f"purchase_payments #{vp.serial_num}",
                    created_by=vp.created_by,
                )

                # 3. Link VendorPayment -> PO and debit_transaction (preserve historical status)
                vp.purchase_order = po
                vp.debit_transaction = debit_vt
                vp.save(update_fields=['purchase_order', 'debit_transaction'])

                # 4. Recalculate ledger & sync due balances
                new_bal = TreasuryService.recalculate_vendor_account_ledger(account)
                TreasuryService.sync_vendor_due_balances(account)
                if new_bal != Decimal('0.00'):
                    raise CommandError(
                        f"INVARIANT FAILURE: expected 0.00 net balance for supplier #{vp.supplier_id}, got {new_bal}."
                    )

                repaired.append({
                    'vp_id': vp.pk,
                    'vp_serial': vp.serial_num,
                    'po_id': po.pk,
                    'po_number': po.order_number,
                    'supplier_id': vp.supplier_id,
                    'supplier_name': vp.supplier.name,
                    'credit_vt_serial': credit_vt.serial,
                    'debit_vt_serial': debit_vt.serial,
                    'amount': str(vp.amount),
                })

            after_vaults = dict(Vault.objects.order_by('id').values_list('id', 'current_balance'))
            after_accounts = dict(VendorAccount.objects.order_by('id').values_list('id', 'current_balance'))
            if after_vaults != before_vaults or after_accounts != before_accounts:
                raise CommandError(
                    "INVARIANT FAILURE: Vault or VendorAccount balances changed during balanced repair. Rolling back."
                )

            if repaired:
                AuditLogService.log(
                    actor=None,
                    action_type='VENDOR_ORPHAN_PAYMENT_PO_REPAIRED',
                    module='treasury',
                    record_id=str(len(repaired)),
                    record_name='Balanced orphan VendorPayment + PO repair',
                    description=(
                        f"إثبات قيد فاتورة وسداد متوازن لعدد {len(repaired)} سند صرف يتيم وربطه بأمر الشراء دون تغيير الرصيد"
                    ),
                    new_values={'repaired': repaired},
                )

        self._print_report(pairs, skipped)
        self.stdout.write(self.style.SUCCESS(
            f"\nAPPLY complete: repaired {len(repaired)} balanced orphan VendorPayment + PO pair(s). "
            "All supplier and vault balances verified 100% unchanged."
        ))

    def _print_report(self, pairs, skipped):
        self.stdout.write(f"\nSummary: balanced orphan pairs found={len(pairs)}, skipped={len(skipped)}")
        for vp, po, account in pairs:
            self.stdout.write(
                f"  VP #{vp.serial_num} (id={vp.pk}, {vp.supplier.name}, {vp.amount:,.2f} ج.م, date={vp.payment_date}) "
                f"<-> PO {po.order_number} (id={po.pk}, total={po.grand_total:,.2f} ج.م, status={po.status}) "
                f"| net balance stays 0.00 ج.م"
            )
        for vp, reason in skipped:
            self.stdout.write(self.style.WARNING(f"  SKIPPED VP #{vp.serial_num}: {reason}"))

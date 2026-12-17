"""
Safe, idempotent, dry-run-by-default management command to repair historical
VendorPayment double-debit duplicates created when an unlinked imported
VendorPayment was edited before the double-debit fix was deployed.

For each unambiguous duplicate pair (orig_vt unlinked, dup_vt linked to vp):
  1. Preserves dup_vt.purchase_order onto orig_vt (if orig_vt has none).
  2. Reassigns any Settlement rows from dup_vt -> orig_vt.
  3. Relinks vp.debit_transaction -> orig_vt.
  4. Deletes the erroneous duplicate dup_vt.
  5. Recalculates VendorAccount ledger running balances and overdue metrics.
  6. Verifies zero Vault balance changes and zero unrelated VendorAccount changes.
  7. Logs SecurityAuditLog (VENDOR_PAYMENT_DUPLICATE_DEBIT_FIXED).

Dry-run by default (zero DB writes). Pass --apply to persist.
"""

import re
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.services import AuditLogService
from treasury.models import Settlement, Vault, VendorAccount, VendorPayment, VendorTransaction
from treasury.services import TreasuryService


def _find_duplicate_pairs(*, lock=False):
    """
    Deterministically locate (vp, orig_vt, dup_vt) triples where:
      - orig_vt is an unlinked active VendorTransaction(reason='purchase_payments', debit)
        whose description contains exact '#<vp.serial_num>'
      - vp is an active VendorPayment currently linked to a DIFFERENT active debit
        VendorTransaction (dup_vt) on the same supplier account with identical amount
      - orig_vt.created_at < dup_vt.created_at
      - Exactly one unlinked orig_vt matches vp (unambiguous 1:1)
    """
    unlinked_qs = VendorTransaction.objects.filter(
        reason='purchase_payments',
        transaction_type='debit',
        is_reversed=False,
        vendor_payment__isnull=True,
    ).select_related('account__supplier').order_by('id')

    if lock:
        unlinked_qs = unlinked_qs.select_for_update()

    unlinked_vts = list(unlinked_qs)
    token_re = re.compile(r'(?<!\d)#(\d+)(?!\d)')

    by_serial = {}
    for vt in unlinked_vts:
        for tok in {int(m) for m in token_re.findall(vt.description or '')}:
            by_serial.setdefault(tok, []).append(vt)

    pairs = []
    skipped = []

    vp_qs = VendorPayment.objects.filter(
        serial_num__in=list(by_serial.keys()),
        debit_transaction__isnull=False,
        is_reversed=False,
    ).select_related('supplier', 'debit_transaction', 'purchase_order').order_by('serial_num')

    if lock:
        vp_qs = vp_qs.select_for_update()

    for vp in vp_qs:
        dup_vt = vp.debit_transaction
        if dup_vt is None:
            continue
        if dup_vt.reason != 'purchase_payments' or dup_vt.transaction_type != 'debit' or dup_vt.is_reversed:
            skipped.append((vp, f"linked VT #{dup_vt.serial} is not an active purchase_payments debit"))
            continue

        cands = [
            vt for vt in by_serial.get(int(vp.serial_num), [])
            if vt.id != dup_vt.id
            and vt.account_id == dup_vt.account_id
            and vt.debit == dup_vt.debit == vp.amount
            and vt.created_at < dup_vt.created_at
        ]
        if len(cands) == 1:
            pairs.append((vp, cands[0], dup_vt))
        elif len(cands) > 1:
            skipped.append((vp, f"ambiguous: {len(cands)} unlinked candidate VTs found"))

    return pairs, skipped


class Command(BaseCommand):
    help = (
        "Safely consolidate pre-fix VendorPayment double-debit duplicate transactions "
        "onto the original imported VendorTransaction. Dry-run by default; pass --apply to persist."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply',
            action='store_true',
            default=False,
            help='Persist deduplication atomically and recalculate affected supplier account ledgers.',
        )

    def handle(self, *args, **options):
        apply_mode = bool(options.get('apply'))
        mode_label = 'APPLY' if apply_mode else 'DRY-RUN (read-only)'
        self.stdout.write(self.style.MIGRATE_HEADING(
            f"=== VendorPayment Duplicate Debit Deduplication [{mode_label}] ==="
        ))

        before_vaults = dict(Vault.objects.order_by('id').values_list('id', 'current_balance'))
        before_accounts = dict(VendorAccount.objects.order_by('id').values_list('id', 'current_balance'))

        if not apply_mode:
            pairs, skipped = _find_duplicate_pairs(lock=False)
            self._print_report(pairs, skipped, before_accounts)
            self.stdout.write(self.style.WARNING(
                "\nDry-run complete. Zero database records were modified. Re-run with --apply to persist."
            ))
            return

        with transaction.atomic():
            pairs, skipped = _find_duplicate_pairs(lock=True)
            repaired = []
            touched_account_ids = set()

            for vp, orig_vt, dup_vt in pairs:
                account = VendorAccount.objects.select_for_update().get(pk=orig_vt.account_id)
                touched_account_ids.add(account.pk)
                prev_balance = account.current_balance

                # 1. Preserve PO link onto original VT if missing
                if orig_vt.purchase_order_id is None and dup_vt.purchase_order_id is not None:
                    orig_vt.purchase_order_id = dup_vt.purchase_order_id
                    orig_vt.save(update_fields=['purchase_order'])

                # 2. Move any Settlement allocations from duplicate VT -> original VT
                moved_settlements = Settlement.objects.filter(
                    payment_transaction_id=dup_vt.pk
                ).update(payment_transaction_id=orig_vt.pk)

                # 3. Relink VendorPayment -> original VT
                dup_serial = dup_vt.serial
                dup_id = dup_vt.pk
                vp.debit_transaction = orig_vt
                vp.save(update_fields=['debit_transaction'])

                # 4. Remove erroneous duplicate debit VT
                dup_vt.delete()

                # 5. Recalculate supplier ledger running balances & overdue metrics
                new_balance = TreasuryService.recalculate_vendor_account_ledger(account)
                TreasuryService.sync_vendor_due_balances(account)

                repaired.append({
                    'vp_id': vp.pk,
                    'vp_serial': vp.serial_num,
                    'supplier_id': vp.supplier_id,
                    'supplier_name': vp.supplier.name,
                    'kept_vt_id': orig_vt.pk,
                    'kept_vt_serial': orig_vt.serial,
                    'removed_dup_vt_id': dup_id,
                    'removed_dup_vt_serial': dup_serial,
                    'amount': str(vp.amount),
                    'purchase_order_id': orig_vt.purchase_order_id,
                    'moved_settlements': moved_settlements,
                    'previous_account_balance': str(prev_balance),
                    'new_account_balance': str(new_balance),
                })

            # Invariant check: zero vault balances changed & zero unrelated supplier accounts changed
            after_vaults = dict(Vault.objects.order_by('id').values_list('id', 'current_balance'))
            if after_vaults != before_vaults:
                raise CommandError("INVARIANT FAILURE: Vault balances changed during deduplication. Rolling back.")

            after_accounts = dict(VendorAccount.objects.order_by('id').values_list('id', 'current_balance'))
            for acc_id, bal in before_accounts.items():
                if acc_id not in touched_account_ids and after_accounts.get(acc_id) != bal:
                    raise CommandError(
                        f"INVARIANT FAILURE: Unrelated VendorAccount #{acc_id} changed. Rolling back."
                    )

            if repaired:
                AuditLogService.log(
                    actor=None,
                    action_type='VENDOR_PAYMENT_DUPLICATE_DEBIT_FIXED',
                    module='treasury',
                    record_id=str(len(repaired)),
                    record_name='VendorPayment duplicate debit deduplication',
                    description=(
                        f"إزالة {len(repaired)} قيد سداد مورد مكرر وإعادة ربط السند بالقيد الأصلي وتصحيح رصيد المورد"
                    ),
                    new_values={'repaired': repaired},
                )

        self._print_report(pairs, skipped, before_accounts)
        self.stdout.write(self.style.SUCCESS(
            f"\nAPPLY complete: deduplicated {len(repaired)} VendorPayment double-debit(s). "
            f"All {len(after_vaults)} vault balances and all unrelated supplier balances verified 100% unchanged."
        ))

    def _print_report(self, pairs, skipped, before_accounts):
        self.stdout.write(f"\nSummary: duplicate pairs found={len(pairs)}, skipped={len(skipped)}")
        for vp, orig_vt, dup_vt in pairs:
            cur_bal = before_accounts.get(orig_vt.account_id, Decimal('0.00'))
            expected_bal = cur_bal + dup_vt.debit
            self.stdout.write(
                f"  VP #{vp.serial_num} (id={vp.pk}, {vp.supplier.name}, {vp.amount:,.2f} ج.م): "
                f"relink from duplicate VT #{dup_vt.serial} (id={dup_vt.pk}) -> original VT #{orig_vt.serial} (id={orig_vt.pk}), "
                f"keep PO={dup_vt.purchase_order_id or orig_vt.purchase_order_id}, "
                f"account balance: {cur_bal:,.2f} -> {expected_bal:,.2f} ج.م"
            )
        for vp, reason in skipped:
            self.stdout.write(self.style.WARNING(f"  SKIPPED VP #{vp.serial_num}: {reason}"))

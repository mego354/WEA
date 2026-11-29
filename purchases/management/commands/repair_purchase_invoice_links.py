"""
Safe, dry-run-first, idempotent, audited management command to repair legacy
PurchaseOrder <-> VendorTransaction invoice links and invoiced_at timestamps.

Usage:
    python manage.py repair_purchase_invoice_links          # Dry-run (default)
    python manage.py repair_purchase_invoice_links --apply  # Persist verified links
"""
import re
from datetime import datetime, time
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from accounts.services import AuditLogService
from purchases.models import PurchaseOrder
from treasury.models import VendorAccount, VendorTransaction


class Command(BaseCommand):
    help = (
        "Link legacy PurchaseOrders to their verified VendorTransaction(reason='purchase') "
        "entries and populate invoiced_at from accounting evidence. Dry-run by default."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Persist verified links and invoiced_at timestamps (without this flag, runs in dry-run mode).',
        )

    @staticmethod
    def _find_verified_candidates(order: PurchaseOrder):
        """
        Return a list of verified matching VendorTransaction rows for `order`.
        Match criteria:
          1. Same supplier (VendorAccount)
          2. reason='purchase', transaction_type='credit', is_reversed=False
          3. Unlinked (purchase_order_id IS NULL) or already linked to this order
          4. Exact order_number token match in description AND exact credit == order.grand_total
        """
        already_linked = list(
            VendorTransaction.objects.filter(
                purchase_order=order,
                reason='purchase',
                transaction_type='credit',
                is_reversed=False,
            ).order_by('id')
        )
        if already_linked:
            return already_linked

        account = VendorAccount.objects.filter(supplier=order.supplier).first()
        if not account or not order.order_number:
            return []

        raw_key = order.order_number.lstrip('#').strip()
        if not raw_key:
            return []

        pat = re.compile(r'(^|[^\dA-Za-z])(#?' + re.escape(raw_key) + r')($|[^\dA-Za-z])')
        candidates = VendorTransaction.objects.filter(
            account=account,
            purchase_order__isnull=True,
            reason='purchase',
            transaction_type='credit',
            is_reversed=False,
            credit=order.grand_total,
            description__icontains=raw_key,
        ).order_by('id')

        return [tx for tx in candidates if pat.search(tx.description or '')]

    @staticmethod
    def _derive_invoiced_at(tx: VendorTransaction):
        if tx.transaction_date:
            return timezone.make_aware(datetime.combine(tx.transaction_date, time(12, 0)))
        if tx.created_at:
            return tx.created_at
        return timezone.now()

    def handle(self, *args, **options):
        apply_changes = options['apply']
        mode_label = "APPLY" if apply_changes else "DRY-RUN"

        repaired = []
        skipped = []
        ambiguous = []
        unmatched = []

        orders = PurchaseOrder.objects.exclude(status__in=['cancelled', 'rejected']).select_related('supplier').order_by('id')

        for po in orders:
            # Skip orders that are not in a ledger-posted lifecycle state unless already linked
            existing_direct = VendorTransaction.objects.filter(
                purchase_order=po,
                reason='purchase',
                transaction_type='credit',
                is_reversed=False,
            ).order_by('id').first()

            if existing_direct and po.invoiced_at:
                skipped.append((po.id, po.order_number, 'already_linked_and_invoiced'))
                continue

            if po.status != 'settled' and not existing_direct:
                skipped.append((po.id, po.order_number, f'status={po.status}'))
                continue

            matches = self._find_verified_candidates(po)
            if len(matches) == 1:
                tx = matches[0]
                invoiced_dt = po.invoiced_at or self._derive_invoiced_at(tx)
                repaired.append((po, tx, invoiced_dt))
            elif len(matches) > 1:
                ambiguous.append((po.id, po.order_number, [m.id for m in matches]))
            else:
                unmatched.append((po.id, po.order_number, str(po.grand_total)))

        self.stdout.write(f"[{mode_label}] Summary:")
        self.stdout.write(f"  - Repaired (verified 1-to-1 match): {len(repaired)}")
        self.stdout.write(f"  - Skipped (already linked / non-settled): {len(skipped)}")
        self.stdout.write(f"  - Ambiguous (multiple matches, skipped): {len(ambiguous)}")
        self.stdout.write(f"  - Unmatched (left unposted): {len(unmatched)}")

        for po, tx, inv_dt in repaired:
            self.stdout.write(
                f"  [REPAIR] PO id={po.id} ({po.order_number}) <-> VendorTx id={tx.id} "
                f"(credit={tx.credit}, invoiced_at={inv_dt.isoformat()})"
            )
        for po_id, num, tx_ids in ambiguous:
            self.stdout.write(self.style.WARNING(f"  [AMBIGUOUS] PO id={po_id} ({num}) matched tx_ids={tx_ids}"))
        for po_id, num, total in unmatched:
            self.stdout.write(self.style.WARNING(f"  [UNMATCHED] PO id={po_id} ({num}, total={total}) -> left unposted"))

        if not apply_changes:
            self.stdout.write(self.style.WARNING("Dry-run complete. Re-run with --apply to persist verified links."))
            return

        if not repaired:
            self.stdout.write(self.style.SUCCESS("Nothing to repair. Command is idempotent."))
            return

        repaired_summary = []
        with transaction.atomic():
            for po, tx, inv_dt in repaired:
                po_locked = PurchaseOrder.objects.select_for_update().get(pk=po.pk)
                tx_locked = VendorTransaction.objects.select_for_update().get(pk=tx.pk)

                if tx_locked.purchase_order_id is None:
                    tx_locked.purchase_order = po_locked
                    tx_locked.save(update_fields=['purchase_order'])

                if not po_locked.invoiced_at:
                    po_locked.invoiced_at = inv_dt
                    po_locked.save(update_fields=['invoiced_at', 'updated_at'])

                repaired_summary.append({'po_id': po_locked.id, 'order_number': po_locked.order_number, 'tx_id': tx_locked.id})

            AuditLogService.log(
                action_type='PURCHASE_ORDER_UPDATED',
                module='purchases',
                actor=None,
                record_type='PurchaseOrder',
                record_name='Legacy Purchase Invoice Link Repair',
                description=f"ربط {len(repaired_summary)} أمر شراء قديم بقيود حسابات الموردين وتحديث تاريخ الفوترة بدون تعديل أي مبالغ مالية",
                new_values={
                    'repaired_count': len(repaired_summary),
                    'repaired': repaired_summary,
                    'ambiguous_count': len(ambiguous),
                    'unmatched_count': len(unmatched),
                },
            )

        self.stdout.write(self.style.SUCCESS(f"Successfully repaired {len(repaired_summary)} purchase order invoice link(s)."))

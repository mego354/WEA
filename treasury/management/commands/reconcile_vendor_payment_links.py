"""
Safe, idempotent, dry-run-by-default reconciliation command for linking
historical unlinked VendorPayment records to their exact corresponding
VendorTransaction(reason='purchase_payments') records.

Updates ONLY `VendorPayment.debit_transaction_id`.
Never creates/deletes transactions, never modifies balances, vault logs,
payment statuses, dates, amounts, suppliers, or purchase orders.
"""

import re
from collections import defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum

from accounts.services import AuditLogService
from treasury.models import Vault, VendorAccount, VendorPayment, VendorTransaction


TOKEN_RE = re.compile(r'(?<!\d)#(\d+)(?!\d)')


def _snapshot_balances():
    """Capture exact aggregate & per-record balances for invariant verification."""
    vendor_balances = dict(
        VendorAccount.objects.order_by('id').values_list('id', 'current_balance')
    )
    vault_balances = dict(
        Vault.objects.order_by('id').values_list('id', 'current_balance')
    )
    vendor_total = VendorAccount.objects.aggregate(s=Sum('current_balance'))['s'] or Decimal('0.00')
    vault_total = Vault.objects.aggregate(s=Sum('current_balance'))['s'] or Decimal('0.00')
    return {
        'vendor_balances': vendor_balances,
        'vault_balances': vault_balances,
        'vendor_total': vendor_total,
        'vault_total': vault_total,
    }


def _evaluate_matches(*, lock=False):
    """
    Inspect all unlinked VendorPayments and unlinked VendorTransactions(reason='purchase_payments')
    and classify every record into deterministic 1:1 matches, ambiguous matches,
    invalid/rejected token candidates, unmatched payments, and unmatched transactions.
    """
    vp_qs = VendorPayment.objects.filter(
        debit_transaction__isnull=True,
        is_reversed=False,
    ).select_related('supplier').order_by('serial_num', 'id')

    vt_qs = VendorTransaction.objects.filter(
        reason='purchase_payments',
        transaction_type='debit',
        is_reversed=False,
        vendor_payment__isnull=True,
    ).select_related('account__supplier').order_by('serial', 'id')

    if lock:
        vp_qs = vp_qs.select_for_update()
        vt_qs = vt_qs.select_for_update()

    unlinked_vps = list(vp_qs)
    unlinked_vts = list(vt_qs)

    # Index unlinked VTs by exact '#<serial>' tokens present in description
    vts_by_token = defaultdict(list)
    vts_without_token = []
    for vt in unlinked_vts:
        tokens = {int(t) for t in TOKEN_RE.findall(vt.description or '')}
        if not tokens:
            vts_without_token.append(vt)
        for tok in tokens:
            vts_by_token[tok].append(vt)

    valid_edges = []       # (vp, vt) satisfying supplier + amount + token
    rejected = []          # (vp, vt, reason_str) where token matched but supplier/amount failed
    vp_to_vts = defaultdict(list)
    vt_to_vps = defaultdict(list)

    for vp in unlinked_vps:
        token_cands = vts_by_token.get(int(vp.serial_num), [])
        for vt in token_cands:
            reasons = []
            if vt.account.supplier_id != vp.supplier_id:
                reasons.append(
                    f"supplier mismatch (VP supplier={vp.supplier_id}, VT supplier={vt.account.supplier_id})"
                )
            if vt.debit != vp.amount:
                reasons.append(
                    f"amount mismatch (VP amount={vp.amount}, VT debit={vt.debit})"
                )
            if reasons:
                rejected.append((vp, vt, '; '.join(reasons)))
            else:
                valid_edges.append((vp, vt))
                vp_to_vts[vp.id].append(vt)
                vt_to_vps[vt.id].append(vp)

    matched_pairs = []
    ambiguous_vps = []
    ambiguous_vts = []
    matched_vp_ids = set()
    matched_vt_ids = set()

    for vp, vt in valid_edges:
        vp_deg = len(vp_to_vts[vp.id])
        vt_deg = len(vt_to_vps[vt.id])
        if vp_deg == 1 and vt_deg == 1:
            matched_pairs.append((vp, vt))
            matched_vp_ids.add(vp.id)
            matched_vt_ids.add(vt.id)
        else:
            if vp_deg > 1 and vp not in ambiguous_vps:
                ambiguous_vps.append(vp)
            if vt_deg > 1 and vt not in ambiguous_vts:
                ambiguous_vts.append(vt)

    ambiguous_vp_ids = {vp.id for vp in ambiguous_vps}
    ambiguous_vt_ids = {vt.id for vt in ambiguous_vts}

    unmatched_vps = [
        vp for vp in unlinked_vps
        if vp.id not in matched_vp_ids and vp.id not in ambiguous_vp_ids
    ]
    unmatched_vts = [
        vt for vt in unlinked_vts
        if vt.id not in matched_vt_ids and vt.id not in ambiguous_vt_ids
    ]

    return {
        'unlinked_vps_count': len(unlinked_vps),
        'unlinked_vts_count': len(unlinked_vts),
        'matched_pairs': matched_pairs,
        'ambiguous_vps': ambiguous_vps,
        'ambiguous_vts': ambiguous_vts,
        'rejected': rejected,
        'unmatched_vps': unmatched_vps,
        'unmatched_vts': unmatched_vts,
    }


class Command(BaseCommand):
    help = (
        "Safely reconcile unlinked VendorPayment.debit_transaction FKs against existing "
        "VendorTransaction(reason='purchase_payments') rows. Dry-run by default; pass --apply to persist."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply',
            action='store_true',
            default=False,
            help='Persist deterministic 1:1 VendorPayment.debit_transaction_id updates inside an atomic transaction.',
        )

    def handle(self, *args, **options):
        apply_mode = bool(options.get('apply'))
        mode_label = 'APPLY' if apply_mode else 'DRY-RUN (read-only)'
        self.stdout.write(self.style.MIGRATE_HEADING(f"=== VendorPayment <-> VendorTransaction Link Reconciliation [{mode_label}] ==="))

        before_snap = _snapshot_balances()
        self.stdout.write(
            f"Before snapshot: VendorAccounts={len(before_snap['vendor_balances'])} "
            f"(sum={before_snap['vendor_total']:,.2f} ج.م), "
            f"Vaults={len(before_snap['vault_balances'])} "
            f"(sum={before_snap['vault_total']:,.2f} ج.م)"
        )

        if not apply_mode:
            result = _evaluate_matches(lock=False)
            self._print_report(result)
            self.stdout.write(self.style.WARNING(
                "\nDry-run complete. Zero database records were modified. Re-run with --apply to persist matched FK links."
            ))
            return

        with transaction.atomic():
            result = _evaluate_matches(lock=True)
            matched_pairs = result['matched_pairs']

            updated_pairs = []
            for vp, vt in matched_pairs:
                # Revalidate immediately before update
                if vp.debit_transaction_id is not None:
                    raise CommandError(f"Invariant failure: VendorPayment #{vp.serial_num} already linked.")
                if vt.account.supplier_id != vp.supplier_id or vt.debit != vp.amount:
                    raise CommandError(f"Invariant failure: match mismatch for VP #{vp.serial_num} <-> VT #{vt.serial}.")
                VendorPayment.objects.filter(pk=vp.pk, debit_transaction__isnull=True).update(
                    debit_transaction_id=vt.pk
                )
                updated_pairs.append({'vp_id': vp.pk, 'vp_serial': vp.serial_num, 'vt_id': vt.pk, 'vt_serial': vt.serial})

            after_snap = _snapshot_balances()
            if (
                after_snap['vendor_balances'] != before_snap['vendor_balances']
                or after_snap['vault_balances'] != before_snap['vault_balances']
            ):
                raise CommandError(
                    "CRITICAL INVARIANT FAILURE: Supplier or Vault balances changed during FK-only reconciliation. Rolling back."
                )

            if updated_pairs:
                AuditLogService.log(
                    actor=None,
                    action_type='VENDOR_PAYMENT_LINKS_RECONCILED',
                    module='treasury',
                    record_id=str(len(updated_pairs)),
                    record_name='VendorPayment.debit_transaction backfill',
                    description=(
                        f"ربط {len(updated_pairs)} سند صرف مورد بقيودها المحاسبية المطابقة (تحديث FK فقط دون تعديل الأرصدة)"
                    ),
                    new_values={
                        'linked_count': len(updated_pairs),
                        'pairs': updated_pairs[:50],
                        'unmatched_payments_count': len(result['unmatched_vps']),
                        'unmatched_transactions_count': len(result['unmatched_vts']),
                    },
                )

        self._print_report(result)
        self.stdout.write(self.style.SUCCESS(
            f"\nAPPLY complete: linked {len(updated_pairs)} VendorPayment record(s). "
            f"All {len(after_snap['vendor_balances'])} supplier balances and {len(after_snap['vault_balances'])} vault balances verified 100% unchanged."
        ))

    def _print_report(self, result):
        matched = result['matched_pairs']
        self.stdout.write(
            f"\nSummary: unlinked VPs={result['unlinked_vps_count']}, "
            f"unlinked VTs(purchase_payments)={result['unlinked_vts_count']}, "
            f"deterministic 1:1 matches={len(matched)}, "
            f"ambiguous VPs={len(result['ambiguous_vps'])}, "
            f"ambiguous VTs={len(result['ambiguous_vts'])}, "
            f"rejected candidates={len(result['rejected'])}, "
            f"unmatched VPs={len(result['unmatched_vps'])}, "
            f"unmatched VTs={len(result['unmatched_vts'])}"
        )

        if matched:
            self.stdout.write("\nDeterministic 1:1 matches (VP -> VT):")
            for vp, vt in matched:
                self.stdout.write(
                    f"  VP id={vp.id} #{vp.serial_num} ({vp.supplier.name}, {vp.amount:,.2f} ج.م, status={vp.status}) "
                    f"-> VT id={vt.id} #{vt.serial} (debit={vt.debit:,.2f} ج.م)"
                )

        if result['ambiguous_vps'] or result['ambiguous_vts']:
            self.stdout.write(self.style.WARNING("\nAmbiguous candidates (SKIPPED):"))
            for vp in result['ambiguous_vps']:
                self.stdout.write(f"  Ambiguous VP id={vp.id} #{vp.serial_num} ({vp.supplier.name}, {vp.amount:,.2f} ج.م)")
            for vt in result['ambiguous_vts']:
                self.stdout.write(f"  Ambiguous VT id={vt.id} #{vt.serial} ({vt.account.supplier.name}, {vt.debit:,.2f} ج.م)")

        if result['rejected']:
            self.stdout.write(self.style.WARNING("\nRejected candidates (SKIPPED):"))
            for vp, vt, reason in result['rejected']:
                self.stdout.write(f"  Rejected VP #{vp.serial_num} <-> VT #{vt.serial}: {reason}")

        if result['unmatched_vps']:
            self.stdout.write("\nUnmatched / Orphan VendorPayments (left untouched):")
            for vp in result['unmatched_vps']:
                self.stdout.write(
                    f"  Unmatched VP id={vp.id} #{vp.serial_num} ({vp.supplier.name}, "
                    f"{vp.amount:,.2f} ج.م, date={vp.payment_date}, status={vp.status})"
                )

        if result['unmatched_vts']:
            self.stdout.write("\nUnmatched VendorTransactions (left untouched):")
            for vt in result['unmatched_vts']:
                self.stdout.write(
                    f"  Unmatched VT id={vt.id} #{vt.serial} ({vt.account.supplier.name}, "
                    f"debit={vt.debit:,.2f} ج.م, date={vt.transaction_date}, desc={vt.description!r})"
                )

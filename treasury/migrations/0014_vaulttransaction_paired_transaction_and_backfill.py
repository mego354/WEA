from django.db import migrations, models
import django.db.models.deletion


def backfill_paired_vault_transfers(apps, schema_editor):
    """
    Safely backfills `VaultTransaction.paired_transaction` for historical paired
    vault transfers (`vault_transfer_out` <-> `vault_transfer_in`) without modifying
    any balances, amounts, or journal entries:
    1. Pass 1 (Authoritative): Uses `SecurityAuditLog(action_type='VAULT_TRANSFER')`
       `new_values['outflow_tx_id']` / `new_values['inflow_tx_id']` when both rows exist,
       match counterparty vaults & exact amount, and are unpaired.
    2. Pass 2 (Strict 1:1 Deterministic Fallback): Pairs remaining unpaired legs ONLY
       when there is a unique mutual 1:1 match on (src_vault, dst_vault, amount,
       created_by_id) within +/- 5 seconds. Ambiguous pairs are intentionally left
       unpaired.
    """
    VaultTransaction = apps.get_model('treasury', 'VaultTransaction')
    SecurityAuditLog = apps.get_model('accounts', 'SecurityAuditLog')

    used_inflow_ids = set(
        VaultTransaction.objects.filter(paired_transaction_id__isnull=False)
        .values_list('paired_transaction_id', flat=True)
    )
    used_outflow_ids = set(
        VaultTransaction.objects.filter(paired_transaction_id__isnull=False)
        .values_list('id', flat=True)
    )

    outflows = {
        tx.id: tx
        for tx in VaultTransaction.objects.filter(
            reference_type='vault_transfer_out',
            paired_transaction_id__isnull=True,
        ).order_by('id')
    }
    inflows = {
        tx.id: tx
        for tx in VaultTransaction.objects.filter(
            reference_type='vault_transfer_in',
        ).exclude(id__in=used_inflow_ids).order_by('id')
    }
    if not outflows or not inflows:
        return

    # Pass 1: Authoritative SecurityAuditLog pairing
    audit_logs = SecurityAuditLog.objects.filter(action_type='VAULT_TRANSFER').only('new_values')
    for log in audit_logs.iterator():
        nv = log.new_values if isinstance(log.new_values, dict) else {}
        out_id = nv.get('outflow_tx_id')
        in_id = nv.get('inflow_tx_id')
        if not out_id or not in_id:
            continue
        try:
            out_id_int = int(out_id)
            in_id_int = int(in_id)
        except (TypeError, ValueError):
            continue
        out_tx = outflows.get(out_id_int)
        in_tx = inflows.get(in_id_int)
        if not out_tx or not in_tx:
            continue
        if out_id_int in used_outflow_ids or in_id_int in used_inflow_ids:
            continue
        if (
            out_tx.amount == in_tx.amount
            and out_tx.reference_id == in_tx.vault_id
            and in_tx.reference_id == out_tx.vault_id
        ):
            VaultTransaction.objects.filter(pk=out_tx.id).update(paired_transaction_id=in_tx.id)
            used_outflow_ids.add(out_id_int)
            used_inflow_ids.add(in_id_int)

    # Pass 2: Strict mutual 1:1 deterministic matching for remaining unpaired rows
    rem_outflows = [tx for oid, tx in outflows.items() if oid not in used_outflow_ids]
    rem_inflows = [tx for iid, tx in inflows.items() if iid not in used_inflow_ids]
    if not rem_outflows or not rem_inflows:
        return

    inflows_by_key = {}
    for in_tx in rem_inflows:
        key = (in_tx.reference_id, in_tx.vault_id, in_tx.amount, in_tx.created_by_id)
        inflows_by_key.setdefault(key, []).append(in_tx)

    out_candidates = {}
    in_candidate_counts = {}
    for out_tx in rem_outflows:
        key = (out_tx.vault_id, out_tx.reference_id, out_tx.amount, out_tx.created_by_id)
        matches = []
        for in_tx in inflows_by_key.get(key, []):
            if out_tx.created_at and in_tx.created_at:
                diff_s = abs((in_tx.created_at - out_tx.created_at).total_seconds())
                if diff_s <= 5.0:
                    matches.append(in_tx)
        if len(matches) == 1:
            target_in = matches[0]
            out_candidates[out_tx.id] = target_in.id
            in_candidate_counts[target_in.id] = in_candidate_counts.get(target_in.id, 0) + 1

    for out_id, in_id in out_candidates.items():
        if in_candidate_counts.get(in_id) == 1:
            VaultTransaction.objects.filter(pk=out_id).update(paired_transaction_id=in_id)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('treasury', '0013_vault_account_number_vault_bank_name_and_more'),
        ('accounts', '0029_add_collections_pdf_permission'),
    ]

    operations = [
        migrations.AddField(
            model_name='vaulttransaction',
            name='paired_transaction',
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='paired_counterpart',
                to='treasury.vaulttransaction',
                verbose_name='الحركة المقابلة (تحويل)',
            ),
        ),
        migrations.RunPython(backfill_paired_vault_transfers, noop_reverse),
    ]

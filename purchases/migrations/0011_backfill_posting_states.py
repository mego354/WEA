from django.db import migrations


def backfill_purchases_posting_states(apps, schema_editor):
    """
    Safely infer `stock_posted` and `financial_posted` metadata for historical
    PurchaseOrder and PurchaseReturnOrder records strictly from persisted evidence
    (InventoryMemo & active non-reversed VendorTransaction records).
    NEVER mutates stock quantities or vendor balances.
    """
    PurchaseOrder = apps.get_model('purchases', 'PurchaseOrder')
    PurchaseReturnOrder = apps.get_model('purchases', 'PurchaseReturnOrder')
    VendorTransaction = apps.get_model('treasury', 'VendorTransaction')

    # 1. PurchaseOrder
    for order in PurchaseOrder.objects.select_related('memo').iterator(chunk_size=500):
        changed = []
        if (order.memo_id and getattr(order.memo, 'status', '') == 'applied') or order.stocked_at:
            order.stock_posted = True
            order.stock_posted_at = order.stocked_at or getattr(order.memo, 'created_at', None) or order.created_at
            changed.extend(['stock_posted', 'stock_posted_at'])

        has_tx = VendorTransaction.objects.filter(
            purchase_order_id=order.pk,
            reason='purchase',
            transaction_type='credit',
            is_reversed=False,
        ).order_by('id').first()
        if has_tx or order.invoiced_at:
            order.financial_posted = True
            order.financial_posted_at = order.invoiced_at or getattr(has_tx, 'created_at', None) or order.created_at
            changed.extend(['financial_posted', 'financial_posted_at'])
        if changed:
            order.save(update_fields=changed)

    # 2. PurchaseReturnOrder
    for ret in PurchaseReturnOrder.objects.select_related('memo').iterator(chunk_size=500):
        changed = []
        if (ret.memo_id and getattr(ret.memo, 'status', '') == 'applied') or ret.dispatched_at:
            ret.stock_posted = True
            ret.stock_posted_at = ret.dispatched_at or getattr(ret.memo, 'created_at', None) or ret.created_at
            changed.extend(['stock_posted', 'stock_posted_at'])

        has_tx = VendorTransaction.objects.filter(
            account__supplier_id=ret.supplier_id,
            reason='purchase_returns',
            transaction_type='debit',
            is_reversed=False,
            description__contains=ret.order_number,
        ).order_by('id').first()
        if has_tx or ret.settled_at or ret.status == 'settled':
            ret.financial_posted = True
            ret.financial_posted_at = ret.settled_at or getattr(has_tx, 'created_at', None) or ret.created_at
            changed.extend(['financial_posted', 'financial_posted_at'])
        if changed:
            ret.save(update_fields=changed)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('purchases', '0010_add_posting_state_and_ledger_fks'),
        ('treasury', '0011_add_posting_state_and_ledger_fks'),
    ]

    operations = [
        migrations.RunPython(backfill_purchases_posting_states, noop_reverse),
    ]

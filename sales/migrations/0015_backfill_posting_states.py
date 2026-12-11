from django.db import migrations


def backfill_sales_posting_states(apps, schema_editor):
    """
    Safely infer `stock_posted` and `financial_posted` metadata for historical
    SalesOrder and SalesReturnOrder records strictly from persisted evidence
    (InventoryMemo & active non-reversed CustomerTransaction records).
    NEVER mutates stock quantities or customer balances.
    """
    SalesOrder = apps.get_model('sales', 'SalesOrder')
    SalesReturnOrder = apps.get_model('sales', 'SalesReturnOrder')
    CustomerTransaction = apps.get_model('sales', 'CustomerTransaction')

    # 1. SalesOrder
    for order in SalesOrder.objects.select_related('memo').iterator(chunk_size=500):
        changed = []
        if order.memo_id and getattr(order.memo, 'status', '') == 'applied':
            order.stock_posted = True
            order.stock_posted_at = getattr(order.memo, 'created_at', None) or order.approved_at or order.created_at
            changed.extend(['stock_posted', 'stock_posted_at'])

        # Check actual active non-reversed CustomerTransaction evidence
        has_tx = CustomerTransaction.objects.filter(
            account__customer_id=order.customer_id,
            reason='sales',
            transaction_type='debit',
            is_reversed=False,
            description__contains=order.order_number,
        ).order_by('id').first()
        if has_tx or order.status == 'invoiced':
            order.financial_posted = True
            order.financial_posted_at = (
                getattr(has_tx, 'created_at', None)
                or order.approved_at
                or order.created_at
            )
            changed.extend(['financial_posted', 'financial_posted_at'])
        if changed:
            order.save(update_fields=changed)

    # 2. SalesReturnOrder
    for ret in SalesReturnOrder.objects.select_related('memo').iterator(chunk_size=500):
        changed = []
        if (ret.memo_id and getattr(ret.memo, 'status', '') == 'applied') or ret.stocked_at:
            ret.stock_posted = True
            ret.stock_posted_at = ret.stocked_at or getattr(ret.memo, 'created_at', None) or ret.created_at
            changed.extend(['stock_posted', 'stock_posted_at'])

        has_tx = CustomerTransaction.objects.filter(
            account__customer_id=ret.customer_id,
            reason='sales_return',
            transaction_type='credit',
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
        ('sales', '0014_add_posting_state_and_ledger_fks'),
    ]

    operations = [
        migrations.RunPython(backfill_sales_posting_states, noop_reverse),
    ]

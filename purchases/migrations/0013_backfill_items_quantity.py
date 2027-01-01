from decimal import Decimal
from django.db import migrations
from django.db.models import Count, Sum


def backfill_purchase_items_quantity(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    PurchaseOrder = apps.get_model('purchases', 'PurchaseOrder')
    PurchaseReturnOrder = apps.get_model('purchases', 'PurchaseReturnOrder')

    for po in PurchaseOrder.objects.using(db_alias).filter(items_quantity=Decimal('0.00')).annotate(
        c=Count('items'), q=Sum('items__quantity')
    ).filter(c__gt=0):
        PurchaseOrder.objects.using(db_alias).filter(pk=po.pk).update(
            items_count=po.c,
            items_quantity=po.q or Decimal('0.00'),
        )

    for pr in PurchaseReturnOrder.objects.using(db_alias).filter(items_quantity=Decimal('0.00')).annotate(
        c=Count('items'), q=Sum('items__quantity')
    ).filter(c__gt=0):
        PurchaseReturnOrder.objects.using(db_alias).filter(pk=pr.pk).update(
            items_count=pr.c,
            items_quantity=pr.q or Decimal('0.00'),
        )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('purchases', '0012_purchasereturnorder_discount_total_and_more'),
    ]

    operations = [
        migrations.RunPython(backfill_purchase_items_quantity, noop_reverse),
    ]

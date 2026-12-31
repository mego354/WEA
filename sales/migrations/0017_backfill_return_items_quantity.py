from decimal import Decimal
from django.db import migrations
from django.db.models import Count, Sum


def backfill_sales_return_items_quantity(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    SalesReturnOrder = apps.get_model('sales', 'SalesReturnOrder')

    for sr in SalesReturnOrder.objects.using(db_alias).filter(items_quantity=Decimal('0.00')).annotate(
        c=Count('items'), q=Sum('items__quantity')
    ).filter(c__gt=0):
        SalesReturnOrder.objects.using(db_alias).filter(pk=sr.pk).update(
            items_count=sr.c,
            items_quantity=sr.q or Decimal('0.00'),
        )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0016_protect_contact_history_fks'),
    ]

    operations = [
        migrations.RunPython(backfill_sales_return_items_quantity, noop_reverse),
    ]

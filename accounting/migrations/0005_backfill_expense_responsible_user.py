from django.db import migrations


def backfill_expense_responsible_user(apps, schema_editor):
    ExpenseVoucher = apps.get_model('accounting', 'ExpenseVoucher')
    for ev in ExpenseVoucher.objects.filter(responsible_user__isnull=True, created_by__isnull=False):
        ev.responsible_user_id = ev.created_by_id
        ev.save(update_fields=['responsible_user_id'])


class Migration(migrations.Migration):
    dependencies = [
        ('accounting', '0004_hr_financials_restructure'),
    ]

    operations = [
        migrations.RunPython(backfill_expense_responsible_user, migrations.RunPython.noop),
    ]

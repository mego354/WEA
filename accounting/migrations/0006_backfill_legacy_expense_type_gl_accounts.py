from django.db import migrations


LEGACY_EXPENSE_TYPE_GL_BACKFILL = (
    ('بدل انتقال وزيارات', '6400'),
    ('ضيافة وهدايا عينات', '6500'),
)


def backfill_legacy_expense_type_gl_accounts(apps, schema_editor):
    """Map legacy NULL-only ExpenseType records to their matching COA expense accounts.

    Strictly additive: never overwrites any administrator-configured `gl_account`,
    and safely skips if the target account or ExpenseType does not exist.
    """
    ExpenseType = apps.get_model('master_data', 'ExpenseType')
    Account = apps.get_model('accounting', 'Account')
    for et_name, account_code in LEGACY_EXPENSE_TYPE_GL_BACKFILL:
        acc = Account.objects.filter(
            code=account_code,
            account_type='expense',
            is_control_account=False,
        ).first()
        if not acc:
            continue
        ExpenseType.objects.filter(
            name=et_name,
            gl_account__isnull=True,
        ).update(gl_account_id=acc.pk)


class Migration(migrations.Migration):
    dependencies = [
        ('accounting', '0005_backfill_expense_responsible_user'),
        ('master_data', '0019_expensetype_display_order_expensetype_gl_account'),
    ]

    operations = [
        migrations.RunPython(
            backfill_legacy_expense_type_gl_accounts,
            migrations.RunPython.noop,
        ),
    ]

from django.db import migrations


def set_builtin_default_account_status_customer(apps, schema_editor):
    ReportDefinition = apps.get_model('reports', 'ReportDefinition')
    for rd in ReportDefinition.objects.filter(is_builtin=True):
        defaults = dict(rd.default_filters or {})
        if defaults.get('account_status') == 'all':
            defaults['account_status'] = 'customer'
            rd.default_filters = defaults
            rd.save(update_fields=['default_filters'])


def revert_builtin_default_account_status(apps, schema_editor):
    ReportDefinition = apps.get_model('reports', 'ReportDefinition')
    for rd in ReportDefinition.objects.filter(is_builtin=True, slug__in=['user-performance', 'account-status']):
        defaults = dict(rd.default_filters or {})
        if defaults.get('account_status') == 'customer':
            defaults['account_status'] = 'all'
            rd.default_filters = defaults
            rd.save(update_fields=['default_filters'])


class Migration(migrations.Migration):

    dependencies = [
        ('reports', '0004_seed_builtin_reports'),
    ]

    operations = [
        migrations.RunPython(
            set_builtin_default_account_status_customer,
            revert_builtin_default_account_status,
        ),
    ]

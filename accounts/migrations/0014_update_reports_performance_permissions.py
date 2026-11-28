from django.db import migrations


OBSOLETE_CODENAMES = [
    'performance:analysis/view',
    'performance:analysis/export',
    'performance:daily/view',
    'performance:daily/export',
    'performance:detailed/view',
    'performance:detailed/export',
    'reports:financial/view',
    'reports:financial/export',
    'reports:sales/view',
    'reports:sales/export',
    'reports:inventory/view',
    'reports:inventory/export',
    'reports:activities/view',
    'reports:activities/export',
]

LEGACY_REPORT_EXPORT_CODENAMES = {
    'reports:financial/export',
    'reports:sales/export',
    'reports:inventory/export',
    'reports:activities/export',
}


def update_permissions(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    # Ensure new permissions exist
    rep_ct = ContentType.objects.filter(app_label='reports', model='salestarget').first()
    if not rep_ct:
        rep_ct = ContentType.objects.filter(app_label='reports').first()
    set_ct = ContentType.objects.filter(app_label='master_data', model='companyprofile').first()
    if not set_ct:
        set_ct = ContentType.objects.filter(app_label='master_data').first()

    export_perm = None
    if rep_ct:
        export_perm, _ = Permission.objects.update_or_create(
            codename='reports:hub/export',
            content_type=rep_ct,
            defaults={'name': 'تصدير التقارير بصيغتي PDF و Excel'},
        )
    manage_perm = None
    if set_ct:
        manage_perm, _ = Permission.objects.update_or_create(
            codename='settings:reports/manage',
            content_type=set_ct,
            defaults={'name': 'إنشاء وتعديل وتعطيل تعريفات التقارير وتخصيص أقسامها وفلاترها'},
        )

    # Preserve export capability for any role that previously held any legacy report export permission
    if export_perm:
        legacy_export_ids = set(
            Permission.objects.filter(codename__in=LEGACY_REPORT_EXPORT_CODENAMES).values_list('id', flat=True)
        )
        for role in Role.objects.all():
            role_perm_ids = set(role.permissions.values_list('id', flat=True))
            if role.is_super or (role_perm_ids & legacy_export_ids):
                role.permissions.add(export_perm)

    # Grant settings:reports/manage to superadmin roles
    if manage_perm:
        for role in Role.objects.filter(is_super=True):
            role.permissions.add(manage_perm)

    # Remove obsolete permission codenames cleanly
    Permission.objects.filter(codename__in=OBSOLETE_CODENAMES).delete()


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0013_seed_performance_report_permissions'),
        ('reports', '0004_seed_builtin_reports'),
    ]

    operations = [
        migrations.RunPython(update_permissions, noop_reverse),
    ]

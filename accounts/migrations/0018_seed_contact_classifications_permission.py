from django.db import migrations


PERM_CODENAME = 'settings:contactClassifications/manage'
PERM_LABEL = 'إدارة التخصصات وأنواع الحسابات لجهات الاتصال'


def seed_permission_forward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    ct, _ = ContentType.objects.get_or_create(app_label='master_data', model='contactspecialty')
    perm_obj, _ = Permission.objects.update_or_create(
        codename=PERM_CODENAME,
        defaults={
            'name': PERM_LABEL,
            'content_type': ct,
        },
    )
    # Seed strictly to superadmin role(s) only; configurable for any role via Role Settings
    for role in Role.objects.filter(name__in=['superadmin', 'SuperAdmin']):
        role.permissions.add(perm_obj)


def seed_permission_backward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    Permission.objects.filter(codename=PERM_CODENAME).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0017_split_visit_gps_bypass_permissions'),
    ]

    operations = [
        migrations.RunPython(seed_permission_forward, seed_permission_backward),
    ]

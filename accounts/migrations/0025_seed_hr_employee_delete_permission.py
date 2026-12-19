from django.db import migrations


def seed_hr_employee_delete_permission(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    ct, _ = ContentType.objects.get_or_create(app_label='accounts', model='role')
    perm, _ = Permission.objects.update_or_create(
        codename='hr:employees/delete',
        content_type=ct,
        defaults={'name': 'حذف موظف (بدون أي حركات أو سجلات مرتبطة)'},
    )
    for role in Role.objects.filter(name='superadmin'):
        role.permissions.add(perm)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0024_seed_hr_accounting_defaults'),
    ]

    operations = [
        migrations.RunPython(seed_hr_employee_delete_permission, noop_reverse),
    ]


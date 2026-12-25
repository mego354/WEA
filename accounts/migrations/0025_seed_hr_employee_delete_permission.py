from django.db import migrations


def seed_hr_employee_delete_permission(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    ct, _ = ContentType.objects.get_or_create(app_label='accounts', model='role')
    label = 'حذف موظف (بدون أي حركات أو سجلات مرتبطة)'
    perm = Permission.objects.filter(codename='hr:employees/delete').order_by('id').first()
    if perm is None:
        perm = Permission.objects.create(
            codename='hr:employees/delete',
            content_type=ct,
            name=label,
        )
    elif perm.name != label:
        perm.name = label
        perm.save(update_fields=['name'])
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


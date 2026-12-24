from django.db import migrations


def add_hr_lifecycle_and_leave_override_permissions_forward(apps, schema_editor):
    """
    Additive-only data migration under canonical ContentType(accounts, role):
    seeds hr:payroll/delete, hr:advances/edit, hr:advances/delete, and
    hr:leaves/override_rules strictly to SuperAdmin only (Decision 5),
    preserving all existing Role Settings across production roles.
    """
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    role_ct, _ = ContentType.objects.get_or_create(app_label='accounts', model='role')

    specs = [
        ('hr:payroll/delete', 'حذف كشوف المرتبات وعكس آثارها المالية'),
        ('hr:advances/edit', 'تعديل بيانات وجدول سلف الموظفين'),
        ('hr:advances/delete', 'حذف سلف الموظفين وعكس آثارها المالية'),
        ('hr:leaves/override_rules', 'تجاوز قيود سياسات الإجازات مع توثيق السبب'),
    ]
    super_roles = list(Role.objects.filter(name__in=['superadmin', 'SuperAdmin']))
    for codename, label in specs:
        perm = Permission.objects.filter(codename=codename).order_by('id').first()
        if perm is None:
            perm = Permission.objects.create(
                codename=codename,
                content_type=role_ct,
                name=label,
            )
        elif perm.name != label:
            perm.name = label
            perm.save(update_fields=['name'])
        for role in super_roles:
            role.permissions.add(perm)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0027_seed_hr_attendance_leave_granular_permissions'),
    ]

    operations = [
        migrations.RunPython(add_hr_lifecycle_and_leave_override_permissions_forward, noop_reverse),
    ]

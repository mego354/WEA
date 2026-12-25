from django.db import migrations


def add_hr_granular_permissions_forward(apps, schema_editor):
    """
    Additive-only data migration under canonical ContentType(accounts, role):
    seeds hr:attendance/view_gps_details, hr:attendance/delete,
    hr:attendance/run_absence_detection, and hr:leaves/export without
    overwriting any existing Role Settings.
    """
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    role_ct, _ = ContentType.objects.get_or_create(app_label='accounts', model='role')

    specs = [
        ('hr:attendance/view_gps_details', 'عرض تفاصيل الموقع الجغرافي والإحداثيات وخريطة الحضور', ['superadmin', 'SuperAdmin', 'manager']),
        ('hr:attendance/delete', 'حذف سجلات الحضور اليدوية غير الموثقة بـ GPS', ['superadmin', 'SuperAdmin']),
        ('hr:attendance/run_absence_detection', 'تشغيل رصد الغياب التلقائي اليومي', ['superadmin', 'SuperAdmin', 'manager']),
        ('hr:leaves/export', 'تصدير طلبات وأرصدة الإجازات إلى Excel', ['superadmin', 'SuperAdmin', 'manager']),
    ]
    for codename, label, default_roles in specs:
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
        for role in Role.objects.filter(name__in=default_roles):
            role.permissions.add(perm)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0026_add_address_and_expense_crud_permissions'),
    ]

    operations = [
        migrations.RunPython(add_hr_granular_permissions_forward, noop_reverse),
    ]

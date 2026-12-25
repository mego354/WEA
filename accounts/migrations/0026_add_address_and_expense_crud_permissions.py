from django.db import migrations


def add_permissions_forward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    # Canonical ERP permissions lookup-first (avoid duplicating module-scoped rows on fresh DBs)
    role_ct, _ = ContentType.objects.get_or_create(app_label='accounts', model='role')

    def _get_or_create_erp_perm(codename, label):
        perm = Permission.objects.filter(codename=codename).order_by('id').first()
        if perm is None:
            return Permission.objects.create(
                codename=codename,
                content_type=role_ct,
                name=label,
            )
        if perm.name != label:
            perm.name = label
            perm.save(update_fields=['name'])
        return perm

    # 1. contacts:contacts/add_address
    add_addr_perm = _get_or_create_erp_perm(
        'contacts:contacts/add_address',
        'إضافة عناوين لجهات الاتصال',
    )
    # Seed to canonical roles + any role holding contacts:contacts/edit
    target_addr_roles = Role.objects.filter(
        name__in=['superadmin', 'SuperAdmin', 'manager', 'rep', 'medical_rep', 'rep_bypass_gps']
    )
    for role in target_addr_roles:
        role.permissions.add(add_addr_perm)
    for role in Role.objects.filter(permissions__codename='contacts:contacts/edit').distinct():
        role.permissions.add(add_addr_perm)

    # 2. accounting:expenses/edit & accounting:expenses/delete
    exp_edit_perm = _get_or_create_erp_perm(
        'accounting:expenses/edit',
        'تعديل سندات المصروفات',
    )
    exp_del_perm = _get_or_create_erp_perm(
        'accounting:expenses/delete',
        'حذف سندات المصروفات المعكوسة',
    )
    for role in Role.objects.filter(name__in=['superadmin', 'SuperAdmin']):
        role.permissions.add(exp_edit_perm, exp_del_perm)
    for role in Role.objects.filter(permissions__codename='accounting:expenses/create').distinct():
        role.permissions.add(exp_edit_perm)
    for role in Role.objects.filter(permissions__codename='accounting:expenses/reverse').distinct():
        role.permissions.add(exp_del_perm)


def add_permissions_backward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    Permission.objects.filter(
        codename__in=[
            'contacts:contacts/add_address',
            'accounting:expenses/edit',
            'accounting:expenses/delete',
        ]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0025_seed_hr_employee_delete_permission'),
    ]

    operations = [
        migrations.RunPython(add_permissions_forward, add_permissions_backward),
    ]

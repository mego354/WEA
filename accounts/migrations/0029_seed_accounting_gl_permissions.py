from django.db import migrations


GL_PERMISSIONS = [
    ('accounting:accounts/view', 'عرض شجرة ودليل الحسابات العامة'),
    ('accounting:accounts/manage', 'إنشاء وتعديل وتعطيل وحذف الحسابات المخصصة في دليل الحسابات'),
    ('accounting:journals/list', 'عرض سجل قيود اليومية العامة وتفاصيلها'),
    ('accounting:journals/create', 'إنشاء وتعديل المسودات وترحيل قيود اليومية اليدوية'),
    ('accounting:journals/reverse', 'عكس قيود اليومية المرحلة'),
    ('accounting:periods/view', 'عرض السنوات والفترات المحاسبية'),
    ('accounting:periods/manage', 'إنشاء السنوات المالية وإغلاق وإعادة فتح الفترات وإقفال السنة المالية'),
]


def seed_accounting_gl_permissions_forward(apps, schema_editor):
    """
    Additive-only data migration seeding Stage 6B General Ledger UI permissions
    under canonical ContentType(accounting, account) (matching accounts.0005),
    and assigning them to canonical SuperAdmin and Accountant roles without
    altering any other roles or DataScope settings.
    """
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    ct, _ = ContentType.objects.get_or_create(app_label='accounting', model='account')
    target_roles = list(Role.objects.filter(name__in=['superadmin', 'SuperAdmin', 'accountant', 'Accountant']))

    for codename, label in GL_PERMISSIONS:
        perm = Permission.objects.filter(codename=codename).order_by('id').first()
        if perm is None:
            perm = Permission.objects.create(
                codename=codename,
                content_type=ct,
                name=label,
            )
        elif perm.name != label:
            perm.name = label
            perm.save(update_fields=['name'])
        for role in target_roles:
            role.permissions.add(perm)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0028_seed_hr_payroll_advances_leaves_permissions'),
        ('accounting', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_accounting_gl_permissions_forward, noop_reverse),
    ]

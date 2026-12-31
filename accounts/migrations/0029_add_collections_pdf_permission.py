from django.db import migrations


def add_collections_pdf_permission_forward(apps, schema_editor):
    """
    Additive, idempotent data migration under canonical ContentType(accounts, role):
    registers `sales:collections/pdf` and seeds it to canonical `superadmin` plus any
    active role that already holds `sales:orders/pdf` or `sales:collections/export`,
    preserving all existing Role Settings and custom roles untouched.
    """
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    role_ct, _ = ContentType.objects.get_or_create(app_label='accounts', model='role')
    codename = 'sales:collections/pdf'
    label = 'إصدار وطباعة بيان / سند التحصيل PDF'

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

    super_roles = list(Role.objects.filter(name__in=['superadmin', 'SuperAdmin']))
    for role in super_roles:
        role.permissions.add(perm)

    # Seed to active roles that already hold sales:orders/pdf or sales:collections/export
    eligible_roles = list(
        Role.objects.filter(
            is_active=True,
            permissions__codename__in=['sales:orders/pdf', 'sales:collections/export'],
        ).distinct()
    )
    for role in eligible_roles:
        role.permissions.add(perm)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0028_seed_hr_payroll_advances_leaves_permissions'),
    ]

    operations = [
        migrations.RunPython(add_collections_pdf_permission_forward, noop_reverse),
    ]

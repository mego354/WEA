from django.db import migrations


def add_hr_payroll_edit_posted_permission(apps, schema_editor):
    """
    Additive, idempotent data migration under canonical ContentType(accounts, role):
    registers `hr:payroll/edit_posted` (`تعديل قسائم الرواتب المعتمدة والمصروفة`)
    and seeds it strictly to canonical `superadmin` only, preserving all existing
    Role Settings and custom roles untouched.
    """
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    role_ct, _ = ContentType.objects.get_or_create(app_label='accounts', model='role')
    codename = 'hr:payroll/edit_posted'
    label = 'تعديل قسائم الرواتب المعتمدة والمصروفة'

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

    for role in Role.objects.filter(name__in=['superadmin', 'SuperAdmin']):
        role.permissions.add(perm)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0029_add_collections_pdf_permission'),
    ]

    operations = [
        migrations.RunPython(add_hr_payroll_edit_posted_permission, noop_reverse),
    ]

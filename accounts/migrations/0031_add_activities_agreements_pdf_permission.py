from django.db import migrations


def add_activities_agreements_pdf_permission(apps, schema_editor):
    """
    Additive, idempotent data migration under canonical ContentType(accounts, role):
    registers `activities:agreements/pdf` (`إصدار وطباعة الاتفاقية PDF`) and seeds it
    to canonical `superadmin` plus active roles that already hold `activities:agreements/export`
    or `activities:agreements/view`, preserving all existing Role Settings untouched.
    """
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    role_ct, _ = ContentType.objects.get_or_create(app_label='accounts', model='role')
    codename = 'activities:agreements/pdf'
    label = 'إصدار وطباعة الاتفاقية PDF'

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

    eligible_roles = list(
        Role.objects.filter(
            is_active=True,
            permissions__codename__in=['activities:agreements/export', 'activities:agreements/view'],
        ).distinct()
    )
    for role in eligible_roles:
        role.permissions.add(perm)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0030_add_hr_payroll_edit_posted_permission'),
    ]

    operations = [
        migrations.RunPython(add_activities_agreements_pdf_permission, noop_reverse),
    ]

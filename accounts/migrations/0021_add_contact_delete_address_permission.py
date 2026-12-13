from django.db import migrations


CODENAME = 'contacts:contacts/delete_address'
LABEL = 'حذف عناوين جهات الاتصال'


def add_contact_delete_address_permission_forward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    ct, _ = ContentType.objects.get_or_create(app_label='contacts', model='contact')
    perm_obj, _ = Permission.objects.get_or_create(
        codename=CODENAME,
        defaults={
            'name': LABEL,
            'content_type': ct,
        },
    )

    # Seed strictly to superadmin only; preserve all existing non-superadmin role configs.
    for role in Role.objects.filter(name__in=['superadmin', 'SuperAdmin']):
        role.permissions.add(perm_obj)


def add_contact_delete_address_permission_backward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    Permission.objects.filter(codename=CODENAME).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0020_audit_permissions_and_seed_notifications'),
    ]

    operations = [
        migrations.RunPython(
            add_contact_delete_address_permission_forward,
            add_contact_delete_address_permission_backward,
        ),
    ]

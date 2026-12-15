from django.db import migrations


EDIT_CODENAME = 'treasury:payments/edit'
EDIT_LABEL = 'تعديل سند صرف مورد'
OBSOLETE_REVERSE_CODENAME = 'sales:collections/reverse'


def forward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    ct, _ = ContentType.objects.get_or_create(app_label='treasury', model='vendorpayment')
    perm_obj, _ = Permission.objects.get_or_create(
        codename=EDIT_CODENAME,
        defaults={
            'name': EDIT_LABEL,
            'content_type': ct,
        },
    )

    # Seed treasury:payments/edit strictly to superadmin only; preserve all other role configs.
    for role in Role.objects.filter(name__in=['superadmin', 'SuperAdmin']):
        role.permissions.add(perm_obj)

    # Remove obsolete active sales:collections/reverse permission (collection removal is حذف only via sales:collections/delete).
    Permission.objects.filter(codename=OBSOLETE_REVERSE_CODENAME).delete()


def backward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')

    Permission.objects.filter(codename=EDIT_CODENAME).delete()
    ct, _ = ContentType.objects.get_or_create(app_label='sales', model='collection')
    Permission.objects.get_or_create(
        codename=OBSOLETE_REVERSE_CODENAME,
        defaults={
            'name': 'عكس وإلغاء سند تحصيل عميل',
            'content_type': ct,
        },
    )


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0021_add_contact_delete_address_permission'),
        ('treasury', '0012_vendorpayment_updated_at_vendorpayment_updated_by'),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]

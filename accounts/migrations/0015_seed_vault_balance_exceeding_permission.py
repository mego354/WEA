from django.db import migrations


PERM_CODENAME = 'treasury:payments/allow_vault_balance_exceeding'
PERM_LABEL = 'السماح بتجاوز رصيد الخزنة عند إنشاء دفعة'


def seed_vault_balance_exceeding_permission_forward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    vault_ct, _ = ContentType.objects.get_or_create(app_label='treasury', model='vault')

    perm_obj, _ = Permission.objects.update_or_create(
        codename=PERM_CODENAME,
        defaults={
            'name': PERM_LABEL,
            'content_type': vault_ct,
        },
    )

    # Add strictly to SuperAdmin and Accountant roles without replacing or
    # altering any existing permissions on these or any other roles.
    for role in Role.objects.filter(name__in=['superadmin', 'SuperAdmin', 'accountant', 'Accountant']):
        role.permissions.add(perm_obj)


def seed_vault_balance_exceeding_permission_backward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    Permission.objects.filter(codename=PERM_CODENAME).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0014_update_reports_performance_permissions'),
        ('treasury', '0008_vendorpayment_is_reversed_and_more'),
    ]

    operations = [
        migrations.RunPython(
            seed_vault_balance_exceeding_permission_forward,
            seed_vault_balance_exceeding_permission_backward,
        ),
    ]

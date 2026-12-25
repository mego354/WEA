from django.db import migrations


def forward_seed_phase2_permissions(apps, schema_editor):
    from accounts.management.commands.setup_permissions import bootstrap_permissions_for_migration
    bootstrap_permissions_for_migration(apps=apps, schema_editor=schema_editor)


def reverse_seed_phase2_permissions(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0010_seed_role_module_scopes'),
        ('activities', '0018_approvalauditlog_payment_request_and_more'),
        ('purchases', '0006_purchasereturnorder_approved_at_and_more'),
        ('sales', '0006_salesreturnorder_approved_at_and_more'),
        ('treasury', '0006_vendorpaymentrequest'),
    ]

    operations = [
        migrations.RunPython(forward_seed_phase2_permissions, reverse_seed_phase2_permissions),
    ]

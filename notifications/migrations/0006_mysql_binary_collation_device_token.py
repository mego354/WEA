from django.db import migrations


def apply_mysql_binary_collation(apps, schema_editor):
    """Preserve case-sensitive FCM/APNs device_token uniqueness under MySQL."""
    if schema_editor.connection.vendor != 'mysql':
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE notifications_notificationdevice "
            "MODIFY COLUMN device_token VARCHAR(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL"
        )


def reverse_mysql_binary_collation(apps, schema_editor):
    if schema_editor.connection.vendor != 'mysql':
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE notifications_notificationdevice "
            "MODIFY COLUMN device_token VARCHAR(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL"
        )


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0005_seed_plan_edit_and_vault_settlement_rules'),
    ]

    operations = [
        migrations.RunPython(apply_mysql_binary_collation, reverse_mysql_binary_collation),
    ]

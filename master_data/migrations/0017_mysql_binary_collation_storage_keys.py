from django.db import migrations


def apply_mysql_binary_collations(apps, schema_editor):
    """Preserve case-sensitive S3/R2 storage_key lookups/uniqueness under MySQL."""
    if schema_editor.connection.vendor != 'mysql':
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE master_data_erpattachment "
            "MODIFY COLUMN storage_key VARCHAR(500) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL"
        )
        cursor.execute(
            "ALTER TABLE master_data_pendingstoragedeletion "
            "MODIFY COLUMN storage_key VARCHAR(500) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL"
        )


def reverse_mysql_binary_collations(apps, schema_editor):
    if schema_editor.connection.vendor != 'mysql':
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE master_data_erpattachment "
            "MODIFY COLUMN storage_key VARCHAR(500) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL"
        )
        cursor.execute(
            "ALTER TABLE master_data_pendingstoragedeletion "
            "MODIFY COLUMN storage_key VARCHAR(500) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL"
        )


class Migration(migrations.Migration):

    dependencies = [
        ('master_data', '0016_standardize_contact_classifications'),
    ]

    operations = [
        migrations.RunPython(apply_mysql_binary_collations, reverse_mysql_binary_collations),
    ]

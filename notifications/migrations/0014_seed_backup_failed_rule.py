from django.db import migrations


def seed_backup_failed_notification_rule(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    Role = apps.get_model('accounts', 'Role')
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')

    for role in Role.objects.using(db_alias).all():
        r_name = (role.name or '').strip().lower()
        is_super = bool(getattr(role, 'is_super', False) or r_name == 'superadmin')
        RoleNotificationRule.objects.using(db_alias).get_or_create(
            role=role,
            event_code='system.backup_failed',
            defaults={
                'is_enabled': is_super,
                'delivery_mode': 'all_in_scope',
                'same_area_only': False,
                'include_record_owner': False,
                'include_actor': True,
            },
        )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0013_enable_accountant_meeting_notifications'),
    ]

    operations = [
        migrations.RunPython(seed_backup_failed_notification_rule, noop_reverse),
    ]

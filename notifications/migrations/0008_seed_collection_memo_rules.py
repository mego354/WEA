from django.db import migrations


NEW_EVENTS = [
    ('sales.collection_updated', 'all_in_scope', ['superadmin', 'manager', 'accountant']),
    ('sales.collection_reversed', 'all_in_scope', ['superadmin', 'manager', 'accountant']),
    ('inventory.memo_updated', 'all_in_scope', ['superadmin', 'accountant']),
    ('inventory.memo_reversed', 'all_in_scope', ['superadmin', 'accountant']),
    ('inventory.memo_deleted', 'all_in_scope', ['superadmin', 'accountant']),
]


def seed_new_rules(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')

    roles = list(Role.objects.all())
    for event_code, mode, default_roles in NEW_EVENTS:
        for role in roles:
            enabled = (role.name in default_roles) or bool(role.is_super)
            RoleNotificationRule.objects.get_or_create(
                role=role,
                event_code=event_code,
                defaults={
                    'is_enabled': enabled,
                    'delivery_mode': mode,
                    'include_actor': False,
                    'include_record_owner': False,
                    'same_area_only': False,
                },
            )


def unseed_new_rules(apps, schema_editor):
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')
    RoleNotificationRule.objects.filter(event_code__in=[e[0] for e in NEW_EVENTS]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0007_push_retry_queue_and_index_cleanup'),
        ('accounts', '0020_audit_permissions_and_seed_notifications'),
    ]

    operations = [
        migrations.RunPython(seed_new_rules, unseed_new_rules),
    ]

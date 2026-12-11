from django.db import migrations


NEW_EVENT_CODES = [
    'activities.visit_gps_bypass_start_unplanned',
    'activities.visit_gps_bypass_start_planned',
    'activities.visit_gps_bypass_end',
    'activities.visit_duplicate_confirmed',
]


def seed_new_activity_rules(apps, schema_editor):
    """
    Additive-only data migration: seeds RoleNotificationRule rows for the 4 new
    activity leadership notification events using get_or_create so existing
    production rules are never overwritten.
    """
    Role = apps.get_model('accounts', 'Role')
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')

    default_enabled_roles = {'superadmin', 'manager'}
    for role in Role.objects.filter(is_active=True):
        role_key = (role.name or '').strip().lower()
        for event_code in NEW_EVENT_CODES:
            RoleNotificationRule.objects.get_or_create(
                role=role,
                event_code=event_code,
                defaults={
                    'is_enabled': role_key in default_enabled_roles,
                    'delivery_mode': 'all_in_scope',
                    'same_area_only': True,
                    'include_record_owner': False,
                    'include_actor': False,
                },
            )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0008_seed_collection_memo_rules'),
        ('accounts', '0020_audit_permissions_and_seed_notifications'),
    ]

    operations = [
        migrations.RunPython(seed_new_activity_rules, noop_reverse),
    ]

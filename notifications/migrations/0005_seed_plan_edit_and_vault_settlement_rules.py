from django.db import migrations


NEW_EVENT_DEFAULTS = [
    ('treasury.vault_balance_settled', 'all_in_scope', ('superadmin', 'accountant'), False),
    ('activities.plan_edit_requested', 'approvers_only', ('superadmin', 'manager'), False),
    ('activities.plan_edit_approved', 'record_owner_only', ('superadmin', 'manager', 'rep', 'medical_rep'), True),
    ('activities.plan_edit_rejected', 'record_owner_only', ('superadmin', 'manager', 'rep', 'medical_rep'), True),
]


def seed_new_notification_rules_forward(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')

    roles = list(Role.objects.all())
    for event_code, delivery_mode, enabled_role_names, include_owner in NEW_EVENT_DEFAULTS:
        for role in roles:
            role_name = (getattr(role, 'name', '') or '').lower()
            is_enabled = bool(getattr(role, 'is_super', False) or role_name in enabled_role_names)
            RoleNotificationRule.objects.get_or_create(
                role=role,
                event_code=event_code,
                defaults={
                    'is_enabled': is_enabled,
                    'delivery_mode': delivery_mode,
                    'same_area_only': True,
                    'include_record_owner': include_owner,
                    'include_actor': False,
                },
            )


def seed_new_notification_rules_backward(apps, schema_editor):
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')
    codes = [e[0] for e in NEW_EVENT_DEFAULTS]
    RoleNotificationRule.objects.filter(event_code__in=codes).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0016_seed_phase2_new_permissions'),
        ('notifications', '0004_seed_visit_created_rule'),
    ]

    operations = [
        migrations.RunPython(
            seed_new_notification_rules_forward,
            seed_new_notification_rules_backward,
        ),
    ]

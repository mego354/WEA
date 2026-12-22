from django.db import migrations


NEW_HR_EVENT_SPECS = [
    ('hr.attendance_absent', {'superadmin', 'manager'}, 'all_in_scope'),
    ('hr.auto_penalty_generated', {'superadmin', 'manager', 'accountant', 'rep', 'medical_rep'}, 'all_in_scope'),
    ('hr.leave_updated', {'superadmin', 'manager', 'accountant', 'rep', 'medical_rep'}, 'record_owner_only'),
]


def seed_hr_attendance_penalty_rules(apps, schema_editor):
    """
    Additive-only data migration: seeds RoleNotificationRule rows for the 3 new
    HR attendance/penalty/leave events using get_or_create so existing production
    preferences are never overwritten.
    """
    Role = apps.get_model('accounts', 'Role')
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')

    for role in Role.objects.filter(is_active=True):
        role_key = (role.name or '').strip().lower()
        for event_code, enabled_roles, default_mode in NEW_HR_EVENT_SPECS:
            RoleNotificationRule.objects.get_or_create(
                role=role,
                event_code=event_code,
                defaults={
                    'is_enabled': role_key in enabled_roles,
                    'delivery_mode': default_mode,
                    'same_area_only': role_key == 'manager',
                    'include_record_owner': True,
                    'include_actor': False,
                },
            )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0010_seed_hr_phase2_notification_rules'),
        ('accounts', '0027_seed_hr_attendance_leave_granular_permissions'),
    ]

    operations = [
        migrations.RunPython(seed_hr_attendance_penalty_rules, noop_reverse),
    ]

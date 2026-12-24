from django.db import migrations


NEW_HR_LIFECYCLE_EVENTS = [
    ('hr.payroll_deleted', {'superadmin', 'accountant'}, 'all_in_scope'),
    ('hr.advance_updated', {'superadmin', 'accountant'}, 'all_in_scope'),
    ('hr.advance_deleted', {'superadmin', 'accountant'}, 'all_in_scope'),
]


def seed_hr_payroll_advance_lifecycle_rules(apps, schema_editor):
    """
    Additive-only data migration: seeds RoleNotificationRule rows for
    hr.payroll_deleted, hr.advance_updated, and hr.advance_deleted using
    get_or_create so existing production notification preferences are preserved.
    """
    Role = apps.get_model('accounts', 'Role')
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')

    for role in Role.objects.filter(is_active=True):
        role_key = (role.name or '').strip().lower()
        for event_code, enabled_roles, default_mode in NEW_HR_LIFECYCLE_EVENTS:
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
        ('notifications', '0011_seed_hr_attendance_penalty_leave_rules'),
        ('accounts', '0028_seed_hr_payroll_advances_leaves_permissions'),
    ]

    operations = [
        migrations.RunPython(seed_hr_payroll_advance_lifecycle_rules, noop_reverse),
    ]

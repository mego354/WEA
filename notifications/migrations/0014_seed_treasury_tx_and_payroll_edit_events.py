from django.db import migrations


NEW_EVENTS = [
    ('treasury.transaction_updated', {'superadmin', 'accountant'}, 'all_in_scope'),
    ('hr.payroll_entry_adjusted', {'superadmin', 'accountant'}, 'all_in_scope'),
]


def seed_treasury_tx_and_payroll_edit_events(apps, schema_editor):
    """
    Additive-only data migration seeding RoleNotificationRule defaults for
    `treasury.transaction_updated` and `hr.payroll_entry_adjusted` via get_or_create,
    preserving all existing production notification preferences.
    """
    Role = apps.get_model('accounts', 'Role')
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')

    for role in Role.objects.filter(is_active=True):
        role_key = (role.name or '').strip().lower()
        for event_code, enabled_roles, default_mode in NEW_EVENTS:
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
        ('notifications', '0013_enable_accountant_meeting_notifications'),
        ('accounts', '0030_add_hr_payroll_edit_posted_permission'),
    ]

    operations = [
        migrations.RunPython(seed_treasury_tx_and_payroll_edit_events, noop_reverse),
    ]

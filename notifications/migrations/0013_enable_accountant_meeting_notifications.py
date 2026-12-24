from django.db import migrations


ACCOUNTANT_MEETING_EVENTS = (
    'hr.meeting_scheduled',
    'hr.meeting_updated',
    'hr.meeting_cancelled',
    'hr.meeting_reminder',
    'hr.meeting_absent',
)


def enable_accountant_meeting_notifications(apps, schema_editor):
    """
    Safe additive data migration enabling meeting notifications for the canonical
    `accountant` role on both fresh and existing production databases:
    - Creates missing RoleNotificationRule rows enabled (`is_enabled=True`).
    - Updates existing rows ONLY when they are still untouched default-disabled rows
      (`is_enabled=False`, `delivery_mode='all_in_scope'`, `same_area_only=False`,
      `include_record_owner=False`, `include_actor=False`, and no `specific_users`),
      preserving any customized production notification preferences.
    """
    Role = apps.get_model('accounts', 'Role')
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')

    accountant_roles = Role.objects.filter(name__iexact='accountant', is_active=True)
    for role in accountant_roles:
        for event_code in ACCOUNTANT_MEETING_EVENTS:
            rule, created = RoleNotificationRule.objects.get_or_create(
                role=role,
                event_code=event_code,
                defaults={
                    'is_enabled': True,
                    'delivery_mode': 'all_in_scope',
                    'same_area_only': False,
                    'include_record_owner': False,
                    'include_actor': False,
                },
            )
            if (
                not created
                and not rule.is_enabled
                and rule.delivery_mode == 'all_in_scope'
                and not rule.same_area_only
                and not rule.include_record_owner
                and not rule.include_actor
                and not rule.specific_users.exists()
            ):
                rule.is_enabled = True
                rule.save(update_fields=['is_enabled'])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0012_seed_hr_payroll_advance_lifecycle_events'),
    ]

    operations = [
        migrations.RunPython(enable_accountant_meeting_notifications, noop_reverse),
    ]

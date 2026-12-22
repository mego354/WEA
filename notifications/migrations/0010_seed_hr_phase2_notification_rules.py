from django.db import migrations


NEW_HR_EVENT_CODES = [
    'hr.advance_repaid',
    'hr.advance_reversed',
    'hr.adjustment_rejected',
    'hr.payroll_reversed',
    'hr.disbursement_reversed',
]


def seed_hr_phase2_rules(apps, schema_editor):
    """
    Additive-only data migration: seeds RoleNotificationRule rows for the 5 new
    HR financial lifecycle notification events using get_or_create so existing
    production preferences are never overwritten.
    """
    Role = apps.get_model('accounts', 'Role')
    RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')

    default_enabled_roles = {'superadmin', 'accountant', 'manager'}
    for role in Role.objects.filter(is_active=True):
        role_key = (role.name or '').strip().lower()
        for event_code in NEW_HR_EVENT_CODES:
            RoleNotificationRule.objects.get_or_create(
                role=role,
                event_code=event_code,
                defaults={
                    'is_enabled': role_key in default_enabled_roles,
                    'delivery_mode': 'all_in_scope',
                    'same_area_only': role_key == 'manager',
                    'include_record_owner': True,
                    'include_actor': False,
                },
            )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0009_seed_gps_bypass_and_duplicate_visit_rules'),
        ('accounts', '0026_add_address_and_expense_crud_permissions'),
    ]

    operations = [
        migrations.RunPython(seed_hr_phase2_rules, noop_reverse),
    ]

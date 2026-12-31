from django.db import migrations


def seed_warehouse_and_hr_roles(apps, schema_editor):
    """
    Non-destructively provisions the `warehouse_keeper` and `hr_specialist` canonical
    roles ONLY if they do not already exist in the database.
    Never modifies existing roles, customized permissions, DataScopes, or notification rules.
    """
    from accounts.management.commands.setup_permissions import (
        _DEFAULT_MODULE_SCOPES_BY_ROLE,
        _HR_SPECIALIST_CODENAMES,
        _WAREHOUSE_KEEPER_CODENAMES,
    )
    from accounts.management.commands.sync_permissions import sync_registered_permissions

    db_alias = schema_editor.connection.alias
    perm_map, _, _ = sync_registered_permissions(apps=apps, db_alias=db_alias)

    Role = apps.get_model('accounts', 'Role')
    RoleModuleScope = apps.get_model('accounts', 'RoleModuleScope')

    specs = [
        (
            'warehouse_keeper',
            {
                'display_name': 'أمين مخزن',
                'description': 'إدارة أرصدة المخازن والتشغيلات وأذونات الصرف والإضافة والتحويلات واستلام وتسليم الطلبات دون صلاحيات مالية أو خزينة.',
                'is_system': True,
                'is_active': True,
            },
            _WAREHOUSE_KEEPER_CODENAMES,
        ),
        (
            'hr_specialist',
            {
                'display_name': 'أخصائي موارد بشرية',
                'description': 'إدارة شؤون الموظفين والحضور والانصراف والإجازات والجزاءات وإعداد مسودات الرواتب دون صلاحيات صرف مالي أو تجاري.',
                'is_system': True,
                'is_active': True,
            },
            _HR_SPECIALIST_CODENAMES,
        ),
    ]

    module_keys = list(_DEFAULT_MODULE_SCOPES_BY_ROLE['superadmin'].keys())
    target_roles = []
    for role_name, defaults, codenames in specs:
        role_obj, created = Role.objects.using(db_alias).get_or_create(
            name=role_name,
            defaults=defaults,
        )
        target_roles.append(role_obj)
        if created:
            perm_objs = [perm_map[c] for c in codenames if c in perm_map]
            role_obj.permissions.set(perm_objs)

        existing_scopes = list(RoleModuleScope.objects.using(db_alias).filter(role=role_obj))
        # On a fresh clean-slate install, accounts.0005 provisioned this role before
        # RoleModuleScope existed, and accounts.0010/0024 populated fallback ('own', 'own')
        # scopes for every module. Upgrade untouched all-('own','own') scopes to canonical
        # defaults while never overwriting customized customer scopes.
        all_untouched_own = (
            len(existing_scopes) > 0
            and all(s.view_scope == 'own' and s.manage_scope == 'own' for s in existing_scopes)
        )
        mapping = _DEFAULT_MODULE_SCOPES_BY_ROLE.get(role_name, {})
        for mod in module_keys:
            v_scope, m_scope = mapping.get(mod, ('own', 'own'))
            if created or all_untouched_own:
                RoleModuleScope.objects.using(db_alias).update_or_create(
                    role=role_obj,
                    module=mod,
                    defaults={'view_scope': v_scope, 'manage_scope': m_scope},
                )
            else:
                RoleModuleScope.objects.using(db_alias).get_or_create(
                    role=role_obj,
                    module=mod,
                    defaults={'view_scope': v_scope, 'manage_scope': m_scope},
                )

    # Seed default RoleNotificationRule rows strictly via get_or_create when table exists
    try:
        RoleNotificationRule = apps.get_model('notifications', 'RoleNotificationRule')
        from notifications.registry import NOTIFICATION_EVENTS_CATALOG
    except LookupError:
        return

    for role_obj in target_roles:
        r_name = (role_obj.name or '').strip().lower()
        for ev in NOTIFICATION_EVENTS_CATALOG:
            default_roles = [x.lower() for x in ev.get('default_roles', [])]
            enabled = (
                (r_name in default_roles)
                or (r_name == 'warehouse_keeper' and ev.get('module') == 'inventory')
                or (r_name == 'hr_specialist' and ev.get('module') == 'hr')
            )
            mode = ev.get('default_delivery_mode', 'all_in_scope')
            RoleNotificationRule.objects.using(db_alias).get_or_create(
                role=role_obj,
                event_code=ev['code'],
                defaults={
                    'is_enabled': enabled,
                    'delivery_mode': mode,
                    'same_area_only': False,
                    'include_record_owner': mode == 'record_owner_only',
                    'include_actor': False,
                },
            )


def noop_reverse(apps, schema_editor):
    # Safe additive migration: never delete roles that may have users assigned.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0029_seed_accounting_gl_permissions'),
        ('notifications', '0009_seed_gps_bypass_and_duplicate_visit_rules'),
    ]

    operations = [
        migrations.RunPython(seed_warehouse_and_hr_roles, noop_reverse),
    ]

# Production-safe additive seeding migration for HR & Accounting integration.
# - Syncs missing auth.Permission rows from ERP_PERMISSIONS_CATALOG (never deletes/resets).
# - Grants new HR/Accounting/Settings permissions ONLY to canonical superadmin role.
# - Seeds missing RoleModuleScope rows for 'hr' and 'accounting' via get_or_create only.
# - Seeds missing RoleNotificationRule rows with overwrite=False.
# - Idempotently seeds Chart of Accounts & AccountingSettings (auto_post_operational_entries=False).

from django.db import migrations
from django.db.models import Q


def forward(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')
    RoleModuleScope = apps.get_model('accounts', 'RoleModuleScope')

    from accounts.permission_registry import get_all_registered_permissions

    app_ct_cache = {}
    app_model_map = {
        'accounts': ('accounts', 'role'),
        'contacts': ('contacts', 'contact'),
        'catalog': ('catalog', 'product'),
        'activities': ('activities', 'visit'),
        'sales': ('sales', 'salesorder'),
        'purchases': ('purchases', 'purchaseorder'),
        'inventory': ('inventory', 'inventorystock'),
        'treasury': ('treasury', 'vault'),
        'performance': ('activities', 'visit'),
        'reports': ('reports', 'salestarget'),
        'settings': ('master_data', 'companyprofile'),
        'notifications': ('notifications', 'notification'),
        'accounting': ('accounting', 'account'),
        'hr': ('hr', 'employee'),
    }

    def get_ct(module_key):
        if module_key not in app_ct_cache:
            app_label, model_name = app_model_map.get(module_key, ('accounts', 'role'))
            ct, _ = ContentType.objects.using(db_alias).get_or_create(app_label=app_label, model=model_name)
            app_ct_cache[module_key] = ct
        return app_ct_cache[module_key]

    new_superadmin_perms = []
    target_prefixes = ('module:hr', 'hr:', 'module:accounting', 'accounting:', 'settings:hr/', 'settings:accounting/')

    for p_info in get_all_registered_permissions():
        codename = p_info['codename']
        name = p_info['name']
        ct = get_ct(p_info['module_key'])
        perm_obj = Permission.objects.using(db_alias).filter(codename=codename).order_by('id').first()
        if perm_obj is None:
            perm_obj = Permission.objects.using(db_alias).create(
                codename=codename,
                name=name,
                content_type=ct,
            )
        if codename.startswith(target_prefixes):
            new_superadmin_perms.append(perm_obj)

    # Grant new HR/Accounting/Settings permissions strictly to superadmin only;
    # preserve all customized hosted non-superadmin roles untouched.
    if new_superadmin_perms:
        for role in Role.objects.using(db_alias).filter(Q(name__in=['superadmin', 'SuperAdmin']) | Q(is_super=True)):
            role.permissions.add(*new_superadmin_perms)

    # Add missing RoleModuleScope rows for 'accounting' and 'hr' only (never overwrite existing).
    default_scopes = {
        'superadmin': {'accounting': ('all', 'all'), 'hr': ('all', 'all')},
        'SuperAdmin': {'accounting': ('all', 'all'), 'hr': ('all', 'all')},
        'manager': {'accounting': ('area', 'area'), 'hr': ('area', 'area')},
        'accountant': {'accounting': ('all', 'all'), 'hr': ('all', 'own')},
        'rep': {'accounting': ('own', 'own'), 'hr': ('own', 'own')},
        'medical_rep': {'accounting': ('own', 'own'), 'hr': ('own', 'own')},
    }
    for role in Role.objects.using(db_alias).all():
        scope_map = default_scopes.get(role.name)
        if not scope_map:
            continue
        for mod_key, (v_scope, m_scope) in scope_map.items():
            RoleModuleScope.objects.using(db_alias).get_or_create(
                role=role,
                module=mod_key,
                defaults={'view_scope': v_scope, 'manage_scope': m_scope},
            )

    # Seed missing notification rules non-destructively (preserves customized hosted rules).
    from notifications.services import NotificationService
    NotificationService.seed_default_rules(overwrite=False)

    # Idempotently initialize Chart of Accounts, ExpenseType GL links, FiscalYears & AccountingSettings
    # (auto_post_operational_entries defaults to False until authorized cutover).
    from accounting.posting_service import AccountingSeedService
    AccountingSeedService.ensure_chart_of_accounts()


def backward(apps, schema_editor):
    # Intentionally non-destructive: never delete permissions, scopes, notification rules, or COA on reverse.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0023_alter_rolemodulescope_module_and_more'),
        ('accounting', '0005_backfill_expense_responsible_user'),
        ('hr', '0005_work_schedule_history_and_snapshots'),
        ('notifications', '0009_seed_gps_bypass_and_duplicate_visit_rules'),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]

import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth.models import Permission
from accounts.models import Role, User, SecurityAuditLog, RoleModuleScope
from accounts.management.commands.sync_permissions import sync_registered_permissions
from accounts.permission_registry import (
    ERP_PERMISSIONS_CATALOG,
    get_all_registered_permissions,
    get_preset_codenames,
)


def _is_production_env():
    return (
        getattr(settings, 'DJANGO_ENV', '') == 'production'
        or os.environ.get('DJANGO_ENV', '').strip().lower() == 'production'
    )


def _filter_fields_for_model(model_cls, values: dict) -> dict:
    """Keep only concrete fields present on `model_cls` (critical for historical migration models)."""
    concrete_names = {f.name for f in model_cls._meta.concrete_fields}
    return {k: v for k, v in values.items() if k in concrete_names}


_CANONICAL_ROLE_KEYS = (
    'superadmin', 'manager', 'accountant', 'rep', 'medical_rep',
    'warehouse_keeper', 'hr_specialist',
)

_DEFAULT_MODULE_SCOPES_BY_ROLE = {
    'superadmin': {
        'contacts': ('all', 'all'),
        'activities': ('all', 'all'),
        'sales': ('all', 'all'),
        'purchases': ('all', 'all'),
        'inventory': ('all', 'all'),
        'treasury': ('all', 'all'),
        'catalog': ('all', 'all'),
        'accounts': ('all', 'all'),
        'accounting': ('all', 'all'),
        'hr': ('all', 'all'),
    },
    'manager': {
        'contacts': ('area', 'area'),
        'activities': ('area', 'area'),
        'sales': ('area', 'area'),
        'purchases': ('area', 'area'),
        'inventory': ('area', 'area'),
        'treasury': ('area', 'area'),
        'catalog': ('all', 'own'),
        'accounts': ('area', 'area'),
        'accounting': ('area', 'area'),
        'hr': ('area', 'area'),
    },
    'accountant': {
        'contacts': ('all', 'own'),
        'activities': ('own', 'own'),
        'sales': ('all', 'all'),
        'purchases': ('all', 'all'),
        'inventory': ('all', 'all'),
        'treasury': ('all', 'all'),
        'catalog': ('all', 'own'),
        'accounts': ('own', 'own'),
        'accounting': ('all', 'all'),
        'hr': ('all', 'own'),
    },
    'rep': {
        'contacts': ('brick', 'brick'),
        'activities': ('own', 'own'),
        'sales': ('own', 'own'),
        'purchases': ('own', 'own'),
        'inventory': ('own', 'own'),
        'treasury': ('own', 'own'),
        'catalog': ('all', 'own'),
        'accounts': ('own', 'own'),
        'accounting': ('own', 'own'),
        'hr': ('own', 'own'),
    },
    'medical_rep': {
        'contacts': ('brick', 'brick'),
        'activities': ('own', 'own'),
        'sales': ('own', 'own'),
        'purchases': ('own', 'own'),
        'inventory': ('own', 'own'),
        'treasury': ('own', 'own'),
        'catalog': ('all', 'own'),
        'accounts': ('own', 'own'),
        'accounting': ('own', 'own'),
        'hr': ('own', 'own'),
    },
    'warehouse_keeper': {
        'contacts': ('own', 'own'),
        'activities': ('own', 'own'),
        'sales': ('all', 'own'),
        'purchases': ('all', 'own'),
        'inventory': ('all', 'all'),
        'treasury': ('own', 'own'),
        'catalog': ('all', 'own'),
        'accounts': ('own', 'own'),
        'accounting': ('own', 'own'),
        'hr': ('own', 'own'),
    },
    'hr_specialist': {
        'contacts': ('own', 'own'),
        'activities': ('own', 'own'),
        'sales': ('own', 'own'),
        'purchases': ('own', 'own'),
        'inventory': ('own', 'own'),
        'treasury': ('own', 'own'),
        'catalog': ('own', 'own'),
        'accounts': ('own', 'own'),
        'accounting': ('own', 'own'),
        'hr': ('all', 'all'),
    },
}

_MANAGER_CODENAMES = [
    'module:activities', 'activities:visits/list', 'activities:visits/view',
    'activities:visits/create', 'activities:visits/edit', 'activities:visits/edit_answers',
    'activities:visits/delete', 'activities:visits/approve',
    'activities:visits/export',
    'activities:visits/bypass_gps_start_unplanned',
    'activities:visits/bypass_gps_start_planned',
    'activities:visits/bypass_gps_end',
    'activities:planned/list', 'activities:planned/manage', 'activities:planned/export',
    'activities:agreements/list', 'activities:agreements/view', 'activities:agreements/create',
    'activities:agreements/edit', 'activities:agreements/delete', 'activities:agreements/approve',
    'activities:agreements/export',
    'module:sales', 'sales:orders/list', 'sales:orders/view', 'sales:orders/create', 'sales:orders/edit', 'sales:orders/approve', 'sales:orders/export',
    'sales:returns/list', 'sales:returns/view', 'sales:returns/create', 'sales:returns/approve', 'sales:returns/manage', 'sales:returns/cancel', 'sales:returns/export',
    'sales:collections/list',
    'sales:customers/accounting', 'sales:customers/accounting_export',
    'sales:customers/transactions', 'sales:customers/transactions_export',
    'module:contacts', 'contacts:contacts/list', 'contacts:contacts/view', 'contacts:contacts/create',
    'contacts:contacts/edit', 'contacts:contacts/add_address', 'contacts:contacts/export',
    'module:catalog', 'catalog:products/list', 'catalog:products/view',
    'module:inventory', 'inventory:stocks/view', 'inventory:stocks/export', 'inventory:transfers/list', 'inventory:transfers/view',
    'module:purchases', 'purchases:orders/list', 'purchases:orders/view', 'purchases:orders/approve',
    'purchases:orders/export',
    'purchases:returns/list', 'purchases:returns/view', 'purchases:returns/create', 'purchases:returns/approve', 'purchases:returns/manage', 'purchases:returns/export',
    'module:treasury', 'treasury:payments/list', 'treasury:payments/export',
    'module:performance', 'performance:overview/view', 'performance:overview/export',
    'module:reports', 'reports:hub/view', 'reports:hub/export',
    'module:notifications', 'notifications:notifications/view',
    'module:hr', 'hr:dashboard/view', 'hr:employees/list', 'hr:employees/view',
    'hr:employees/change_branch',
    'hr:leaves/list', 'hr:leaves/create', 'hr:leaves/edit', 'hr:leaves/approve', 'hr:leaves/calendar', 'hr:leaves/export',
    'hr:attendance/list', 'hr:attendance/view_gps_details', 'hr:attendance/checkin', 'hr:attendance/request_exception',
    'hr:attendance/approve_exception', 'hr:attendance/correct', 'hr:attendance/approve', 'hr:attendance/run_absence_detection',
    'hr:meetings/list', 'hr:meetings/manage', 'hr:meetings/checkin', 'hr:meetings/override',
    'hr:advances/list', 'hr:advances/create', 'hr:advances/approve',
    'hr:adjustments/list', 'hr:adjustments/create', 'hr:adjustments/approve',
    'hr:targets/view', 'hr:company_lists/view',
    'hr:self_service/view',
]

_ACCOUNTANT_CODENAMES = [
    'module:treasury', 'treasury:treasury/view',
    'treasury:vaults/view', 'treasury:vaults/transfer',
    'treasury:transactions/list', 'treasury:transactions/create', 'treasury:transactions/edit',
    'treasury:transactions/approve', 'treasury:transactions/reverse',
    'treasury:payments/list', 'treasury:payments/create',
    'treasury:payments/allow_vault_balance_exceeding',
    'treasury:payments/reverse', 'treasury:payments/export',
    'treasury:vendors/accounting', 'treasury:vendors/transactions',
    'module:purchases', 'purchases:orders/list', 'purchases:orders/view',
    'purchases:orders/invoice', 'purchases:orders/undoInvoice', 'purchases:orders/export',
    'purchases:returns/list', 'purchases:returns/view', 'purchases:returns/create', 'purchases:returns/manage', 'purchases:returns/export',
    'module:sales', 'sales:orders/list', 'sales:orders/view', 'sales:orders/invoice',
    'sales:returns/list', 'sales:returns/view', 'sales:returns/manage', 'sales:returns/export',
    'sales:collections/list', 'sales:collections/create', 'sales:collections/export',
    'sales:customers/accounting', 'sales:customers/accounting_export',
    'sales:customers/transactions', 'sales:customers/transactions_export',
    'module:contacts', 'contacts:contacts/list', 'contacts:contacts/view', 'contacts:contacts/export',
    'module:inventory', 'inventory:stocks/view', 'inventory:stocks/export', 'inventory:memos/manage',
    'inventory:transfers/list', 'inventory:transfers/view', 'inventory:transfers/approve', 'inventory:transfers/execute',
    'module:reports', 'reports:hub/view', 'reports:hub/export',
    'module:notifications', 'notifications:notifications/view',
    'module:accounting', 'accounting:dashboard/view', 'accounting:cashflow/view', 'accounting:dashboard/export',
    'accounting:expenses/list', 'accounting:expenses/create', 'accounting:expenses/edit',
    'accounting:expenses/approve', 'accounting:expenses/reverse', 'accounting:expenses/delete',
    'accounting:expenses/export',
    'accounting:reports/view', 'accounting:reports/export',
    'accounting:accounts/view', 'accounting:accounts/manage',
    'accounting:journals/list', 'accounting:journals/create', 'accounting:journals/reverse',
    'accounting:periods/view', 'accounting:periods/manage',
    'module:hr', 'hr:self_service/view',
    'hr:leaves/create', 'hr:leaves/edit',
    'hr:attendance/checkin', 'hr:attendance/request_exception',
    'hr:meetings/list', 'hr:meetings/checkin',
    'hr:advances/list', 'hr:advances/create', 'hr:advances/approve', 'hr:advances/disburse',
    'hr:adjustments/list', 'hr:targets/view', 'hr:company_lists/view',
    'hr:payroll/view', 'hr:payroll/prepare', 'hr:payroll/pay', 'hr:payroll/export',
]

_REP_CODENAMES = [
    'module:activities', 'activities:visits/list', 'activities:visits/view',
    'activities:visits/create', 'activities:visits/edit', 'activities:visits/edit_answers',
    'activities:planned/list',
    'activities:agreements/list', 'activities:agreements/view', 'activities:agreements/create',
    'activities:agreements/edit', 'activities:agreements/delete',
    'module:contacts', 'contacts:contacts/list', 'contacts:contacts/view', 'contacts:contacts/create',
    'contacts:contacts/add_address',
    'module:sales', 'sales:orders/list', 'sales:orders/view', 'sales:orders/create',
    'sales:returns/list', 'sales:returns/view', 'sales:returns/create',
    'sales:collections/list', 'sales:collections/create',
    'sales:customers/accounting', 'sales:customers/accounting_export',
    'sales:customers/transactions', 'sales:customers/transactions_export',
    'module:catalog', 'catalog:products/list', 'catalog:products/view',
    'module:inventory', 'inventory:transfers/list', 'inventory:transfers/view', 'inventory:transfers/create',
    'module:performance', 'performance:overview/view',
    'module:reports', 'reports:hub/view',
    'module:notifications', 'notifications:notifications/view',
    'module:hr', 'hr:self_service/view',
    'hr:leaves/create', 'hr:leaves/edit',
    'hr:attendance/checkin', 'hr:attendance/request_exception',
    'hr:meetings/list', 'hr:meetings/checkin',
    'hr:advances/list', 'hr:advances/create',
    'hr:targets/view', 'hr:company_lists/view',
]

_WAREHOUSE_KEEPER_CODENAMES = [
    'module:inventory', 'inventory:stocks/view', 'inventory:stocks/export',
    'inventory:warehouses/manage', 'inventory:warehouses/export',
    'inventory:memos/manage', 'inventory:memos/edit', 'inventory:memos/reverse', 'inventory:memos/export',
    'inventory:transfers/list', 'inventory:transfers/view', 'inventory:transfers/create',
    'inventory:transfers/edit', 'inventory:transfers/execute', 'inventory:transfers/cancel', 'inventory:transfers/export',
    'module:catalog', 'catalog:products/list', 'catalog:products/view',
    'module:purchases', 'purchases:orders/list', 'purchases:orders/view', 'purchases:orders/pick',
    'purchases:returns/list', 'purchases:returns/view',
    'module:sales', 'sales:orders/list', 'sales:orders/view', 'sales:orders/deliver',
    'sales:returns/list', 'sales:returns/view',
    'module:reports', 'reports:hub/view',
    'module:notifications', 'notifications:notifications/view',
    'module:hr', 'hr:self_service/view',
    'hr:leaves/create', 'hr:leaves/edit',
    'hr:attendance/checkin', 'hr:attendance/request_exception',
    'hr:meetings/list', 'hr:meetings/checkin',
    'hr:advances/list', 'hr:advances/create',
]

_HR_SPECIALIST_CODENAMES = [
    'module:hr', 'hr:dashboard/view',
    'hr:employees/list', 'hr:employees/view', 'hr:employees/create', 'hr:employees/edit',
    'hr:employees/change_branch', 'hr:employees/export',
    'hr:leaves/list', 'hr:leaves/create', 'hr:leaves/edit', 'hr:leaves/approve',
    'hr:leaves/calendar', 'hr:leaves/export',
    'hr:attendance/list', 'hr:attendance/view_gps_details', 'hr:attendance/checkin',
    'hr:attendance/request_exception', 'hr:attendance/approve_exception',
    'hr:attendance/correct', 'hr:attendance/approve', 'hr:attendance/run_absence_detection',
    'hr:attendance/export',
    'hr:meetings/list', 'hr:meetings/manage', 'hr:meetings/checkin', 'hr:meetings/override',
    'hr:advances/list', 'hr:advances/create', 'hr:advances/edit', 'hr:advances/approve',
    'hr:adjustments/list', 'hr:adjustments/create', 'hr:adjustments/edit', 'hr:adjustments/approve',
    'hr:payroll/view', 'hr:payroll/prepare', 'hr:payroll/export',
    'hr:targets/view', 'hr:targets/manage',
    'hr:company_lists/view', 'hr:company_lists/manage',
    'hr:self_service/view',
    'module:settings', 'settings:hr/manage',
    'module:reports', 'reports:hub/view', 'reports:hub/export',
    'module:notifications', 'notifications:notifications/view',
]


def _provision_canonical_roles(perm_map, *, apps=None, schema_editor=None, deactivate_non_canonical=True, role_keys=None):
    """
    Provisions or synchronizes the canonical roles and their default module scopes.
    When `apps` is passed (from historical migrations), uses ONLY historical
    `apps.get_model()` models and filters attributes against each historical model's
    concrete fields — guaranteeing future migrations on `accounts.Role` never break
    clean-slate installs at `accounts.0005` or `accounts.0011`.
    """
    from django.db import connection

    db_alias = schema_editor.connection.alias if schema_editor is not None else 'default'
    RoleModel = apps.get_model('accounts', 'Role') if apps is not None else Role
    role_mgr = RoleModel.objects.using(db_alias) if apps is not None else RoleModel.objects

    role_specs = [
        (
            'superadmin',
            {
                'display_name': 'مدير النظام الأعلى',
                'description': 'إدارة شاملة للنظام، كافة الصلاحيات والإعدادات والحسابات.',
                'is_system': True,
                'is_active': True,
                'is_super': True,
                'can_hold_vault': True,
            },
            list(perm_map.values()),
        ),
        (
            'manager',
            {
                'display_name': 'مدير',
                'description': 'إشراف على مناديب المنطقة، اعتماد خطط الزيارات وأوامر البيع وعمليات الشراء والاتفاقيات.',
                'is_system': True,
                'is_active': True,
                'is_sales_team': True,
                'is_area_manager': True,
                'is_main_area_bound': True,
                'has_sales_targets': True,
            },
            [perm_map[c] for c in _MANAGER_CODENAMES if c in perm_map],
        ),
        (
            'accountant',
            {
                'display_name': 'محاسب',
                'description': 'إدارة الحسابات، الخزن النقدية، ترحيل الفواتير، مدفوعات الموردين.',
                'is_system': True,
                'is_active': True,
                'can_hold_vault': True,
            },
            [perm_map[c] for c in _ACCOUNTANT_CODENAMES if c in perm_map],
        ),
        (
            'rep',
            {
                'display_name': 'مندوب مبيعات',
                'description': 'المبيعات التجارية، الفواتير، أوامر البيع، والتحصيلات الميدانية.',
                'is_system': True,
                'is_active': True,
                'is_sales_team': True,
                'is_rep': True,
                'is_sub_area_bound': True,
                'can_hold_vault': True,
                'has_sales_targets': True,
            },
            [perm_map[c] for c in _REP_CODENAMES if c in perm_map],
        ),
        (
            'medical_rep',
            {
                'display_name': 'مندوب دعاية طبية',
                'description': 'الدعاية الطبية، الزيارات الميدانية للأطباء والمراكز الطبية والصيدليات، عينات الأدوية، والاتفاقيات.',
                'is_system': True,
                'is_active': True,
                'is_sales_team': True,
                'is_rep': True,
                'is_sub_area_bound': True,
                'can_hold_vault': True,
                'has_sales_targets': True,
            },
            [perm_map[c] for c in _REP_CODENAMES if c in perm_map],
        ),
        (
            'warehouse_keeper',
            {
                'display_name': 'أمين مخزن',
                'description': 'إدارة أرصدة المخازن والتشغيلات وأذونات الصرف والإضافة والتحويلات واستلام وتسليم الطلبات دون صلاحيات مالية أو خزينة.',
                'is_system': True,
                'is_active': True,
            },
            [perm_map[c] for c in _WAREHOUSE_KEEPER_CODENAMES if c in perm_map],
        ),
        (
            'hr_specialist',
            {
                'display_name': 'أخصائي موارد بشرية',
                'description': 'إدارة شؤون الموظفين والحضور والانصراف والإجازات والجزاءات وإعداد مسودات الرواتب دون صلاحيات صرف مالي أو تجاري.',
                'is_system': True,
                'is_active': True,
            },
            [perm_map[c] for c in _HR_SPECIALIST_CODENAMES if c in perm_map],
        ),
    ]

    selected_keys = tuple(role_keys) if role_keys is not None else _CANONICAL_ROLE_KEYS
    super_admin = None
    for role_name, raw_attrs, perm_objs in role_specs:
        if role_name not in selected_keys:
            continue
        safe_attrs = _filter_fields_for_model(RoleModel, raw_attrs)
        role_obj, _ = role_mgr.get_or_create(name=role_name, defaults=safe_attrs)
        for k, v in safe_attrs.items():
            setattr(role_obj, k, v)
        role_obj.save()
        role_obj.permissions.set(perm_objs)
        if role_name == 'superadmin':
            super_admin = role_obj

    # Sync legacy 'SuperAdmin' role if present in DB
    legacy_super = role_mgr.filter(name='SuperAdmin').first()
    if legacy_super and (super_admin is None or legacy_super.pk != super_admin.pk):
        legacy_attrs = _filter_fields_for_model(
            RoleModel, {'is_super': True, 'is_system': True, 'is_active': False}
        )
        for k, v in legacy_attrs.items():
            setattr(legacy_super, k, v)
        legacy_super.save()
        legacy_super.permissions.set(list(perm_map.values()))

    if deactivate_non_canonical and 'is_active' in {f.name for f in RoleModel._meta.concrete_fields}:
        role_mgr.exclude(name__in=_CANONICAL_ROLE_KEYS).update(is_active=False)

    # Synchronize default module scopes only when RoleModuleScope exists in historical state/DB
    ScopeModel = None
    if apps is not None:
        try:
            ScopeModel = apps.get_model('accounts', 'RoleModuleScope')
        except LookupError:
            ScopeModel = None
    else:
        try:
            if 'accounts_rolemodulescope' in connection.introspection.table_names():
                ScopeModel = RoleModuleScope
        except Exception:
            ScopeModel = None

    if ScopeModel is not None:
        scope_mgr = ScopeModel.objects.using(db_alias) if apps is not None else ScopeModel.objects
        module_keys = list(_DEFAULT_MODULE_SCOPES_BY_ROLE['superadmin'].keys())
        for role_obj in role_mgr.filter(name__in=_CANONICAL_ROLE_KEYS):
            mapping = _DEFAULT_MODULE_SCOPES_BY_ROLE.get(role_obj.name, {})
            for mod in module_keys:
                v_scope, m_scope = mapping.get(mod, ('own', 'own'))
                scope_mgr.get_or_create(
                    role=role_obj,
                    module=mod,
                    defaults={'view_scope': v_scope, 'manage_scope': m_scope},
                )


def bootstrap_permissions_for_migration(apps=None, schema_editor=None):
    """
    Migration-safe, idempotent permission bootstrapper for historical migrations
    (`accounts.0005` & `accounts.0011`).

    - Resolves `Permission`, `ContentType`, `Role`, and `RoleModuleScope` strictly via
      historical `apps.get_model()` when invoked from migrations (never queries live
      runtime `accounts.models.Role`, remaining resilient to future schema changes).
    - Always registers missing ERP catalog permissions non-destructively via
      `sync_registered_permissions(apps=apps)`.
    - Provisions the 5 initial canonical roles ONLY when `Role.objects.count() == 0`
      (i.e. a genuinely fresh, empty database — including clean-slate production deploys).
    - Never overwrites or resets roles, custom roles, permissions, or DataScope on
      populated databases.
    """
    db_alias = schema_editor.connection.alias if schema_editor is not None else 'default'
    perm_map, _, _ = sync_registered_permissions(apps=apps, db_alias=db_alias)

    PermissionModel = apps.get_model('auth', 'Permission') if apps is not None else Permission
    RoleModel = apps.get_model('accounts', 'Role') if apps is not None else Role
    perm_mgr = PermissionModel.objects.using(db_alias) if apps is not None else PermissionModel.objects
    role_mgr = RoleModel.objects.using(db_alias) if apps is not None else RoleModel.objects

    perm_mgr.filter(codename='activities:visits/evidence').delete()
    if not role_mgr.exists():
        # Historical accounts.0005/0011 provision the original 5 roles;
        # `warehouse_keeper` and `hr_specialist` are provisioned cleanly at
        # `accounts.0030` after `RoleModuleScope` and `RoleNotificationRule` exist.
        _provision_canonical_roles(
            perm_map,
            apps=apps,
            schema_editor=schema_editor,
            deactivate_non_canonical=False,
            role_keys=('superadmin', 'manager', 'accountant', 'rep', 'medical_rep'),
        )
    return perm_map


class Command(BaseCommand):
    help = (
        "Bootstraps centralized permissions and standard canonical roles for fresh/test databases. "
        "WARNING: Resets canonical role permissions and deactivates non-canonical roles. "
        "For production deployments, use `python manage.py sync_permissions` instead."
    )

    def add_arguments(self, parser):
        parser.add_argument('--no-audit', action='store_true', help='Skip recording security audit log.')
        parser.add_argument(
            '--permissions-only',
            action='store_true',
            help='Only register missing permissions without touching roles, scopes, or custom roles.',
        )
        parser.add_argument(
            '--force-reset-roles',
            action='store_true',
            help='Explicitly allow resetting canonical role permissions in production (requires --confirm-reset).',
        )
        parser.add_argument(
            '--confirm-reset',
            action='store_true',
            help='Confirm destructive role permission reset in production.',
        )

    def handle(self, *args, **options):
        if options.get('permissions_only'):
            self.stdout.write(self.style.NOTICE("Running permissions-only safe synchronization..."))
            created_perm_objs, created_count, updated_count = sync_registered_permissions()
            self.stdout.write(self.style.SUCCESS(
                f"Permissions-only sync complete: {len(created_perm_objs)} registered "
                f"(Created: {created_count}, Labels updated: {updated_count})."
            ))
            return

        if _is_production_env() and not (options.get('force_reset_roles') and options.get('confirm_reset')):
            raise CommandError(
                "SAFETY BLOCK: `setup_permissions` resets canonical role permissions and deactivates custom roles, "
                "which is forbidden during routine production deployments (DJANGO_ENV=production). "
                "Use `python manage.py sync_permissions` to safely register new permissions without overwriting "
                "hosted Role Settings. If a deliberate full reset is genuinely required, pass BOTH "
                "`--force-reset-roles --confirm-reset`."
            )

        self.stdout.write(self.style.NOTICE("Starting ERP permissions synchronization..."))

        created_perm_objs, created_count, updated_count = sync_registered_permissions()

        # Remove obsolete permissions no longer registered
        Permission.objects.filter(codename='activities:visits/evidence').delete()

        self.stdout.write(self.style.SUCCESS(
            f"Successfully processed {len(created_perm_objs)} permissions (Created: {created_count}, Updated: {updated_count})."
        ))

        # Setup / Ensure Standard Enterprise Roles
        self.setup_standard_roles(created_perm_objs)

        # Record Security Audit Log
        if not options.get('no_audit'):
            try:
                from accounts.services import AuditLogService
                AuditLogService.log(
                    action='create',
                    module='roles',
                    record_name='تهيئة الصلاحيات والأدوار',
                    status='success',
                    reason=f"Permissions seeded: {len(created_perm_objs)} registered permissions synchronized across standard roles."
                )
                self.stdout.write(self.style.SUCCESS("Recorded security audit log entry."))
            except Exception:
                pass

    def setup_standard_roles(self, perm_map):
        """
        Configures the seven canonical supported enterprise roles:
        1. superadmin
        2. manager
        3. accountant
        4. rep
        5. medical_rep
        6. warehouse_keeper
        7. hr_specialist
        """
        _provision_canonical_roles(perm_map, apps=None, schema_editor=None, deactivate_non_canonical=True)
        self.stdout.write(self.style.SUCCESS("Canonical 7 enterprise roles configured and synchronized successfully."))

    def sync_standard_scopes(self):
        from django.db import connection
        try:
            if 'accounts_rolemodulescope' not in connection.introspection.table_names():
                return
        except Exception:
            return

        for role in Role.objects.filter(name__in=Role.CANONICAL_ROLE_KEYS):
            mapping = _DEFAULT_MODULE_SCOPES_BY_ROLE.get(role.name, {})
            for mod in RoleModuleScope.MODULE_KEYS:
                v_scope, m_scope = mapping.get(mod, ('own', 'own'))
                RoleModuleScope.objects.get_or_create(
                    role=role,
                    module=mod,
                    defaults={'view_scope': v_scope, 'manage_scope': m_scope}
                )

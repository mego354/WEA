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
        Configures exactly the five canonical supported enterprise roles:
        1. superadmin
        2. manager
        3. accountant
        4. rep
        5. medical_rep
        """
        # 1. superadmin (System Superuser - All registered permissions)
        super_admin, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={
                'display_name': 'مدير النظام الأعلى',
                'description': 'إدارة شاملة للنظام، كافة الصلاحيات والإعدادات والحسابات.',
                'is_system': True,
                'is_active': True,
                'is_super': True,
                'can_hold_vault': True,
            }
        )
        super_admin.display_name = 'مدير النظام الأعلى'
        super_admin.is_super = True
        super_admin.is_system = True
        super_admin.is_active = True
        super_admin.can_hold_vault = True
        super_admin.save()
        super_admin.permissions.set(list(perm_map.values()))

        # Also sync legacy 'SuperAdmin' role if present in DB
        legacy_super = Role.objects.filter(name='SuperAdmin').first()
        if legacy_super and legacy_super.pk != super_admin.pk:
            legacy_super.is_super = True
            legacy_super.is_system = True
            legacy_super.is_active = False
            legacy_super.save()
            legacy_super.permissions.set(list(perm_map.values()))

        # 2. manager (Executive & Operational Manager)
        manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={
                'display_name': 'مدير',
                'description': 'إشراف على مناديب المنطقة، اعتماد خطط الزيارات وأوامر البيع وعمليات الشراء والاتفاقيات.',
                'is_system': True,
                'is_active': True,
                'is_sales_team': True,
                'is_area_manager': True,
                'is_main_area_bound': True,
                'has_sales_targets': True,
            }
        )
        manager_role.display_name = 'مدير'
        manager_role.is_system = True
        manager_role.is_active = True
        manager_role.is_sales_team = True
        manager_role.is_area_manager = True
        manager_role.is_main_area_bound = True
        manager_role.has_sales_targets = True
        manager_role.save()

        manager_codenames = [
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
        manager_role.permissions.set([perm_map[c] for c in manager_codenames if c in perm_map])

        # 3. accountant (Finance & Treasury)
        accountant, _ = Role.objects.get_or_create(
            name=Role.ROLE_ACCOUNTANT,
            defaults={
                'display_name': 'محاسب',
                'description': 'إدارة الحسابات، الخزن النقدية، ترحيل الفواتير، مدفوعات الموردين.',
                'is_system': True,
                'is_active': True,
                'can_hold_vault': True,
            }
        )
        accountant.display_name = 'محاسب'
        accountant.is_system = True
        accountant.is_active = True
        accountant.can_hold_vault = True
        accountant.save()

        acc_codenames = [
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
            'sales:collections/list', 'sales:collections/create', 'sales:collections/export', 'sales:collections/pdf',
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
            'module:hr', 'hr:self_service/view',
            'hr:leaves/create', 'hr:leaves/edit',
            'hr:attendance/checkin', 'hr:attendance/request_exception',
            'hr:meetings/list', 'hr:meetings/checkin',
            'hr:advances/list', 'hr:advances/create', 'hr:advances/approve', 'hr:advances/disburse',
            'hr:adjustments/list', 'hr:targets/view', 'hr:company_lists/view',
            'hr:payroll/view', 'hr:payroll/prepare', 'hr:payroll/pay', 'hr:payroll/export',
        ]
        accountant.permissions.set([perm_map[c] for c in acc_codenames if c in perm_map])

        # 4. rep (Commercial Sales Representative)
        rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={
                'display_name': 'مندوب مبيعات',
                'description': 'المبيعات التجارية، الفواتير، أوامر البيع، والتحصيلات الميدانية.',
                'is_system': True,
                'is_active': True,
                'is_sales_team': True,
                'is_rep': True,
                'is_sub_area_bound': True,
                'can_hold_vault': True,
                'has_sales_targets': True,
            }
        )
        rep_role.display_name = 'مندوب مبيعات'
        rep_role.is_system = True
        rep_role.is_active = True
        rep_role.is_sales_team = True
        rep_role.is_rep = True
        rep_role.is_sub_area_bound = True
        rep_role.can_hold_vault = True
        rep_role.has_sales_targets = True
        rep_role.save()

        rep_codenames = [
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
        rep_role.permissions.set([perm_map[c] for c in rep_codenames if c in perm_map])

        # 5. medical_rep (Medical / Scientific Representative)
        medical_rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MEDICAL_REP,
            defaults={
                'display_name': 'مندوب دعاية طبية',
                'description': 'الدعاية الطبية، الزيارات الميدانية للأطباء والمراكز الطبية والصيدليات، عينات الأدوية، والاتفاقيات.',
                'is_system': True,
                'is_active': True,
                'is_sales_team': True,
                'is_rep': True,
                'is_sub_area_bound': True,
                'can_hold_vault': True,
                'has_sales_targets': True,
            }
        )
        medical_rep_role.display_name = 'مندوب دعاية طبية'
        medical_rep_role.is_system = True
        medical_rep_role.is_active = True
        medical_rep_role.is_sales_team = True
        medical_rep_role.is_rep = True
        medical_rep_role.is_sub_area_bound = True
        medical_rep_role.can_hold_vault = True
        medical_rep_role.has_sales_targets = True
        medical_rep_role.save()
        medical_rep_role.permissions.set([perm_map[c] for c in rep_codenames if c in perm_map])

        # Deactivate any non-canonical roles so only the 5 canonical roles are active
        Role.objects.exclude(name__in=Role.CANONICAL_ROLE_KEYS).update(is_active=False)

        # Synchronize default module scopes
        self.sync_standard_scopes()

        self.stdout.write(self.style.SUCCESS("Canonical 5 enterprise roles configured and synchronized successfully."))

    def sync_standard_scopes(self):
        from django.db import connection, OperationalError, ProgrammingError
        try:
            if 'accounts_rolemodulescope' not in connection.introspection.table_names():
                return
        except Exception:
            return

        default_scopes_by_role = {
            Role.ROLE_SUPERADMIN: {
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
            Role.ROLE_MANAGER: {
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
            Role.ROLE_ACCOUNTANT: {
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
            Role.ROLE_REP: {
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
            Role.ROLE_MEDICAL_REP: {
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
        }

        for role in Role.objects.filter(name__in=Role.CANONICAL_ROLE_KEYS):
            mapping = default_scopes_by_role.get(role.name, {})
            for mod in RoleModuleScope.MODULE_KEYS:
                v_scope, m_scope = mapping.get(mod, ('own', 'own'))
                RoleModuleScope.objects.get_or_create(
                    role=role,
                    module=mod,
                    defaults={'view_scope': v_scope, 'manage_scope': m_scope}
                )

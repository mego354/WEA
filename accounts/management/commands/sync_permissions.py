from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand

from accounts.permission_registry import get_all_registered_permissions


def sync_registered_permissions(apps=None, db_alias='default'):
    """
    Idempotently register all permissions from ERP_PERMISSIONS_CATALOG into
    Django's auth.Permission table WITHOUT modifying any Role, Role.permissions,
    Role.is_active, RoleModuleScope, RoleNotificationRule, or singleton settings.

    When `apps` is provided (from a Django migration), resolves historical
    `auth.Permission` and `contenttypes.ContentType` via `apps.get_model()` so
    historical migrations never depend on live runtime ORM models.

    Returns:
        tuple[dict[str, Permission], int, int]: (perm_map, created_count, updated_count)
    """
    PermissionModel = apps.get_model('auth', 'Permission') if apps is not None else Permission
    ContentTypeModel = apps.get_model('contenttypes', 'ContentType') if apps is not None else ContentType
    perm_mgr = PermissionModel.objects.using(db_alias) if apps is not None else PermissionModel.objects
    ct_mgr = ContentTypeModel.objects.using(db_alias) if apps is not None else ContentTypeModel.objects

    def _get_ct(app_lbl, mdl):
        ct, _ = ct_mgr.get_or_create(app_label=app_lbl, model=mdl)
        return ct

    app_ct_map = {
        'accounts': _get_ct('accounts', 'role'),
        'catalog': _get_ct('catalog', 'product'),
        'contacts': _get_ct('contacts', 'contact'),
        'purchases': _get_ct('purchases', 'purchaseorder'),
        'sales': _get_ct('sales', 'salesorder'),
        'inventory': _get_ct('inventory', 'inventorystock'),
        'treasury': _get_ct('treasury', 'vault'),
        'activities': _get_ct('activities', 'visit'),
        'performance': _get_ct('activities', 'visit'),
        'reports': _get_ct('reports', 'salestarget'),
        'settings': _get_ct('master_data', 'companyprofile'),
        'notifications': _get_ct('notifications', 'notification'),
        'accounting': _get_ct('accounting', 'account'),
        'hr': _get_ct('hr', 'employee'),
    }

    registered = get_all_registered_permissions()
    created_count = 0
    updated_count = 0
    perm_map = {}

    for p_info in registered:
        codename = p_info['codename']
        name = p_info['name']
        mod_key = p_info['module_key']
        ct = app_ct_map.get(mod_key, app_ct_map['accounts'])

        existing = perm_mgr.filter(codename=codename).order_by('id').first()
        if existing is None:
            perm_obj = perm_mgr.create(
                codename=codename,
                name=name,
                content_type=ct,
            )
            created_count += 1
        else:
            perm_obj = existing
            if perm_obj.name != name:
                perm_obj.name = name
                perm_obj.save(update_fields=['name'])
                updated_count += 1
        perm_map[codename] = perm_obj

    return perm_map, created_count, updated_count


class Command(BaseCommand):
    help = (
        "Safely and idempotently registers missing permissions from ERP_PERMISSIONS_CATALOG "
        "without modifying existing roles, role permissions, custom roles, module scopes, "
        "notification rules, or application settings."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--no-audit',
            action='store_true',
            help='Skip recording security audit log.',
        )

    def handle(self, *args, **options):
        self.stdout.write(self.style.NOTICE("Running safe non-destructive ERP permission sync..."))
        perm_map, created_count, updated_count = sync_registered_permissions()
        self.stdout.write(
            self.style.SUCCESS(
                f"Safe permission sync complete: {len(perm_map)} registered "
                f"(Created: {created_count}, Labels updated: {updated_count}). "
                "Existing roles, permissions, scopes, notification rules, and settings were preserved."
            )
        )

        if not options.get('no_audit'):
            try:
                from accounts.services import AuditLogService
                AuditLogService.log(
                    action='update',
                    module='roles',
                    record_name='مزامنة تعريفات الصلاحيات (آمنة)',
                    status='success',
                    reason=(
                        f"Non-destructive permission sync: {len(perm_map)} catalog permissions "
                        f"(created={created_count}, updated={updated_count})."
                    ),
                )
            except Exception:
                pass

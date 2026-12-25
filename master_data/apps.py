from django.apps import AppConfig
from django.core.signals import request_finished, request_started, setting_changed
from django.db.backends.signals import connection_created


def _enforce_sqlite_foreign_keys(sender, connection, **kwargs):
    if connection.vendor == 'sqlite':
        with connection.cursor() as cursor:
            cursor.execute('PRAGMA foreign_keys = ON;')


def _clear_entitlement_cache_signal(*args, **kwargs):
    from master_data.module_registry import clear_module_entitlement_cache
    clear_module_entitlement_cache()


def _install_admin_module_entitlement_guard():
    """Choke Point 6: Hide disabled-module apps from Django Admin index & navigation."""
    from django.contrib import admin
    from master_data.module_registry import APP_LABEL_MODULE_MAP, is_module_enabled

    if getattr(admin.site, '_entitlement_guard_installed', False):
        return

    orig_get_app_list = admin.site.get_app_list

    def _filtered_get_app_list(request, app_label=None):
        app_list = orig_get_app_list(request, app_label=app_label)
        filtered = []
        for app_dict in app_list:
            lbl = (app_dict.get('app_label') or '').lower()
            mod = APP_LABEL_MODULE_MAP.get(lbl, 'core')
            if is_module_enabled(mod, request=request):
                filtered.append(app_dict)
        return filtered

    admin.site.get_app_list = _filtered_get_app_list
    admin.site._entitlement_guard_installed = True


class MasterDataConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'master_data'

    def ready(self):
        import master_data.signals  # noqa: F401
        connection_created.connect(
            _enforce_sqlite_foreign_keys,
            dispatch_uid='erp_enforce_sqlite_foreign_keys',
        )
        setting_changed.connect(_clear_entitlement_cache_signal, dispatch_uid='erp_ent_setting_chg')
        _install_admin_module_entitlement_guard()

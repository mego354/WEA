"""
Centralized Server-Side Module Entitlement Registry (`P1-02`).

Provides:
- Canonical 12 module keys & transitive dependency resolution
- 5 commercial packages (`crm_field_force`, `commercial_trading`,
  `complete_distribution`, `hr_finance`, `complete_erp`)
- Optional read-only env lock (`ENABLED_MODULES` in `.env` / `settings.ENABLED_MODULES`)
- Fast, strictly read-only, cache-backed `is_module_enabled()` & `get_enabled_modules()`
  (never performs DB writes during GET/read operations)
- Permission codename, URL prefix, and Django app-label to module resolvers.
"""

from __future__ import annotations

import os
import time
from typing import Dict, FrozenSet, Iterable, Optional, Tuple

from django.conf import settings


ALL_MODULE_KEYS: Tuple[str, ...] = (
    'core',
    'contacts',
    'activities',
    'catalog',
    'inventory',
    'treasury',
    'sales',
    'purchases',
    'accounting',
    'hr',
    'reports',
    'push_notifications',
)

OPTIONAL_MODULE_KEYS: Tuple[str, ...] = tuple(k for k in ALL_MODULE_KEYS if k != 'core')
ALL_MODULES_FROZEN: FrozenSet[str] = frozenset(ALL_MODULE_KEYS)

# Transitive module dependency graph
MODULE_DEPENDENCIES: Dict[str, Tuple[str, ...]] = {
    'core': (),
    'contacts': ('core',),
    'activities': ('core', 'contacts'),
    'catalog': ('core',),
    'inventory': ('core', 'catalog'),
    'treasury': ('core',),
    'sales': ('core', 'contacts', 'catalog', 'inventory', 'treasury'),
    'purchases': ('core', 'contacts', 'catalog', 'inventory', 'treasury'),
    'accounting': ('core', 'treasury'),
    'hr': ('core',),
    'reports': ('core',),
    'push_notifications': ('core',),
}

# 5 Canonical Commercial Packages (Part D.2)
COMMERCIAL_PACKAGES: Dict[str, Dict[str, object]] = {
    'crm_field_force': {
        'label_ar': 'حزمة إدارة العملاء والعمل الميداني (CRM & Field Force)',
        'modules': ('core', 'contacts', 'activities', 'reports'),
        'optional_addons': ('catalog', 'push_notifications'),
    },
    'commercial_trading': {
        'label_ar': 'حزمة التجارة والمبيعات والمخازن (Commercial Trading ERP)',
        'modules': ('core', 'contacts', 'catalog', 'inventory', 'sales', 'purchases', 'treasury', 'reports'),
        'optional_addons': ('push_notifications',),
    },
    'complete_distribution': {
        'label_ar': 'حزمة التوزيع المتكاملة (Complete Distribution ERP)',
        'modules': (
            'core', 'contacts', 'activities', 'catalog', 'inventory',
            'sales', 'purchases', 'treasury', 'accounting', 'reports',
        ),
        'optional_addons': ('push_notifications',),
    },
    'hr_finance': {
        'label_ar': 'حزمة الموارد البشرية والإدارة المالية (HR & Financial Management)',
        'modules': ('core', 'hr', 'treasury', 'accounting'),
        'optional_addons': ('push_notifications',),
    },
    'complete_erp': {
        'label_ar': 'النظام المتكامل الشامل (Complete ERP + CRM)',
        'modules': ALL_MODULE_KEYS,
        'optional_addons': (),
    },
}

# URL prefix -> owning module key (longest prefixes first where overlapping)
URL_PREFIX_MODULE_MAP: Tuple[Tuple[str, str], ...] = (
    ('/sales-return-orders/', 'sales'),
    ('/sales/', 'sales'),
    ('/purchase-return-orders/', 'purchases'),
    ('/purchase-orders/', 'purchases'),
    ('/purchases/', 'purchases'),
    ('/inventory/', 'inventory'),
    ('/vendor-payments/', 'treasury'),
    ('/treasury/', 'treasury'),
    ('/accounting/', 'accounting'),
    ('/finance/', 'accounting'),
    ('/hr/', 'hr'),
    ('/planned-visits/', 'activities'),
    ('/visits/', 'activities'),
    ('/agreements/', 'activities'),
    ('/agenda/', 'activities'),
    ('/activities/', 'activities'),
    ('/performance/', 'reports'),
    ('/reports/', 'reports'),
    ('/product-categories/', 'catalog'),
    ('/products/', 'catalog'),
    ('/catalog/', 'catalog'),
    ('/contacts/', 'contacts'),
)

# Django app_label -> owning module key (used for Admin & cross-app checks)
APP_LABEL_MODULE_MAP: Dict[str, str] = {
    'accounts': 'core',
    'master_data': 'core',
    'notifications': 'core',
    'auth': 'core',
    'contenttypes': 'core',
    'sessions': 'core',
    'admin': 'core',
    'contacts': 'contacts',
    'activities': 'activities',
    'catalog': 'catalog',
    'inventory': 'inventory',
    'treasury': 'treasury',
    'sales': 'sales',
    'purchases': 'purchases',
    'accounting': 'accounting',
    'hr': 'hr',
    'reports': 'reports',
}

# Permission module prefix -> canonical entitlement key
PERM_MODULE_MAP: Dict[str, str] = {
    'core': 'core',
    'accounts': 'core',
    'users': 'core',
    'roles': 'core',
    'settings': 'core',
    'master_data': 'core',
    'notifications': 'core',
    'contacts': 'contacts',
    'activities': 'activities',
    'catalog': 'catalog',
    'inventory': 'inventory',
    'treasury': 'treasury',
    'sales': 'sales',
    'purchases': 'purchases',
    'accounting': 'accounting',
    'hr': 'hr',
    'reports': 'reports',
    'performance': 'reports',
    'push_notifications': 'push_notifications',
}

# Lightweight in-process cache with short monotonic TTL, invalidated immediately by
# ModuleEntitlement post_save/post_delete signals, setting_changed, and explicit clear_module_entitlement_cache().
_ENTITLEMENT_CACHE: Optional[FrozenSet[str]] = None
_ENTITLEMENT_CACHE_EXPIRES_AT: float = 0.0
_ENTITLEMENT_CACHE_TTL_SECONDS: float = 30.0


def clear_module_entitlement_cache() -> None:
    global _ENTITLEMENT_CACHE, _ENTITLEMENT_CACHE_EXPIRES_AT
    _ENTITLEMENT_CACHE = None
    _ENTITLEMENT_CACHE_EXPIRES_AT = 0.0


def resolve_enabled_modules_with_dependencies(raw_keys: Iterable[str]) -> FrozenSet[str]:
    """
    Validate module keys and transitively include all required dependencies.
    Always includes `'core'`. Raises ValueError on unknown module keys.
    """
    resolved = {'core'}
    stack = []
    for k in (raw_keys or ()):
        norm = str(k).strip().lower()
        if not norm:
            continue
        if norm not in ALL_MODULES_FROZEN:
            raise ValueError(
                f"Unknown module key {k!r}. Expected one of: {', '.join(ALL_MODULE_KEYS)}"
            )
        stack.append(norm)
    while stack:
        key = stack.pop()
        if key in resolved:
            continue
        resolved.add(key)
        for dep in MODULE_DEPENDENCIES.get(key, ()):
            if dep not in resolved:
                stack.append(dep)
    return frozenset(resolved)


def get_package_modules(package_key: str, addons: Iterable[str] = ()) -> FrozenSet[str]:
    pkg = COMMERCIAL_PACKAGES.get((package_key or '').strip().lower())
    if not pkg:
        raise ValueError(
            f"Unknown package '{package_key}'. Expected one of: {', '.join(COMMERCIAL_PACKAGES.keys())}"
        )
    requested = list(pkg['modules']) + list(addons or ())
    return resolve_enabled_modules_with_dependencies(requested)


def get_env_locked_modules() -> Optional[FrozenSet[str]]:
    """
    If `settings.ENABLED_MODULES` or `ENABLED_MODULES` env var is non-empty,
    return the env-locked module set (with dependencies) taking precedence over DB.
    """
    raw = getattr(settings, 'ENABLED_MODULES', None)
    if raw is None:
        raw = os.environ.get('ENABLED_MODULES', '')
    if isinstance(raw, (list, tuple, set, frozenset)):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        raw_str = str(raw or '').strip()
        if not raw_str:
            return None
        if raw_str.lower() in COMMERCIAL_PACKAGES:
            return get_package_modules(raw_str.lower())
        items = [p.strip() for p in raw_str.split(',') if p.strip()]
    if not items:
        return None
    if len(items) == 1 and items[0].lower() in COMMERCIAL_PACKAGES:
        return get_package_modules(items[0].lower())
    return resolve_enabled_modules_with_dependencies(items)


def get_enabled_modules(force_refresh: bool = False, request=None) -> FrozenSet[str]:
    """
    Return the authoritative frozenset of enabled module keys.
    Strictly read-only (never inserts or mutates DB rows on GET).
    Precedence:
      1. Optional offline Ed25519-signed license manifest (`ERP_LICENSE_MANIFEST_PATH`)
      2. Optional env lock (`ENABLED_MODULES`)
      3. `master_data.ModuleEntitlement` DB singleton (cached 30s, signal-invalidated)
    """
    global _ENTITLEMENT_CACHE, _ENTITLEMENT_CACHE_EXPIRES_AT

    from master_data.license_service import get_licensed_modules
    current_host = request.get_host() if request is not None and hasattr(request, 'get_host') else None
    licensed = get_licensed_modules(current_host=current_host)
    if licensed is not None:
        return licensed

    env_locked = get_env_locked_modules()
    if env_locked is not None:
        return env_locked

    now = time.monotonic()
    if not force_refresh and _ENTITLEMENT_CACHE is not None and now < _ENTITLEMENT_CACHE_EXPIRES_AT:
        return _ENTITLEMENT_CACHE

    try:
        from master_data.models import ModuleEntitlement
        ent = ModuleEntitlement.objects.filter(id=1).first()
        if ent is None:
            result = ALL_MODULES_FROZEN
        else:
            raw = ['core'] + [k for k in OPTIONAL_MODULE_KEYS if getattr(ent, k, True)]
            result = resolve_enabled_modules_with_dependencies(raw)
    except Exception:
        # During early migrations or before table creation, fail open to core+all
        # so migrations and bootstrap never deadlock on a missing table.
        return ALL_MODULES_FROZEN

    _ENTITLEMENT_CACHE = result
    _ENTITLEMENT_CACHE_EXPIRES_AT = now + _ENTITLEMENT_CACHE_TTL_SECONDS
    return result


def is_module_enabled(module_key: Optional[str], *, request=None) -> bool:
    if not module_key:
        return True
    key = PERM_MODULE_MAP.get(str(module_key).strip().lower(), str(module_key).strip().lower())
    if key == 'core' or key not in ALL_MODULES_FROZEN:
        return True
    return key in get_enabled_modules(request=request)


def resolve_module_for_permission(perm_codename: Optional[str]) -> str:
    """Map any permission codename (`module:sales`, `sales:orders/view`, `performance:overview/view`) to its module key."""
    if not perm_codename or not isinstance(perm_codename, str):
        return 'core'
    code = perm_codename.strip().lower()
    if code.startswith('module:'):
        mod = code.split(':', 1)[1].strip()
        return PERM_MODULE_MAP.get(mod, mod)
    if ':' in code:
        prefix = code.split(':', 1)[0].strip()
        return PERM_MODULE_MAP.get(prefix, 'core')
    return 'core'


def resolve_module_for_path(path: str) -> Optional[str]:
    """
    Map an incoming URL path to its owning module key, or None for core/unmatched paths.
    Also inspects Django Admin app paths (`/admin/<app_label>/...`).
    """
    if not path:
        return None
    norm = path if path.endswith('/') else (path + '/')

    # Admin app path gating: /admin/<app_label>/...
    if norm.startswith('/admin/'):
        parts = [p for p in norm.split('/') if p]
        if len(parts) >= 2:
            app_label = parts[1].lower()
            mod = APP_LABEL_MODULE_MAP.get(app_label)
            if mod and mod != 'core':
                return mod
        return None

    for prefix, mod in URL_PREFIX_MODULE_MAP:
        if norm.startswith(prefix):
            return mod

    # Module-scoped settings sub-pages
    if norm.startswith('/home/settings/hr/') or norm.startswith('/settings/hr/'):
        return 'hr'
    if norm.startswith('/home/settings/accounting/') or norm.startswith('/settings/accounting/'):
        return 'accounting'
    if norm.startswith('/home/settings/sales/') or norm.startswith('/settings/sales/'):
        return 'sales'
    if norm.startswith('/home/settings/purchases/') or norm.startswith('/settings/purchases/'):
        return 'purchases'
    if norm.startswith('/home/settings/inventory/') or norm.startswith('/settings/inventory/'):
        return 'inventory'
    if norm.startswith('/home/settings/report-groups/') or norm.startswith('/settings/report-groups/'):
        return 'reports'
    if norm.startswith('/home/settings/reports/') or norm.startswith('/settings/reports/'):
        return 'reports'
    if norm.startswith('/home/settings/location/') or norm.startswith('/settings/location/'):
        return 'activities'

    return None

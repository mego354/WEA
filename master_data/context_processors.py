from django.conf import settings
from .formatting import (
    DEFAULT_CURRENCY_CODE,
    DEFAULT_CURRENCY_SYMBOL,
    DEFAULT_PRIMARY_COLOR,
    build_brand_palette,
)
from .services import SettingsService


def company_context(request):
    try:
        profile = SettingsService.get_company_profile(request=request)
    except Exception:
        profile = None
    is_auth = bool(getattr(getattr(request, 'user', None), 'is_authenticated', False))
    primary_color = getattr(profile, 'primary_color', None) or DEFAULT_PRIMARY_COLOR
    brand_palette = build_brand_palette(primary_color)
    brand_initials = profile.get_brand_initials() if profile else 'ERP'
    currency_symbol = (getattr(profile, 'currency_symbol', '') or '').strip() or DEFAULT_CURRENCY_SYMBOL
    currency_code = (getattr(profile, 'currency', '') or '').strip() or DEFAULT_CURRENCY_CODE
    from .module_registry import get_enabled_modules
    enabled_modules = get_enabled_modules(request=request)
    demo_mode = bool(getattr(settings, 'DEMO_MODE', False))
    demo_roles = []
    demo_active_role_key = ''
    if demo_mode:
        from .demo_views import DEMO_ROLE_PROFILES, DEMO_ROLES_BY_USERNAME
        demo_roles = DEMO_ROLE_PROFILES
        if is_auth:
            uname = getattr(request.user, 'username', '') or ''
            matched = DEMO_ROLES_BY_USERNAME.get(uname)
            demo_active_role_key = matched['key'] if matched else (request.session.get('demo_role_key') or '')
    return {
        'company': profile,
        'brand_palette': brand_palette,
        'brand_initials': brand_initials,
        'currency_symbol': currency_symbol,
        'currency_code': currency_code,
        'enabled_modules': enabled_modules,
        'google_maps_api_key': getattr(settings, 'GOOGLE_MAPS_API_KEY', '') if is_auth else '',
        'demo_mode': demo_mode,
        'demo_roles': demo_roles,
        'demo_active_role_key': demo_active_role_key,
    }


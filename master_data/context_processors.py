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
    return {
        'company': profile,
        'brand_palette': brand_palette,
        'brand_initials': brand_initials,
        'currency_symbol': currency_symbol,
        'currency_code': currency_code,
        'enabled_modules': enabled_modules,
        'google_maps_api_key': getattr(settings, 'GOOGLE_MAPS_API_KEY', '') if is_auth else '',
    }


import logging
from django.conf import settings
from .models import CompanyProfile

logger = logging.getLogger(__name__)


def _safe_resolve_logo_url(profile) -> str:
    """Resolve CompanyProfile.logo URL defensively so storage/R2 errors never 500-crash global templates."""
    if not profile or not getattr(profile, 'logo', None):
        return ''
    logo_name = getattr(profile.logo, 'name', '') or ''
    if not logo_name:
        return ''
    try:
        return profile.logo.url or ''
    except Exception as exc:
        logger.warning(
            "[company_context] Failed to resolve company logo URL for key=%s: %s",
            logo_name,
            type(exc).__name__,
        )
        return ''


def company_context(request):
    try:
        profile = CompanyProfile.get_settings()
    except Exception:
        profile = None
    is_auth = bool(getattr(getattr(request, 'user', None), 'is_authenticated', False))
    display_name = (
        (getattr(profile, 'company_name', '') or '').strip()
        if profile is not None else ''
    ) or 'WEA Pharma'
    monogram = display_name[0].upper() if display_name else 'W'
    return {
        'company': profile,
        'company_logo_url': _safe_resolve_logo_url(profile),
        'company_display_name': display_name,
        'company_monogram': monogram,
        'google_maps_api_key': getattr(settings, 'GOOGLE_MAPS_API_KEY', '') if is_auth else '',
    }

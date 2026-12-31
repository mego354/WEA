"""
Centralized white-label formatting, dynamic currency helpers, export naming,
and runtime CSS brand palette computation driven strictly by `CompanyProfile`.

All monetary calculations in services/models remain pure `Decimal` (`0.01`);
helpers here are strictly presentation-layer utilities.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Any, Dict, Optional, Tuple


DEFAULT_PRIMARY_COLOR = "#0d9488"
DEFAULT_CURRENCY_SYMBOL = "ج.م"
DEFAULT_CURRENCY_CODE = "EGP"
DEFAULT_EXPORT_PREFIX = "ERP"

_HEX_COLOR_RE = re.compile(r"^#?[0-9A-Fa-f]{6}$")
_SAFE_PREFIX_RE = re.compile(r"[^A-Za-z0-9_-]+")


def normalize_hex_color(value: Optional[str], default: str = DEFAULT_PRIMARY_COLOR) -> str:
    raw = (value or "").strip()
    if not raw or not _HEX_COLOR_RE.match(raw):
        return default
    return f"#{raw.lstrip('#').lower()}"


def _hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    h = normalize_hex_color(hex_color).lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return "#{:02x}{:02x}{:02x}".format(
        max(0, min(255, int(round(r)))),
        max(0, min(255, int(round(g)))),
        max(0, min(255, int(round(b)))),
    )


def _mix_rgb(src: Tuple[int, int, int], dst: Tuple[int, int, int], ratio: float) -> Tuple[int, int, int]:
    """Linearly interpolate `src` toward `dst` by `ratio` in [0, 1]."""
    return (
        int(round(src[0] + (dst[0] - src[0]) * ratio)),
        int(round(src[1] + (dst[1] - src[1]) * ratio)),
        int(round(src[2] + (dst[2] - src[2]) * ratio)),
    )


def build_brand_palette(primary_color: Optional[str]) -> Dict[str, str]:
    """
    Generate a full Tailwind-compatible 50..900 color scale plus RGB triplets
    from a single `#RRGGBB` primary color stored on `CompanyProfile`.

    RGB triplet tokens (`rgb_50` .. `rgb_900`) enable compiled Tailwind utilities
    such as `bg-brand-500/20` and `shadow-brand-500/25` to adapt dynamically at
    runtime without rebuilding CSS.
    """
    base_hex = normalize_hex_color(primary_color)
    base_rgb = _hex_to_rgb(base_hex)
    white = (255, 255, 255)
    dark = (15, 23, 42)  # Slate-900 for natural rich shadows

    shades_rgb = {
        "50": _mix_rgb(base_rgb, white, 0.93),
        "100": _mix_rgb(base_rgb, white, 0.83),
        "200": _mix_rgb(base_rgb, white, 0.66),
        "300": _mix_rgb(base_rgb, white, 0.44),
        "400": _mix_rgb(base_rgb, white, 0.20),
        "500": base_rgb,
        "600": _mix_rgb(base_rgb, dark, 0.16),
        "700": _mix_rgb(base_rgb, dark, 0.30),
        "800": _mix_rgb(base_rgb, dark, 0.45),
        "900": _mix_rgb(base_rgb, dark, 0.60),
    }

    palette: Dict[str, str] = {}
    for shade, rgb in shades_rgb.items():
        palette[shade] = _rgb_to_hex(*rgb)
        palette[f"rgb_{shade}"] = f"{rgb[0]} {rgb[1]} {rgb[2]}"

    palette["primary"] = palette["500"]
    palette["hover"] = palette["600"]
    palette["dark"] = palette["700"]
    palette["soft"] = palette["50"]
    palette["border"] = palette["200"]
    palette["ring"] = palette["500"]
    palette["primary_rgb"] = palette["rgb_500"]
    palette["hover_rgb"] = palette["rgb_600"]
    palette["dark_rgb"] = palette["rgb_700"]
    return palette


def get_company_profile_safe(company=None):
    """
    Strictly read-only CompanyProfile lookup for presentation/formatting helpers.
    Reuses the request-level `SettingsService` cache when available and NEVER
    performs an implicit DB `INSERT`/`get_or_create` during read operations.
    """
    if company is not None:
        return company
    try:
        from master_data.services import SettingsService
        req_cache = SettingsService._get_cache()
        if req_cache is not None and 'company_profile' in req_cache:
            return req_cache['company_profile']
        from master_data.models import CompanyProfile
        prof = CompanyProfile.objects.filter(id=1).first()
        if req_cache is not None and prof is not None:
            req_cache['company_profile'] = prof
        return prof
    except Exception:
        return None


def get_currency_symbol(company=None) -> str:
    prof = get_company_profile_safe(company)
    sym = (getattr(prof, "currency_symbol", "") or "").strip() if prof else ""
    return sym or DEFAULT_CURRENCY_SYMBOL


def get_currency_code(company=None) -> str:
    prof = get_company_profile_safe(company)
    code = (getattr(prof, "currency", "") or "").strip() if prof else ""
    return code or DEFAULT_CURRENCY_CODE


def get_export_prefix(company=None) -> str:
    prof = get_company_profile_safe(company)
    raw = (getattr(prof, "export_prefix", "") or "").strip() if prof else ""
    cleaned = _SAFE_PREFIX_RE.sub("_", raw).strip("_-")
    return cleaned or DEFAULT_EXPORT_PREFIX


def build_export_filename(stem: str, ext: str = "xlsx", company=None) -> str:
    """Build a safe export filename prefixed with `CompanyProfile.export_prefix`."""
    prefix = get_export_prefix(company)
    clean_stem = str(stem or "export").strip()
    for legacy_prefix in ("WEA_", "wea_"):
        if clean_stem.startswith(legacy_prefix):
            clean_stem = clean_stem[len(legacy_prefix):]
    if clean_stem.lower().endswith(f".{ext.lower()}"):
        clean_stem = clean_stem[: -(len(ext) + 1)]
    if prefix and not clean_stem.lower().startswith(f"{prefix.lower()}_"):
        clean_stem = f"{prefix}_{clean_stem}"
    return f"{clean_stem}.{ext}"


def format_money(
    amount: Any,
    include_symbol: bool = True,
    symbol: Optional[str] = None,
    decimals: int = 2,
    company=None,
) -> str:
    """
    Format a numeric/Decimal value cleanly with thousand separators and the
    active `CompanyProfile.currency_symbol` (presentation-only).
    """
    if amount is None or amount == "":
        dec = Decimal("0.00")
    else:
        try:
            dec = Decimal(str(amount).replace(",", "").strip())
        except (InvalidOperation, ValueError, TypeError):
            dec = Decimal("0.00")

    quant = Decimal("1") if decimals <= 0 else Decimal("1." + ("0" * decimals))
    dec = dec.quantize(quant, rounding=ROUND_HALF_UP)
    num_str = f"{dec:,.{max(0, decimals)}f}"
    if not include_symbol:
        return num_str
    sym = symbol if symbol is not None else get_currency_symbol(company=company)
    return f"{num_str} {sym}".strip()


def format_number(value: Any, decimals: int = 2) -> str:
    """Format a number with English dot decimal separator and comma thousands (`12,345.67`)."""
    return format_money(value, include_symbol=False, decimals=decimals)


def format_date_display(value: Any, default: str = "—") -> str:
    """Format a date/datetime consistently as `dd/mm/yyyy`."""
    if not value:
        return default
    import datetime as _dt
    from django.utils import timezone as _tz
    if isinstance(value, _dt.datetime):
        try:
            value = _tz.localtime(value)
        except Exception:
            pass
        return value.strftime("%d/%m/%Y")
    if isinstance(value, _dt.date):
        return value.strftime("%d/%m/%Y")
    raw = str(value).strip()
    if len(raw) >= 10:
        try:
            return _dt.date.fromisoformat(raw[:10]).strftime("%d/%m/%Y")
        except ValueError:
            pass
    return raw or default


def format_datetime_display(value: Any, default: str = "—") -> str:
    """Format a datetime consistently as `dd/mm/yyyy HH:MM`."""
    if not value:
        return default
    import datetime as _dt
    from django.utils import timezone as _tz
    if isinstance(value, _dt.datetime):
        try:
            value = _tz.localtime(value)
        except Exception:
            pass
        return value.strftime("%d/%m/%Y %H:%M")
    if isinstance(value, _dt.date):
        return value.strftime("%d/%m/%Y")
    return str(value) or default

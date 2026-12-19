"""
Shared GPS validation, distance math, accuracy evaluation, and spoofing/integrity
signal primitives used across Visits (`activities`), Employee Attendance (`hr`),
and Meetings (`hr`).

All validation is strictly server-side; client-supplied distances or timestamps
are never trusted as authoritative.
"""

import math
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional, Tuple

from django.core.exceptions import ValidationError
from django.utils import timezone

DETECTOR_VERSION = 'v1'
IMPOSSIBLE_SPEED_KMH = 180.0
CONFIRMED_SPEED_KMH = 500.0
MIN_JUMP_METERS = 1000.0
MAX_SANE_ACCURACY_M = 5000.0
TIMESTAMP_DRIFT_MAX_SEC = 600.0


def calculate_haversine_distance(lat1, lon1, lat2, lon2) -> Optional[float]:
    """
    Calculate Haversine distance in meters between two GPS coordinates
    (lat1, lon1) and (lat2, lon2). Returns float meters or None.
    """
    if lat1 is None or lon1 is None or lat2 is None or lon2 is None:
        return None

    try:
        lat1_f = float(str(lat1).replace(',', '.'))
        lon1_f = float(str(lon1).replace(',', '.'))
        lat2_f = float(str(lat2).replace(',', '.'))
        lon2_f = float(str(lon2).replace(',', '.'))
    except (ValueError, TypeError):
        return None

    earth_radius_m = 6371000.0
    phi1 = math.radians(lat1_f)
    phi2 = math.radians(lat2_f)
    delta_phi = math.radians(lat2_f - lat1_f)
    delta_lambda = math.radians(lon2_f - lon1_f)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    a = min(1.0, max(0.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return earth_radius_m * c


def parse_decimal_coord(value) -> Optional[Decimal]:
    """Safely parse a coordinate string/number into a quantized Decimal(6dp)."""
    if value in (None, ''):
        return None
    try:
        d = Decimal(str(value).strip().replace(',', '.'))
        if not d.is_finite():
            return None
        return d.quantize(Decimal('0.000001'))
    except (InvalidOperation, ValueError, TypeError):
        return None


def validate_gps_coordinates(lat, lng) -> Tuple[Decimal, Decimal]:
    """
    Validate GPS latitude/longitude server-side.
    Rejects missing, non-numeric, out-of-range, and Null Island (0, 0) coordinates.
    """
    lat_d = parse_decimal_coord(lat)
    lng_d = parse_decimal_coord(lng)
    if lat_d is None or lng_d is None:
        raise ValidationError('إحداثيات الموقع GPS غير صالحة أو غير مكتملة.')
    if not (Decimal('-90') <= lat_d <= Decimal('90')) or not (Decimal('-180') <= lng_d <= Decimal('180')):
        raise ValidationError('إحداثيات الموقع GPS خارج النطاق الجغرافي المسموح.')
    if lat_d == Decimal('0') and lng_d == Decimal('0'):
        raise ValidationError('إحداثيات الموقع GPS غير صالحة (0, 0).')
    return lat_d, lng_d


_GMAPS_SHORT_RE = re.compile(r'https?://(?:maps\.app\.goo\.gl|goo\.gl/maps|g\.co/maps)/', re.IGNORECASE)
_GMAPS_COORD_PATTERNS = [
    re.compile(r'@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)'),
    re.compile(r'[?&](?:q|ll|query|destination)=(-?\d+(?:\.\d+)?)(?:,|%2C)(-?\d+(?:\.\d+)?)', re.IGNORECASE),
    re.compile(r'!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)'),
]


def extract_coords_from_google_maps_url(raw_url: str) -> Tuple[Decimal, Decimal]:
    """
    Extract and validate (latitude, longitude) from a standard Google Maps URL without making external network requests.
    Shortened redirect links (e.g. maps.app.goo.gl) are rejected with a clear Arabic explanation.
    """
    url = (raw_url or '').strip()
    if not url:
        raise ValidationError('يرجى إدخال رابط خرائط جوجل صالح.')
    if _GMAPS_SHORT_RE.search(url):
        raise ValidationError(
            'الروابط المختصرة (مثل maps.app.goo.gl) تتطلب إعادة توجيه خارجية ولا يمكن قراءتها تلقائياً؛ يرجى فتح الرابط في المتصفح ونسخ الرابط الكامل الذي يحتوي على الإحداثيات أو تحديد الموقع مباشرة على الخريطة.'
        )
    for pat in _GMAPS_COORD_PATTERNS:
        m = pat.search(url)
        if m:
            return validate_gps_coordinates(m.group(1), m.group(2))
    raise ValidationError(
        'تعذر استخراج الإحداثيات من رابط خرائط جوجل المدخل. يرجى لصق رابط يحتوي على الإحداثيات (مثل @30.0444,31.2357 أو ?q=30.0444,31.2357) أو التحديد على الخريطة.'
    )


def parse_optional_accuracy(value) -> Optional[float]:
    """Safely parse optional device GPS accuracy in meters."""
    if value in (None, ''):
        return None
    try:
        acc = float(str(value).strip().replace(',', '.'))
        if not math.isfinite(acc):
            return None
        return acc
    except (ValueError, TypeError):
        return None


def evaluate_gps_accuracy(accuracy_m: Optional[float], location_settings=None) -> Tuple[str, str]:
    """
    Evaluate device accuracy against LocationSettings thresholds.
    Returns (level, arabic_message) where level in {'ok', 'warn', 'poor', 'unknown'}.
    """
    if accuracy_m is None:
        return 'unknown', ''
    if accuracy_m <= 0.0:
        return 'poor', f'قيمة دقة GPS غير منطقية ({accuracy_m:.1f}م).'

    if location_settings is None:
        from master_data.models import LocationSettings
        location_settings = LocationSettings.get_settings()

    max_ok = float(getattr(location_settings, 'max_verified_accuracy', 50) or 50)
    max_warn = float(getattr(location_settings, 'max_verified_warn_accuracy', 100) or 100)

    if accuracy_m <= max_ok:
        return 'ok', ''
    if accuracy_m <= max_warn:
        return 'warn', f'دقة GPS متوسطة ({accuracy_m:.0f}م؛ الحد المثالي {max_ok:.0f}م).'
    return 'poor', f'دقة GPS ضعيفة ({accuracy_m:.0f}م؛ الحد الأقصى المقبول {max_warn:.0f}م).'


def evaluate_gps_integrity_signals(
    lat,
    lng,
    accuracy_m: Optional[float] = None,
    prior_points: Optional[Iterable[Dict[str, Any]]] = None,
    client_telemetry: Optional[Dict[str, Any]] = None,
    now=None,
) -> Dict[str, Any]:
    """
    Generic, non-blocking GPS integrity / anti-spoofing analyzer.
    Evaluates:
      1. Accuracy anomalies (<= 0 or > 5000m)
      2. Impossible travel speed compared against prior same-day points
      3. Browser geolocation timestamp drift (> 600s vs server time)

    `prior_points`: iterable of dicts with keys {'lat', 'lng', 'timestamp', 'ref_id'}.
    Returns dict: {status, signals, reasons, context, detector_version}.
    """
    now = now or timezone.now()
    if lat is None or lng is None:
        return {
            'status': 'undetermined',
            'signals': [],
            'reasons': ['لم يتم توفير إحداثيات GPS لتقييم نزاهة الموقع.'],
            'context': {},
            'detector_version': DETECTOR_VERSION,
        }

    signals: List[str] = []
    reasons: List[str] = []
    context: Dict[str, Any] = {
        'lat': float(lat),
        'lng': float(lng),
        'accuracy': float(accuracy_m) if accuracy_m is not None else None,
    }
    high_confidence_speed = False

    # 1. Accuracy anomaly
    if accuracy_m is not None:
        acc = float(accuracy_m)
        if acc <= 0.0 or acc > MAX_SANE_ACCURACY_M:
            signals.append('invalid_or_zero_accuracy')
            reasons.append(f'قيمة دقة الجهاز غير طبيعية ({acc:.1f}م).')

    # 2. Impossible travel speed vs prior points
    if prior_points:
        for pt in prior_points:
            p_lat = pt.get('lat')
            p_lng = pt.get('lng')
            p_ts = pt.get('timestamp')
            if p_lat is None or p_lng is None or p_ts is None:
                continue
            delta_sec = (now - p_ts).total_seconds()
            if 1.0 <= delta_sec <= 43200.0:
                jump_m = calculate_haversine_distance(lat, lng, p_lat, p_lng)
                if jump_m is not None and jump_m >= MIN_JUMP_METERS:
                    speed_kmh = (jump_m / 1000.0) / (delta_sec / 3600.0)
                    if speed_kmh > IMPOSSIBLE_SPEED_KMH:
                        signals.append('impossible_travel_speed')
                        reasons.append(
                            f'انتقال غير منطقي ({jump_m / 1000.0:.1f} كم خلال {int(delta_sec)} ثانية ≈ {speed_kmh:.0f} كم/س).'
                        )
                        context['prior_ref_id'] = pt.get('ref_id')
                        context['jump_km'] = round(jump_m / 1000.0, 2)
                        context['delta_sec'] = int(delta_sec)
                        context['implied_speed_kmh'] = round(speed_kmh, 1)
                        if speed_kmh > CONFIRMED_SPEED_KMH and jump_m > 5000.0:
                            high_confidence_speed = True
                        break

    # 3. Client timestamp drift
    if isinstance(client_telemetry, dict):
        ts_ms = client_telemetry.get('coords_timestamp_ms')
        if ts_ms not in (None, ''):
            try:
                drift_sec = abs(now.timestamp() - (float(ts_ms) / 1000.0))
                if drift_sec > TIMESTAMP_DRIFT_MAX_SEC:
                    signals.append('stale_or_drifted_timestamp')
                    reasons.append(f'تفاوت زمني ملحوظ في طابع إحداثيات المتصفح ({int(drift_sec)} ثانية).')
                    context['timestamp_drift_sec'] = int(drift_sec)
            except (TypeError, ValueError):
                pass

    if high_confidence_speed and 'stale_or_drifted_timestamp' in signals:
        status = 'confirmed_manipulation'
    elif signals:
        status = 'suspicious'
    else:
        status = 'normal'

    return {
        'status': status,
        'signals': signals,
        'reasons': reasons,
        'context': context,
        'detector_version': DETECTOR_VERSION,
    }

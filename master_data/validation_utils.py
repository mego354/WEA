"""
Shared server-side validation helpers for Commercial ERP/CRM.
"""

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Optional
from django.core.exceptions import ValidationError


_ARABIC_DIGIT_TRANSLATION = str.maketrans(
    '٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹',
    '01234567890123456789',
)

_EN_THOUSANDS_WITH_DOT_RE = re.compile(r'^[+-]?\d{1,3}(,\d{3})+\.\d+$')
_EU_THOUSANDS_WITH_COMMA_RE = re.compile(r'^[+-]?\d{1,3}(\.\d{3})+,\d+$')
_ARABIC_THOUSANDS_RE = re.compile(r'^[+-]?\d{1,3}(\u066c\d{3})+(\.\d+)?$')
_AMBIGUOUS_SINGLE_COMMA_THOUSANDS_RE = re.compile(r'^[+-]?[1-9]\d{0,2},\d{3}$')
_PLAIN_DECIMAL_RE = re.compile(r'^[+-]?(\d+(\.\d+)?|\.\d+)$')


def parse_decimal_input(
    raw_val,
    *,
    field_label: str = 'القيمة',
    required: bool = True,
    default: Optional[Decimal] = Decimal('0.00'),
    allow_negative: bool = False,
    allow_zero: bool = True,
    min_value: Optional[Decimal] = None,
    max_value: Optional[Decimal] = Decimal('1000000000.00'),
    quantize_to: Optional[Decimal] = None,
) -> Optional[Decimal]:
    """
    Authoritative locale-safe Decimal parser for financial, price, discount,
    tax, and shipping inputs across Commercial ERP/CRM.

    - Supports English digits and Arabic-Indic / Extended Arabic-Indic digits.
    - Normalizes unambiguous comma decimal strings emitted under Arabic L10N
      (e.g., '5,00' -> Decimal('5.00'), '0,90' -> Decimal('0.90'), '125,5' -> Decimal('125.5'))
      as well as Arabic decimal separator '٫' ('125٫50' -> Decimal('125.50')).
    - Accepts explicit grouped-thousands formats ONLY when paired unambiguously
      with a distinct decimal separator (e.g. '1,234.50', '1.234,50', '1٬234٫50').
    - Rejects ambiguous thousands-or-decimal strings (e.g. '1,000', '12,500',
      '1,234,567', '1.234.567') and malformed inputs ('abc', '12..3', 'NaN', bool)
      with a Django ValidationError — never silently turning bad input into zero.
    """
    if isinstance(raw_val, bool):
        raise ValidationError(f"{field_label} غير صالحة.")

    if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
        if required:
            raise ValidationError(f"{field_label} مطلوبة ويجب إدخال قيمة رقمية صالحة.")
        return default

    if isinstance(raw_val, Decimal):
        dec_val = raw_val
    elif isinstance(raw_val, int):
        dec_val = Decimal(raw_val)
    else:
        if isinstance(raw_val, float):
            if raw_val != raw_val or raw_val in (float('inf'), float('-inf')):
                raise ValidationError(f"{field_label} غير صالحة.")
            text = str(raw_val)
        elif isinstance(raw_val, str):
            text = raw_val
        else:
            raise ValidationError(f"{field_label} غير صالحة.")

        cleaned = text.strip().translate(_ARABIC_DIGIT_TRANSLATION)
        # Normalize Unicode minus sign if pasted
        cleaned = cleaned.replace('\u2212', '-')

        # Explicit Arabic decimal separator '٫' (\u066b) is unambiguously decimal
        has_arabic_dec = '\u066b' in cleaned
        has_arabic_thousands = '\u066c' in cleaned
        if has_arabic_dec:
            if '.' in cleaned or ',' in cleaned or cleaned.count('\u066b') > 1:
                raise ValidationError(f"{field_label} تحتوي على فواصل عشرية غير صالحة.")
            cleaned = cleaned.replace('\u066b', '.')

        if has_arabic_thousands:
            if ',' in cleaned or not _ARABIC_THOUSANDS_RE.match(cleaned):
                raise ValidationError(f"{field_label} تحتوي على فواصل آلاف غير صالحة.")
            cleaned = cleaned.replace('\u066c', '')

        has_comma = ',' in cleaned
        has_dot = '.' in cleaned

        if has_comma and has_dot:
            if _EN_THOUSANDS_WITH_DOT_RE.match(cleaned):
                normalized = cleaned.replace(',', '')
            elif _EU_THOUSANDS_WITH_COMMA_RE.match(cleaned):
                normalized = cleaned.replace('.', '').replace(',', '.')
            else:
                raise ValidationError(f"{field_label} تحتوي على تنسيق أرقام غير صالح أو ملتبس.")
        elif has_comma:
            if cleaned.count(',') > 1:
                raise ValidationError(
                    f"{field_label} تحتوي على فواصل آلاف ملتبسة؛ يرجى إدخال الرقم بدون فواصل آلاف (مثال: 12500.00)."
                )
            if _AMBIGUOUS_SINGLE_COMMA_THOUSANDS_RE.match(cleaned):
                raise ValidationError(
                    f"{field_label} ملتبسة بين فاصلة الآلاف والفاصلة العشرية ({cleaned})؛ يرجى استخدام النقطة العشرية بدون فواصل آلاف."
                )
            normalized = cleaned.replace(',', '.')
        else:
            normalized = cleaned

        if not _PLAIN_DECIMAL_RE.match(normalized):
            raise ValidationError(f"{field_label} يجب أن تكون رقماً عشرياً صالحاً.")

        try:
            dec_val = Decimal(normalized)
        except (InvalidOperation, ValueError):
            raise ValidationError(f"{field_label} يجب أن تكون رقماً عشرياً صالحاً.")

    if not dec_val.is_finite():
        raise ValidationError(f"{field_label} غير صالحة.")

    if not allow_negative and dec_val < Decimal('0'):
        raise ValidationError(f"{field_label} لا يمكن أن تكون سالبة.")

    if not allow_zero and dec_val == Decimal('0'):
        raise ValidationError(f"{field_label} يجب أن تكون أكبر من الصفر.")

    if min_value is not None and dec_val < min_value:
        raise ValidationError(f"{field_label} يجب ألا تقل عن {min_value}.")

    if max_value is not None and dec_val > max_value:
        raise ValidationError(f"{field_label} تتجاوز الحد الأقصى المسموح به ({max_value}).")

    if quantize_to is not None:
        dec_val = dec_val.quantize(quantize_to, rounding=ROUND_HALF_UP)

    return dec_val


def parse_positive_integer_quantity(raw_val, *, item_label: str = '', allow_zero: bool = False) -> Decimal:
    """
    Validate and parse a quantity value as an authoritative whole integer.
    Rejects empty, non-numeric, negative, zero (unless allow_zero=True),
    and fractional/decimal quantities without silent rounding or truncation.

    Returns a Decimal with zero fractional part (e.g., Decimal('5')) for
    compatibility with existing DecimalField database columns and calculations.
    """
    prefix = f"الكمية للصنف '{item_label}'" if item_label else "الكمية"

    if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
        raise ValidationError(f"{prefix} مطلوبة ويجب إدخال رقم صحيح.")

    if isinstance(raw_val, bool):
        raise ValidationError(f"{prefix} غير صالحة.")

    cleaned = str(raw_val).strip().translate(_ARABIC_DIGIT_TRANSLATION).replace(',', '')
    try:
        dec_val = Decimal(cleaned)
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{prefix} يجب أن تكون رقماً صحيحاً صالحاً.")

    if not dec_val.is_finite():
        raise ValidationError(f"{prefix} غير صالحة.")

    if dec_val != dec_val.to_integral_value():
        raise ValidationError(f"{prefix} يجب أن تكون رقماً صحيحاً بدون كسور عشرية (القيمة المدخلة: {cleaned}).")

    int_val = int(dec_val)
    if allow_zero:
        if int_val < 0:
            raise ValidationError(f"{prefix} لا يمكن أن تكون سالبة.")
    else:
        if int_val <= 0:
            raise ValidationError(f"{prefix} يجب أن تكون رقماً صحيحاً أكبر من الصفر.")

    if int_val > 10_000_000:
        raise ValidationError(f"{prefix} تتجاوز الحد الأقصى المسموح به.")

    return Decimal(int_val)

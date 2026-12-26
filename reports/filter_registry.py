"""
Strict allowlisted Filter Registry for the Commercial ERP/CRM Reports Engine.

No report definition may accept arbitrary query fields or raw expressions.
All filter parsing and DataScope validation delegates to `resolve_performance_filters`.
"""

FILTER_REGISTRY = [
    {
        'key': 'date_range',
        'label': 'الفترة الزمنية',
        'description': 'اختيار مدة زمنية محددة أو نطاق تاريخ مخصص',
        'icon': 'date_range',
        'supports_default': True,
    },
    {
        'key': 'rep',
        'label': 'المندوب / المستخدم',
        'description': 'تصفية التقرير حسب مستخدم واحد أو أكثر ضمن النطاق المصرح به',
        'icon': 'person',
        'supports_default': False,
    },
    {
        'key': 'customer',
        'label': 'العميل / الحساب',
        'description': 'اختيار عميل أو حساب محدد عبر البحث المباشر المقيد بالنطاق',
        'icon': 'storefront',
        'supports_default': False,
    },
    {
        'key': 'account_status',
        'label': 'حالة الحساب (عميل / محتمل / الكل)',
        'description': 'عملاء فعليون فقط أو عملاء محتملون فقط أو كلاهما معاً',
        'icon': 'badge',
        'supports_default': True,
    },
    {
        'key': 'area',
        'label': 'المحافظة / المنطقة الرئيسية',
        'description': 'تصفية جغرافية حسب المحافظة المصرح بها',
        'icon': 'map',
        'supports_default': False,
    },
    {
        'key': 'brick',
        'label': 'الخط الجغرافي (Brick)',
        'description': 'تصفية حسب الخط الفرعي التابع للمحافظة المصرح بها',
        'icon': 'pin_drop',
        'supports_default': False,
    },
    {
        'key': 'account_groups',
        'label': 'مجموعات أنواع الحسابات',
        'description': 'اختيار مجموعة أو أكثر من مجموعات أنواع الحسابات',
        'icon': 'workspaces',
        'supports_default': False,
    },
]

FILTER_MAP = {f['key']: f for f in FILTER_REGISTRY}
VALID_FILTER_KEYS = frozenset(FILTER_MAP.keys())


def normalize_filter_config(raw_config):
    """
    Validate and normalize a `ReportDefinition.filter_config` list.
    Returns a clean deduplicated list of `{'key': str, 'required': bool}`.
    Raises ValueError on any unknown filter key.
    """
    if not isinstance(raw_config, list):
        raise ValueError("إعدادات الفلاتر يجب أن تكون قائمة صالحة.")
    seen = set()
    cleaned = []
    for item in raw_config:
        if isinstance(item, str):
            key = item.strip()
            required = False
        elif isinstance(item, dict):
            key = str(item.get('key') or '').strip()
            required = bool(item.get('required', False))
        else:
            raise ValueError("عنصر فلتر غير صالح في إعدادات التقرير.")
        if key not in VALID_FILTER_KEYS:
            raise ValueError(f"فلتر غير مصرح به: {key}")
        if key not in seen:
            seen.add(key)
            cleaned.append({'key': key, 'required': required})
    return cleaned

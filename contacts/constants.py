# Constants for Contacts.
# NOTE: Contact `specialty` and `account_type` values are centrally managed in the
# database (`master_data.ContactSpecialty` and `master_data.ContactAccountType`) via
# `SettingsService.get_specialty_names()` / `SettingsService.get_account_type_names()`.
# The lists below mirror the canonical initial seed definitions ONLY as static fallbacks
# and must NOT be extended independently.

from master_data.classification_service import APPROVED_ACCOUNT_TYPES, APPROVED_SPECIALTIES

CUSTOMER_CATEGORIES = [
    'HH', 'HM', 'HL',
    'MH', 'MM', 'ML',
    'LH', 'LM', 'LL',
]

CUSTOMER_CATEGORY_CHOICES = [(cat, cat) for cat in CUSTOMER_CATEGORIES]

SPECIALTIES = [name for name, _ in APPROVED_SPECIALTIES]

ACCOUNT_TYPES = [name for name, _ in APPROVED_ACCOUNT_TYPES]

COUNTRY_CODES = [
    {"flag": "🇪🇬", "name": "مصر", "code": "+20", "is_default": True},
    {"flag": "🇩🇿", "name": "الجزائر", "code": "+213", "is_default": False},
    {"flag": "🇧🇭", "name": "البحرين", "code": "+973", "is_default": False},
    {"flag": "🇮🇶", "name": "العراق", "code": "+964", "is_default": False},
    {"flag": "🇯🇴", "name": "الأردن", "code": "+962", "is_default": False},
    {"flag": "🇰🇼", "name": "الكويت", "code": "+965", "is_default": False},
    {"flag": "🇱🇧", "name": "لبنان", "code": "+961", "is_default": False},
    {"flag": "🇱🇾", "name": "ليبيا", "code": "+218", "is_default": False},
    {"flag": "🇲🇦", "name": "المغرب", "code": "+212", "is_default": False},
    {"flag": "🇴🇲", "name": "عمان", "code": "+968", "is_default": False},
    {"flag": "🇵🇸", "name": "فلسطين", "code": "+970", "is_default": False},
    {"flag": "🇶🇦", "name": "قطر", "code": "+974", "is_default": False},
    {"flag": "🇸🇦", "name": "السعودية", "code": "+966", "is_default": False},
    {"flag": "🇸🇩", "name": "السودان", "code": "+249", "is_default": False},
    {"flag": "🇸🇾", "name": "سوريا", "code": "+963", "is_default": False},
    {"flag": "🇹🇿", "name": "تنزانيا", "code": "+255", "is_default": False},
    {"flag": "🇹🇳", "name": "تونس", "code": "+216", "is_default": False},
    {"flag": "🇦🇪", "name": "الإمارات", "code": "+971", "is_default": False},
    {"flag": "🇾🇪", "name": "اليمن", "code": "+967", "is_default": False},
]

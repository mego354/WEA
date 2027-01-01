"""
Data-driven Industry Presets (Stage 4B / P1-06).

Configures industry-specific master data (account types, specialties/sectors,
report groups, visit templates, representative role label, and pharma-field toggle)
purely through database records — zero vertical `if` branches in operational views.
"""

from __future__ import annotations

from django.db import transaction

DEFAULT_INDUSTRY_PRESET = 'general_wholesale'

INDUSTRY_PRESETS: dict[str, dict] = {
    'general_wholesale': {
        'label_ar': 'تجارة الجملة والتوزيع العام',
        'label_en': 'General Wholesale & Distribution',
        'rep_role_display_name': 'مندوب مبيعات',
        'enable_pharma_fields': False,
        'account_types': [
            'تاجر جملة',
            'موزع',
            'تاجر تجزئة',
            'شركة',
            'عميل مباشر',
        ],
        'specialties': [
            'توزيع عام',
            'مواد غذائية وسلع استهلاكية',
            'تجزئة ومراكز بيع',
            'توريدات شركات',
            'مبيعات مباشرة',
        ],
        'report_groups': [
            {
                'code': 'wholesale_distributors',
                'name': 'تجار الجملة والموزعون',
                'account_types': ['تاجر جملة', 'موزع'],
                'display_order': 1,
            },
            {
                'code': 'retail_direct',
                'name': 'التجزئة والشركات والعملاء المباشرون',
                'account_types': ['تاجر تجزئة', 'شركة', 'عميل مباشر'],
                'display_order': 2,
            },
        ],
        'visit_templates': [
            {
                'name': 'sales_visit',
                'display_name_ar': 'زيارة مبيعات',
                'display_name_en': 'Sales Visit',
                'enable_product_detailing': True,
                'restrict_account_types': [],
            },
            {
                'name': 'collection_followup_visit',
                'display_name_ar': 'زيارة متابعة وتحصيل',
                'display_name_en': 'Collection & Follow-up Visit',
                'enable_product_detailing': False,
                'restrict_account_types': [],
            },
        ],
    },
    'pharma_distribution': {
        'label_ar': 'توزيع الأدوية والمستلزمات الطبية',
        'label_en': 'Pharmaceutical & Medical Distribution',
        'rep_role_display_name': 'مندوب دعاية طبية',
        'enable_pharma_fields': True,
        'account_types': [
            'Pharmacy',
            'Clinic',
            'Hospital',
            'Drug Store',
            'Medical Center',
            'Distributor',
        ],
        'specialties': [
            'باطنة',
            'أطفال',
            'نساء وتوليد',
            'عظام',
            'جلدية',
            'قلب وأوعية دموية',
            'أنف وأذن وحنجرة',
            'عام',
        ],
        'report_groups': [
            {
                'code': 'pharmacies_stores',
                'name': 'الصيدليات ومخازن الأدوية',
                'account_types': ['Pharmacy', 'Drug Store', 'Distributor'],
                'display_order': 1,
            },
            {
                'code': 'medical_providers',
                'name': 'الأطباء والعيادات والمستشفيات',
                'account_types': ['Clinic', 'Hospital', 'Medical Center'],
                'display_order': 2,
            },
        ],
        'visit_templates': [
            {
                'name': 'single_visit_dr',
                'display_name_ar': 'زيارة فردية لطبيب',
                'display_name_en': 'Single Visit (Doctor)',
                'enable_product_detailing': True,
                'restrict_account_types': ['Clinic', 'Hospital', 'Medical Center'],
            },
            {
                'name': 'single_visit_pharmacy',
                'display_name_ar': 'زيارة فردية لصيدلية',
                'display_name_en': 'Single Visit (Pharmacy)',
                'enable_product_detailing': True,
                'restrict_account_types': ['Pharmacy'],
            },
            {
                'name': 'coaching_visit',
                'display_name_ar': 'زيارة مرافقة وتدريب',
                'display_name_en': 'Coaching Visit',
                'enable_product_detailing': False,
                'restrict_account_types': [],
            },
        ],
    },
    'b2b_services': {
        'label_ar': 'شركات الخدمات والأعمال (B2B)',
        'label_en': 'B2B Services & Corporate Accounts',
        'rep_role_display_name': 'مدير حسابات',
        'enable_pharma_fields': False,
        'account_types': [
            'شركة كبرى',
            'شركة متوسطة',
            'مؤسسة ناشئة',
            'جهة حكومية',
            'شريك استراتيجي',
        ],
        'specialties': [
            'استشارات إدارية ومالية',
            'تقنية معلومات وبرمجيات',
            'لوجستيات وسلاسل إمداد',
            'خدمات أعمال وتشغيل',
            'مقاولات وهندسة',
        ],
        'report_groups': [
            {
                'code': 'enterprise_gov',
                'name': 'الحسابات الكبرى والحكومية',
                'account_types': ['شركة كبرى', 'جهة حكومية', 'شريك استراتيجي'],
                'display_order': 1,
            },
            {
                'code': 'smb_startups',
                'name': 'الشركات المتوسطة والناشئة',
                'account_types': ['شركة متوسطة', 'مؤسسة ناشئة'],
                'display_order': 2,
            },
        ],
        'visit_templates': [
            {
                'name': 'client_meeting',
                'display_name_ar': 'اجتماع عميل أعمال',
                'display_name_en': 'Client Business Meeting',
                'enable_product_detailing': True,
                'restrict_account_types': [],
            },
            {
                'name': 'account_review',
                'display_name_ar': 'مراجعة حساب وعقد',
                'display_name_en': 'Account & Contract Review',
                'enable_product_detailing': False,
                'restrict_account_types': [],
            },
        ],
    },
    'retail_trading': {
        'label_ar': 'تجارة التجزئة ونقاط البيع',
        'label_en': 'Retail Trading & POS',
        'rep_role_display_name': 'مسؤول مبيعات',
        'enable_pharma_fields': False,
        'account_types': [
            'سلسلة متاجر',
            'معرض تجزئة',
            'نقطة بيع',
            'عميل نقدي',
        ],
        'specialties': [
            'تجزئة حديثة',
            'تجزئة تقليدية',
            'تجارة إلكترونية',
            'مبيعات مباشرة',
        ],
        'report_groups': [
            {
                'code': 'chains_showrooms',
                'name': 'السلاسل التجارية والمعارض',
                'account_types': ['سلسلة متاجر', 'معرض تجزئة'],
                'display_order': 1,
            },
            {
                'code': 'pos_cash_clients',
                'name': 'نقاط البيع والعملاء النقديون',
                'account_types': ['نقطة بيع', 'عميل نقدي'],
                'display_order': 2,
            },
        ],
        'visit_templates': [
            {
                'name': 'store_audit_visit',
                'display_name_ar': 'زيارة متابعة نقطة بيع',
                'display_name_en': 'Store Audit & Merchandising Visit',
                'enable_product_detailing': True,
                'restrict_account_types': [],
            },
        ],
    },
}


def get_industry_preset(preset_key: str) -> dict:
    key = (preset_key or '').strip().lower()
    if key not in INDUSTRY_PRESETS:
        valid = ', '.join(sorted(INDUSTRY_PRESETS.keys()))
        raise ValueError(f"Unknown industry preset {preset_key!r}. Valid presets: {valid}")
    return INDUSTRY_PRESETS[key]


@transaction.atomic
def apply_industry_preset(
    preset_key: str,
    *,
    activities_enabled: bool = True,
    overwrite_report_groups: bool = False,
) -> dict:
    """
    Idempotently apply a data-driven industry preset to the active database.
    Safe on clean installs and repeatable without creating duplicate rows.
    """
    preset = get_industry_preset(preset_key)

    from accounts.models import Role
    from master_data.models import (
        AccountTypeReportGroup,
        CompanyProfile,
        ContactAccountType,
        ContactSpecialty,
    )
    from master_data.services import SettingsService

    summary = {
        'preset': preset_key,
        'enable_pharma_fields': bool(preset['enable_pharma_fields']),
        'rep_role_display_name': preset['rep_role_display_name'],
        'account_types_created': 0,
        'specialties_created': 0,
        'report_groups_created': 0,
        'visit_templates_created': 0,
    }

    # 1. CompanyProfile industry toggle
    profile = CompanyProfile.get_settings()
    if profile.enable_pharma_fields != bool(preset['enable_pharma_fields']):
        profile.enable_pharma_fields = bool(preset['enable_pharma_fields'])
        profile.save(update_fields=['enable_pharma_fields'])

    # 2. Customize representative role display label (preserving canonical name='medical_rep' for DB compat)
    rep_role = Role.objects.filter(name=Role.ROLE_REP).first()
    if rep_role and rep_role.display_name != preset['rep_role_display_name']:
        rep_role.display_name = preset['rep_role_display_name']
        rep_role.save(update_fields=['display_name'])

    # 3. Account types
    for idx, acc_name in enumerate(preset['account_types'], start=1):
        _, created = ContactAccountType.objects.get_or_create(
            name=acc_name,
            defaults={'is_active': True, 'display_order': idx},
        )
        if created:
            summary['account_types_created'] += 1

    # 4. Specialties / business sectors
    for idx, spec_name in enumerate(preset['specialties'], start=1):
        _, created = ContactSpecialty.objects.get_or_create(
            name=spec_name,
            defaults={'is_active': True, 'display_order': idx},
        )
        if created:
            summary['specialties_created'] += 1

    # 5. Report groups (strictly exclusive active membership; only seed when empty or explicitly requested)
    if overwrite_report_groups:
        AccountTypeReportGroup.objects.filter(is_active=True).update(is_active=False)

    if overwrite_report_groups or not AccountTypeReportGroup.objects.filter(is_active=True).exists():
        for grp in preset['report_groups']:
            obj, created = AccountTypeReportGroup.objects.update_or_create(
                code=grp['code'],
                defaults={
                    'name': grp['name'],
                    'account_types': list(grp['account_types']),
                    'display_order': grp['display_order'],
                    'is_active': True,
                },
            )
            if created:
                summary['report_groups_created'] += 1

    # 6. Visit templates (only when activities module is enabled)
    if activities_enabled:
        from activities.models import VisitTemplate, VisitTemplateQuestion

        for tpl_spec in preset['visit_templates']:
            tpl, created = VisitTemplate.objects.get_or_create(
                name=tpl_spec['name'],
                defaults={
                    'display_name_ar': tpl_spec['display_name_ar'],
                    'display_name_en': tpl_spec.get('display_name_en', ''),
                    'enable_product_detailing': bool(tpl_spec.get('enable_product_detailing', True)),
                    'restrict_account_types': list(tpl_spec.get('restrict_account_types', [])),
                    'active': True,
                },
            )
            if created:
                summary['visit_templates_created'] += 1
            # Ensure canonical visit_outcome question exists on every preset template
            if not VisitTemplateQuestion.objects.filter(template=tpl, system_key='visit_outcome').exists():
                VisitTemplateQuestion.objects.create(
                    template=tpl,
                    system_key='visit_outcome',
                    text_ar='نتيجة الزيارة',
                    text_en='Visit Outcome',
                    question_type='single_choice',
                    stage='end_only',
                    options=[
                        {'value': 'successful', 'text_ar': 'زيارة ناجحة', 'text_en': 'Successful Visit'},
                        {'value': 'unsuccessful', 'text_ar': 'زيارة غير ناجحة', 'text_en': 'Unsuccessful Visit'},
                    ],
                    is_required=True,
                    is_active=True,
                    order=1,
                )

    SettingsService.clear_cache()
    return summary

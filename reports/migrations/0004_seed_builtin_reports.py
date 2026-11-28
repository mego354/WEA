from django.db import migrations


BUILTIN_REPORTS = [
    {
        'slug': 'user-performance',
        'name': 'تقرير أداء المستخدم',
        'description': 'إحصائيات الزيارات وأيام العمل ومجموعات الحسابات وقائمة التغطية لمستخدم محدد خلال فترة.',
        'icon': 'person_play',
        'display_order': 1,
        'default_export_format': 'pdf',
        'filter_config': [
            {'key': 'rep', 'required': True},
            {'key': 'date_range', 'required': True},
            {'key': 'area', 'required': False},
            {'key': 'brick', 'required': False},
            {'key': 'account_status', 'required': False},
            {'key': 'account_groups', 'required': False},
        ],
        'default_filters': {'period': 'this_month', 'account_status': 'all'},
        'enabled_sections': [
            'visit_kpis',
            'planned_vs_unplanned',
            'account_groups',
            'daily_activity',
            'coverage_list',
            'top_detailed_products',
        ],
    },
    {
        'slug': 'customer-field-activity',
        'name': 'تقرير النشاط الميداني للعميل',
        'description': 'بطاقة العميل ومؤشرات الزيارات وسجل الزيارات التفصيلي وشرح الأصناف (غير مالي).',
        'icon': 'clinical_notes',
        'display_order': 2,
        'default_export_format': 'pdf',
        'filter_config': [
            {'key': 'customer', 'required': True},
            {'key': 'date_range', 'required': True},
        ],
        'default_filters': {'period': 'this_month'},
        'enabled_sections': [
            'customer_profile',
            'visit_kpis',
            'planned_vs_unplanned',
            'visit_history',
            'top_detailed_products',
        ],
    },
    {
        'slug': 'customer-financial',
        'name': 'التقرير المالي للعميل',
        'description': 'المبيعات والمرتجعات والتحصيلات والرصيد القائم وبيانات الائتمان للعميل (خاضع للصلاحيات المالية).',
        'icon': 'account_balance_wallet',
        'display_order': 3,
        'default_export_format': 'pdf',
        'filter_config': [
            {'key': 'customer', 'required': True},
            {'key': 'date_range', 'required': True},
        ],
        'default_filters': {'period': 'this_month'},
        'enabled_sections': [
            'customer_profile',
            'account_balance',
            'credit_info',
            'sales_and_returns',
            'collections_summary',
        ],
    },
    {
        'slug': 'account-status',
        'name': 'تقرير حالة الحسابات (عملاء / محتملون)',
        'description': 'إحصائيات وتغطية العملاء الفعليين أو المحتملين أو كليهما مع خيار التصفية الجغرافية والمجموعات.',
        'icon': 'groups_2',
        'display_order': 4,
        'default_export_format': 'excel',
        'filter_config': [
            {'key': 'account_status', 'required': True},
            {'key': 'date_range', 'required': True},
            {'key': 'area', 'required': False},
            {'key': 'brick', 'required': False},
            {'key': 'rep', 'required': False},
            {'key': 'account_groups', 'required': False},
        ],
        'default_filters': {'period': 'this_month', 'account_status': 'all'},
        'enabled_sections': [
            'visit_kpis',
            'account_groups',
            'coverage_list',
        ],
    },
]


def seed_builtin_reports(apps, schema_editor):
    ReportDefinition = apps.get_model('reports', 'ReportDefinition')
    for spec in BUILTIN_REPORTS:
        ReportDefinition.objects.update_or_create(
            slug=spec['slug'],
            defaults={
                'name': spec['name'],
                'description': spec['description'],
                'icon': spec['icon'],
                'is_builtin': True,
                'is_active': True,
                'display_order': spec['display_order'],
                'filter_config': spec['filter_config'],
                'default_filters': spec['default_filters'],
                'enabled_sections': spec['enabled_sections'],
                'default_export_format': spec['default_export_format'],
            },
        )


def unseed_builtin_reports(apps, schema_editor):
    ReportDefinition = apps.get_model('reports', 'ReportDefinition')
    ReportDefinition.objects.filter(slug__in=[s['slug'] for s in BUILTIN_REPORTS], is_builtin=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('reports', '0003_reportdefinition'),
    ]

    operations = [
        migrations.RunPython(seed_builtin_reports, unseed_builtin_reports),
    ]

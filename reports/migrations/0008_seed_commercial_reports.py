from django.db import migrations


COMMERCIAL_REPORTS = [
    {
        'slug': 'inventory-valuation-lots',
        'name': 'تقييم المخزون والتشغيلات والصلاحية',
        'description': 'أرصدة المخزون الفعلي والمتاح ومتوسط التكلفة وإجمالي التقييم المالي وتفاصيل التشغيلات وتواريخ الصلاحية.',
        'icon': 'inventory_2',
        'display_order': 5,
        'default_export_format': 'excel',
        'filter_config': [
            {'key': 'area', 'required': False},
            {'key': 'brick', 'required': False},
        ],
        'default_filters': {'period': 'this_month'},
        'enabled_sections': ['inventory_valuation_and_lots'],
    },
    {
        'slug': 'sales-margin-analysis',
        'name': 'تحليل المبيعات والربحية وهوامش الربح',
        'description': 'صافي المبيعات وتكلفة البضاعة المباعة (COGS) ومجمل الربح ونسبة هامش الربح حسب المنتج والتصنيف والعميل.',
        'icon': 'trending_up',
        'display_order': 6,
        'default_export_format': 'excel',
        'filter_config': [
            {'key': 'date_range', 'required': True},
            {'key': 'rep', 'required': False},
            {'key': 'area', 'required': False},
            {'key': 'brick', 'required': False},
        ],
        'default_filters': {'period': 'this_month'},
        'enabled_sections': ['sales_margin_breakdown'],
    },
    {
        'slug': 'ar-ap-aging',
        'name': 'تقرير أعمار الديون (العملاء والموردون)',
        'description': 'توزيع أرصدة مديونية العملاء (AR) ومستحقات الموردين (AP) على شرائح الأعمار (0-30 / 31-60 / 61-90 / +90 يوم).',
        'icon': 'hourglass_bottom',
        'display_order': 7,
        'default_export_format': 'pdf',
        'filter_config': [
            {'key': 'date_range', 'required': False},
            {'key': 'area', 'required': False},
            {'key': 'brick', 'required': False},
        ],
        'default_filters': {'period': 'this_month'},
        'enabled_sections': ['ar_ap_aging_buckets'],
    },
    {
        'slug': 'purchases-vendor-summary',
        'name': 'ملخص المشتريات ومدفوعات الموردين',
        'description': 'إجمالي أوامر الشراء والمرتجعات وصافي الإنفاق والمدفوعات والرصيد المتبقي لكل مورد خلال الفترة.',
        'icon': 'local_shipping',
        'display_order': 8,
        'default_export_format': 'excel',
        'filter_config': [
            {'key': 'date_range', 'required': True},
            {'key': 'area', 'required': False},
            {'key': 'brick', 'required': False},
        ],
        'default_filters': {'period': 'this_month'},
        'enabled_sections': ['purchases_vendor_summary'],
    },
    {
        'slug': 'hr-attendance-payroll',
        'name': 'ملخص الحضور والإجازات وتكلفة الرواتب',
        'description': 'نسبة الحضور وحالات التأخير والغياب وأيام الإجازات المعتمدة وإجمالي وصافي الرواتب حسب القسم والفرع.',
        'icon': 'groups',
        'display_order': 9,
        'default_export_format': 'pdf',
        'filter_config': [
            {'key': 'date_range', 'required': True},
        ],
        'default_filters': {'period': 'this_month'},
        'enabled_sections': ['hr_attendance_payroll_summary'],
    },
]


def seed_commercial_reports(apps, schema_editor):
    ReportDefinition = apps.get_model('reports', 'ReportDefinition')
    for spec in COMMERCIAL_REPORTS:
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


def unseed_commercial_reports(apps, schema_editor):
    ReportDefinition = apps.get_model('reports', 'ReportDefinition')
    ReportDefinition.objects.filter(
        slug__in=[s['slug'] for s in COMMERCIAL_REPORTS],
        is_builtin=True,
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('reports', '0007_sync_builtin_report_sections'),
    ]

    operations = [
        migrations.RunPython(seed_commercial_reports, unseed_commercial_reports),
    ]

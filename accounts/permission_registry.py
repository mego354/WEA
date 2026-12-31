"""
Centralized Permission Registry for Commercial ERP/CRM.
Defines all enterprise modules, pages, actions, and their hierarchical codenames.
"""

from typing import Dict, List, Any

# Sensitive permissions that must ALWAYS be resolved explicitly from Role Settings
# (never auto-granted via is_superuser or is_super_admin bypass).
EXPLICIT_ROLE_ONLY_PERMISSIONS = frozenset({
    'treasury:payments/allow_vault_balance_exceeding',
    'treasury:vaults/settle',
    'settings:backups/download',
})

# Single authoritative alias mapping for legacy / redundant permission codenames.
PERM_ALIASES: Dict[str, str] = {
    'treasury:vaults/transactions': 'treasury:transactions/list',
    'sales:customer_accounts/list': 'sales:customers/accounting',
    'sales:customer_accounts/view': 'sales:customers/accounting',
    'sales:customers/accounts': 'sales:customers/accounting',
    'sales:customer_accounts/export': 'sales:customers/accounting_export',
    'sales:customers/accounts_export': 'sales:customers/accounting_export',
    'sales:customer_transactions/list': 'sales:customers/transactions',
    'sales:customer_transactions/view': 'sales:customers/transactions',
    'sales:customer_transactions/export': 'sales:customers/transactions_export',
}


def normalize_permission_codename(codename: str) -> str:
    """Normalizes legacy/alias permission codenames to their canonical registry key."""
    return PERM_ALIASES.get(codename, codename)

# Hierarchy: Module -> Submodule/Page -> Actions
ERP_PERMISSIONS_CATALOG = {
    'accounts': {
        'code': 'accounts',
        'name_ar': 'المستخدمون والأدوار والصلاحيات',
        'name_en': 'Users, Roles & RBAC',
        'icon': 'shield_person',
        'root_perm': 'module:accounts',
        'pages': {
            'users': {
                'name_ar': 'دليل حسابات المستخدمين',
                'actions': [
                    ('users:users/list', 'عرض قائمة المستخدمين', 'read'),
                    ('users:users/create', 'إنشاء حساب مستخدم جديد', 'write'),
                    ('users:users/edit', 'تعديل بيانات المستخدم وكلمة المرور', 'write'),
                    ('users:users/delete', 'تعطيل أو حذف حساب المستخدم', 'delete'),
                    ('users:users/export', 'تصدير بيانات المستخدمين (Excel/CSV)', 'export'),
                    ('users:users/view', 'عرض ملف وتفاصيل المستخدم', 'read'),
                ]
            },
            'audit': {
                'name_ar': 'سجل التدقيق الأمني للعمليات الحساسة',
                'actions': [
                    ('settings:auditLogs/view', 'عرض وتصفح سجل التدقيق الأمني', 'admin'),
                    ('settings:auditLogs/export', 'تصدير سجل التدقيق الأمني إلى Excel', 'export'),
                ]
            }
        }
    },
    'catalog': {
        'code': 'catalog',
        'name_ar': 'دليل المنتجات والتصنيفات',
        'name_en': 'Product Catalog',
        'icon': 'store',
        'root_perm': 'module:catalog',
        'pages': {
            'products': {
                'name_ar': 'المنتجات والأصناف الطبية',
                'actions': [
                    ('catalog:products/list', 'عرض قائمة المنتجات', 'read'),
                    ('catalog:products/view', 'عرض تفاصيل المنتج والتسعير', 'read'),
                    ('catalog:products/create', 'إضافة صنف أو منتج جديد', 'write'),
                    ('catalog:products/edit', 'تعديل بيانات المنتج وسعر البيع', 'write'),
                    ('catalog:products/delete', 'حذف منتج من الدليل', 'delete'),
                    ('catalog:products/export', 'تصدير دليل المنتجات إلى Excel', 'export'),
                    ('catalog:products/import', 'استيراد المنتجات من ملف Excel', 'write'),
                ]
            },
            'categories': {
                'name_ar': 'تصنيفات المنتجات',
                'actions': [
                    ('catalog:categories/list', 'عرض تصنيفات المنتجات', 'read'),
                    ('catalog:categories/create', 'إضافة تصنيف منتجات جديد', 'write'),
                    ('catalog:categories/edit', 'تعديل بيانات التصنيف', 'write'),
                    ('catalog:categories/delete', 'حذف تصنيف منتجات', 'delete'),
                    ('catalog:categories/export', 'تصدير تصنيفات المنتجات إلى Excel', 'export'),
                    ('catalog:categories/import', 'استيراد تصنيفات المنتجات من Excel', 'write'),
                ]
            }
        }
    },
    'contacts': {
        'code': 'contacts',
        'name_ar': 'جهات الاتصال (العملاء والموردين)',
        'name_en': 'Contacts Master',
        'icon': 'contacts',
        'root_perm': 'module:contacts',
        'pages': {
            'contacts': {
                'name_ar': 'دليل جهات الاتصال',
                'actions': [
                    ('contacts:contacts/list', 'عرض قائمة جهات الاتصال والعملاء والموردين', 'read'),
                    ('contacts:contacts/view', 'عرض ملف العميل/المورد الشامل والمعاملات', 'read'),
                    ('contacts:contacts/create', 'إنشاء عميل أو مورد جديد', 'write'),
                    ('contacts:contacts/edit', 'تعديل بيانات العميل أو المورد والحد الائتماني', 'write'),
                    ('contacts:contacts/add_address', 'إضافة عناوين لجهات الاتصال', 'write'),
                    ('contacts:contacts/manage_gold', 'تعيين أو إلغاء تصنيف الحساب الذهبي (Gold)', 'write'),
                    ('contacts:contacts/delete', 'حذف جهة اتصال', 'delete'),
                    ('contacts:contacts/delete_address', 'حذف عناوين جهات الاتصال', 'delete'),
                    ('contacts:contacts/export', 'تصدير جهات الاتصال إلى Excel', 'export'),
                    ('contacts:contacts/import', 'استيراد جهات الاتصال من Excel', 'write'),
                ]
            }
        }
    },
    'purchases': {
        'code': 'purchases',
        'name_ar': 'المشتريات والموردين',
        'name_en': 'Purchasing & Vendors',
        'icon': 'storefront',
        'root_perm': 'module:purchases',
        'pages': {
            'orders': {
                'name_ar': 'أوامر المشتريات',
                'actions': [
                    ('purchases:orders/list', 'عرض قائمة أوامر المشتريات', 'read'),
                    ('purchases:orders/view', 'عرض تفاصيل أمر المشتريات والبنود', 'read'),
                    ('purchases:orders/create', 'إنشاء أمر مشتريات جديد', 'write'),
                    ('purchases:orders/edit', 'تعديل أمر المشتريات والخصومات والكميات', 'write'),
                    ('purchases:orders/delete', 'حذف أمر مشتريات مع عكس القيود والمخزون', 'delete'),
                    ('purchases:orders/approve', 'اعتماد أمر المشتريات (Approve)', 'workflow'),
                    ('purchases:orders/stock', 'إدخال أمر المشتريات للمخزن (Stock / Picked)', 'workflow'),
                    ('purchases:orders/invoice', 'ترحيل فاتورة الشراء لحساب المورد (Invoice / Settle)', 'financial'),
                    ('purchases:orders/undoInvoice', 'إلغاء ترحيل فاتورة المشتريات من الحسابات', 'financial'),
                    ('purchases:orders/cancel', 'إلغاء أمر المشتريات', 'workflow'),
                    ('purchases:orders/manage_payment_status', 'تعديل وتحديد حالة سداد أمر الشراء التجارية', 'workflow'),
                    ('purchases:orders/export', 'تصدير أوامر المشتريات إلى Excel', 'export'),
                    ('purchases:orders/pdf', 'إصدار وطباعة فاتورة أمر الشراء PDF', 'export'),
                ]
            },
            'returns': {
                'name_ar': 'مرتجعات المشتريات',
                'actions': [
                    ('purchases:returns/list', 'عرض قائمة مرتجعات المشتريات', 'read'),
                    ('purchases:returns/view', 'عرض تفاصيل إذن مرتجع المشتريات', 'read'),
                    ('purchases:returns/create', 'إنشاء إذن مرتجع مشتريات جديد', 'write'),
                    ('purchases:returns/edit', 'تعديل أمر مرتجع المشتريات', 'write'),
                    ('purchases:returns/delete', 'حذف أمر مرتجع المشتريات وعكس القيود', 'delete'),
                    ('purchases:returns/approve', 'اعتماد أو رفض أمر مرتجع المشتريات', 'workflow'),
                    ('purchases:returns/manage', 'تنفيذ وتسوية حركات مرتجع المشتريات', 'workflow'),
                    ('purchases:returns/export', 'تصدير مرتجعات المشتريات إلى Excel', 'export'),
                    ('purchases:returns/pdf', 'إصدار إشعار مرتجع المشتريات PDF', 'export'),
                ]
            },
            'statements': {
                'name_ar': 'كشوف حسابات الموردين PDF',
                'actions': [
                    ('purchases:statements/pdf', 'إصدار كشف حساب مورد PDF', 'export'),
                ]
            }
        }
    },
    'sales': {
        'code': 'sales',
        'name_ar': 'المبيعات والعملاء',
        'name_en': 'Sales & Customers',
        'icon': 'point_of_sale',
        'root_perm': 'module:sales',
        'pages': {
            'orders': {
                'name_ar': 'أوامر المبيعات',
                'actions': [
                    ('sales:orders/list', 'عرض قائمة أوامر المبيعات', 'read'),
                    ('sales:orders/view', 'عرض تفاصيل أمر البيع والأسعار', 'read'),
                    ('sales:orders/create', 'إنشاء وتجهيز أمر بيع جديد', 'write'),
                    ('sales:orders/edit', 'تعديل بيانات أمر البيع والبنود قبل الاعتماد', 'write'),
                    ('sales:orders/delete', 'حذف أمر بيع مع عكس القيود والمخزون', 'delete'),
                    ('sales:orders/approve', 'اعتماد أمر البيع من مدير المبيعات', 'workflow'),
                    ('sales:orders/unstock', 'صرف بضاعة أمر البيع من المخزن (Delivered)', 'workflow'),
                    ('sales:orders/invoice', 'ترحيل فاتورة البيع لحساب العميل المدين', 'financial'),
                    ('sales:orders/cancel', 'إلغاء أمر البيع', 'workflow'),
                    ('sales:orders/manage_payment_status', 'تعديل وتحديد حالة سداد أمر البيع التجارية', 'workflow'),
                    ('sales:orders/export', 'تصدير أوامر البيع إلى Excel', 'export'),
                    ('sales:orders/pdf', 'إصدار وطباعة فاتورة البيع PDF', 'export'),
                ]
            },
            'returns': {
                'name_ar': 'مرتجعات المبيعات',
                'actions': [
                    ('sales:returns/list', 'عرض قائمة مرتجعات المبيعات', 'read'),
                    ('sales:returns/view', 'عرض تفاصيل وأمر مرتجع المبيعات', 'read'),
                    ('sales:returns/create', 'إنشاء أمر مرتجع مبيعات جديد', 'write'),
                    ('sales:returns/edit', 'تعديل أمر مرتجع المبيعات', 'write'),
                    ('sales:returns/delete', 'حذف أمر مرتجع المبيعات وعكس القيود', 'delete'),
                    ('sales:returns/approve', 'اعتماد أو رفض أمر مرتجع المبيعات', 'workflow'),
                    ('sales:returns/manage', 'استلام وتسوية مرتجع المبيعات', 'workflow'),
                    ('sales:returns/cancel', 'إلغاء أمر مرتجع المبيعات', 'workflow'),
                    ('sales:returns/export', 'تصدير مرتجعات المبيعات إلى Excel', 'export'),
                    ('sales:returns/pdf', 'إصدار إشعار مرتجع المبيعات PDF', 'export'),
                ]
            },
            'collections': {
                'name_ar': 'التحصيلات النقدية والشيكات',
                'actions': [
                    ('sales:collections/list', 'عرض قائمة تحصيلات العملاء', 'read'),
                    ('sales:collections/create', 'تسجيل تحصيل نقدي جديد من عميل', 'financial'),
                    ('sales:collections/edit', 'تعديل سند تحصيل عميل', 'financial'),
                    ('sales:collections/delete', 'حذف سند تحصيل عميل وعكس أثره', 'delete'),
                    ('sales:collections/export', 'تصدير سجل التحصيلات إلى Excel', 'export'),
                    ('sales:collections/import', 'استيراد التحصيلات من Excel', 'financial'),
                ]
            },
            'customer_accounts': {
                'name_ar': 'حسابات وأرصدة العملاء (sales/customers/accounts/)',
                'actions': [
                    ('sales:customers/accounting', 'عرض صفحة كشف حسابات وأرصدة العملاء', 'read'),
                    ('sales:customers/accounting_export', 'تصدير كشف حسابات وأرصدة العملاء إلى Excel', 'export'),
                    ('sales:customers/zero_balance', 'تصفير رصيد حساب عميل (تسوية غير نقدية)', 'financial'),
                    ('sales:statements/pdf', 'إصدار كشف حساب عميل PDF', 'export'),
                ]
            },
            'customer_transactions': {
                'name_ar': 'عمليات وحركات العملاء (sales/customer-transactions/)',
                'actions': [
                    ('sales:customers/transactions', 'عرض صفحة دفتر عمليات وحركات العملاء', 'read'),
                    ('sales:customers/transactions_export', 'تصدير سجل عمليات وحركات العملاء إلى Excel', 'export'),
                ]
            }
        }
    },
    'inventory': {
        'code': 'inventory',
        'name_ar': 'المخازن وإدارة المخزون',
        'name_en': 'Inventory & Warehousing',
        'icon': 'warehouse',
        'root_perm': 'module:inventory',
        'pages': {
            'stocks': {
                'name_ar': 'أرصدة المخزون والتشغيلات',
                'actions': [
                    ('inventory:stocks/view', 'عرض أرصدة المخزون والتشغيلات وتواريخ الصلاحية', 'read'),
                    ('inventory:stocks/export', 'تصدير كشف أرصدة المخزون إلى Excel', 'export'),
                    ('inventory:stocks/import', 'استيراد أرصدة وتسويات المخزون من Excel', 'workflow'),
                ]
            },
            'warehouses': {
                'name_ar': 'دليل المخازن ومراكز التوزيع',
                'actions': [
                    ('inventory:warehouses/manage', 'إدارة وإضافة وتعديل بيانات المخازن', 'write'),
                    ('inventory:warehouses/delete', 'حذف المخازن الخالية من الحركات والأرصدة', 'admin'),
                    ('inventory:warehouses/export', 'تصدير دليل المخازن إلى Excel', 'export'),
                    ('inventory:warehouses/import', 'استيراد دليل المخازن من Excel', 'write'),
                ]
            },
            'memos': {
                'name_ar': 'أذونات المخزن (إضافة وصرف وتحويل)',
                'actions': [
                    ('inventory:memos/manage', 'إنشاء واعتماد أذونات الإضافة والصرف المخزني', 'workflow'),
                    ('inventory:memos/edit', 'تعديل إذن مخزني يدوي', 'workflow'),
                    ('inventory:memos/reverse', 'عكس وإلغاء إذن مخزني يدوي', 'workflow'),
                    ('inventory:memos/delete', 'حذف إذن مخزني يدوي وعكس أثره', 'delete'),
                    ('inventory:memos/export', 'تصدير أذونات المخزن إلى Excel', 'export'),
                    ('inventory:memos/import', 'استيراد تسويات المخزون من Excel', 'workflow'),
                ]
            },
            'transfers': {
                'name_ar': 'التحويلات المخزنية بين الفروع',
                'actions': [
                    ('inventory:transfers/list', 'عرض قائمة التحويلات المخزنية', 'read'),
                    ('inventory:transfers/view', 'عرض تفاصيل التحويل المخزني والبنود', 'read'),
                    ('inventory:transfers/create', 'إنشاء وتنفيذ تحويل مخزني جديد', 'write'),
                    ('inventory:transfers/edit', 'تعديل التحويل المخزني', 'write'),
                    ('inventory:transfers/approve', 'اعتماد أو رفض طلبات التحويل (للسجلات التاريخية)', 'workflow'),
                    ('inventory:transfers/execute', 'تنفيذ طلبات التحويل (للسجلات التاريخية)', 'workflow'),
                    ('inventory:transfers/cancel', 'إلغاء وعكس التحويل المخزني', 'workflow'),
                    ('inventory:transfers/export', 'تصدير التحويلات المخزنية إلى Excel', 'export'),
                ]
            }
        }
    },
    'treasury': {
        'code': 'treasury',
        'name_ar': 'الخزينة والمالية والمدفوعات',
        'name_en': 'Treasury & Cash Management',
        'icon': 'account_balance_wallet',
        'root_perm': 'module:treasury',
        'pages': {
            'overview': {
                'name_ar': 'لوحة الخزينة',
                'actions': [
                    ('treasury:treasury/view', 'عرض لوحة الخزينة والمعلومات المالية العامة', 'read'),
                ]
            },
            'vaults': {
                'name_ar': 'الخزن النقدية وحسابات العهد',
                'actions': [
                    ('treasury:vaults/view', 'عرض الخزن النقدية وأرصدتها الحالية المصرح بها', 'read'),
                    ('treasury:vaults/manage', 'إدارة وإنشاء وتعديل وتفعيل الخزن النقدية', 'admin'),
                    ('treasury:vaults/delete', 'حذف الخزن النقدية الخالية من الحركات والأرصدة', 'admin'),
                    ('treasury:vaults/transfer', 'إجراء تحويلات نقدية بين الخزن والحسابات المصرح بها', 'financial'),
                    ('treasury:vaults/settle', 'تصفير رصيد الخزنة (تسوية رصيد إلى صفر)', 'financial'),
                    ('treasury:vaults/export', 'تصدير الخزن النقدية وأرصدتها إلى Excel', 'export'),
                ]
            },
            'transactions': {
                'name_ar': 'حركات وسندات الخزن',
                'actions': [
                    ('treasury:transactions/list', 'عرض سجل وتاريخ حركات الخزن النقدية', 'read'),
                    ('treasury:transactions/create', 'تسجيل حركة خزينة وسند قبض/صرف نقدي', 'financial'),
                    ('treasury:transactions/edit', 'تعديل بيانات وحركات الخزينة غير المقفلة', 'write'),
                    ('treasury:transactions/approve', 'اعتماد حركات الخزينة والتحويلات المالية', 'workflow'),
                    ('treasury:transactions/reverse', 'عكس وتسوية الحركات النقدية الخاطئة (Financial Reversal)', 'financial'),
                    ('treasury:transactions/export', 'تصدير حركات وسندات الخزن إلى Excel', 'export'),
                ]
            },
            'vendor_payments': {
                'name_ar': 'مدفوعات وسندات صرف الموردين',
                'actions': [
                    ('treasury:payments/list', 'عرض قائمة مدفوعات وسندات صرف الموردين', 'read'),
                    ('treasury:payments/create', 'تسجيل مدفوعة نقدية/بنكية لمورد', 'financial'),
                    ('treasury:payments/edit', 'تعديل سند صرف مورد', 'financial'),
                    ('treasury:payments/allow_vault_balance_exceeding', 'السماح بتجاوز رصيد الخزنة عند إنشاء دفعة', 'financial'),
                    ('treasury:payments/reverse', 'عكس وإلغاء سند صرف مورد', 'financial'),
                    ('treasury:payments/export', 'تصدير مدفوعات الموردين إلى Excel', 'export'),
                    ('treasury:payments/import', 'استيراد مدفوعات الموردين من Excel', 'financial'),
                ]
            },
            'vendor_accounting': {
                'name_ar': 'حسابات وعمليات الموردين',
                'actions': [
                    ('treasury:vendors/accounting', 'عرض أرصدة وكشوفات حسابات الموردين', 'read'),
                    ('treasury:vendors/accounting_export', 'تصدير أرصدة حسابات الموردين إلى Excel', 'export'),
                    ('treasury:vendors/zero_balance', 'تصفير رصيد حساب مورد (تسوية غير نقدية)', 'financial'),
                    ('treasury:vendors/transactions', 'عرض دفتر قيود وعمليات الموردين التفصيلية', 'read'),
                    ('treasury:vendors/transactions_export', 'تصدير دفتر قيود الموردين إلى Excel', 'export'),
                ]
            }
        }
    },
    'activities': {
        'code': 'activities',
        'name_ar': 'الأنشطة الميدانية والزيارات والاتفاقيات',
        'name_en': 'Field Activities & Visits',
        'icon': 'timeline',
        'root_perm': 'module:activities',
        'pages': {
            'visits': {
                'name_ar': 'الزيارات الميدانية',
                'actions': [
                    ('activities:visits/list', 'عرض قائمة وسجل الزيارات الميدانية', 'read'),
                    ('activities:visits/view', 'عرض تفاصيل الزيارة والاستبيان وموقع GPS', 'read'),
                    ('activities:visits/create', 'تسجيل وبدء زيارة ميدانية (مخططة أو حرة)', 'write'),
                    ('activities:visits/edit', 'تعديل بيانات الزيارة الميدانية', 'write'),
                    ('activities:visits/edit_answers', 'تعديل إجابات استبيان الزيارة بعد اكتمالها', 'write'),
                    ('activities:visits/delete', 'حذف الزيارات', 'delete'),
                    ('activities:visits/approve', 'اعتماد أو رفض الزيارة الميدانية من المشرف', 'workflow'),
                    ('activities:visits/export', 'تصدير تقارير الزيارات الميدانية إلى Excel', 'export'),
                    ('activities:visits/bypass_gps_start_unplanned', 'تجاوز قيد المسافة عند بدء زيارة غير مخططة', 'workflow'),
                    ('activities:visits/bypass_gps_start_planned', 'تجاوز قيد المسافة عند بدء زيارة مخططة', 'workflow'),
                    ('activities:visits/bypass_gps_end', 'تجاوز قيد المسافة عند إنهاء الزيارة', 'workflow'),
                    ('activities:visits/view_gps_suspicion', 'عرض وفلترة تنبيهات الموقع المشبوه أو المزيف (GBS)', 'admin'),
                ]
            },
            'plans': {
                'name_ar': 'خطط وجداول الزيارات',
                'actions': [
                    ('activities:planned/list', 'عرض خطط الزيارات المجدولة للمناديب', 'read'),
                    ('activities:planned/manage', 'إنشاء وإضافة وحذف مواعيد خطة الزيارات', 'write'),
                    ('activities:planned/copy', 'نسخ خطة زيارات مستخدم آخر ضمن النطاق المصرح به', 'write'),
                    ('activities:planned/export', 'تصدير خطة الزيارات إلى Excel', 'export'),
                    ('activities:planned/import', 'استيراد خطط الزيارات من Excel', 'write'),
                ]
            },
            'agreements': {
                'name_ar': 'الاتفاقيات والعقود التجارية',
                'actions': [
                    ('activities:agreements/list', 'عرض قائمة الاتفاقيات التجارية', 'read'),
                    ('activities:agreements/view', 'عرض تفاصيل وبنود الاتفاقية', 'read'),
                    ('activities:agreements/create', 'إنشاء اتفاقية أو عقد جديد مع عميل', 'write'),
                    ('activities:agreements/edit', 'تعديل بنود وشروط الاتفاقية الجديدة', 'write'),
                    ('activities:agreements/delete', 'حذف مسودة اتفاقية', 'delete'),
                    ('activities:agreements/approve', 'اعتماد أو إنهاء الاتفاقية التجارية (Approve / Done)', 'workflow'),
                    ('activities:agreements/export', 'تصدير الاتفاقيات إلى Excel', 'export'),
                ]
            }
        }
    },
    'settings': {
        'code': 'settings',
        'name_ar': 'إعدادات النظام والتهيئة العامة',
        'name_en': 'System Settings',
        'icon': 'settings',
        'root_perm': 'module:settings',
        'pages': {
            'branding': {
                'name_ar': 'بيانات وهوية الشركة والفاتورة',
                'actions': [
                    ('settings:branding/edit', 'تعديل الاسم التجاري والشعار والرقم الضريبي', 'admin'),
                ]
            },
            'location': {
                'name_ar': 'إعدادات الموقع الجغرافي والتتبع',
                'actions': [
                    ('settings:location/manage', 'ضبط نصف قطر النطاق الجغرافي وسماحية الـ GPS', 'admin'),
                ]
            },
            'areas': {
                'name_ar': 'المناطق والمحافظات الجغرافية',
                'actions': [
                    ('settings:areas/manage', 'إضافة وتعديل وحذف المحافظات والمناطق التوزيعية', 'admin'),
                    ('settings:areas/export', 'تصدير المناطق والخطوط الجغرافية إلى Excel', 'export'),
                    ('settings:areas/import', 'استيراد المناطق والخطوط الجغرافية من Excel', 'admin'),
                ]
            },
            'expenses': {
                'name_ar': 'أنواع المصروفات وبنود الصرف',
                'actions': [
                    ('settings:expenses/manage', 'إدارة وتخصيص تصنيفات المصروفات الميدانية والإدارية', 'admin'),
                ]
            },
            'tickets': {
                'name_ar': 'أنواع وتصنيفات المهام',
                'actions': [
                    ('settings:tickets/manage', 'إدارة أنواع المهام والمتابعات', 'admin'),
                ]
            },
            'requests': {
                'name_ar': 'أنواع الطلبات والموافقات',
                'actions': [
                    ('settings:requests/manage', 'إدارة وتخصيص فئات طلبات الموافقات الإدارية', 'admin'),
                ]
            },
            'agreements_types': {
                'name_ar': 'أنواع وتصنيفات الاتفاقيات',
                'actions': [
                    ('settings:agreements/manage', 'إدارة أنواع الاتفاقيات والعقود المعتمدة', 'admin'),
                ]
            },
            'sales_settings': {
                'name_ar': 'إعدادات المبيعات والضرائب',
                'actions': [
                    ('settings:sales/manage', 'ضبط سياسات البيع والضريبة الافتراضية والحدود', 'admin'),
                ]
            },
            'purchase_settings': {
                'name_ar': 'إعدادات المشتريات والتوريد',
                'actions': [
                    ('settings:purchase/manage', 'ضبط سياسات الشراء وأرقام أوامر التوريد', 'admin'),
                ]
            },
            'inventory_settings': {
                'name_ar': 'إعدادات المخازن والصلاحية',
                'actions': [
                    ('settings:inventory/manage', 'إلزامية أرقام التشغيلات وتواريخ الصلاحية', 'admin'),
                ]
            },
            'contact_classifications': {
                'name_ar': 'تصنيفات جهات الاتصال (التخصصات وأنواع الحسابات)',
                'actions': [
                    ('settings:contactClassifications/manage', 'إدارة التخصصات وأنواع الحسابات لجهات الاتصال', 'admin'),
                ]
            },
            'visits_templates': {
                'name_ar': 'قوالب واستبيانات الزيارات الميدانية',
                'actions': [
                    ('settings:visitsTemplates/manage', 'تصميم وإدارة قوالب الزيارات وأسئلة الاستبيانات', 'admin'),
                ]
            },
            'storage': {
                'name_ar': 'التخزين السحابي وحاسبة تكلفة Cloudflare R2',
                'actions': [
                    ('settings:storage/manage', 'عرض وتعديل إعدادات وحاسبة تكلفة التخزين السحابي (R2)', 'admin'),
                ]
            },
            'backups': {
                'name_ar': 'النسخ الاحتياطي لقاعدة البيانات',
                'actions': [
                    ('settings:backups/view', 'عرض حالة وسجل النسخ الاحتياطي لقاعدة البيانات', 'read'),
                    ('settings:backups/create', 'إنشاء نسخة احتياطية فورية لقاعدة البيانات', 'admin'),
                    ('settings:backups/download', 'تنزيل ملفات النسخ الاحتياطي لقاعدة البيانات', 'admin'),
                ]
            },
            'report_groups': {
                'name_ar': 'مجموعات أنواع الحسابات بالتقارير',
                'actions': [
                    ('settings:reportGroups/manage', 'إدارة وتكوين مجموعات أنواع الحسابات في تقارير الأداء والزيارات', 'admin'),
                ]
            },
            'reports_config': {
                'name_ar': 'إعدادات وتعريفات التقارير العامة',
                'actions': [
                    ('settings:reports/manage', 'إنشاء وتعديل وتعطيل تعريفات التقارير وتخصيص أقسامها وفلاترها', 'admin'),
                ]
            },
            'hr_config': {
                'name_ar': 'إعدادات الموارد البشرية والهيكل التنظيمي',
                'actions': [
                    ('settings:hr/manage', 'إدارة الهيكل التنظيمي (الإدارات، الأقسام، الوظائف) وإعدادات الموارد البشرية والإجازات والحضور', 'admin'),
                ]
            },
            'accounting_config': {
                'name_ar': 'إعدادات الحسابات العامة وبنود المصروفات',
                'actions': [
                    ('settings:accounting/manage', 'إدارة إعدادات الحسابات العامة وربط شجرة الحسابات وبنود المصروفات', 'admin'),
                ]
            }
        }
    },
    'performance': {
        'code': 'performance',
        'name_ar': 'الأداء والتحليلات الميدانية',
        'name_en': 'Performance & Field Analytics',
        'icon': 'speed',
        'root_perm': 'module:performance',
        'pages': {
            'overview': {
                'name_ar': 'النظرة العامة ومؤشرات الأداء الميداني',
                'actions': [
                    ('performance:overview/view', 'عرض لوحة النظرة العامة ومؤشرات الأداء وقائمة التغطية', 'read'),
                    ('performance:overview/export', 'تصدير نظرة عامة على الأداء وقائمة التغطية (Excel / PDF)', 'export'),
                ]
            }
        }
    },
    'reports': {
        'code': 'reports',
        'name_ar': 'التقارير وسجلات الأعمال',
        'name_en': 'Business & Field Reports',
        'icon': 'bar_chart',
        'root_perm': 'module:reports',
        'pages': {
            'hub': {
                'name_ar': 'بوابة التقارير وتوليد التقارير',
                'actions': [
                    ('reports:hub/view', 'عرض بوابة التقارير وتشغيل التقارير ضمن نطاق الصلاحيات', 'read'),
                    ('reports:hub/export', 'تصدير التقارير بصيغتي PDF و Excel', 'export'),
                ]
            }
        }
    },
    'notifications': {
        'code': 'notifications',
        'name_ar': 'الإشعارات والتنبيهات المركزية',
        'name_en': 'Notifications Center',
        'icon': 'notifications',
        'root_perm': 'module:notifications',
        'pages': {
            'inbox': {
                'name_ar': 'صندوق الإشعارات والتنبيهات',
                'actions': [
                    ('notifications:notifications/view', 'عرض وقراءة الإشعارات الواردة', 'read'),
                    ('notifications:push/test', 'إرسال إشعار Push تجريبي لأجهزتي المسجلة', 'write'),
                    ('notifications:push/diagnostics', 'عرض تشخيصات وحالة مزود Push وسجلات الإرسال', 'admin'),
                ]
            }
        }
    },
    'accounting': {
        'code': 'accounting',
        'name_ar': 'الحسابات العامة والمصروفات',
        'name_en': 'General Ledger & Accounting',
        'icon': 'account_balance',
        'root_perm': 'module:accounting',
        'pages': {
            'dashboard': {
                'name_ar': 'لوحة المعلومات المالية',
                'actions': [
                    ('accounting:dashboard/view', 'عرض لوحة المعلومات المالية الشاملة', 'financial'),
                    ('accounting:cashflow/view', 'عرض مؤشرات التدفق النقدي والأرصدة القائمة', 'financial'),
                    ('accounting:dashboard/export', 'تصدير تقارير لوحة المعلومات المالية (PDF / Excel) واختيار الأعمدة', 'export'),
                ]
            },
            'expenses': {
                'name_ar': 'المصروفات التشغيلية',
                'actions': [
                    ('accounting:expenses/list', 'عرض سندات المصروفات التشغيلية', 'read'),
                    ('accounting:expenses/create', 'تسجيل سند مصروف جديد', 'financial'),
                    ('accounting:expenses/edit', 'تعديل سندات المصروفات', 'financial'),
                    ('accounting:expenses/approve', 'اعتماد سندات المصروفات فوق الحد', 'workflow'),
                    ('accounting:expenses/reverse', 'عكس سند مصروف مرحّل', 'financial'),
                    ('accounting:expenses/delete', 'حذف سندات المصروفات المعكوسة', 'delete'),
                    ('accounting:expenses/export', 'تصدير سجل المصروفات إلى Excel', 'export'),
                ]
            },
            'statements': {
                'name_ar': 'القوائم والتقارير المالية',
                'actions': [
                    ('accounting:reports/view', 'عرض القوائم المالية (ميزان المراجعة، الأرباح والخسائر، الميزانية، المطابقة، كشف الحساب) وكشف حساب الموردين', 'financial'),
                    ('accounting:reports/export', 'تصدير القوائم والتقارير المالية ولوحة المعلومات (PDF / Excel)', 'export'),
                ]
            },
            'accounts': {
                'name_ar': 'دليل الحسابات (شجرة الحسابات)',
                'actions': [
                    ('accounting:accounts/view', 'عرض شجرة ودليل الحسابات العامة', 'financial'),
                    ('accounting:accounts/manage', 'إنشاء وتعديل وتعطيل وحذف الحسابات المخصصة في دليل الحسابات', 'admin'),
                ]
            },
            'journals': {
                'name_ar': 'قيود اليومية العامة',
                'actions': [
                    ('accounting:journals/list', 'عرض سجل قيود اليومية العامة وتفاصيلها', 'financial'),
                    ('accounting:journals/create', 'إنشاء وتعديل المسودات وترحيل قيود اليومية اليدوية', 'financial'),
                    ('accounting:journals/reverse', 'عكس قيود اليومية المرحلة', 'workflow'),
                ]
            },
            'periods': {
                'name_ar': 'السنوات والفترات المحاسبية',
                'actions': [
                    ('accounting:periods/view', 'عرض السنوات والفترات المحاسبية', 'financial'),
                    ('accounting:periods/manage', 'إنشاء السنوات المالية وإغلاق وإعادة فتح الفترات وإقفال السنة المالية', 'admin'),
                ]
            }
        }
    },
    'hr': {
        'code': 'hr',
        'name_ar': 'الموارد البشرية والرواتب',
        'name_en': 'Human Resources & Payroll',
        'icon': 'badge',
        'root_perm': 'module:hr',
        'pages': {
            'dashboard': {
                'name_ar': 'لوحة معلومات الموارد البشرية',
                'actions': [
                    ('hr:dashboard/view', 'عرض لوحة معلومات الموارد البشرية', 'read'),
                ]
            },
            'employees': {
                'name_ar': 'دليل وملفات الموظفين',
                'actions': [
                    ('hr:employees/list', 'عرض دليل الموظفين', 'read'),
                    ('hr:employees/view', 'عرض ملف الموظف (البيانات الأساسية والوظيفية)', 'read'),
                    ('hr:employees/view_sensitive', 'عرض البيانات الحساسة (الرقم القومي وتاريخ الميلاد والعنوان)', 'admin'),
                    ('hr:employees/create', 'إضافة موظف جديد', 'write'),
                    ('hr:employees/edit', 'تعديل بيانات الموظف الأساسية والوظيفية', 'write'),
                    ('hr:employees/delete', 'حذف موظف (بدون أي حركات أو سجلات مرتبطة)', 'delete'),
                    ('hr:employees/change_branch', 'تغيير الفرع المخصص للموظف (فردي أو جماعي)', 'workflow'),
                    ('hr:employees/change_status', 'تغيير حالة الموظف (إجازة / استقالة / فصل)', 'workflow'),
                    ('hr:employees/view_salary', 'عرض الراتب الأساسي وسجل الرواتب وكشف حساب الموظف', 'financial'),
                    ('hr:employees/edit_salary', 'تعديل الراتب الأساسي والبدلات الثابتة', 'financial'),
                    ('hr:employees/export', 'تصدير دليل الموظفين إلى Excel', 'export'),
                ]
            },
            'documents': {
                'name_ar': 'مستندات الموظفين الخاصة',
                'actions': [
                    ('hr:documents/view', 'عرض وتحميل مستندات الموظفين', 'read'),
                    ('hr:documents/manage', 'رفع واستبدال وأرشفة مستندات الموظفين', 'write'),
                ]
            },
            'leaves': {
                'name_ar': 'إدارة الإجازات والأرصدة',
                'actions': [
                    ('hr:leaves/list', 'عرض طلبات وأرصدة الإجازات', 'read'),
                    ('hr:leaves/create', 'تقديم طلب إجازة', 'write'),
                    ('hr:leaves/edit', 'تعديل طلبات الإجازات المعلقة', 'write'),
                    ('hr:leaves/approve', 'اعتماد ورفض طلبات الإجازات', 'workflow'),
                    ('hr:leaves/manage_balances', 'تعديل وترحيل أرصدة الإجازات السنوية', 'admin'),
                    ('hr:leaves/calendar', 'عرض تقويم إجازات الفريق', 'read'),
                    ('hr:leaves/export', 'تصدير طلبات وأرصدة الإجازات إلى Excel', 'export'),
                    ('hr:leaves/override_rules', 'تجاوز قيود سياسات الإجازات مع توثيق السبب', 'admin'),
                ]
            },
            'attendance': {
                'name_ar': 'الحضور والانصراف اليومي',
                'actions': [
                    ('hr:attendance/list', 'عرض سجلات وملخصات الحضور والانصراف', 'read'),
                    ('hr:attendance/view_gps_details', 'عرض تفاصيل الموقع الجغرافي والإحداثيات وخريطة الحضور', 'admin'),
                    ('hr:attendance/checkin', 'تسجيل الحضور والانصراف اليومي', 'write'),
                    ('hr:attendance/bypass_gps', 'تجاوز تحقق الموقع GPS عند تسجيل الحضور والانصراف', 'admin'),
                    ('hr:attendance/request_exception', 'تقديم طلب استثناء حضور وانصراف عند تعذر تحقق GPS', 'write'),
                    ('hr:attendance/approve_exception', 'اعتماد ورفض طلبات استثناء الحضور والانصراف', 'workflow'),
                    ('hr:attendance/correct', 'تصحيح وتعديل سجلات الحضور والانصراف', 'workflow'),
                    ('hr:attendance/delete', 'حذف سجلات الحضور اليدوية غير الموثقة بـ GPS', 'delete'),
                    ('hr:attendance/run_absence_detection', 'تشغيل رصد الغياب التلقائي اليومي', 'workflow'),
                    ('hr:attendance/approve', 'اعتماد تصحيحات وساعات إضافي الحضور', 'workflow'),
                    ('hr:attendance/export', 'تصدير تقارير الحضور والانصراف', 'export'),
                ]
            },
            'meetings': {
                'name_ar': 'إدارة الاجتماعات وحضورها',
                'actions': [
                    ('hr:meetings/list', 'عرض الاجتماعات وسجل حضورها', 'read'),
                    ('hr:meetings/manage', 'إنشاء وتعديل وإلغاء الاجتماعات وإدارة المشاركين', 'write'),
                    ('hr:meetings/checkin', 'تسجيل حضور الاجتماعات المدعو إليها', 'write'),
                    ('hr:meetings/override', 'تصحيح وتعديل حالة حضور المشاركين في الاجتماعات', 'workflow'),
                ]
            },
            'advances': {
                'name_ar': 'السلف والقروض',
                'actions': [
                    ('hr:advances/list', 'عرض السلف والقروض', 'read'),
                    ('hr:advances/create', 'تسجيل طلب سلفة موظف', 'write'),
                    ('hr:advances/edit', 'تعديل بيانات وجدول سلف الموظفين', 'financial'),
                    ('hr:advances/approve', 'اعتماد ورفض طلبات سلف الموظفين', 'workflow'),
                    ('hr:advances/disburse', 'صرف وتحصيل سلف الموظفين من الخزنة', 'financial'),
                    ('hr:advances/delete', 'حذف سلف الموظفين وعكس آثارها المالية', 'delete'),
                ]
            },
            'adjustments': {
                'name_ar': 'الجزاءات والمكافآت والبدلات',
                'actions': [
                    ('hr:adjustments/list', 'عرض الجزاءات والمكافآت والبدلات', 'read'),
                    ('hr:adjustments/create', 'إضافة وتعديل الجزاءات والمكافآت والبدلات المعلقة', 'write'),
                    ('hr:adjustments/approve', 'اعتماد وإلغاء الجزاءات والمكافآت والبدلات', 'workflow'),
                ]
            },
            'targets': {
                'name_ar': 'الأهداف والحوافز',
                'actions': [
                    ('hr:targets/view', 'عرض أهداف المبيعات ومعدلات التحقيق', 'read'),
                    ('hr:targets/manage', 'إعداد وتعديل أهداف الأدوار وقواعد الحوافز', 'admin'),
                    ('hr:targets/apply_payroll', 'اعتماد وإدراج حوافز الأهداف في كشوف المرتبات', 'financial'),
                ]
            },
            'company_lists': {
                'name_ar': 'لوائح وسياسات الشركة',
                'actions': [
                    ('hr:company_lists/view', 'عرض لوائح وسياسات الشركة الداخلية', 'read'),
                    ('hr:company_lists/manage', 'إضافة وتعديل وأرشفة لوائح وسياسات الشركة', 'admin'),
                ]
            },
            'payroll': {
                'name_ar': 'المرتبات وتسوية نهاية الخدمة',
                'actions': [
                    ('hr:payroll/view', 'عرض كشوف المرتبات وقسائم الراتب', 'financial'),
                    ('hr:payroll/prepare', 'إنشاء وتعديل مسودة كشف المرتبات الشهري', 'financial'),
                    ('hr:payroll/approve', 'اعتماد وترحيل كشف المرتبات للحسابات', 'admin'),
                    ('hr:payroll/pay', 'صرف المرتبات من الخزن والحسابات البنكية', 'financial'),
                    ('hr:payroll/reverse', 'عكس كشف مرتبات أو سند صرف راتب', 'admin'),
                    ('hr:payroll/delete', 'حذف كشوف المرتبات وعكس آثارها المالية', 'delete'),
                    ('hr:payroll/export', 'تصدير كشف المرتبات وملف التحويلات', 'export'),
                ]
            },
            'self_service': {
                'name_ar': 'الخدمة الذاتية للموظف',
                'actions': [
                    ('hr:self_service/view', 'عرض ملفي الشخصي وإجازاتي وحضوري وقسيمة راتبي', 'read'),
                ]
            }
        }
    }
}


def get_all_registered_permissions() -> List[Dict[str, Any]]:
    """
    Flattens the catalog into a list of all permission definitions,
    including root module permissions.
    """
    perms = []
    
    for mod_key, mod_info in ERP_PERMISSIONS_CATALOG.items():
        # Root module perm
        perms.append({
            'codename': mod_info['root_perm'],
            'name': f"الوصول إلى موديول {mod_info['name_ar']}",
            'module_key': mod_key,
            'page_key': '__root__',
            'action_type': 'module_root',
            'is_root': True,
        })
        
        for page_key, page_info in mod_info['pages'].items():
            for codename, name_ar, action_type in page_info['actions']:
                perms.append({
                    'codename': codename,
                    'name': name_ar,
                    'module_key': mod_key,
                    'page_key': page_key,
                    'action_type': action_type,
                    'is_root': False,
                })
                
    return perms


def get_module_for_permission(codename: str) -> str:
    """
    Returns the module key for any given permission codename.
    """
    if codename.startswith('module:'):
        return codename.split(':', 1)[1]
    
    for mod_key, mod_info in ERP_PERMISSIONS_CATALOG.items():
        if mod_info['root_perm'] == codename:
            return mod_key
        for page_key, page_info in mod_info['pages'].items():
            for c, _, _ in page_info['actions']:
                if c == codename:
                    return mod_key
                
    # Fallback by domain prefix
    if ':' in codename:
        prefix = codename.split(':', 1)[0]
        if prefix in ERP_PERMISSIONS_CATALOG:
            return prefix
    return None


def get_preset_codenames(preset: str) -> List[str]:
    """
    Returns lists of codenames for quick role configuration presets.
    Presets:
    - 'admin': all registered permissions.
    - 'readonly': all module roots + read actions.
    - 'default': module roots + read + write actions (no admin/super settings).
    """
    all_perms = get_all_registered_permissions()
    
    if preset == 'admin':
        return [p['codename'] for p in all_perms]
        
    elif preset == 'readonly':
        return [
            p['codename'] for p in all_perms 
            if p['is_root'] or p['action_type'] in ['read', 'export']
        ]
        
    elif preset == 'default':
        return [
            p['codename'] for p in all_perms
            if p['is_root'] or p['action_type'] in ['read', 'write', 'export', 'workflow']
        ]
        
    return []

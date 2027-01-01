"""
Centralized, Permission-Safe Breadcrumb Resolver for Commercial ERP/CRM.

Architecture:
- Single declarative route hierarchy (`BREADCRUMB_ROUTES`) aligned 1:1 with the
  sidebar navigation (`_NAV_URL_MAP` in `master_data/templatetags/erp_tags.py`).
- Automatic permission checks on every parent link: if the current user lacks
  permission for a parent route, that crumb renders as plain text (never a 403 link).
- Automatic dynamic record titles from template context (`emp`, `contact`, `order`,
  `return_order`, `visit`, `agreement`, `product`, `vault`, `target_user`, `meeting`,
  `run`, `entry`, `voucher`, `memo`, `transfer`, `report_def`, `stmt`, etc.).
- Automatic query-string `?tab=...` crumb appending on tabbed pages.
- Views may optionally pass an explicit `breadcrumbs` list in context
  (`[{"label": "...", "url": "/.../" | None}, ...]`) to override.
"""
from django.urls import NoReverseMatch, reverse

from accounts.permissions import has_perm_or_admin


# Tab labels for query-string tabbed pages (`?tab=...`)
TAB_LABELS = {
    'contact_detail': {
        'visits': 'الزيارات',
        'sales': 'المبيعات',
        'purchases': 'المشتريات',
        'timeline': 'الجدول الزمني',
        'activities': 'الأنشطة',
        'todos': 'المهام',
        'attachments': 'المرفقات',
    },
    'hr_employee_detail': {
        'attendance': 'الحضور والاجتماعات',
        'meetings': 'الحضور والاجتماعات',
        'leaves': 'الإجازات والأرصدة',
        'financials': 'المالية والراتب',
        'finance': 'المالية والراتب',
        'targets': 'الأهداف والحوافز',
    },
    'hr_settings': {
        'org': 'الهيكل التنظيمي',
        'branches': 'الفروع والمواقع',
        'schedules': 'جداول العمل',
        'leave_types': 'أنواع الإجازات',
        'holidays': 'العطلات الرسمية',
        'rules': 'قواعد الاستحقاق',
        'salaries': 'الرواتب الافتراضية',
        'targets': 'قواعد الأهداف',
    },
    'accounting_settings': {
        'general': 'الإعدادات العامة',
        'gl_mappings': 'ربط حسابات الأستاذ العام',
        'categories': 'فئات المصروفات',
    },
    'agenda': {
        'todos': 'المهام',
    },
    'contact_classifications_settings': {
        'account_type': 'أنواع الحسابات',
    },
}


# Each route entry is a list of tuples: (label_or_token, url_name_or_None, required_perm_or_None)
# Dynamic tokens starting with '@' are resolved from template context in `_resolve_dynamic_label`.
BREADCRUMB_ROUTES = {
    # Home & Agenda
    'home': [],
    'agenda': [('جدول الأعمال', None, None)],
    'notifications_inbox': [('الإشعارات', None, None)],

    # Contacts
    'contacts_list': [('جهات الاتصال', None, None)],
    'contact_create': [('جهات الاتصال', 'contacts_list', 'contacts:contacts/list'), ('جهة اتصال جديدة', None, None)],
    'contact_detail': [('جهات الاتصال', 'contacts_list', 'contacts:contacts/list'), ('@contact', None, None)],
    'contact_edit': [
        ('جهات الاتصال', 'contacts_list', 'contacts:contacts/list'),
        ('@contact_link', 'contact_detail', 'contacts:contacts/view'),
        ('تعديل', None, None),
    ],
    'excel_import': [('استيراد Excel', None, None)],

    # Catalog
    'products_list': [('المنتجات', None, None), ('قائمة المنتجات', None, None)],
    'product_create': [('المنتجات', 'products_list', 'catalog:products/list'), ('منتج جديد', None, None)],
    'product_detail': [('المنتجات', 'products_list', 'catalog:products/list'), ('@product', None, None)],
    'product_edit': [
        ('المنتجات', 'products_list', 'catalog:products/list'),
        ('@product_link', 'product_detail', 'catalog:products/view'),
        ('تعديل', None, None),
    ],
    'categories_list': [('المنتجات', 'products_list', 'catalog:products/list'), ('فئات المنتجات', None, None)],

    # Activities
    'visits_list': [('الأنشطة', None, None), ('الزيارات', None, None)],
    'visit_create': [('الزيارات', 'visits_list', 'activities:visits/list'), ('زيارة جديدة', None, None)],
    'visit_detail': [('الزيارات', 'visits_list', 'activities:visits/list'), ('@visit', None, None)],
    'visit_edit': [
        ('الزيارات', 'visits_list', 'activities:visits/list'),
        ('@visit_link', 'visit_detail', 'activities:visits/view'),
        ('تعديل', None, None),
    ],
    'planned_visits_list': [('الأنشطة', None, None), ('خطة الزيارات', None, None)],
    'plan_edit_page': [('خطة الزيارات', 'planned_visits_list', 'activities:planned/list'), ('تعديل الخطة', None, None)],
    'plan_copy_page': [('خطة الزيارات', 'planned_visits_list', 'activities:planned/list'), ('نسخ الخطة', None, None)],
    'agreements_list': [('الأنشطة', None, None), ('الاتفاقيات', None, None)],
    'agreement_create': [('الاتفاقيات', 'agreements_list', 'activities:agreements/list'), ('اتفاقية جديدة', None, None)],
    'agreement_detail': [('الاتفاقيات', 'agreements_list', 'activities:agreements/list'), ('@agreement', None, None)],
    'agreement_edit': [
        ('الاتفاقيات', 'agreements_list', 'activities:agreements/list'),
        ('@agreement_link', 'agreement_detail', 'activities:agreements/view'),
        ('تعديل', None, None),
    ],
    'approvals_hub': [('الأنشطة', None, None), ('مركز الاعتمادات', None, None)],

    # Sales
    'sales_orders_list': [('المبيعات', None, None), ('أوامر البيع', None, None)],
    'sales_order_create': [('أوامر البيع', 'sales_orders_list', 'sales:orders/list'), ('أمر بيع جديد', None, None)],
    'sales_order_detail': [('أوامر البيع', 'sales_orders_list', 'sales:orders/list'), ('@order', None, None)],
    'sales_order_edit': [
        ('أوامر البيع', 'sales_orders_list', 'sales:orders/list'),
        ('@order_link', 'sales_order_detail', 'sales:orders/view'),
        ('تعديل', None, None),
    ],
    'sales_return_orders_list': [('المبيعات', 'sales_orders_list', 'sales:orders/list'), ('مرتجعات المبيعات', None, None)],
    'sales_return_order_create': [('مرتجعات المبيعات', 'sales_return_orders_list', 'sales:returns/list'), ('مرتجع مبيعات جديد', None, None)],
    'sales_return_order_detail': [('مرتجعات المبيعات', 'sales_return_orders_list', 'sales:returns/list'), ('@return_order', None, None)],
    'sales_return_order_edit': [
        ('مرتجعات المبيعات', 'sales_return_orders_list', 'sales:returns/list'),
        ('@return_order_link', 'sales_return_order_detail', 'sales:returns/view'),
        ('تعديل', None, None),
    ],
    'collections_list': [('المبيعات', 'sales_orders_list', 'sales:orders/list'), ('التحصيلات', None, None)],
    'collection_create': [('التحصيلات', 'collections_list', 'sales:collections/list'), ('تحصيل جديد', None, None)],
    'collection_edit': [('التحصيلات', 'collections_list', 'sales:collections/list'), ('تعديل تحصيل', None, None)],
    'accounting_customers_list': [('المبيعات', 'sales_orders_list', 'sales:orders/list'), ('حسابات العملاء', None, None)],
    'customer_transactions_list': [('المبيعات', 'sales_orders_list', 'sales:orders/list'), ('حركات العملاء', None, None)],

    # Purchases
    'purchase_orders_list': [('المشتريات', None, None), ('أوامر الشراء', None, None)],
    'purchase_order_create': [('أوامر الشراء', 'purchase_orders_list', 'purchases:orders/list'), ('أمر شراء جديد', None, None)],
    'purchase_order_detail': [('أوامر الشراء', 'purchase_orders_list', 'purchases:orders/list'), ('@order', None, None)],
    'purchase_order_edit': [
        ('أوامر الشراء', 'purchase_orders_list', 'purchases:orders/list'),
        ('@order_link', 'purchase_order_detail', 'purchases:orders/view'),
        ('تعديل', None, None),
    ],
    'purchase_return_orders_list': [('المشتريات', 'purchase_orders_list', 'purchases:orders/list'), ('مرتجعات المشتريات', None, None)],
    'purchase_return_order_create': [('مرتجعات المشتريات', 'purchase_return_orders_list', 'purchases:returns/list'), ('مرتجع مشتريات جديد', None, None)],
    'purchase_return_order_detail': [('مرتجعات المشتريات', 'purchase_return_orders_list', 'purchases:returns/list'), ('@return_order', None, None)],
    'purchase_return_order_edit': [
        ('مرتجعات المشتريات', 'purchase_return_orders_list', 'purchases:returns/list'),
        ('@return_order_link', 'purchase_return_order_detail', 'purchases:returns/view'),
        ('تعديل', None, None),
    ],
    'vendor_payments_list': [('المشتريات', 'purchase_orders_list', 'purchases:orders/list'), ('مدفوعات الموردين', None, None)],
    'vendor_payment_create': [('مدفوعات الموردين', 'vendor_payments_list', 'treasury:payments/list'), ('دفعة مورد جديدة', None, None)],
    'vendor_payment_edit': [('مدفوعات الموردين', 'vendor_payments_list', 'treasury:payments/list'), ('تعديل دفعة مورد', None, None)],
    'accounting_vendors_list': [('المشتريات', 'purchase_orders_list', 'purchases:orders/list'), ('حسابات الموردين', None, None)],
    'vendor_transactions_list': [('المشتريات', 'purchase_orders_list', 'purchases:orders/list'), ('حركات الموردين', None, None)],

    # Inventory
    'inventory_stock_list': [('المخازن والمخزون', None, None), ('أرصدة المخزون', None, None)],
    'warehouses_list': [('المخازن والمخزون', 'inventory_stock_list', 'inventory:stocks/view'), ('المخازن', None, None)],
    'warehouse_create': [('المخازن', 'warehouses_list', 'inventory:warehouses/manage'), ('مخزن جديد', None, None)],
    'warehouse_edit': [('المخازن', 'warehouses_list', 'inventory:warehouses/manage'), ('تعديل مخزن', None, None)],
    'inventory_memos_list': [('المخازن والمخزون', 'inventory_stock_list', 'inventory:stocks/view'), ('مذكرات المخزون', None, None)],
    'inventory_memo_create': [('مذكرات المخزون', 'inventory_memos_list', 'inventory:memos/manage'), ('@form_mode_memo', None, None)],
    'inventory_memo_detail': [('مذكرات المخزون', 'inventory_memos_list', 'inventory:memos/manage'), ('@memo', None, None)],
    'product_transfers_list': [('المخازن والمخزون', 'inventory_stock_list', 'inventory:stocks/view'), ('التحويلات المخزنية', None, None)],
    'product_transfer_create': [('التحويلات المخزنية', 'product_transfers_list', 'inventory:transfers/list'), ('تحويل مخزني جديد', None, None)],
    'product_transfer_edit': [('التحويلات المخزنية', 'product_transfers_list', 'inventory:transfers/list'), ('تعديل تحويل مخزني', None, None)],
    'product_transfer_detail': [('التحويلات المخزنية', 'product_transfers_list', 'inventory:transfers/list'), ('@transfer', None, None)],

    # Treasury
    'vaults_list': [('الخزن النقدية', None, None), ('الخزن والحسابات', None, None)],
    'vault_create': [('الخزن والحسابات', 'vaults_list', 'treasury:vaults/view'), ('خزنة جديدة', None, None)],
    'vault_edit': [('الخزن والحسابات', 'vaults_list', 'treasury:vaults/view'), ('تعديل خزنة', None, None)],
    'vault_detail': [('الخزن والحسابات', 'vaults_list', 'treasury:vaults/view'), ('@vault', None, None)],
    'vault_transactions_list': [('الخزن النقدية', 'vaults_list', 'treasury:vaults/view'), ('حركات الخزن', None, None)],
    'vault_deposit': [('حركات الخزن', 'vault_transactions_list', 'treasury:transactions/list'), ('إيداع نقدي', None, None)],
    'vault_withdraw': [('حركات الخزن', 'vault_transactions_list', 'treasury:transactions/list'), ('سحب نقدي', None, None)],
    'vault_transfer': [('حركات الخزن', 'vault_transactions_list', 'treasury:transactions/list'), ('تحويل بين الخزن', None, None)],

    # HR
    'hr_dashboard': [('الموارد البشرية', None, None), ('لوحة الموارد البشرية', None, None)],
    'hr_employees_list': [('الموارد البشرية', 'hr_dashboard', 'hr:dashboard/view'), ('الموظفون', None, None)],
    'hr_employee_create': [('الموظفون', 'hr_employees_list', 'hr:employees/list'), ('موظف جديد', None, None)],
    'hr_employee_detail': [('الموظفون', 'hr_employees_list', 'hr:employees/list'), ('@emp', None, None)],
    'hr_employee_edit': [
        ('الموظفون', 'hr_employees_list', 'hr:employees/list'),
        ('@emp_link', 'hr_employee_detail', 'hr:employees/view'),
        ('تعديل', None, None),
    ],
    'hr_employees_bulk_schedule': [('الموظفون', 'hr_employees_list', 'hr:employees/list'), ('جداول العمل (جماعي)', None, None)],
    'hr_attendance_list': [('الموارد البشرية', 'hr_dashboard', 'hr:dashboard/view'), ('الحضور والانصراف', None, None)],
    'hr_leaves_list': [('الموارد البشرية', 'hr_dashboard', 'hr:dashboard/view'), ('الإجازات', None, None)],
    'hr_leaves_balances': [('الإجازات', 'hr_leaves_list', 'hr:leaves/list'), ('أرصدة الإجازات', None, None)],
    'hr_leave_create': [('الإجازات', 'hr_leaves_list', 'hr:leaves/list'), ('طلب إجازة جديد', None, None)],
    'hr_leave_edit': [('الإجازات', 'hr_leaves_list', 'hr:leaves/list'), ('تعديل طلب إجازة', None, None)],
    'hr_meetings_list': [('الموارد البشرية', 'hr_dashboard', 'hr:dashboard/view'), ('الاجتماعات', None, None)],
    'hr_meeting_create': [('الاجتماعات', 'hr_meetings_list', 'hr:meetings/list'), ('اجتماع جديد', None, None)],
    'hr_meeting_detail': [('الاجتماعات', 'hr_meetings_list', 'hr:meetings/list'), ('@meeting', None, None)],
    'hr_meeting_edit': [
        ('الاجتماعات', 'hr_meetings_list', 'hr:meetings/list'),
        ('@meeting_link', 'hr_meeting_detail', 'hr:meetings/list'),
        ('تعديل', None, None),
    ],
    'hr_advances_list': [('الموارد البشرية', 'hr_dashboard', 'hr:dashboard/view'), ('السلف والقروض', None, None)],
    'hr_advance_create': [('السلف والقروض', 'hr_advances_list', 'hr:advances/list'), ('طلب سلفة جديد', None, None)],
    'hr_advance_edit': [('السلف والقروض', 'hr_advances_list', 'hr:advances/list'), ('تعديل طلب سلفة', None, None)],
    'hr_adjustments_list': [('الموارد البشرية', 'hr_dashboard', 'hr:dashboard/view'), ('الجزاءات والمكافآت والبدلات', None, None)],
    'hr_adjustment_create': [('الجزاءات والمكافآت والبدلات', 'hr_adjustments_list', 'hr:adjustments/list'), ('حركة جديدة', None, None)],
    'hr_adjustment_edit': [('الجزاءات والمكافآت والبدلات', 'hr_adjustments_list', 'hr:adjustments/list'), ('تعديل حركة', None, None)],
    'hr_targets_list': [('الموارد البشرية', 'hr_dashboard', 'hr:dashboard/view'), ('الأهداف والحوافز', None, None)],
    'hr_target_rule_create': [('الأهداف والحوافز', 'hr_targets_list', 'hr:targets/view'), ('قاعدة هدف جديدة', None, None)],
    'hr_target_rule_edit': [('الأهداف والحوافز', 'hr_targets_list', 'hr:targets/view'), ('تعديل قاعدة هدف', None, None)],
    'hr_company_lists': [('الموارد البشرية', 'hr_dashboard', 'hr:dashboard/view'), ('لوائح الشركة', None, None)],
    'hr_policy_item_create': [('لوائح الشركة', 'hr_company_lists', 'hr:company_lists/view'), ('لائحة جديدة', None, None)],
    'hr_policy_item_edit': [('لوائح الشركة', 'hr_company_lists', 'hr:company_lists/view'), ('تعديل لائحة', None, None)],
    'hr_policy_categories': [('لوائح الشركة', 'hr_company_lists', 'hr:company_lists/view'), ('تصنيفات اللوائح', None, None)],
    'hr_policy_category_create': [('تصنيفات اللوائح', 'hr_policy_categories', 'hr:company_lists/manage'), ('تصنيف جديد', None, None)],
    'hr_policy_category_edit': [('تصنيفات اللوائح', 'hr_policy_categories', 'hr:company_lists/manage'), ('تعديل تصنيف', None, None)],
    'hr_payroll_list': [('الموارد البشرية', 'hr_dashboard', 'hr:dashboard/view'), ('كشوف المرتبات', None, None)],
    'hr_payroll_generate': [('كشوف المرتبات', 'hr_payroll_list', 'hr:payroll/view'), ('إنشاء كشف مرتبات', None, None)],
    'hr_payroll_detail': [('كشوف المرتبات', 'hr_payroll_list', 'hr:payroll/view'), ('@payroll_run', None, None)],
    'hr_payroll_entry_payslip': [
        ('كشوف المرتبات', 'hr_payroll_list', 'hr:payroll/view'),
        ('@payroll_run_from_entry', 'hr_payroll_detail', 'hr:payroll/view'),
        ('@payslip_emp', None, None),
    ],

    # Finance / Accounting
    'accounting_dashboard': [('الحسابات والمصروفات', None, None), ('لوحة المعلومات المالية', None, None)],
    'accounting_expenses_list': [('الحسابات والمصروفات', 'accounting_dashboard', 'accounting:dashboard/view'), ('المصروفات', None, None)],
    'accounting_expense_create': [('المصروفات', 'accounting_expenses_list', 'accounting:expenses/list'), ('سند مصروف جديد', None, None)],
    'accounting_expense_edit': [('المصروفات', 'accounting_expenses_list', 'accounting:expenses/list'), ('@expense_edit', None, None)],
    'accounting_statements': [('الحسابات والمصروفات', 'accounting_dashboard', 'accounting:dashboard/view'), ('القوائم المالية', None, None)],
    'accounting_accounts_list': [('الحسابات والمصروفات', 'accounting_dashboard', 'accounting:dashboard/view'), ('دليل الحسابات', None, None)],
    'accounting_account_create': [('دليل الحسابات', 'accounting_accounts_list', 'accounting:accounts/view'), ('حساب جديد', None, None)],
    'accounting_account_edit': [('دليل الحسابات', 'accounting_accounts_list', 'accounting:accounts/view'), ('تعديل حساب', None, None)],
    'accounting_journals_list': [('الحسابات والمصروفات', 'accounting_dashboard', 'accounting:dashboard/view'), ('القيود اليومية', None, None)],
    'accounting_journal_create': [('القيود اليومية', 'accounting_journals_list', 'accounting:journals/list'), ('قيد يدوي جديد', None, None)],
    'accounting_journal_detail': [('القيود اليومية', 'accounting_journals_list', 'accounting:journals/list'), ('تفاصيل القيد', None, None)],
    'accounting_journal_edit': [('القيود اليومية', 'accounting_journals_list', 'accounting:journals/list'), ('تعديل مسودة قيد', None, None)],
    'accounting_periods_list': [('الحسابات والمصروفات', 'accounting_dashboard', 'accounting:dashboard/view'), ('السنوات والفترات المالية', None, None)],
    'accounting_supplier_statement': [('حسابات الموردين', 'accounting_vendors_list', 'treasury:vendors/accounting'), ('@supplier_stmt', None, None)],

    # Performance & Reports
    'performance_overview': [('الأداء والتقارير', None, None), ('تحليلات الأداء', None, None)],
    'reports_hub': [('الأداء والتقارير', None, None), ('التقارير', None, None)],
    'report_detail': [('التقارير', 'reports_hub', 'reports:hub/view'), ('@report_def', None, None)],

    # Settings & Accounts
    'settings_root': [('الإعدادات', None, None)],
    'users_list': [('الإعدادات', 'settings_root', None), ('المستخدمون', None, None)],
    'user_create': [('الإعدادات', 'settings_root', None), ('المستخدمون', 'users_list', 'users:users/list'), ('مستخدم جديد', None, None)],
    'user_detail': [('الإعدادات', 'settings_root', None), ('المستخدمون', 'users_list', 'users:users/list'), ('@target_user', None, None)],
    'user_edit': [
        ('الإعدادات', 'settings_root', None),
        ('المستخدمون', 'users_list', 'users:users/list'),
        ('@target_user_link', 'user_detail', 'users:users/view'),
        ('تعديل', None, None),
    ],
    'roles_list': [('الإعدادات', 'settings_root', None), ('الأدوار والصلاحيات', None, None)],
    'role_create': [('الإعدادات', 'settings_root', None), ('الأدوار والصلاحيات', 'roles_list', None), ('دور جديد', None, None)],
    'role_edit': [('الإعدادات', 'settings_root', None), ('الأدوار والصلاحيات', 'roles_list', None), ('تعديل دور', None, None)],
    'audit_logs_list': [('الإعدادات', 'settings_root', None), ('سجل المراجعة الأمني', None, None)],
    'hr_settings': [('الإعدادات', 'settings_root', None), ('إعدادات الموارد البشرية', None, None)],
    'hr_settings_item_create': [('الإعدادات', 'settings_root', None), ('إعدادات الموارد البشرية', 'hr_settings', 'settings:hr/manage'), ('إضافة', None, None)],
    'hr_settings_item_edit': [('الإعدادات', 'settings_root', None), ('إعدادات الموارد البشرية', 'hr_settings', 'settings:hr/manage'), ('تعديل', None, None)],
    'accounting_settings': [('الإعدادات', 'settings_root', None), ('إعدادات المحاسبة', None, None)],
    'accounting_expense_type_create': [('الإعدادات', 'settings_root', None), ('إعدادات المحاسبة', 'accounting_settings', 'settings:accounting/manage'), ('فئة مصروف جديدة', None, None)],
    'accounting_expense_type_edit': [('الإعدادات', 'settings_root', None), ('إعدادات المحاسبة', 'accounting_settings', 'settings:accounting/manage'), ('تعديل فئة مصروف', None, None)],
    'areas_settings': [('الإعدادات', 'settings_root', None), ('المناطق والخطوط', None, None)],
    'location_settings': [('الإعدادات', 'settings_root', None), ('إعدادات الموقع وGPS', None, None)],
    'branding_settings': [('الإعدادات', 'settings_root', None), ('الهوية والشركة', None, None)],
    'sales_settings': [('الإعدادات', 'settings_root', None), ('إعدادات المبيعات', None, None)],
    'purchase_settings': [('الإعدادات', 'settings_root', None), ('إعدادات المشتريات', None, None)],
    'inventory_settings': [('الإعدادات', 'settings_root', None), ('إعدادات المخازن', None, None)],
    'contact_classifications_settings': [('الإعدادات', 'settings_root', None), ('تصنيفات جهات الاتصال', None, None)],
    'expenses_settings': [('الإعدادات', 'settings_root', None), ('إعدادات المصروفات', None, None)],
    'report_groups_settings': [('الإعدادات', 'settings_root', None), ('مجموعات التقارير', None, None)],
    'reports_settings_list': [('الإعدادات', 'settings_root', None), ('إدارة التقارير', None, None)],
    'reports_settings_create': [('الإعدادات', 'settings_root', None), ('إدارة التقارير', 'reports_settings_list', 'settings:reports/manage'), ('تقرير جديد', None, None)],
    'reports_settings_edit': [('الإعدادات', 'settings_root', None), ('إدارة التقارير', 'reports_settings_list', 'settings:reports/manage'), ('تعديل تقرير', None, None)],
    'visit_templates_list': [('الإعدادات', 'settings_root', None), ('قوالب الزيارات', None, None)],
    'visit_template_create': [('الإعدادات', 'settings_root', None), ('قوالب الزيارات', 'visit_templates_list', None), ('قالب جديد', None, None)],
    'visit_template_edit': [('الإعدادات', 'settings_root', None), ('قوالب الزيارات', 'visit_templates_list', None), ('تعديل قالب', None, None)],
    'visit_template_preview': [('الإعدادات', 'settings_root', None), ('قوالب الزيارات', 'visit_templates_list', None), ('معاينة قالب', None, None)],
    'agreements_settings': [('الإعدادات', 'settings_root', None), ('أنواع الاتفاقيات', None, None)],
    'r2_storage_settings': [('الإعدادات', 'settings_root', None), ('التخزين السحابي', None, None)],
    'backups_settings': [('الإعدادات', 'settings_root', None), ('النسخ الاحتياطي لقاعدة البيانات', None, None)],
}


def _safe_reverse(url_name, kwargs=None):
    if not url_name:
        return None
    try:
        return reverse(url_name, kwargs=kwargs or {})
    except NoReverseMatch:
        return None


def _can_link(user, required_perm):
    if not required_perm:
        return True
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    return has_perm_or_admin(user, required_perm)


def _resolve_dynamic_token(token, context):
    """Returns `(label, reverse_kwargs)` for `@...` dynamic breadcrumb tokens."""
    if token in ('@contact', '@contact_link'):
        c = context.get('contact')
        return (getattr(c, 'name', 'جهة اتصال'), {'pk': c.pk} if c else None)
    if token in ('@product', '@product_link'):
        p = context.get('product')
        return (getattr(p, 'name', 'منتج'), {'pk': p.pk} if p else None)
    if token in ('@visit', '@visit_link'):
        v = context.get('visit')
        lbl = f"زيارة #{v.serial_num}" if v and getattr(v, 'serial_num', None) else 'تفاصيل الزيارة'
        return (lbl, {'pk': v.pk} if v else None)
    if token in ('@agreement', '@agreement_link'):
        a = context.get('agreement')
        lbl = f"اتفاقية #{a.serial_num}" if a and getattr(a, 'serial_num', None) else 'تفاصيل الاتفاقية'
        return (lbl, {'pk': a.pk} if a else None)
    if token in ('@order', '@order_link'):
        o = context.get('order')
        return (getattr(o, 'order_number', 'تفاصيل الأمر'), {'pk': o.pk} if o else None)
    if token in ('@return_order', '@return_order_link'):
        ro = context.get('return_order')
        return (getattr(ro, 'order_number', 'تفاصيل المرتجع'), {'pk': ro.pk} if ro else None)
    if token == '@memo':
        m = context.get('memo')
        return (getattr(m, 'memo_number', 'مذكرة مخزون'), None)
    if token == '@form_mode_memo':
        return ('تعديل مذكرة' if context.get('edit_mode') or context.get('is_edit') else 'مذكرة جديدة', None)
    if token == '@transfer':
        t = context.get('transfer')
        return (getattr(t, 'reference_number', 'تحويل مخزني'), None)
    if token == '@vault':
        v = context.get('vault')
        return (getattr(v, 'name', 'تفاصيل الخزنة'), None)
    if token in ('@emp', '@emp_link'):
        e = context.get('emp') or context.get('employee')
        return (getattr(e, 'full_name', 'ملف الموظف'), {'pk': e.pk} if e else None)
    if token in ('@meeting', '@meeting_link'):
        m = context.get('meeting')
        return (getattr(m, 'meeting_number', None) or getattr(m, 'title', 'تفاصيل الاجتماع'), {'pk': m.pk} if m else None)
    if token == '@payroll_run':
        r = context.get('run')
        return (getattr(r, 'run_code', 'كشف مرتبات'), None)
    if token == '@payroll_run_from_entry':
        entry = context.get('entry')
        r = getattr(entry, 'payroll_run', None) if entry else context.get('run')
        return (getattr(r, 'run_code', 'كشف مرتبات'), {'pk': r.pk} if r else None)
    if token == '@payslip_emp':
        entry = context.get('entry')
        emp = getattr(entry, 'employee', None) if entry else None
        return (getattr(emp, 'full_name', 'قسيمة راتب'), None)
    if token == '@expense_edit':
        v = context.get('voucher')
        return (f"تعديل {v.voucher_number}" if v else 'تعديل مصروف', None)
    if token == '@supplier_stmt':
        stmt = context.get('stmt')
        supp = stmt.get('supplier') if isinstance(stmt, dict) else None
        return (f"كشف حساب {supp.name}" if supp else 'كشف حساب مورد', None)
    if token == '@report_def':
        rd = context.get('report_def')
        return (getattr(rd, 'name', 'تقرير'), None)
    if token in ('@target_user', '@target_user_link'):
        tu = context.get('target_user')
        lbl = (getattr(tu, 'name', '') or getattr(tu, 'username', '')) if tu else 'مستخدم'
        return (lbl, {'pk': tu.pk} if tu else None)
    return (token.lstrip('@'), None)


def build_breadcrumbs(context):
    """
    Build normalized breadcrumb trail:
    `[{'label': str, 'url': str | None, 'is_home': bool, 'is_current': bool}, ...]`
    """
    explicit = context.get('breadcrumbs')
    if explicit:
        out = []
        total = len(explicit)
        for idx, item in enumerate(explicit):
            is_last = (idx == total - 1)
            out.append({
                'label': item.get('label', ''),
                'url': None if is_last else item.get('url'),
                'is_home': bool(item.get('is_home', idx == 0 and item.get('label') == 'الرئيسية')),
                'is_current': is_last,
            })
        return out

    request = context.get('request')
    user = getattr(request, 'user', None) if request else None
    resolver_match = getattr(request, 'resolver_match', None) if request else None
    url_name = getattr(resolver_match, 'url_name', '') or ''

    home_url = _safe_reverse('home')
    if url_name in ('home', 'dashboard', ''):
        return [{'label': 'الرئيسية', 'url': None, 'is_home': True, 'is_current': True}]

    crumbs = [{'label': 'الرئيسية', 'url': home_url, 'is_home': True, 'is_current': False}]
    route_spec = BREADCRUMB_ROUTES.get(url_name)

    if route_spec is not None:
        for label_spec, target_url_name, required_perm in route_spec:
            if label_spec.startswith('@'):
                label, rev_kwargs = _resolve_dynamic_token(label_spec, context)
            else:
                label, rev_kwargs = label_spec, None

            resolved_url = None
            if target_url_name and _can_link(user, required_perm):
                resolved_url = _safe_reverse(target_url_name, rev_kwargs)
            crumbs.append({'label': label, 'url': resolved_url, 'is_home': False, 'is_current': False})

        # Append active query-string tab label when applicable
        tab_map = TAB_LABELS.get(url_name)
        if tab_map and request:
            active_tab = (request.GET.get('tab') or '').strip()
            if active_tab and active_tab in tab_map:
                crumbs.append({'label': tab_map[active_tab], 'url': None, 'is_home': False, 'is_current': False})
    else:
        # Graceful fallback for any unlisted route (e.g. 403 page or custom aliases)
        fallback_label = context.get('page_title') or context.get('title') or (
            getattr(context.get('importer'), 'title_ar', None) if context.get('importer') else None
        )
        if fallback_label:
            crumbs.append({'label': str(fallback_label), 'url': None, 'is_home': False, 'is_current': False})

    # Mark final item as current (non-clickable)
    if crumbs:
        crumbs[-1]['url'] = None
        crumbs[-1]['is_current'] = True
    return crumbs

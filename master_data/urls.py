from django.urls import path
from django.shortcuts import redirect
from . import views
from . import attachment_views
from . import list_search_api
from . import excel_views
from reports import views_reports as reports_settings_views

urlpatterns = [
    path('', views.home_view, name='home'),
    path('settings/', lambda request: redirect('users_list'), name='settings_root'),
    path('settings/users/', lambda request: redirect('users_settings'), name='settings_users_redirect'),

    # Company Branding & R2 Storage Calculator
    path('settings/branding/', views.branding_settings_view, name='branding_settings'),
    path('settings/storage/', attachment_views.r2_storage_settings_view, name='r2_storage_settings'),

    # Unified Protected Attachments (R2 / Local)
    path('attachments/<str:model_key>/<int:object_id>/upload/', attachment_views.erp_attachment_upload, name='erp_attachment_upload'),
    path('attachments/<str:model_key>/<int:object_id>/list/', attachment_views.erp_attachments_list_api, name='erp_attachments_list_api'),
    path('attachments/<int:attachment_id>/view/', attachment_views.erp_attachment_view, name='erp_attachment_view'),
    path('attachments/<int:attachment_id>/download/', attachment_views.erp_attachment_download, name='erp_attachment_download'),
    path('attachments/<int:attachment_id>/delete/', attachment_views.erp_attachment_delete, name='erp_attachment_delete'),

    # Location Settings & Geofence API
    path('settings/location/', views.location_settings_view, name='location_settings'),
    path('api/v1/geofence/settings', views.geofence_settings_api, name='geofence_settings_api'),

    # Areas & Territories
    path('settings/areas/', views.areas_settings_view, name='areas_settings'),
    path('settings/areas/export/', views.areas_export, name='areas_export'),
    path('settings/areas/add/', views.area_create, name='area_create'),
    path('settings/areas/<int:pk>/edit/', views.area_edit, name='area_edit'),
    path('settings/areas/<int:pk>/delete/', views.area_delete, name='area_delete'),

    # Expense Types
    path('settings/expenses/', views.expenses_settings_view, name='expenses_settings'),
    path('settings/expenses/export/', views.expenses_export, name='expenses_export'),
    path('settings/expenses/add/', views.expense_create, name='expense_create'),
    path('settings/expenses/<int:pk>/edit/', views.expense_edit, name='expense_edit'),
    path('settings/expenses/<int:pk>/delete/', views.expense_delete, name='expense_delete'),

    # Ticket Types
    path('settings/tickets/', views.tickets_settings_view, name='tickets_settings'),
    path('settings/tickets/export/', views.tickets_export, name='tickets_export'),
    path('settings/tickets/add/', views.ticket_create, name='ticket_create'),
    path('settings/tickets/<int:pk>/edit/', views.ticket_edit, name='ticket_edit'),
    path('settings/tickets/<int:pk>/delete/', views.ticket_delete, name='ticket_delete'),

    # Approval Request Types
    path('settings/requests/', views.requests_settings_view, name='requests_settings'),
    path('settings/requests/export/', views.requests_export, name='requests_export'),
    path('settings/requests/add/', views.request_type_create, name='request_type_create'),
    path('settings/requests/<int:pk>/edit/', views.request_type_edit, name='request_type_edit'),
    path('settings/requests/<int:pk>/delete/', views.request_type_delete, name='request_type_delete'),

    # Agreement Settings (Types, Position Options, Configurable Fields)
    path('settings/agreements/', views.agreements_settings_view, name='agreements_settings'),
    path('settings/agreements/export/', views.agreements_types_export, name='agreements_types_export'),
    path('settings/agreements/add/', views.agreement_create, name='agreement_type_create'),
    path('settings/agreements/<int:pk>/edit/', views.agreement_edit, name='agreement_type_edit'),
    path('settings/agreements/<int:pk>/delete/', views.agreement_delete, name='agreement_type_delete'),
    path('settings/agreements/positions/add/', views.agreement_position_create, name='agreement_position_create'),
    path('settings/agreements/positions/<int:pk>/edit/', views.agreement_position_edit, name='agreement_position_edit'),
    path('settings/agreements/positions/<int:pk>/toggle/', views.agreement_position_toggle, name='agreement_position_toggle'),
    path('settings/agreements/positions/<int:pk>/reorder/', views.agreement_position_reorder, name='agreement_position_reorder'),
    path('settings/agreements/positions/<int:pk>/delete/', views.agreement_position_delete, name='agreement_position_delete'),
    path('settings/agreements/fields/save/', views.agreement_fields_save, name='agreement_fields_save'),

    # Reusable Global Excel Import Engine (10 Approved First-Wave Entities; Users Strictly Excluded)
    path('excel/import/<str:entity>/', excel_views.excel_import_view, name='excel_import'),
    path('excel/import/<str:entity>/template/', excel_views.excel_import_template_view, name='excel_import_template'),
    path('excel/import/<str:entity>/errors/<str:batch_id>/', excel_views.excel_import_errors_view, name='excel_import_errors'),

    # Workflow Settings
    path('settings/sales/', views.sales_settings_view, name='sales_settings'),
    path('settings/purchase/', views.purchase_settings_view, name='purchase_settings'),
    path('settings/inventory/', views.inventory_settings_view, name='inventory_settings'),
    path('settings/hr/', __import__('hr.views_settings', fromlist=['hr_settings_view']).hr_settings_view, name='hr_settings'),
    path('settings/hr/<str:entity>/create/', __import__('hr.views_settings', fromlist=['hr_settings_item_form']).hr_settings_item_form, name='hr_settings_item_create'),
    path('settings/hr/<str:entity>/<int:pk>/edit/', __import__('hr.views_settings', fromlist=['hr_settings_item_form']).hr_settings_item_form, name='hr_settings_item_edit'),
    path('settings/accounting/', __import__('accounting.views_dashboard', fromlist=['accounting_settings_view']).accounting_settings_view, name='accounting_settings'),
    path('settings/accounting/categories/create/', __import__('accounting.views_dashboard', fromlist=['accounting_expense_type_form']).accounting_expense_type_form, name='accounting_expense_type_create'),
    path('settings/accounting/categories/<int:pk>/edit/', __import__('accounting.views_dashboard', fromlist=['accounting_expense_type_form']).accounting_expense_type_form, name='accounting_expense_type_edit'),

    # Contact Classifications Settings (Specialties & Account Types — Hub 4)
    path('settings/contact-classifications/', views.contact_classifications_settings_view, name='contact_classifications_settings'),
    path('settings/contact-classifications/<str:kind>/add/', views.contact_classification_create, name='contact_classification_create'),
    path('settings/contact-classifications/<str:kind>/<int:pk>/edit/', views.contact_classification_edit, name='contact_classification_edit'),
    path('settings/contact-classifications/<str:kind>/<int:pk>/toggle/', views.contact_classification_toggle, name='contact_classification_toggle'),
    path('settings/contact-classifications/<str:kind>/<int:pk>/reorder/', views.contact_classification_reorder, name='contact_classification_reorder'),
    path('settings/contact-classifications/<str:kind>/<int:pk>/delete/', views.contact_classification_delete, name='contact_classification_delete'),

    # Configurable Account-Type Report Groups
    path('settings/report-groups/', views.report_groups_settings_view, name='report_groups_settings'),
    path('settings/report-groups/add/', views.report_group_create, name='report_group_create'),
    path('settings/report-groups/<int:pk>/edit/', views.report_group_edit, name='report_group_edit'),
    path('settings/report-groups/<int:pk>/toggle/', views.report_group_toggle, name='report_group_toggle'),
    path('settings/report-groups/<int:pk>/reorder/', views.report_group_reorder, name='report_group_reorder'),
    path('settings/report-groups/<int:pk>/delete/', views.report_group_delete, name='report_group_delete'),
    path('settings/report-groups/unclassified-default/', views.report_group_toggle_unclassified_default, name='report_group_toggle_unclassified_default'),

    # Global Report Definitions Configuration (/settings/reports/)
    path('settings/reports/', reports_settings_views.reports_settings_list, name='reports_settings_list'),
    path('settings/reports/add/', reports_settings_views.reports_settings_create, name='reports_settings_create'),
    path('settings/reports/<int:pk>/edit/', reports_settings_views.reports_settings_edit, name='reports_settings_edit'),
    path('settings/reports/<int:pk>/toggle/', reports_settings_views.reports_settings_toggle, name='reports_settings_toggle'),
    path('settings/reports/<int:pk>/delete/', reports_settings_views.reports_settings_delete, name='reports_settings_delete'),

    # Geocoding & Map Proxy APIs
    path('api/geocoding/search/', views.geocoding_search_api, name='geocoding_search_api'),
    path('api/geocoding/reverse/', views.geocoding_reverse_api, name='geocoding_reverse_api'),
    path('api/list-suggestions/', list_search_api.list_suggestions_api, name='list_suggestions_api'),
    path('api/dashboard/search-areas/', views.dashboard_search_areas_api, name='dashboard_search_areas_api'),
    path('api/dashboard/search-bricks/', views.dashboard_search_bricks_api, name='dashboard_search_bricks_api'),
]


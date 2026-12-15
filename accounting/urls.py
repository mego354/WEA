from django.urls import path
from accounting import views, views_dashboard

urlpatterns = [
    path('dashboard/', views_dashboard.accounting_dashboard, name='accounting_dashboard'),
    path('dashboard/export/', views_dashboard.accounting_dashboard_export, name='accounting_dashboard_export'),
    path('expenses/', views.expenses_list, name='accounting_expenses_list'),
    path('expenses/create/', views.expense_create, name='accounting_expense_create'),
    path('expenses/<int:pk>/edit/', views.expense_edit, name='accounting_expense_edit'),
    path('expenses/<int:pk>/cancel/', views.expense_cancel, name='accounting_expense_cancel'),
    path('expenses/export/', views.expenses_export, name='accounting_expenses_export'),
    path('expenses/<int:pk>/approve/', views.expense_approve, name='accounting_expense_approve'),
    path('expenses/<int:pk>/reverse/', views.expense_reverse, name='accounting_expense_reverse'),
    # Merged Vendor Bills under Expenses (+ compatibility redirect from /finance/vendor-bills/)
    path('vendor-bills/', views.vendor_bills_legacy_redirect, name='accounting_vendor_bills_list'),
    path('expenses/vendor-bills/create/', views.vendor_bill_create, name='accounting_vendor_bill_create'),
    path('expenses/vendor-bills/<int:pk>/reverse/', views.vendor_bill_reverse, name='accounting_vendor_bill_reverse'),
    path('vendor-bills/create/', views.vendor_bill_create),
    path('vendor-bills/<int:pk>/reverse/', views.vendor_bill_reverse),
    path('suppliers/<int:supplier_id>/statement/', views.supplier_statement, name='accounting_supplier_statement'),
    path('statements/', views.accounting_statements, name='accounting_statements'),
    path('statements/export/', views.accounting_statements_export, name='accounting_statements_export'),
]

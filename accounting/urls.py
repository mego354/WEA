from django.urls import path
from accounting import views

urlpatterns = [
    path('accounts/', views.accounts_list, name='accounting_accounts_list'),
    path('accounts/create/', views.account_create, name='accounting_account_create'),
    path('accounts/<int:pk>/ledger/', views.account_ledger, name='accounting_account_ledger'),
    path('journals/', views.journals_list, name='accounting_journals_list'),
    path('journals/create/', views.journal_create, name='accounting_journal_create'),
    path('journals/<int:pk>/', views.journal_detail, name='accounting_journal_detail'),
    path('journals/<int:pk>/post/', views.journal_post, name='accounting_journal_post'),
    path('journals/<int:pk>/reverse/', views.journal_reverse, name='accounting_journal_reverse'),
    path('expenses/', views.expenses_list, name='accounting_expenses_list'),
    path('expenses/create/', views.expense_create, name='accounting_expense_create'),
    path('expenses/<int:pk>/edit/', views.expense_edit, name='accounting_expense_edit'),
    path('expenses/<int:pk>/cancel/', views.expense_cancel, name='accounting_expense_cancel'),
    path('expenses/export/', views.expenses_export, name='accounting_expenses_export'),
    path('expenses/<int:pk>/approve/', views.expense_approve, name='accounting_expense_approve'),
    path('expenses/<int:pk>/reverse/', views.expense_reverse, name='accounting_expense_reverse'),
    path('vendor-bills/', views.vendor_bills_list, name='accounting_vendor_bills_list'),
    path('vendor-bills/create/', views.vendor_bill_create, name='accounting_vendor_bill_create'),
    path('vendor-bills/<int:pk>/reverse/', views.vendor_bill_reverse, name='accounting_vendor_bill_reverse'),
    path('suppliers/<int:supplier_id>/statement/', views.supplier_statement, name='accounting_supplier_statement'),
    path('periods/', views.periods_and_reconciliation, name='accounting_periods_list'),
    path('periods/<int:pk>/toggle/', views.period_toggle_status, name='accounting_period_toggle'),
    path('reconciliation/create/', views.vault_reconciliation_create, name='accounting_vault_reconciliation_create'),
    path('statements/', views.accounting_statements, name='accounting_statements'),
    path('statements/export/', views.accounting_statements_export, name='accounting_statements_export'),
]

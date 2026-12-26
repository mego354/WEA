from django.urls import path
from accounting import views, views_dashboard, views_gl

urlpatterns = [
    path('dashboard/', views_dashboard.accounting_dashboard, name='accounting_dashboard'),
    path('dashboard/export/', views_dashboard.accounting_dashboard_export, name='accounting_dashboard_export'),
    path('api/areas/', views_dashboard.accounting_search_areas_api, name='accounting_search_areas_api'),
    path('api/bricks/', views_dashboard.accounting_search_bricks_api, name='accounting_search_bricks_api'),
    path('api/customers/search/', views.accounting_customers_search_api, name='accounting_customers_search_api'),
    path('expenses/', views.expenses_list, name='accounting_expenses_list'),
    path('expenses/create/', views.expense_create, name='accounting_expense_create'),
    path('expenses/<int:pk>/edit/', views.expense_edit, name='accounting_expense_edit'),
    path('expenses/<int:pk>/cancel/', views.expense_cancel, name='accounting_expense_cancel'),
    path('expenses/export/', views.expenses_export, name='accounting_expenses_export'),
    path('expenses/<int:pk>/approve/', views.expense_approve, name='accounting_expense_approve'),
    path('expenses/<int:pk>/reverse/', views.expense_reverse, name='accounting_expense_reverse'),
    path('expenses/<int:pk>/delete/', views.expense_delete, name='accounting_expense_delete'),
    path('suppliers/<int:supplier_id>/statement/', views.supplier_statement, name='accounting_supplier_statement'),

    # Financial Statements & Exports (Stage 6B — 6 GL Tabs)
    path('statements/', views_gl.accounting_statements, name='accounting_statements'),
    path('statements/export/', views_gl.accounting_statements_export, name='accounting_statements_export'),

    # Chart of Accounts (COA)
    path('accounts/', views_gl.accounting_accounts_list, name='accounting_accounts_list'),
    path('accounts/create/', views_gl.accounting_account_create, name='accounting_account_create'),
    path('accounts/<int:pk>/edit/', views_gl.accounting_account_edit, name='accounting_account_edit'),
    path('accounts/<int:pk>/toggle/', views_gl.accounting_account_toggle, name='accounting_account_toggle'),
    path('accounts/<int:pk>/delete/', views_gl.accounting_account_delete, name='accounting_account_delete'),

    # Manual Journal Entries
    path('journals/', views_gl.accounting_journals_list, name='accounting_journals_list'),
    path('journals/export/', views_gl.accounting_journals_export, name='accounting_journals_export'),
    path('journals/create/', views_gl.accounting_journal_create, name='accounting_journal_create'),
    path('journals/<int:pk>/', views_gl.accounting_journal_detail, name='accounting_journal_detail'),
    path('journals/<int:pk>/pdf/', views_gl.accounting_journal_pdf, name='accounting_journal_pdf'),
    path('journals/<int:pk>/edit/', views_gl.accounting_journal_edit, name='accounting_journal_edit'),
    path('journals/<int:pk>/post/', views_gl.accounting_journal_post, name='accounting_journal_post'),
    path('journals/<int:pk>/reverse/', views_gl.accounting_journal_reverse, name='accounting_journal_reverse'),
    path('journals/<int:pk>/delete/', views_gl.accounting_journal_delete, name='accounting_journal_delete'),

    # Fiscal Years, Periods & Year-End Closing
    path('periods/', views_gl.accounting_periods_list, name='accounting_periods_list'),
    path('periods/fiscal-years/create/', views_gl.accounting_fiscal_year_create, name='accounting_fiscal_year_create'),
    path('periods/<int:pk>/close/', views_gl.accounting_period_close, name='accounting_period_close'),
    path('periods/<int:pk>/reopen/', views_gl.accounting_period_reopen, name='accounting_period_reopen'),
    path('periods/fiscal-years/<int:pk>/close/', views_gl.accounting_fiscal_year_close, name='accounting_fiscal_year_close'),
]

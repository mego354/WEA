from django.urls import path
from . import views

urlpatterns = [
    path('payments/', views.vendor_payments_list, name='vendor_payments_list'),
    path('payments/export/', views.vendor_payments_export, name='vendor_payments_export'),
    path('payments/create/', views.vendor_payment_create, name='vendor_payment_create'),
    path('payments/<int:pk>/reverse/', views.vendor_payment_reverse, name='vendor_payment_reverse'),
    path('vendors/', views.accounting_vendors_list, name='accounting_vendors_list'),
    path('api/vendors/<int:pk>/balance/', views.treasury_vendor_balance_api, name='treasury_vendor_balance_api'),
    path('vendors/export/', views.accounting_vendors_export, name='accounting_vendors_export'),
    path('vendors/<int:pk>/zero/', views.accounting_vendor_zero_balance, name='accounting_vendor_zero_balance'),
    path('vendors/<int:pk>/settle/', views.accounting_vendor_settle, name='accounting_vendor_settle'),
    path('vendor-transactions/', views.vendor_transactions_list, name='vendor_transactions_list'),
    path('vendor-transactions/<int:pk>/reverse/', views.vendor_settlement_reverse, name='vendor_settlement_reverse'),
    path('vendor-transactions/export/', views.vendor_transactions_export, name='vendor_transactions_export'),
    path('vaults/', views.vaults_list, name='vaults_list'),
    path('vaults/export/', views.vaults_export, name='vaults_export'),
    path('vaults/<int:pk>/', views.vault_detail, name='vault_detail'),
    path('vaults/create/', views.vault_create, name='vault_create'),
    path('vaults/<int:pk>/edit/', views.vault_edit, name='vault_edit'),
    path('vaults/<int:pk>/delete/', views.vault_delete, name='vault_delete'),
    path('vault-transactions/', views.vault_transactions_list, name='vault_transactions_list'),
    path('vault-transactions/export/', views.vault_transactions_export, name='vault_transactions_export'),
    path('vault-transactions/<int:pk>/reverse/', views.vault_transaction_reverse, name='vault_transaction_reverse'),
    path('transfer/', views.vault_transfer, name='vault_transfer'),
    path('deposit/', views.vault_deposit, name='vault_deposit'),
    path('withdraw/', views.vault_withdraw, name='vault_withdraw'),
]

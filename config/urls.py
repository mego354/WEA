from django.contrib import admin
from django.db import connection
from django.http import JsonResponse
from django.urls import path, include


def healthz_view(request):
    """Lightweight unauthenticated health check (DB SELECT 1, exposes zero secrets)."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return JsonResponse({"status": "ok"}, status=200)
    except Exception:
        return JsonResponse({"status": "error"}, status=503)
import catalog.views as catalog_views
import purchases.views as purchases_views
import sales.views as sales_views
import treasury.views as treasury_views
import contacts.views as contacts_views


import accounts.views as accounts_views
import activities.approvals_views as approvals_views
import activities.views as activities_views
import master_data.demo_views as demo_views


# Enterprise Django Admin Site Branding (overridden dynamically by CompanyProfile in templates/admin/base_site.html)
admin.site.site_header = "نظام إدارة الموارد المؤسسي — لوحة الإدارة المركزية"
admin.site.site_title = "بوابة إدارة النظام"
admin.site.index_title = "لوحة التحكم والعمليات التنفيذية"

urlpatterns = [
    path('healthz/', healthz_view, name='healthz'),
    path('admin/', admin.site.urls),
    path('login/', accounts_views.login_view, name='login_root_alias'),
    path('logout/', accounts_views.logout_view, name='logout_root_alias'),
    path('auth/', include('accounts.urls')),
    path('settings/', include('accounts.urls')),
    path('users/', accounts_views.users_list, name='users_list_root_alias'),
    path('users/add/', accounts_views.user_create, name='user_create_root_alias'),
    path('users/create/', accounts_views.user_create, name='user_create_page_root_alias'),
    path('users/<int:pk>/', accounts_views.user_detail, name='user_detail_root_alias'),
    path('users/<int:pk>/edit/', accounts_views.user_edit, name='user_edit_root_alias'),
    path('users/<int:pk>/reset-password/', accounts_views.user_reset_password, name='user_reset_password_root_alias'),
    path('users/<int:pk>/toggle-status/', accounts_views.user_toggle_status, name='user_toggle_status_root_alias'),
    path('users/<int:pk>/delete/', accounts_views.user_delete, name='user_delete_root_alias'),
    path('users/<int:pk>/toggle-bypass-location/', accounts_views.user_toggle_bypass_location, name='user_toggle_bypass_location_root_alias'),
    path('roles/', accounts_views.roles_list, name='roles_list_root_alias'),
    path('approvals/', approvals_views.approvals_hub, name='approvals_hub_root'),
    path('agenda/', activities_views.agenda_view, name='agenda_root'),
    path('', demo_views.demo_landing_view, name='demo_landing'),
    path('demo/quick-login/<str:role_key>/', demo_views.demo_quick_login_view, name='demo_quick_login'),
    path('', include('master_data.urls')),
    path('contacts/', include('contacts.urls')),
    path('catalog/', include('catalog.urls')),
    path('purchases/', include('purchases.urls')),
    path('inventory/', include('inventory.urls')),
    path('treasury/', include('treasury.urls')),
    path('finance/', include('accounting.urls')),
    path('hr/', include('hr.urls')),
    path('sales/', include('sales.urls')),
    path('activities/', include('activities.urls')),
    path('performance/', include('reports.urls_performance')),
    path('reports/', include('reports.urls_reports')),
    path('notifications/', include('notifications.urls')),
    path('api/v1/notifications/', include('notifications.api_urls')),
    path('', include('activities.urls')),

    # Reference ERP URL Parity Aliases
    path('products/', include('catalog.urls')),
    path('product-categories/', catalog_views.categories_list, name='product_categories_alias'),
    path('purchase-orders/', include('purchases.urls')),
    path('purchase-return-orders/', purchases_views.purchase_return_orders_list, name='purchase_return_orders_alias'),
    path('purchase-return-orders/create/', purchases_views.purchase_return_order_create, name='purchase_return_order_create_alias'),
    path('purchase-return-orders/export/', purchases_views.purchase_return_orders_export, name='purchase_return_orders_export_alias'),
    path('purchase-return-orders/<int:pk>/', purchases_views.purchase_return_order_detail, name='purchase_return_order_detail_alias'),
    path('purchase-return-orders/<int:pk>/edit/', purchases_views.purchase_return_order_edit, name='purchase_return_order_edit_alias'),
    path('purchase-return-orders/<int:pk>/action/<str:action>/', purchases_views.purchase_return_order_action, name='purchase_return_order_action_alias'),
    path('purchase-return-orders/<int:pk>/print/', purchases_views.purchase_return_order_print, name='purchase_return_order_print_alias'),
    path('sales-return-orders/', sales_views.sales_return_orders_list, name='sales_return_orders_alias'),
    path('sales-return-orders/create/', sales_views.sales_return_order_create, name='sales_return_order_create_alias'),
    path('sales-return-orders/export/', sales_views.sales_return_orders_export, name='sales_return_orders_export_alias'),
    path('sales-return-orders/<int:pk>/', sales_views.sales_return_order_detail, name='sales_return_order_detail_alias'),
    path('sales-return-orders/<int:pk>/edit/', sales_views.sales_return_order_edit, name='sales_return_order_edit_alias'),
    path('sales-return-orders/<int:pk>/action/<str:action>/', sales_views.sales_return_order_action, name='sales_return_order_action_alias'),
    path('sales-return-orders/<int:pk>/print/', sales_views.sales_return_order_print, name='sales_return_order_print_alias'),

    path('vendor-payments/', treasury_views.vendor_payments_list, name='vendor_payments_alias'),
    path('vendor-payments/create/', treasury_views.vendor_payment_create, name='vendor_payment_create_alias'),
    path('vendor-payments/<int:pk>/edit/', treasury_views.vendor_payment_edit, name='vendor_payment_edit_alias'),
    path('accounting/vendors/', treasury_views.accounting_vendors_list, name='accounting_vendors_alias'),
    path('accounting/vendor-transactions/', treasury_views.vendor_transactions_list, name='vendor_transactions_alias'),
    path('accounting/customers/', sales_views.accounting_customers_list, name='accounting_customers_root_alias'),
    path('accounting/customer-transactions/', sales_views.customer_transactions_list, name='customer_transactions_root_alias'),

    # Customer and Visit Search API Parity
    path('api/customers/search/', contacts_views.customers_search_api, name='customers_search_global_api'),
    path('api/v1/visits/contacts/list', contacts_views.customers_search_api, name='visits_contacts_list_reference_api'),
]

# Media files serving:
# - In production (Cloudflare R2-only), local /media/ serving is disabled completely.
# - In explicit local development (ALLOW_LOCAL_MEDIA_DEV=1), ONLY public branding & product
#   thumbnails are served locally; all private business attachments are strictly blocked here
#   and must be accessed through authenticated RBAC + DataScope views.
from django.conf import settings
from django.http import HttpResponseForbidden, Http404
from django.views.static import serve
from django.urls import re_path

_LOCAL_PUBLIC_MEDIA_PREFIXES = ('branding/', 'products/thumbnails/')


def _serve_public_media(request, path):
    normalized = (path or '').lstrip('/').replace('\\', '/')
    if '..' in normalized.split('/'):
        return HttpResponseForbidden("Invalid media path.")
    storage_mode = str(getattr(settings, 'MEDIA_STORAGE_MODE', 'local_dev') or '').lower()
    if getattr(settings, 'R2_ENABLED', False) or storage_mode in ('r2', 'r2_strict', 's3'):
        raise Http404("Local media serving is disabled when object storage is active.")
    if getattr(settings, 'IS_PRODUCTION', False) and storage_mode != 'local_protected':
        raise Http404("Local media serving is disabled.")
    if not normalized.startswith(_LOCAL_PUBLIC_MEDIA_PREFIXES):
        return HttpResponseForbidden("Private media requires authenticated access.")
    return serve(request, normalized, document_root=settings.MEDIA_ROOT)


urlpatterns += [
    re_path(r'^media/(?P<path>.*)$', _serve_public_media),
]



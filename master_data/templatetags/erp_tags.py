import json
from django import template
from django.utils.html import json_script as _django_json_script
from urllib.parse import urlencode

register = template.Library()


@register.filter(name='to_json')
def to_json(value):
    """Serialize a Python object to a JSON string (auto-escaped by Django when placed in HTML attributes)."""
    return json.dumps(value if value is not None else [], ensure_ascii=False)


@register.filter(name='safe_json_script')
def safe_json_script(value, element_id):
    """
    Delegates to Django's built-in json_script (escaping <, >, & as unicode escapes),
    accepting either a Python object or an already-serialized JSON string.
    """
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            value = {}
        else:
            try:
                value = json.loads(raw)
            except (ValueError, TypeError):
                value = {}
    elif value is None:
        value = {}
    return _django_json_script(value, element_id)


@register.simple_tag(takes_context=True)
def url_replace(context, **kwargs):
    """
    Safely replace or add GET parameters while preserving existing ones.
    Usage:
        <a href="{% url_replace page=page_obj.next_page_number %}">التالي</a>
        <a href="{% url_replace per_page=50 page=1 %}">50 سجل</a>
    """
    request = context.get('request')
    if not request:
        return '?' + urlencode({k: v for k, v in kwargs.items() if v is not None and v != ''})

    dict_ = request.GET.copy()
    for key, value in kwargs.items():
        if value is None or value == '':
            if key in dict_:
                del dict_[key]
        else:
            dict_[key] = str(value)
    
    encoded = dict_.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.simple_tag(takes_context=True)
def url_set_param(context, param_name, value):
    """Safely set a dynamic query parameter name (e.g. per-section page param) while preserving all other GET params."""
    request = context.get('request')
    if not request:
        return f"?{urlencode({param_name: value})}" if value not in (None, '') else "?"
    dict_ = request.GET.copy()
    if value is None or value == '':
        dict_.pop(param_name, None)
    else:
        dict_[param_name] = str(value)
    encoded = dict_.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.simple_tag
def make_choice_options(choices, selected_values=None):
    """
    Converts a list of strings, (value, label) tuples, {'value','label'} dicts,
    or a compact string spec `"val1:Label 1,val2:Label 2"` into
    {'options': [...], 'selected_items': [...]} for `components/choice_multiselect.html`.
    """
    sel_list = []
    if selected_values:
        if isinstance(selected_values, str):
            sel_list = [p.strip() for p in selected_values.split(',') if p.strip()]
        else:
            sel_list = [str(v) for v in selected_values if v not in (None, '')]
    sel_set = set(sel_list)
    options = []
    label_map = {}
    if isinstance(choices, str):
        parsed_choices = []
        for entry in choices.split(','):
            entry = entry.strip()
            if not entry:
                continue
            if ':' in entry:
                k, lbl = entry.split(':', 1)
                parsed_choices.append((k.strip(), lbl.strip()))
            else:
                parsed_choices.append((entry, entry))
        choices_iter = parsed_choices
    else:
        choices_iter = choices or []
    for ch in choices_iter:
        if isinstance(ch, dict):
            val = str(ch.get('value', ''))
            lbl = str(ch.get('label', val))
        elif isinstance(ch, (list, tuple)) and len(ch) >= 2:
            val = str(ch[0])
            lbl = str(ch[1])
        else:
            val = str(ch)
            lbl = val
        if val:
            options.append({'value': val, 'label': lbl})
            label_map[val] = lbl
    selected_items = [{'value': v, 'label': label_map.get(v, v)} for v in sel_list if v in sel_set]
    return {'options': options, 'selected_items': selected_items}


@register.simple_tag(takes_context=True)
def url_remove_param(context, param_name, value=None, **kwargs):
    """
    Safely remove a dynamic parameter (or a single value from a multi-value parameter,
    supporting repeated, comma-separated, and bracketed `[]` query formats)
    while preserving other parameters and clearing companion date/alias params cleanly.
    """
    request = context.get('request')
    if not request:
        return "?"
    dict_ = request.GET.copy()
    alias_groups = {
        'main_area': ('main_area', 'main_area[]', 'area_id', 'area_id[]', 'governorate'),
        'area_id': ('area_id', 'area_id[]', 'main_area', 'main_area[]', 'governorate'),
        'brick': ('brick', 'brick[]', 'brick_id', 'brick_id[]', 'area', 'area[]'),
        'brick_id': ('brick_id', 'brick_id[]', 'brick', 'brick[]', 'area', 'area[]'),
        'area': ('area', 'area[]', 'brick', 'brick[]', 'brick_id', 'brick_id[]'),
        'responsible_user': ('responsible_user', 'responsible_user[]', 'user_id', 'user_id[]'),
        'user_id': ('user_id', 'user_id[]', 'responsible_user', 'responsible_user[]'),
        'customer': ('customer', 'customer[]', 'customer_id', 'customer_id[]'),
        'supplier': ('supplier', 'supplier[]', 'vendor_id', 'vendor_id[]'),
    }
    target_keys = list(alias_groups.get(param_name, (param_name, f"{param_name}[]"))) if param_name else []

    if param_name:
        if value is not None and value != '':
            target = str(value).strip()
            for k in target_keys:
                if k not in dict_:
                    continue
                expanded = []
                for raw in dict_.getlist(k):
                    for part in str(raw).split(','):
                        p = part.strip()
                        if p and p != target:
                            expanded.append(p)
                if expanded:
                    dict_.setlist(k, expanded)
                else:
                    del dict_[k]
        else:
            for k in target_keys:
                dict_.pop(k, None)
            # Removing a date preset chip must also clear companion start/end date params
            if param_name in ('preset', 'period'):
                for dp in ('start_date', 'end_date', 'date_from', 'date_to'):
                    dict_.pop(dp, None)
            elif param_name in ('start_date', 'end_date', 'date_from', 'date_to'):
                # Always clear any preset/period when removing explicit date bounds so
                # resolve_date_range does not snap back to the old preset range.
                for pp in ('preset', 'period'):
                    dict_.pop(pp, None)
    for key, val in kwargs.items():
        if val is None or val == '':
            if key in dict_:
                del dict_[key]
        else:
            dict_[key] = str(val)
    encoded = dict_.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.simple_tag
def smart_page_range(paginator, current_page, on_each_side=2, on_ends=1):
    """
    Returns a list of page numbers and ellipsis strings for smart pagination.
    Example output for page 6 of 20:
        [1, '...', 4, 5, 6, 7, 8, '...', 20]
    """
    if not paginator or paginator.num_pages <= 1:
        return []

    num_pages = paginator.num_pages
    current = int(current_page) if current_page else 1

    if num_pages <= (on_each_side * 2) + (on_ends * 2) + 2:
        return list(range(1, num_pages + 1))

    pages = []
    
    # Left ends
    for p in range(1, on_ends + 1):
        pages.append(p)

    left_start = max(on_ends + 1, current - on_each_side)
    left_end = min(num_pages - on_ends, current + on_each_side)

    if left_start > on_ends + 1:
        pages.append('...')

    for p in range(left_start, left_end + 1):
        if p not in pages:
            pages.append(p)

    if left_end < num_pages - on_ends:
        pages.append('...')

    # Right ends
    for p in range(num_pages - on_ends + 1, num_pages + 1):
        if p not in pages:
            pages.append(p)

    return pages


@register.filter
def get_item(dictionary, key):
    """Safely get dictionary item in templates."""
    if isinstance(dictionary, dict):
        return dictionary.get(key)
    return None


@register.filter(name='money')
def money_filter(value, include_symbol=True):
    """Format a monetary amount using the active CompanyProfile.currency_symbol."""
    from master_data.formatting import format_money
    inc = include_symbol
    if isinstance(inc, str):
        inc = inc.strip().lower() not in ('0', 'false', 'no', 'off')
    return format_money(value, include_symbol=bool(inc))


@register.filter(name='num')
def num_filter(value, decimals=2):
    """Format a number with Western dot decimal separator and comma thousands (`12,345.67`)."""
    from master_data.formatting import format_number
    try:
        dec = int(decimals)
    except (TypeError, ValueError):
        dec = 2
    return format_number(value, decimals=dec)


@register.filter(name='erp_date')
def erp_date_filter(value):
    """Format date/datetime uniformly as `dd/mm/yyyy`."""
    from master_data.formatting import format_date_display
    return format_date_display(value)


@register.filter(name='erp_datetime')
def erp_datetime_filter(value):
    """Format datetime uniformly as `dd/mm/yyyy HH:MM`."""
    from master_data.formatting import format_datetime_display
    return format_datetime_display(value)


@register.simple_tag(name='currency_symbol')
def currency_symbol_tag():
    """Return the active CompanyProfile.currency_symbol."""
    from master_data.formatting import get_currency_symbol
    return get_currency_symbol()


@register.filter(name='stat_number')
def stat_number_filter(value):
    """
    Format numeric statistics cleanly for KPI/stat boxes:
    rounds decimals to nearest integer for large amounts (>= 100) or up to 1 decimal place
    for small amounts so the entire number fits comfortably on mobile screens without truncation.
    """
    if value is None or value == '':
        return '0'
    try:
        num = float(value)
    except (ValueError, TypeError):
        return str(value)
    if abs(num) >= 100 or num == int(num):
        return f"{int(round(num)):,}"
    return f"{round(num, 1):,}".rstrip('0').rstrip('.')


@register.filter(name='has_permission')
def has_permission_filter(user, perm_codename):
    """
    Template filter to check user permission:
    Usage: {% if request.user|has_permission:'purchases:orders/create' %}
    Delegates to accounts.permissions.has_perm_or_admin so UI and backend
    permission checks share a single authoritative source of truth.
    """
    if not user or not user.is_authenticated:
        return False
    from accounts.permissions import has_perm_or_admin
    return has_perm_or_admin(user, perm_codename)


@register.filter(name='can_access_module')
def can_access_module_filter(user, module_key):
    """
    Template filter to check top-level module access:
    Usage: {% if request.user|can_access_module:'purchases' %}
    Delegates to accounts.permissions.can_user_access_module for UI/backend parity.
    """
    if not user or not user.is_authenticated:
        return False
    from accounts.permissions import can_user_access_module
    return can_user_access_module(user, module_key)


@register.filter(name='is_super_admin')
def is_super_admin_filter(user):
    """
    Template filter to check whether user is SuperAdmin:
    Usage: {% if request.user|is_super_admin %}
    """
    if not user or not user.is_authenticated:
        return False
    return getattr(user, 'is_super_admin', False) or user.is_superuser


@register.filter(name='is_manager')
def is_manager_filter(user):
    """
    Template filter to check if user has manager role or is super admin:
    Usage: {% if request.user|is_manager %}
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or getattr(user, 'is_super_admin', False):
        return True
    if getattr(user, 'role', None):
        return getattr(user.role, 'is_manager_role', False)
    return False


@register.simple_tag(takes_context=True)
def get_admin_dashboard_metrics(context):
    """
    Computes real-time KPIs and recent activity for the Django Admin Dashboard.
    Restricted to superusers / superadmin role so non-superadmin staff users cannot
    view unscoped global financial volumes or liquidity.
    """
    from accounts.models import User
    from contacts.models import Contact
    from catalog.models import Product
    from inventory.models import Warehouse
    from sales.models import SalesOrder
    from purchases.models import PurchaseOrder
    from treasury.models import Vault
    from activities.models import Visit
    from django.db.models import Sum, Q
    from django.utils import timezone
    from decimal import Decimal

    request = context.get('request')
    user = getattr(request, 'user', None) or context.get('user')
    is_super = bool(
        user and getattr(user, 'is_authenticated', False)
        and (getattr(user, 'is_superuser', False) or getattr(user, 'is_super_admin', False))
    )
    if not is_super:
        return {
            'restricted': True,
            'users': {'total': 0, 'active': 0, 'reps': 0, 'managers': 0},
            'contacts': {'total': 0, 'customers': 0, 'suppliers': 0},
            'catalog': {'total': 0, 'sellable': 0, 'warehouses': 0},
            'visits': {'total': 0, 'today': 0, 'pending': 0, 'approved': 0},
            'sales': {'total_orders': 0, 'pending': 0, 'volume': Decimal('0.00')},
            'purchases': {'total_orders': 0, 'pending': 0, 'volume': Decimal('0.00')},
            'treasury': {'vaults': 0, 'liquidity': Decimal('0.00')},
            'approvals': {'total_pending': 0, 'visits': 0, 'sales': 0, 'purchases': 0},
            'recent_visits': [],
            'recent_sales': [],
        }

    today = timezone.localdate()

    # 1. Users & Team
    total_users = User.objects.count()
    active_users = User.objects.filter(is_active=True).count()
    reps_count = User.objects.filter(role__is_rep=True).count()
    managers_count = User.objects.filter(
        Q(role__is_area_manager=True) | Q(role__is_sub_area_manager=True) | Q(role__is_super=True)
    ).count()

    # 2. Contacts
    total_contacts = Contact.objects.count()
    customers_count = Contact.objects.filter(is_customer=True).count()
    suppliers_count = Contact.objects.filter(is_supplier=True).count()

    # 3. Products & Stock
    total_products = Product.objects.count()
    sellable_products = Product.objects.filter(sellable=True, is_active=True).count()
    total_warehouses = Warehouse.objects.filter(is_active=True).count()

    # 4. Visits
    total_visits = Visit.objects.count()
    today_visits = Visit.objects.filter(date=today).count()
    pending_visits = Visit.objects.filter(approval_status='pending').count()
    approved_visits = Visit.objects.filter(approval_status='approved').count()

    # 5. Sales
    sales_qs = SalesOrder.objects.all()
    total_sales_orders = sales_qs.count()
    pending_sales = sales_qs.filter(status__in=['pending', 'manager_approval']).count()
    total_sales_volume = sales_qs.exclude(status='cancelled').aggregate(s=Sum('grand_total'))['s'] or Decimal('0.00')

    # 6. Purchases
    po_qs = PurchaseOrder.objects.all()
    total_po_orders = po_qs.count()
    pending_po = po_qs.filter(status='pending').count()
    total_po_volume = po_qs.exclude(status='cancelled').aggregate(s=Sum('grand_total'))['s'] or Decimal('0.00')

    # 7. Treasury
    total_vaults = Vault.objects.filter(is_active=True).count()
    total_liquidity = Vault.objects.filter(is_active=True).aggregate(s=Sum('current_balance'))['s'] or Decimal('0.00')

    # 8. Approvals & Pending Total
    total_pending_approvals = pending_visits + pending_sales + pending_po

    # 9. Recent Activity (only queries actually rendered in templates/admin/index.html)
    recent_visits = list(Visit.objects.select_related('contact', 'owner', 'template').order_by('-id')[:6])
    recent_sales = list(SalesOrder.objects.select_related('customer', 'created_by').order_by('-id')[:6])

    return {
        'restricted': False,
        'users': {
            'total': total_users,
            'active': active_users,
            'reps': reps_count,
            'managers': managers_count,
        },
        'contacts': {
            'total': total_contacts,
            'customers': customers_count,
            'suppliers': suppliers_count,
        },
        'catalog': {
            'total': total_products,
            'sellable': sellable_products,
            'warehouses': total_warehouses,
        },
        'visits': {
            'total': total_visits,
            'today': today_visits,
            'pending': pending_visits,
            'approved': approved_visits,
        },
        'sales': {
            'total_orders': total_sales_orders,
            'pending': pending_sales,
            'volume': total_sales_volume,
        },
        'purchases': {
            'total_orders': total_po_orders,
            'pending': pending_po,
            'volume': total_po_volume,
        },
        'treasury': {
            'vaults': total_vaults,
            'liquidity': total_liquidity,
        },
        'approvals': {
            'total_pending': total_pending_approvals,
            'visits': pending_visits,
            'sales': pending_sales,
            'purchases': pending_po,
        },
        'recent_visits': recent_visits,
        'recent_sales': recent_sales,
    }


@register.simple_tag
def get_erp_attachments(obj):
    """Returns ERPAttachment queryset for any model instance."""
    if not obj or not getattr(obj, 'pk', None):
        return []
    from django.contrib.contenttypes.models import ContentType
    from master_data.models import ERPAttachment
    ct = ContentType.objects.get_for_model(obj.__class__)
    return ERPAttachment.objects.filter(content_type=ct, object_id=obj.pk).select_related('uploaded_by')


_NAV_URL_MAP = {
    # Top-level items
    'home': ('', 'home'),
    'notifications_inbox': ('', 'notifications'),
    'agenda': ('', 'agenda'),
    'agenda_root': ('', 'agenda'),
    'agenda_todo_add': ('', 'agenda'),
    'agenda_todo_toggle': ('', 'agenda'),
    'agenda_todo_delete': ('', 'agenda'),
    'contacts_list': ('', 'contacts'),
    'contact_create': ('', 'contacts'),
    'contacts_export': ('', 'contacts'),
    'contacts_import': ('', 'contacts'),
    'contacts_import_template': ('', 'contacts'),
    'contact_detail': ('', 'contacts'),
    'contact_detail_overview': ('', 'contacts'),
    'contact_edit': ('', 'contacts'),
    'contact_delete': ('', 'contacts'),
    'contact_update_status': ('', 'contacts'),
    'approvals_hub': ('', 'approvals'),
    'approvals_hub_root': ('', 'approvals'),

    # Catalog
    'products_list': ('submenu-catalog', 'products'),
    'product_create': ('submenu-catalog', 'products'),
    'products_export': ('submenu-catalog', 'products'),
    'product_import': ('submenu-catalog', 'products'),
    'product_import_template': ('submenu-catalog', 'products'),
    'product_detail': ('submenu-catalog', 'products'),
    'product_edit': ('submenu-catalog', 'products'),
    'product_delete': ('submenu-catalog', 'products'),
    'categories_list': ('submenu-catalog', 'categories'),
    'categories_export': ('submenu-catalog', 'categories'),
    'category_edit': ('submenu-catalog', 'categories'),
    'category_delete': ('submenu-catalog', 'categories'),
    'product_categories_alias': ('submenu-catalog', 'categories'),

    # Activities
    'planned_visits_list': ('submenu-activities', 'planned_visits'),
    'planned_visit_add_item': ('submenu-activities', 'planned_visits'),
    'planned_visits_bulk_add': ('submenu-activities', 'planned_visits'),
    'planned_visits_export': ('submenu-activities', 'planned_visits'),
    'planned_visit_item_delete': ('submenu-activities', 'planned_visits'),
    'planned_visit_item_execute': ('submenu-activities', 'planned_visits'),
    'plan_action': ('submenu-activities', 'planned_visits'),
    'plan_action_alias': ('submenu-activities', 'planned_visits'),
    'visits_list': ('submenu-activities', 'visits'),
    'visit_create': ('submenu-activities', 'visits'),
    'visits_export': ('submenu-activities', 'visits'),
    'visit_detail': ('submenu-activities', 'visits'),
    'visit_edit': ('submenu-activities', 'visits'),
    'visit_delete': ('submenu-activities', 'visits'),
    'visit_update_answers': ('submenu-activities', 'visits'),
    'visit_action': ('submenu-activities', 'visits'),
    'agreements_list': ('submenu-activities', 'agreements'),
    'agreements_bulk_status': ('submenu-activities', 'agreements'),
    'agreement_create': ('submenu-activities', 'agreements'),
    'agreements_export': ('submenu-activities', 'agreements'),
    'agreement_detail': ('submenu-activities', 'agreements'),
    'agreement_edit': ('submenu-activities', 'agreements'),
    'agreement_delete': ('submenu-activities', 'agreements'),
    'agreement_action': ('submenu-activities', 'agreements'),

    # Sales
    'sales_orders_list': ('submenu-sales', 'sales_orders'),
    'sales_orders_export': ('submenu-sales', 'sales_orders'),
    'sales_order_create': ('submenu-sales', 'sales_orders'),
    'sales_order_detail': ('submenu-sales', 'sales_orders'),
    'sales_order_pdf': ('submenu-sales', 'sales_orders'),
    'sales_order_edit': ('submenu-sales', 'sales_orders'),
    'sales_order_delete': ('submenu-sales', 'sales_orders'),
    'sales_order_action': ('submenu-sales', 'sales_orders'),
    'sales_order_update_payment_status': ('submenu-sales', 'sales_orders'),
    'sales_return_orders_list': ('submenu-sales', 'sales_returns'),
    'sales_return_orders_export': ('submenu-sales', 'sales_returns'),
    'sales_return_order_create': ('submenu-sales', 'sales_returns'),
    'sales_return_order_detail': ('submenu-sales', 'sales_returns'),
    'sales_return_order_delete': ('submenu-sales', 'sales_returns'),
    'sales_return_order_action': ('submenu-sales', 'sales_returns'),
    'sales_return_order_print': ('submenu-sales', 'sales_returns'),
    'sales_return_order_pdf': ('submenu-sales', 'sales_returns'),
    'sales_return_orders_alias': ('submenu-sales', 'sales_returns'),
    'sales_return_order_create_alias': ('submenu-sales', 'sales_returns'),
    'sales_return_orders_export_alias': ('submenu-sales', 'sales_returns'),
    'sales_return_order_detail_alias': ('submenu-sales', 'sales_returns'),
    'sales_return_order_action_alias': ('submenu-sales', 'sales_returns'),
    'sales_return_order_print_alias': ('submenu-sales', 'sales_returns'),
    'collections_list': ('submenu-sales', 'collections'),
    'collections_export': ('submenu-sales', 'collections'),
    'collection_create': ('submenu-sales', 'collections'),
    'accounting_customers_list': ('submenu-sales', 'accounting_customers'),
    'accounting_customers_export': ('submenu-sales', 'accounting_customers'),
    'accounting_customers_root_alias': ('submenu-sales', 'accounting_customers'),
    'sales_customers_list': ('submenu-sales', 'accounting_customers'),
    'sales_customer_create': ('submenu-sales', 'accounting_customers'),
    'sales_customer_detail': ('submenu-sales', 'accounting_customers'),
    'customer_statement_pdf': ('submenu-sales', 'accounting_customers'),
    'sales_customer_edit': ('submenu-sales', 'accounting_customers'),
    'customer_transactions_list': ('submenu-sales', 'customer_transactions'),
    'customer_transactions_export': ('submenu-sales', 'customer_transactions'),
    'customer_transactions_root_alias': ('submenu-sales', 'customer_transactions'),

    # Purchases & Vendor Ledger
    'purchase_orders_list': ('submenu-purchases', 'purchase_orders'),
    'purchase_order_create': ('submenu-purchases', 'purchase_orders'),
    'purchase_orders_export': ('submenu-purchases', 'purchase_orders'),
    'purchase_order_detail': ('submenu-purchases', 'purchase_orders'),
    'purchase_order_edit': ('submenu-purchases', 'purchase_orders'),
    'purchase_order_delete': ('submenu-purchases', 'purchase_orders'),
    'purchase_order_update_payment_status': ('submenu-purchases', 'purchase_orders'),
    'purchase_order_split': ('submenu-purchases', 'purchase_orders'),
    'purchase_order_action': ('submenu-purchases', 'purchase_orders'),
    'purchase_order_print': ('submenu-purchases', 'purchase_orders'),
    'purchase_order_pdf': ('submenu-purchases', 'purchase_orders'),
    'purchase_return_orders_list': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_create': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_orders_export': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_detail': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_delete': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_action': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_print': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_pdf': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_orders_alias': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_create_alias': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_orders_export_alias': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_detail_alias': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_action_alias': ('submenu-purchases', 'purchase_returns'),
    'purchase_return_order_print_alias': ('submenu-purchases', 'purchase_returns'),
    'vendor_payments_list': ('submenu-purchases', 'vendor_payments'),
    'vendor_payments_export': ('submenu-purchases', 'vendor_payments'),
    'vendor_payment_create': ('submenu-purchases', 'vendor_payments'),
    'vendor_payments_alias': ('submenu-purchases', 'vendor_payments'),
    'vendor_payment_create_alias': ('submenu-purchases', 'vendor_payments'),
    'accounting_vendors_list': ('submenu-purchases', 'accounting_vendors'),
    'accounting_vendors_export': ('submenu-purchases', 'accounting_vendors'),
    'accounting_vendors_alias': ('submenu-purchases', 'accounting_vendors'),
    'vendor_statement_pdf': ('submenu-purchases', 'accounting_vendors'),
    'vendor_transactions_list': ('submenu-purchases', 'vendor_transactions'),
    'vendor_transactions_export': ('submenu-purchases', 'vendor_transactions'),
    'vendor_transactions_alias': ('submenu-purchases', 'vendor_transactions'),

    # Inventory
    'inventory_stock_list': ('submenu-inventory', 'inventory_stock'),
    'inventory_stock_export': ('submenu-inventory', 'inventory_stock'),
    'warehouses_list': ('submenu-inventory', 'warehouses'),
    'warehouses_export': ('submenu-inventory', 'warehouses'),
    'warehouse_create': ('submenu-inventory', 'warehouses'),
    'warehouse_edit': ('submenu-inventory', 'warehouses'),
    'warehouse_delete': ('submenu-inventory', 'warehouses'),
    'inventory_memos_list': ('submenu-inventory', 'inventory_memos'),
    'inventory_memos_export': ('submenu-inventory', 'inventory_memos'),
    'inventory_memo_create': ('submenu-inventory', 'inventory_memos'),
    'inventory_memo_detail': ('submenu-inventory', 'inventory_memos'),
    'product_transfers_list': ('submenu-inventory', 'inventory_memos'),
    'product_transfers_export': ('submenu-inventory', 'inventory_memos'),
    'product_transfer_create': ('submenu-inventory', 'inventory_memos'),
    'product_transfer_detail': ('submenu-inventory', 'inventory_memos'),
    'product_transfer_action': ('submenu-inventory', 'inventory_memos'),

    # Treasury
    'vaults_list': ('submenu-treasury', 'vaults'),
    'vaults_export': ('submenu-treasury', 'vaults'),
    'vault_detail': ('submenu-treasury', 'vaults'),
    'vault_create': ('submenu-treasury', 'vaults'),
    'vault_edit': ('submenu-treasury', 'vaults'),
    'vault_delete': ('submenu-treasury', 'vaults'),
    'vault_transactions_list': ('submenu-treasury', 'vault_transactions'),
    'vault_transactions_export': ('submenu-treasury', 'vault_transactions'),
    'vault_transaction_reverse': ('submenu-treasury', 'vault_transactions'),
    'vault_transfer': ('submenu-treasury', 'vault_transactions'),
    'vault_deposit': ('submenu-treasury', 'vault_transactions'),
    'vault_withdraw': ('submenu-treasury', 'vault_transactions'),

    # Performance & Reports (unified under الأداء والتقارير sidebar entry)
    'performance_root': ('', 'reports_hub'),
    'performance_overview': ('', 'reports_hub'),
    'performance_overview_export': ('', 'reports_hub'),
    'performance_overview_accounts_api': ('', 'reports_hub'),
    'performance_overview_unsuccessful_visits_api': ('', 'reports_hub'),
    'performance_contacts_search_api': ('', 'reports_hub'),

    # Reports (consolidated top-level Reports Hub + Dynamic Report Runner)
    'reports_hub': ('', 'reports_hub'),
    'reports_contacts_search_api': ('', 'reports_hub'),
    'report_detail': ('', 'reports_hub'),
    'report_export': ('', 'reports_hub'),

    # Settings (6 logical hubs)
    # Hub 1: Users & Permissions
    'users_list': ('submenu-settings', 'settings_users_hub'),
    'users_list_root_alias': ('submenu-settings', 'settings_users_hub'),
    'users_settings': ('submenu-settings', 'settings_users_hub'),
    'user_create': ('submenu-settings', 'settings_users_hub'),
    'user_create_root_alias': ('submenu-settings', 'settings_users_hub'),
    'user_create_page': ('submenu-settings', 'settings_users_hub'),
    'user_create_page_root_alias': ('submenu-settings', 'settings_users_hub'),
    'user_detail': ('submenu-settings', 'settings_users_hub'),
    'user_detail_root_alias': ('submenu-settings', 'settings_users_hub'),
    'user_edit': ('submenu-settings', 'settings_users_hub'),
    'user_edit_root_alias': ('submenu-settings', 'settings_users_hub'),
    'user_reset_password': ('submenu-settings', 'settings_users_hub'),
    'user_reset_password_root_alias': ('submenu-settings', 'settings_users_hub'),
    'user_toggle_status': ('submenu-settings', 'settings_users_hub'),
    'user_toggle_status_root_alias': ('submenu-settings', 'settings_users_hub'),
    'user_delete': ('submenu-settings', 'settings_users_hub'),
    'user_delete_root_alias': ('submenu-settings', 'settings_users_hub'),
    'user_toggle_bypass_location': ('submenu-settings', 'settings_users_hub'),
    'user_toggle_bypass_location_root_alias': ('submenu-settings', 'settings_users_hub'),
    'users_export': ('submenu-settings', 'settings_users_hub'),
    'roles_list': ('submenu-settings', 'settings_users_hub'),
    'roles_list_root_alias': ('submenu-settings', 'settings_users_hub'),
    'role_create': ('submenu-settings', 'settings_users_hub'),
    'role_edit': ('submenu-settings', 'settings_users_hub'),
    'role_duplicate': ('submenu-settings', 'settings_users_hub'),
    'role_delete': ('submenu-settings', 'settings_users_hub'),
    # Hub 2: Visits & Field Operations
    'visit_templates_list': ('submenu-settings', 'settings_field_hub'),
    'visit_template_create': ('submenu-settings', 'settings_field_hub'),
    'visit_template_edit': ('submenu-settings', 'settings_field_hub'),
    'visit_template_preview': ('submenu-settings', 'settings_field_hub'),
    'visit_template_delete': ('submenu-settings', 'settings_field_hub'),
    'visit_template_toggle_status': ('submenu-settings', 'settings_field_hub'),
    'template_question_add': ('submenu-settings', 'settings_field_hub'),
    'template_question_edit': ('submenu-settings', 'settings_field_hub'),
    'template_question_delete': ('submenu-settings', 'settings_field_hub'),
    'template_questions_reorder': ('submenu-settings', 'settings_field_hub'),
    'location_settings': ('submenu-settings', 'settings_field_hub'),
    'agreements_settings': ('submenu-settings', 'settings_field_hub'),
    'agreement_type_create': ('submenu-settings', 'settings_field_hub'),
    'agreement_type_edit': ('submenu-settings', 'settings_field_hub'),
    'agreement_type_delete': ('submenu-settings', 'settings_field_hub'),
    # Hub 3: Areas & Bricks
    'areas_settings': ('submenu-settings', 'areas_settings'),
    'area_create': ('submenu-settings', 'areas_settings'),
    'area_edit': ('submenu-settings', 'areas_settings'),
    'area_delete': ('submenu-settings', 'areas_settings'),
    # Hub 4: Company & Operations (Branding, Sales, Purchases, Inventory, Contact Classifications)
    'branding_settings': ('submenu-settings', 'settings_company_hub'),
    'sales_settings': ('submenu-settings', 'settings_company_hub'),
    'purchase_settings': ('submenu-settings', 'settings_company_hub'),
    'inventory_settings': ('submenu-settings', 'settings_company_hub'),
    'contact_classifications_settings': ('submenu-settings', 'settings_company_hub'),
    'contact_classification_create': ('submenu-settings', 'settings_company_hub'),
    'contact_classification_edit': ('submenu-settings', 'settings_company_hub'),
    'contact_classification_toggle': ('submenu-settings', 'settings_company_hub'),
    'contact_classification_reorder': ('submenu-settings', 'settings_company_hub'),
    'contact_classification_delete': ('submenu-settings', 'settings_company_hub'),
    # Hub 5: Reports & Report Groups
    'report_groups_settings': ('submenu-settings', 'report_groups_settings'),
    'report_group_create': ('submenu-settings', 'report_groups_settings'),
    'report_group_edit': ('submenu-settings', 'report_groups_settings'),
    'report_group_toggle': ('submenu-settings', 'report_groups_settings'),
    'report_group_reorder': ('submenu-settings', 'report_groups_settings'),
    'report_group_delete': ('submenu-settings', 'report_groups_settings'),
    'reports_settings_list': ('submenu-settings', 'report_groups_settings'),
    'reports_settings_create': ('submenu-settings', 'report_groups_settings'),
    'reports_settings_edit': ('submenu-settings', 'report_groups_settings'),
    'reports_settings_toggle': ('submenu-settings', 'report_groups_settings'),
    'reports_settings_delete': ('submenu-settings', 'report_groups_settings'),
    # Hub 6: System & Audit
    'audit_logs_list': ('submenu-settings', 'settings_system_hub'),
    'audit_logs_export': ('submenu-settings', 'settings_system_hub'),
    'audit_log_detail': ('submenu-settings', 'settings_system_hub'),
    'r2_storage_settings': ('submenu-settings', 'settings_system_hub'),
    'backups_settings': ('submenu-settings', 'settings_system_hub'),
    'hr_settings': ('submenu-settings', 'settings_hr_hub'),
    'accounting_settings': ('submenu-settings', 'settings_accounting_hub'),
    # HR (الموارد البشرية)
    'hr_dashboard': ('submenu-hr', 'hr_dashboard'),
    'hr_employees_list': ('submenu-hr', 'hr_employees'),
    'hr_employee_create': ('submenu-hr', 'hr_employees'),
    'hr_employee_edit': ('submenu-hr', 'hr_employees'),
    'hr_employee_detail': ('submenu-hr', 'hr_employees'),
    'hr_my_profile': ('submenu-hr', 'hr_my_profile'),
    'hr_leaves_list': ('submenu-hr', 'hr_leaves'),
    'hr_leave_create': ('submenu-hr', 'hr_leaves'),
    'hr_leave_edit': ('submenu-hr', 'hr_leaves'),
    'hr_attendance_list': ('submenu-hr', 'hr_attendance'),
    'hr_meetings_list': ('submenu-hr', 'hr_meetings'),
    'hr_meeting_create': ('submenu-hr', 'hr_meetings'),
    'hr_meeting_detail': ('submenu-hr', 'hr_meetings'),
    'hr_meeting_edit': ('submenu-hr', 'hr_meetings'),
    'hr_advances_list': ('submenu-hr', 'hr_advances'),
    'hr_advance_create': ('submenu-hr', 'hr_advances'),
    'hr_adjustments_list': ('submenu-hr', 'hr_adjustments'),
    'hr_adjustment_create': ('submenu-hr', 'hr_adjustments'),
    'hr_adjustment_edit': ('submenu-hr', 'hr_adjustments'),
    'hr_targets_list': ('submenu-hr', 'hr_targets'),
    'hr_target_rule_create': ('submenu-hr', 'hr_targets'),
    'hr_target_rule_edit': ('submenu-hr', 'hr_targets'),
    'hr_company_lists': ('submenu-hr', 'hr_company_lists'),
    'hr_policy_item_create': ('submenu-hr', 'hr_company_lists'),
    'hr_policy_item_edit': ('submenu-hr', 'hr_company_lists'),
    'hr_policy_category_create': ('submenu-hr', 'hr_company_lists'),
    'hr_policy_category_edit': ('submenu-hr', 'hr_company_lists'),
    'hr_policy_categories': ('submenu-hr', 'hr_company_lists'),
    'hr_employees_bulk_schedule': ('submenu-hr', 'hr_employees'),
    'hr_leaves_balances': ('submenu-hr', 'hr_leaves'),
    'hr_payroll_list': ('submenu-hr', 'hr_payroll'),
    'hr_payroll_generate': ('submenu-hr', 'hr_payroll'),
    'hr_payroll_detail': ('submenu-hr', 'hr_payroll'),
    'hr_payroll_entry_payslip': ('submenu-hr', 'hr_payroll'),
    'hr_settings': ('submenu-settings', 'settings_hr_hub'),
    'hr_settings_item_create': ('submenu-settings', 'settings_hr_hub'),
    'hr_settings_item_edit': ('submenu-settings', 'settings_hr_hub'),
    # Accounting & Finance (الحسابات والمصروفات)
    'accounting_dashboard': ('submenu-accounting', 'accounting_dashboard'),
    'accounting_expenses_list': ('submenu-accounting', 'accounting_expenses'),
    'accounting_expense_create': ('submenu-accounting', 'accounting_expenses'),
    'accounting_expense_edit': ('submenu-accounting', 'accounting_expenses'),
    'accounting_supplier_statement': ('submenu-accounting', 'accounting_expenses'),
    'accounting_statements': ('submenu-accounting', 'accounting_statements'),
    'accounting_accounts_list': ('submenu-accounting', 'accounting_accounts'),
    'accounting_account_create': ('submenu-accounting', 'accounting_accounts'),
    'accounting_account_edit': ('submenu-accounting', 'accounting_accounts'),
    'accounting_journals_list': ('submenu-accounting', 'accounting_journals'),
    'accounting_journal_create': ('submenu-accounting', 'accounting_journals'),
    'accounting_journal_detail': ('submenu-accounting', 'accounting_journals'),
    'accounting_journal_edit': ('submenu-accounting', 'accounting_journals'),
    'accounting_periods_list': ('submenu-accounting', 'accounting_periods'),
    'accounting_settings': ('submenu-settings', 'settings_accounting_hub'),
    'accounting_expense_type_create': ('submenu-settings', 'settings_accounting_hub'),
    'accounting_expense_type_edit': ('submenu-settings', 'settings_accounting_hub'),
    # Missing edit/copy routes
    'plan_edit': ('submenu-activities', 'planned_visits'),
    'plan_copy': ('submenu-activities', 'planned_visits'),
    'collection_edit': ('submenu-sales', 'collections'),
    'vendor_payment_edit': ('submenu-purchases', 'vendor_payments'),
    'sales_order_edit': ('submenu-sales', 'sales_orders'),
    'sales_return_order_edit': ('submenu-sales', 'sales_returns'),
    'purchase_return_order_edit': ('submenu-purchases', 'purchase_returns'),
    'product_transfer_edit': ('submenu-inventory', 'inventory_memos'),
}

# Ordered longest-prefix-first fallback when resolver_match is absent (e.g. unit tests)
_NAV_PATH_PREFIXES = [
    ('/hr/dashboard', ('submenu-hr', 'hr_dashboard')),
    ('/hr/my-profile', ('submenu-hr', 'hr_my_profile')),
    ('/hr/employees', ('submenu-hr', 'hr_employees')),
    ('/hr/leaves', ('submenu-hr', 'hr_leaves')),
    ('/hr/attendance', ('submenu-hr', 'hr_attendance')),
    ('/hr/meetings', ('submenu-hr', 'hr_meetings')),
    ('/hr/advances', ('submenu-hr', 'hr_advances')),
    ('/hr/adjustments', ('submenu-hr', 'hr_adjustments')),
    ('/hr/targets', ('submenu-hr', 'hr_targets')),
    ('/hr/company-lists', ('submenu-hr', 'hr_company_lists')),
    ('/hr/payroll', ('submenu-hr', 'hr_payroll')),
    ('/finance/dashboard', ('submenu-accounting', 'accounting_dashboard')),
    ('/finance/expenses', ('submenu-accounting', 'accounting_expenses')),
    ('/finance/statements', ('submenu-accounting', 'accounting_statements')),
    ('/finance/accounts', ('submenu-accounting', 'accounting_accounts')),
    ('/finance/journals', ('submenu-accounting', 'accounting_journals')),
    ('/finance/periods', ('submenu-accounting', 'accounting_periods')),
    ('/settings/hr', ('submenu-settings', 'settings_hr_hub')),
    ('/settings/accounting', ('submenu-settings', 'settings_accounting_hub')),
    ('/settings/visits/templates', ('submenu-settings', 'settings_field_hub')),
    ('/activities/settings/visits/templates', ('submenu-settings', 'settings_field_hub')),
    ('/settings/location', ('submenu-settings', 'settings_field_hub')),
    ('/settings/agreements', ('submenu-settings', 'settings_field_hub')),
    ('/settings/areas', ('submenu-settings', 'areas_settings')),
    ('/settings/branding', ('submenu-settings', 'settings_company_hub')),
    ('/settings/sales', ('submenu-settings', 'settings_company_hub')),
    ('/settings/purchase', ('submenu-settings', 'settings_company_hub')),
    ('/settings/inventory', ('submenu-settings', 'settings_company_hub')),
    ('/settings/contact-classifications', ('submenu-settings', 'settings_company_hub')),
    ('/settings/report-groups', ('submenu-settings', 'report_groups_settings')),
    ('/settings/reports', ('submenu-settings', 'report_groups_settings')),
    ('/settings/audit-logs', ('submenu-settings', 'settings_system_hub')),
    ('/settings/storage', ('submenu-settings', 'settings_system_hub')),
    ('/settings/roles', ('submenu-settings', 'settings_users_hub')),
    ('/settings/users', ('submenu-settings', 'settings_users_hub')),
    ('/auth/audit-logs', ('submenu-settings', 'settings_system_hub')),
    ('/auth/roles', ('submenu-settings', 'settings_users_hub')),
    ('/auth/users', ('submenu-settings', 'settings_users_hub')),
    ('/audit-logs', ('submenu-settings', 'settings_system_hub')),
    ('/roles', ('submenu-settings', 'settings_users_hub')),
    ('/users', ('submenu-settings', 'settings_users_hub')),
    ('/reports', ('', 'reports_hub')),
    ('/performance', ('', 'reports_hub')),
    ('/activities/planned-visits', ('submenu-activities', 'planned_visits')),
    ('/planned-visits', ('submenu-activities', 'planned_visits')),
    ('/activities/agreements', ('submenu-activities', 'agreements')),
    ('/agreements', ('submenu-activities', 'agreements')),
    ('/activities/visits', ('submenu-activities', 'visits')),
    ('/visits', ('submenu-activities', 'visits')),
    ('/sales/customer-transactions', ('submenu-sales', 'customer_transactions')),
    ('/accounting/customer-transactions', ('submenu-sales', 'customer_transactions')),
    ('/sales/customers/accounts', ('submenu-sales', 'accounting_customers')),
    ('/sales/accounting/customers', ('submenu-sales', 'accounting_customers')),
    ('/accounting/customers', ('submenu-sales', 'accounting_customers')),
    ('/sales/customers', ('submenu-sales', 'accounting_customers')),
    ('/sales/collections', ('submenu-sales', 'collections')),
    ('/sales-return-orders', ('submenu-sales', 'sales_returns')),
    ('/sales/returns', ('submenu-sales', 'sales_returns')),
    ('/sales', ('submenu-sales', 'sales_orders')),
    ('/treasury/vendor-transactions', ('submenu-purchases', 'vendor_transactions')),
    ('/accounting/vendor-transactions', ('submenu-purchases', 'vendor_transactions')),
    ('/treasury/vendors', ('submenu-purchases', 'accounting_vendors')),
    ('/accounting/vendors', ('submenu-purchases', 'accounting_vendors')),
    ('/treasury/payments', ('submenu-purchases', 'vendor_payments')),
    ('/vendor-payments', ('submenu-purchases', 'vendor_payments')),
    ('/purchase-return-orders', ('submenu-purchases', 'purchase_returns')),
    ('/purchases/returns', ('submenu-purchases', 'purchase_returns')),
    ('/purchase-orders', ('submenu-purchases', 'purchase_orders')),
    ('/purchases', ('submenu-purchases', 'purchase_orders')),
    ('/inventory/warehouses', ('submenu-inventory', 'warehouses')),
    ('/inventory/transfers', ('submenu-inventory', 'inventory_memos')),
    ('/inventory/memos', ('submenu-inventory', 'inventory_memos')),
    ('/inventory', ('submenu-inventory', 'inventory_stock')),
    ('/treasury/vault-transactions', ('submenu-treasury', 'vault_transactions')),
    ('/treasury/transfer', ('submenu-treasury', 'vault_transactions')),
    ('/treasury/deposit', ('submenu-treasury', 'vault_transactions')),
    ('/treasury/withdraw', ('submenu-treasury', 'vault_transactions')),
    ('/treasury/vaults', ('submenu-treasury', 'vaults')),
    ('/product-categories', ('submenu-catalog', 'categories')),
    ('/products/categories', ('submenu-catalog', 'categories')),
    ('/catalog/categories', ('submenu-catalog', 'categories')),
    ('/products', ('submenu-catalog', 'products')),
    ('/catalog', ('submenu-catalog', 'products')),
    ('/contacts', ('', 'contacts')),
    ('/agenda', ('', 'agenda')),
    ('/home', ('', 'home')),
]


@register.simple_tag(takes_context=True)
def resolve_active_nav(context):
    """
    Deterministically resolve active sidebar section and link item from Django's
    URL resolver_match (or ordered longest-prefix path fallback). Eliminates all
    ambiguous substring collisions (e.g. 'visits', 'agreements', 'sales').
    """
    request = context.get('request')
    if not request:
        return {'section': '', 'item': ''}

    resolver_match = getattr(request, 'resolver_match', None)
    url_name = getattr(resolver_match, 'url_name', '') or ''
    if url_name in _NAV_URL_MAP:
        section, item = _NAV_URL_MAP[url_name]
        return {'section': section, 'item': item}

    path = getattr(request, 'path', '') or '/'
    normalized = '/' + path.strip('/') if path.strip('/') else '/'
    if normalized == '/':
        return {'section': '', 'item': 'home'}

    for prefix, (section, item) in _NAV_PATH_PREFIXES:
        if normalized == prefix or normalized.startswith(prefix + '/'):
            return {'section': section, 'item': item}

    return {'section': '', 'item': ''}


@register.simple_tag(takes_context=True)
def resolve_breadcrumbs(context):
    """Resolve centralized, permission-safe breadcrumb trail for the current request."""
    from master_data.breadcrumbs import build_breadcrumbs
    return build_breadcrumbs(context)





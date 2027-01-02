import json
import datetime
import urllib.request
import urllib.parse
from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.db.models import Sum, Count, Q, Avg, ProtectedError
from django.http import JsonResponse, HttpResponse
from django.utils import timezone
from purchases.models import PurchaseOrder
from treasury.models import VendorAccount, Vault, VendorPayment
from catalog.models import Product
from contacts.models import Contact
from sales.models import SalesOrder, SalesReturnOrder, Collection, CustomerAccount
from activities.models import Visit, AgreementType
from accounts.permissions import (
    require_permission, has_perm_or_admin, get_scoped_queryset,
    is_manager_or_higher, is_accountant, is_representative,
    get_user_managed_representatives, is_manager_eligible_for_user
)
from django.contrib.auth import get_user_model
from inventory.models import Warehouse, InventoryStock
from .models import (
    CompanyProfile, LocationSettings, Area, ExpenseType,
    TicketType, ApprovalRequestType,
    SalesSettings, PurchaseSettings, ContactFieldSetting,
)
from .services import SettingsService


def _format_metric_amount(val):
    if not val:
        return '0 جنيه'
    v = float(val)
    sign = '-' if v < 0 else ''
    abs_v = abs(v)
    if abs_v >= 1_000_000:
        return sign + f"{abs_v / 1_000_000:.1f}".rstrip('0').rstrip('.') + "M جنيه"
    if abs_v >= 10_000:
        return sign + f"{abs_v / 1_000:.0f}k جنيه"
    if abs_v >= 1_000:
        return sign + f"{abs_v / 1_000:.1f}".rstrip('0').rstrip('.') + "k جنيه"
    return f"{int(round(v)):,} جنيه"


def _build_geo_sunburst_tree(rows, gov_key, brick_key, legacy_parent_key, legacy_area_key, max_parents=8, max_children=10, is_int=False):
    """
    Build a clean 2-ring ECharts Sunburst hierarchy strictly reflecting
    Governorate (inner ring) -> Brick (outer ring), supporting both normalized
    (area=Governorate, brick=Subarea) and legacy (area=Subarea) contact records
    without duplicate governorates or empty child levels.
    """
    tree = {}
    for item in rows:
        raw_val = item['val'] or 0
        val = int(raw_val) if is_int else float(raw_val)
        if val <= 0:
            continue

        gov_name = (
            item.get(legacy_parent_key)
            or item.get(gov_key)
            or item.get(legacy_area_key)
        )
        if not gov_name:
            continue

        brick_name = item.get(brick_key)
        if not brick_name and item.get(legacy_parent_key):
            brick_name = item.get(legacy_area_key)

        node = tree.setdefault(gov_name, {'name': gov_name, 'children_map': {}, 'direct_val': 0})
        if brick_name and brick_name != gov_name:
            node['children_map'][brick_name] = node['children_map'].get(brick_name, 0) + val
        else:
            node['direct_val'] += val

    def _node_total(n):
        return sum(n['children_map'].values()) + n['direct_val']

    result = []
    for node in sorted(tree.values(), key=_node_total, reverse=True)[:max_parents]:
        children = [
            {'name': b_name, 'value': round(b_val, 2) if not is_int else int(b_val)}
            for b_name, b_val in sorted(node['children_map'].items(), key=lambda kv: kv[1], reverse=True)[:max_children]
        ]
        if children:
            if node['direct_val'] > 0:
                children.append({
                    'name': 'بدون خط محدد',
                    'value': round(node['direct_val'], 2) if not is_int else int(node['direct_val']),
                })
            result.append({'name': node['name'], 'children': children})
        elif node['direct_val'] > 0:
            result.append({
                'name': node['name'],
                'value': round(node['direct_val'], 2) if not is_int else int(node['direct_val']),
            })
    return result


def _build_area_sunburst(queryset, amount_field='grand_total', is_count=False):
    base = queryset.filter(Q(customer__area__isnull=False) | Q(customer__brick__isnull=False)).values(
        'customer__area__name',
        'customer__area__parent__name',
        'customer__brick__name',
        'customer__brick__parent__name',
    )
    qs = base.annotate(val=Count('id') if is_count else Sum(amount_field)).order_by('-val')
    return _build_geo_sunburst_tree(
        qs,
        gov_key='customer__brick__parent__name',
        brick_key='customer__brick__name',
        legacy_parent_key='customer__area__parent__name',
        legacy_area_key='customer__area__name',
        max_parents=8,
        max_children=10,
        is_int=is_count,
    )


def _build_visits_sunburst(queryset):
    qs = queryset.filter(Q(contact__area__isnull=False) | Q(contact__brick__isnull=False)).values(
        'contact__area__name',
        'contact__area__parent__name',
        'contact__brick__name',
        'contact__brick__parent__name',
    ).annotate(val=Count('id')).order_by('-val')
    return _build_geo_sunburst_tree(
        qs,
        gov_key='contact__brick__parent__name',
        brick_key='contact__brick__name',
        legacy_parent_key='contact__area__parent__name',
        legacy_area_key='contact__area__name',
        max_parents=8,
        max_children=10,
        is_int=True,
    )


def _build_reps_sunburst_pair(base_qs, due_metrics_map=None):
    """
    Build BOTH 2-ring ECharts Sunbursts (current_balance & overdue_balance) grouped by
    Representative -> Area in a single lightweight .values() pass + 1 M2M lookup.
    """
    rows = list(
        base_qs.values(
            'id',
            'customer_id',
            'current_balance',
            'overdue_balance',
            'customer__created_by__name',
            'customer__created_by__username',
            'customer__brick__name',
            'customer__area__name',
        )
    )
    if not rows:
        return [], []

    cust_ids = [r['customer_id'] for r in rows]
    team_rep_map = {}
    through_model = Contact.assigned_team.through
    for i in range(0, len(cust_ids), 900):
        chunk = cust_ids[i:i + 900]
        for tr in (
            through_model.objects.filter(contact_id__in=chunk)
            .select_related('user')
            .values('contact_id', 'user__name', 'user__username')
            .order_by('id')
        ):
            cid = tr['contact_id']
            if cid not in team_rep_map:
                team_rep_map[cid] = tr['user__name'] or tr['user__username']

    bal_tree = {}
    ovd_tree = {}
    for r in rows:
        cid = r['customer_id']
        m = due_metrics_map.get(r['id']) if due_metrics_map else None
        bal = float((m['effective_balance'] if m else r['current_balance']) or 0)
        ovd = float((m['overdue_balance'] if m else r['overdue_balance']) or 0)
        if bal <= 0 and ovd <= 0:
            continue

        rep_name = (
            team_rep_map.get(cid)
            or r['customer__created_by__name']
            or r['customer__created_by__username']
            or 'غير معين لمندوب'
        )
        area_name = r['customer__brick__name'] or r['customer__area__name'] or 'منطقة عامة'

        if bal > 0:
            node = bal_tree.setdefault(rep_name, {'name': rep_name, 'children_map': {}})
            node['children_map'][area_name] = node['children_map'].get(area_name, 0.0) + bal

        if ovd > 0:
            node = ovd_tree.setdefault(rep_name, {'name': rep_name, 'children_map': {}})
            node['children_map'][area_name] = node['children_map'].get(area_name, 0.0) + ovd

    def _finalize(tree):
        out = []
        for node in sorted(tree.values(), key=lambda n: sum(n['children_map'].values()), reverse=True)[:8]:
            children = [
                {'name': a_name, 'value': round(a_val, 2)}
                for a_name, a_val in sorted(node['children_map'].items(), key=lambda kv: kv[1], reverse=True)[:8]
            ]
            out.append({'name': node['name'], 'children': children})
        return out

    return _finalize(bal_tree), _finalize(ovd_tree)


def _build_reps_sunburst(amount_field='current_balance', user=None, base_qs=None):
    """Backward-compatible wrapper for single-field rep sunburst."""
    if base_qs is None:
        base_qs = CustomerAccount.objects.all()
        if user:
            base_qs = get_scoped_queryset(base_qs, user, 'customeraccount')
    bal, ovd = _build_reps_sunburst_pair(base_qs)
    return bal if amount_field == 'current_balance' else ovd


def _get_dashboard_visible_modules(user):
    from accounts.permissions import has_perm_or_admin
    mods = []
    if has_perm_or_admin(user, ['sales:orders/list', 'sales:orders/view', 'sales:collections/list']):
        mods.append('sales')
    if has_perm_or_admin(user, ['activities:visits/list', 'activities:visits/view']):
        mods.append('activities')
    if has_perm_or_admin(user, ['purchases:orders/list', 'purchases:orders/view']):
        mods.append('purchases')
    if has_perm_or_admin(user, ['contacts:contacts/list', 'contacts:contacts/view']):
        mods.append('contacts')
    return mods or ['contacts']


def _get_dashboard_scoped_geo_querysets(user):
    """
    Resolve permitted governorates and bricks as the union across all dashboard modules
    visible to `user`, so a restrictive scope on one module never blocks legitimate filters
    on another authorized module.
    """
    from accounts.scope_service import ScopeResolutionService
    mods = _get_dashboard_visible_modules(user)
    gov_ids = set()
    brick_ids = set()
    for m in mods:
        gov_ids.update(ScopeResolutionService.get_scoped_choices(user, 'governorates', m).values_list('id', flat=True))
        brick_ids.update(ScopeResolutionService.get_scoped_choices(user, 'bricks', m).values_list('id', flat=True))
    govs_qs = Area.objects.filter(id__in=gov_ids, parent__isnull=True).order_by('name')
    bricks_qs = Area.objects.filter(id__in=brick_ids, parent__isnull=False).select_related('parent').order_by('name')
    return govs_qs, bricks_qs


@login_required
def dashboard_search_areas_api(request):
    from master_data.search_utils import filter_by_arabic_search
    q = (request.GET.get('q') or '').strip()
    qs, _ = _get_dashboard_scoped_geo_querysets(request.user)
    if q:
        qs = filter_by_arabic_search(qs, ['name', 'name_en', 'code'], q)
    results = [{'id': a.id, 'name': a.name, 'code': a.code or ''} for a in qs[:50]]
    return JsonResponse({'results': results})


@login_required
def dashboard_search_bricks_api(request):
    from master_data.filter_utils import parse_multi_int
    from master_data.search_utils import filter_by_arabic_search
    q = (request.GET.get('q') or '').strip()
    _, qs = _get_dashboard_scoped_geo_querysets(request.user)
    main_area_ids = parse_multi_int(request.GET, 'main_area', 'area', 'area_id', 'governorate')
    if main_area_ids:
        qs = qs.filter(parent_id__in=main_area_ids)
    if q:
        qs = filter_by_arabic_search(qs, ['name', 'name_en', 'code', 'parent__name'], q)
    results = [
        {'id': b.id, 'name': b.name, 'parent_id': b.parent_id, 'parent_name': b.parent.name if b.parent else ''}
        for b in qs[:60]
    ]
    return JsonResponse({'results': results})


@login_required
def home_view(request):
    """
    Unified Permission-Controlled & Data-Scope-Aware Home Dashboard:
    - Strictly governed by backend module permissions and ScopeResolutionService
      (zero hardcoded role-name authorization checks).
    - Visit KPIs and sunburst charts strictly use canonical completed-visit rules.
    - Supports scoped Smart Area/Brick multi-select filters, unified Date Range, and Rep selector.
    """
    user = request.user
    UserModel = get_user_model()
    from accounts.scope_service import ScopeResolutionService
    from accounts.permissions import is_accountant, is_manager_or_higher, has_perm_or_admin
    from master_data.filter_utils import (
        parse_multi_int,
        build_contact_area_q,
        build_contact_brick_q,
    )
    from reports.visit_analytics import COMPLETED_VISIT_Q, PLANNED_INCOMPLETE_Q

    is_super = getattr(user, 'is_super_admin', False) or user.is_superuser
    user_act_scope = 'all' if is_super else ScopeResolutionService.get_user_scope(user, 'activities', 'view')
    user_sales_scope = 'all' if is_super else ScopeResolutionService.get_user_scope(user, 'sales', 'view')
    user_contacts_scope = 'all' if is_super else ScopeResolutionService.get_user_scope(user, 'contacts', 'view')
    user_accounts_scope = 'all' if is_super else ScopeResolutionService.get_user_scope(user, 'accounts', 'view')

    # Scope-driven capability flags (never hardcoded role checks)
    can_select_team_reps = is_super or user_accounts_scope in ('area', 'all')
    can_view_cross_rep_charts = is_super or user_sales_scope in ('area', 'all')
    can_view_leads_card = is_super or user_contacts_scope in ('area', 'all')

    # Backward-compatible display booleans for legacy template/test contexts only
    is_acct = not is_super and is_accountant(user)
    is_mgr = not is_super and not is_acct and (is_manager_or_higher(user) or user_act_scope in ['area', 'all'] or user_sales_scope in ['area', 'all'])
    is_rep = not is_super and not is_mgr and not is_acct

    # Strict backend module permissions
    can_view_sales = has_perm_or_admin(user, ['sales:orders/list', 'sales:orders/view'])
    can_view_sales_returns = has_perm_or_admin(user, ['sales:returns/list', 'sales:returns/view'])
    can_view_collections = has_perm_or_admin(user, ['sales:collections/list'])
    can_view_customer_acc = has_perm_or_admin(user, ['sales:customers/accounting'])
    can_view_purchases = has_perm_or_admin(user, ['purchases:orders/list', 'purchases:orders/view'])
    can_view_treasury_payments = has_perm_or_admin(user, ['treasury:payments/list'])
    can_view_treasury_vaults = has_perm_or_admin(user, ['treasury:vaults/view'])
    can_view_treasury_vendors = has_perm_or_admin(user, ['treasury:vendors/accounting'])
    can_view_contacts = has_perm_or_admin(user, ['contacts:contacts/list', 'contacts:contacts/view'])
    can_view_inventory = has_perm_or_admin(user, ['inventory:stocks/view', 'inventory:warehouses/manage'])
    can_view_activities = has_perm_or_admin(user, ['activities:visits/list', 'activities:visits/view'])

    # Scope-governed representative selection
    eligible_reps = []
    selected_rep = None
    if can_select_team_reps:
        if is_super:
            eligible_reps = list(UserModel.objects.filter(is_active=True).filter(
                Q(role__is_rep=True) | Q(assigned_warehouses__isnull=False) | Q(assigned_vaults__isnull=False)
            ).distinct().select_related('role').order_by('name'))
        else:
            eligible_reps = list(ScopeResolutionService.get_user_managed_subordinates(user, 'sales').filter(
                is_active=True
            ).exclude(id=user.id).select_related('role').order_by('name'))

        eligible_rep_ids = {r.id for r in eligible_reps}
        selected_rep_id = request.GET.get('rep_id', '').strip()
        if selected_rep_id and selected_rep_id.isdigit():
            rid = int(selected_rep_id)
            target_user = UserModel.objects.filter(id=rid, is_active=True).first()
            if target_user and (is_super or rid in eligible_rep_ids or ScopeResolutionService.is_manager_eligible_for_user(user, target_user)):
                selected_rep = target_user
            elif target_user:
                selected_rep = None
                messages.warning(request, "لا تملك صلاحية استعراض بيانات هذا المندوب، تم الرجوع لإحصائيات الفريق.")

    # Multi-module scoped Area / Brick filters
    visible_mods = _get_dashboard_visible_modules(user)
    can_filter_area_brick = is_super or any(
        ScopeResolutionService.get_user_scope(user, m, 'view') in ('brick', 'area', 'all')
        for m in visible_mods
    )
    if can_filter_area_brick:
        auth_govs_qs, auth_bricks_qs = _get_dashboard_scoped_geo_querysets(user)
        auth_gov_ids = set(auth_govs_qs.values_list('id', flat=True))
        auth_brick_parent_map = dict(auth_bricks_qs.values_list('id', 'parent_id'))
        raw_area_ids = parse_multi_int(request.GET, 'main_area', 'area_id', 'governorate', 'area')
        raw_brick_ids = parse_multi_int(request.GET, 'brick', 'subarea', 'brick_id')
        main_area_ids = [aid for aid in raw_area_ids if aid in auth_gov_ids]
        brick_ids = [
            bid for bid in raw_brick_ids
            if bid in auth_brick_parent_map and (not main_area_ids or auth_brick_parent_map[bid] in main_area_ids)
        ]
        selected_main_areas_chips = list(Area.objects.filter(id__in=main_area_ids).values('id', 'name')) if main_area_ids else []
        selected_bricks_chips = (
            [
                {'id': b.id, 'name': b.name, 'parent_id': b.parent_id, 'parent_name': b.parent.name if b.parent else ''}
                for b in Area.objects.filter(id__in=brick_ids).select_related('parent')
            ]
            if brick_ids else []
        )
    else:
        main_area_ids, brick_ids, selected_main_areas_chips, selected_bricks_chips = [], [], [], []

    from master_data.date_filter_utils import resolve_date_range
    start_date, end_date, active_preset, start_date_str, end_date_str = resolve_date_range(
        request, default_preset='this_month'
    )
    if start_date and end_date:
        display_range = f"{start_date.strftime('%d/%m/%Y')} – {end_date.strftime('%d/%m/%Y')}"
    elif start_date:
        display_range = f"من {start_date.strftime('%d/%m/%Y')}"
    elif end_date:
        display_range = f"حتى {end_date.strftime('%d/%m/%Y')}"
    else:
        display_range = "كل الوقت"

    # Querysets strictly gated by BOTH module permissions and data scope
    so_qs = (
        get_scoped_queryset(SalesOrder.objects.exclude(status='cancelled'), user, 'salesorder')
        if can_view_sales else SalesOrder.objects.none()
    )
    ro_qs = (
        get_scoped_queryset(SalesReturnOrder.objects.exclude(status='cancelled'), user, 'salesreturnorder')
        if can_view_sales_returns else SalesReturnOrder.objects.none()
    )
    col_qs = (
        get_scoped_queryset(Collection.objects.filter(is_reversed=False), user, 'collection')
        if can_view_collections else Collection.objects.none()
    )
    vis_qs = (
        get_scoped_queryset(Visit.objects.all(), user, 'visit')
        if can_view_activities else Visit.objects.none()
    )
    cont_qs = (
        get_scoped_queryset(Contact.objects.filter(is_customer=True).exclude(status='inactive'), user, 'contact')
        if can_view_contacts else Contact.objects.none()
    )
    all_contacts_scoped = (
        get_scoped_queryset(Contact.objects.exclude(status='inactive'), user, 'contact')
        if can_view_contacts else Contact.objects.none()
    )
    cust_acc_qs = (
        get_scoped_queryset(CustomerAccount.objects.all(), user, 'customeraccount')
        if can_view_customer_acc else CustomerAccount.objects.none()
    )
    po_qs = (
        get_scoped_queryset(PurchaseOrder.objects.all(), user, 'purchaseorder')
        if can_view_purchases else PurchaseOrder.objects.none()
    )
    vendor_payments_qs = (
        get_scoped_queryset(VendorPayment.objects.filter(is_reversed=False), user, 'vendorpayment')
        if can_view_treasury_payments else VendorPayment.objects.none()
    )

    if selected_rep:
        if can_view_sales:
            so_qs = so_qs.filter(created_by=selected_rep)
        if can_view_sales_returns:
            ro_qs = ro_qs.filter(created_by=selected_rep)
        if can_view_collections:
            col_qs = col_qs.filter(created_by=selected_rep)
        if can_view_activities:
            vis_qs = vis_qs.filter(owner=selected_rep)
        if can_view_contacts:
            cont_qs = cont_qs.filter(Q(created_by=selected_rep) | Q(assigned_team=selected_rep)).distinct()
            all_contacts_scoped = all_contacts_scoped.filter(Q(created_by=selected_rep) | Q(assigned_team=selected_rep)).distinct()
        if can_view_customer_acc:
            cust_acc_qs = cust_acc_qs.filter(
                Q(customer__created_by=selected_rep)
                | Q(customer__assigned_team=selected_rep)
                | Q(customer__sales_orders__created_by=selected_rep)
            ).distinct()
        if can_view_purchases:
            po_qs = po_qs.filter(created_by=selected_rep)
        if can_view_treasury_payments:
            vendor_payments_qs = vendor_payments_qs.filter(created_by=selected_rep)

    # Apply validated Area & Brick filters
    if main_area_ids:
        so_qs = so_qs.filter(build_contact_area_q(main_area_ids, prefix='customer'))
        ro_qs = ro_qs.filter(build_contact_area_q(main_area_ids, prefix='customer'))
        col_qs = col_qs.filter(build_contact_area_q(main_area_ids, prefix='customer'))
        vis_qs = vis_qs.filter(build_contact_area_q(main_area_ids, prefix='contact'))
        cont_qs = cont_qs.filter(build_contact_area_q(main_area_ids, prefix=''))
        all_contacts_scoped = all_contacts_scoped.filter(build_contact_area_q(main_area_ids, prefix=''))
        cust_acc_qs = cust_acc_qs.filter(build_contact_area_q(main_area_ids, prefix='customer'))
        po_qs = po_qs.filter(build_contact_area_q(main_area_ids, prefix='supplier'))
        vendor_payments_qs = vendor_payments_qs.filter(build_contact_area_q(main_area_ids, prefix='supplier'))
    if brick_ids:
        so_qs = so_qs.filter(build_contact_brick_q(brick_ids, prefix='customer'))
        ro_qs = ro_qs.filter(build_contact_brick_q(brick_ids, prefix='customer'))
        col_qs = col_qs.filter(build_contact_brick_q(brick_ids, prefix='customer'))
        vis_qs = vis_qs.filter(build_contact_brick_q(brick_ids, prefix='contact'))
        cont_qs = cont_qs.filter(build_contact_brick_q(brick_ids, prefix=''))
        all_contacts_scoped = all_contacts_scoped.filter(build_contact_brick_q(brick_ids, prefix=''))
        cust_acc_qs = cust_acc_qs.filter(build_contact_brick_q(brick_ids, prefix='customer'))
        po_qs = po_qs.filter(build_contact_brick_q(brick_ids, prefix='supplier'))
        vendor_payments_qs = vendor_payments_qs.filter(build_contact_brick_q(brick_ids, prefix='supplier'))

    so_base_qs = so_qs
    ro_base_qs = ro_qs

    if start_date and end_date:
        so_qs = so_qs.filter(order_date__range=(start_date, end_date))
        so_deliv_qs = so_base_qs.filter(status__in=['delivered', 'invoiced']).filter(
            Q(delivery_date__range=(start_date, end_date))
            | Q(delivery_date__isnull=True, order_date__range=(start_date, end_date))
        )
        ro_qs = ro_qs.filter(order_date__range=(start_date, end_date))
        ro_acc_qs = ro_base_qs.filter(status__in=['settled', 'delivered', 'approved']).filter(
            Q(settled_at__date__range=(start_date, end_date))
            | Q(settled_at__isnull=True, order_date__range=(start_date, end_date))
        )
        col_qs = col_qs.filter(collection_date__range=(start_date, end_date))
        vis_qs = vis_qs.filter(date__range=(start_date, end_date))
        cont_qs = cont_qs.filter(created_at__date__range=(start_date, end_date))
        po_period_qs = po_qs.filter(order_date__range=(start_date, end_date))
        vendor_payments_qs = vendor_payments_qs.filter(payment_date__range=(start_date, end_date))
    else:
        so_deliv_qs = so_base_qs.filter(status__in=['delivered', 'invoiced'])
        ro_acc_qs = ro_base_qs.filter(status__in=['settled', 'delivered', 'approved'])
        po_period_qs = po_qs

    # Canonical completed visits queryset for all dashboard visit metrics & charts
    vis_completed_qs = vis_qs.filter(COMPLETED_VISIT_Q)

    # Unified Permission-Driven KPI Cards
    kpi_cards = []

    if can_view_sales:
        so_created = so_qs.exclude(status__in=['cancelled', 'rejected']).aggregate(total=Sum('grand_total'), count=Count('id'))
        so_deliv = so_deliv_qs.aggregate(total=Sum('grand_total'), count=Count('id'))
        so_proc = so_qs.filter(status__in=['pending', 'manager_approval', 'preparing']).aggregate(total=Sum('grand_total'), count=Count('id'))
        kpi_cards.extend([
            {'id': 'pos_created_stats', 'title': 'الطلبات المنشأة', 'amount': _format_metric_amount(so_created['total']), 'subtitle': f"{so_created['count']} طلب"},
            {'id': 'pos_delivered_stats', 'title': 'الطلبات المسلمة', 'amount': _format_metric_amount(so_deliv['total']), 'subtitle': f"{so_deliv['count']} طلب"},
            {'id': 'pos_pipeline_stats', 'title': 'الطلبات تحت التشغيل', 'amount': _format_metric_amount(so_proc['total']), 'subtitle': f"{so_proc['count']} طلب"},
        ])
    else:
        so_deliv = {'total': Decimal('0.00'), 'count': 0}

    if can_view_sales_returns:
        ro_created = ro_qs.exclude(status__in=['cancelled', 'rejected']).aggregate(total=Sum('grand_total'), count=Count('id'))
        ro_acc = ro_acc_qs.aggregate(total=Sum('grand_total'), count=Count('id'))
        kpi_cards.extend([
            {'id': 'ros_created_stats', 'title': 'المرتجعات المنشأة', 'amount': _format_metric_amount(ro_created['total']), 'subtitle': f"{ro_created['count']} مرتجع"},
            {'id': 'ros_picked_stats', 'title': 'المرتجعات المقبولة', 'amount': _format_metric_amount(ro_acc['total']), 'subtitle': f"{ro_acc['count']} مرتجع"},
        ])
    else:
        ro_acc = {'total': Decimal('0.00'), 'count': 0}

    if can_view_sales:
        net_sales = max(Decimal('0.00'), (so_deliv['total'] or Decimal('0.00')) - (ro_acc['total'] or Decimal('0.00')))
        kpi_cards.append({'id': 'net_sales_stats', 'title': 'صافي المبيعات', 'amount': _format_metric_amount(net_sales), 'subtitle': ''})

    if can_view_collections:
        flat_col_qs = Collection.objects.filter(id__in=col_qs.values('id'))
        colls = flat_col_qs.aggregate(total=Sum('amount'), count=Count('id'))
        kpi_cards.append({'id': 'collections_collected_stats', 'title': 'التحصيلات', 'amount': _format_metric_amount(colls['total']), 'subtitle': f"{colls['count']} تحصيل"})

    if can_view_purchases:
        po_active = po_period_qs.exclude(status__in=['cancelled', 'rejected'])
        po_created = po_active.aggregate(total=Sum('grand_total'), count=Count('id'))
        kpi_cards.append({'id': 'po_total_stats', 'title': 'إجمالي المشتريات', 'amount': _format_metric_amount(po_created['total']), 'subtitle': f"{po_created['count']} أمر شراء"})
        if can_view_treasury_payments:
            flat_vp_qs = VendorPayment.objects.filter(id__in=vendor_payments_qs.values('id'))
            vendor_paid_agg = flat_vp_qs.aggregate(total=Sum('amount'), count=Count('id'))
            total_vendor_paid = vendor_paid_agg['total'] or Decimal('0.00')
            kpi_cards.append({'id': 'po_paid_stats', 'title': 'المدفوع للموردين', 'amount': _format_metric_amount(total_vendor_paid), 'subtitle': f"{vendor_paid_agg['count']} دفعة"})

    if can_view_contacts:
        new_customers_count = cont_qs.count()
        cont_counts = all_contacts_scoped.filter(is_customer=True).aggregate(
            customers_count=Count('id', filter=Q(status='customer'), distinct=True),
            leads_count=Count('id', filter=Q(status='lead'), distinct=True),
        )
        customers_count = cont_counts['customers_count'] or 0
        leads_count = cont_counts['leads_count'] or 0
        kpi_cards.extend([
            {'id': 'customers_count_stats', 'title': 'العملاء المعتمدين', 'amount': f"{customers_count}", 'subtitle': 'حساب نشط'},
            {'id': 'merchants_to_customers_stats', 'title': 'الحسابات الجديدة بالفترة', 'amount': f"{new_customers_count}", 'subtitle': 'عملاء ومحتملون'},
        ])
        if can_view_leads_card:
            kpi_cards.append({'id': 'leads_count_stats', 'title': 'العملاء المحتملين (Leads)', 'amount': f"{leads_count}", 'subtitle': 'قيد المتابعة'})

    cust_due_metrics_map = None
    if can_view_customer_acc:
        from sales.services import CustomerAccountService
        cust_acc_objs = list(
            CustomerAccount.objects.filter(id__in=cust_acc_qs.values('id'))
            .only('id', 'customer_id', 'current_balance', 'overdue_balance', 'due_this_month_balance')
        )
        cust_due_metrics_map = CustomerAccountService.compute_accounts_due_metrics(cust_acc_objs)
        total_balance = sum(
            (m['effective_balance'] for m in cust_due_metrics_map.values() if m['effective_balance'] > Decimal('0.00')),
            Decimal('0.00'),
        )
        accounts_count = sum(1 for m in cust_due_metrics_map.values() if m['effective_balance'] > Decimal('0.00'))
        total_overdue = sum(
            (m['overdue_balance'] for m in cust_due_metrics_map.values() if m['overdue_balance'] > Decimal('0.00')),
            Decimal('0.00'),
        )
        total_due_this_month = sum(
            (m['due_this_month_balance'] for m in cust_due_metrics_map.values() if m['due_this_month_balance'] > Decimal('0.00')),
            Decimal('0.00'),
        )
        kpi_cards.extend([
            {'id': 'acc_stats_balance', 'title': 'إجمالي رصيد العملاء', 'amount': _format_metric_amount(total_balance), 'subtitle': f"{accounts_count} حساب"},
            {'id': 'acc_stats_overdue', 'title': 'المديونية المتأخرة للعملاء', 'amount': _format_metric_amount(total_overdue), 'subtitle': 'متأخر السداد'},
            {'id': 'acc_stats_due_this_month', 'title': 'واجب السداد الشهر الحالي', 'amount': _format_metric_amount(total_due_this_month), 'subtitle': 'مستحق هذا الشهر'},
        ])

    if can_view_treasury_vaults:
        scoped_vaults = get_scoped_queryset(Vault.objects.filter(is_active=True), user, 'vault')
        if main_area_ids:
            scoped_vaults = scoped_vaults.filter(Q(area_id__in=main_area_ids) | Q(area__parent_id__in=main_area_ids))
        if brick_ids:
            scoped_vaults = scoped_vaults.filter(area_id__in=brick_ids)
        if selected_rep:
            scoped_vaults = scoped_vaults.filter(assigned_user=selected_rep)
        v_agg = Vault.objects.filter(id__in=scoped_vaults.values('id')).aggregate(total=Sum('current_balance'), cnt=Count('id'))
        vaults_total = v_agg['total'] or Decimal('0.00')
        kpi_cards.append({'id': 'vaults_total_stats', 'title': 'إجمالي أرصدة الخزن', 'amount': _format_metric_amount(vaults_total), 'subtitle': f"{v_agg['cnt'] or 0} خزنة وحساب"})

    if can_view_treasury_vendors:
        from treasury.services import TreasuryService
        scoped_vendors = get_scoped_queryset(VendorAccount.objects.all(), user, 'vendoraccount')
        if main_area_ids:
            scoped_vendors = scoped_vendors.filter(build_contact_area_q(main_area_ids, prefix='supplier'))
        if brick_ids:
            scoped_vendors = scoped_vendors.filter(build_contact_brick_q(brick_ids, prefix='supplier'))
        v_acc_objs = list(
            VendorAccount.objects.filter(id__in=scoped_vendors.values('id'))
            .only('id', 'supplier_id', 'current_balance', 'overdue_balance')
        )
        vendor_due_map = TreasuryService.compute_vendor_due_metrics(v_acc_objs)
        vendors_total = sum((m['effective_balance'] for m in vendor_due_map.values()), Decimal('0.00'))
        vendors_cnt = len(v_acc_objs)
        kpi_cards.append({'id': 'vendors_total_stats', 'title': 'إجمالي مستحقات الموردين', 'amount': _format_metric_amount(vendors_total), 'subtitle': f"{vendors_cnt} مورد"})

    if can_view_inventory:
        scoped_whs = get_scoped_queryset(Warehouse.objects.filter(is_active=True), user, 'warehouse')
        if selected_rep:
            scoped_whs = scoped_whs.filter(assigned_user=selected_rep)
        from django.db.models import ExpressionWrapper, F, DecimalField as DField
        rep_stock_qty = InventoryStock.objects.filter(warehouse__in=scoped_whs).aggregate(
            total=Sum(ExpressionWrapper(F('qty_on_hand') - F('qty_reserved'), output_field=DField(max_digits=14, decimal_places=2)))
        )['total'] or Decimal('0.00')
        kpi_cards.append({'id': 'rep_stock_stats', 'title': 'كمية المخزون المتاح', 'amount': f"{rep_stock_qty:,.0f} قطعة", 'subtitle': f"{scoped_whs.count()} مخزن"})

    if can_view_activities:
        vis_agg = vis_qs.aggregate(
            lead_done=Count('id', filter=COMPLETED_VISIT_Q & Q(contact__status='lead'), distinct=True),
            cust_done=Count('id', filter=COMPLETED_VISIT_Q & Q(contact__status='customer'), distinct=True),
            planned_inc=Count('id', filter=PLANNED_INCOMPLETE_Q, distinct=True),
        )
        visits_lead_count = vis_agg['lead_done'] or 0
        visits_cust_count = vis_agg['cust_done'] or 0
        planned_inc_count = vis_agg['planned_inc'] or 0
        kpi_cards.extend([
            {
                'id': 'visits_created_lead_stats',
                'title': 'زيارات العملاء المحتملين (مكتملة)',
                'amount': f"{visits_lead_count}",
                'subtitle': 'زيارات منتهية',
            },
            {
                'id': 'visits_created_customer_stats',
                'title': 'زيارات العملاء الحاليين (مكتملة)',
                'amount': f"{visits_cust_count}",
                'subtitle': f"مخططة غير مكتملة: {planned_inc_count}" if planned_inc_count else 'زيارات منتهية',
            },
        ])

    # Recent orders strictly gated by permission & annotated to avoid N+1
    recent_sales = (
        so_qs.select_related('customer').order_by('-order_date', '-id')[:5]
        if can_view_sales else SalesOrder.objects.none()
    )
    recent_purchases = (
        PurchaseOrder.with_payment_totals(po_qs.select_related('supplier').order_by('-order_date', '-id'))[:5]
        if can_view_purchases else PurchaseOrder.objects.none()
    )

    # Build Permission-Controlled Charts (zero data computed or serialized for hidden charts)
    charts_dict = {}
    available_chart_keys = []

    if can_view_collections:
        charts_dict['collections_by_area'] = _build_area_sunburst(col_qs, amount_field='amount')
        available_chart_keys.append('collections_by_area')

    if can_view_activities:
        charts_dict['visits_by_area'] = _build_visits_sunburst(vis_completed_qs)
        available_chart_keys.append('visits_by_area')

    if can_view_sales:
        charts_dict['orders_created_by_area'] = _build_area_sunburst(so_qs, amount_field='grand_total')
        available_chart_keys.append('orders_created_by_area')
        charts_dict['orders_delivered_by_area'] = _build_area_sunburst(so_deliv_qs, amount_field='grand_total')
        available_chart_keys.append('orders_delivered_by_area')

    if can_view_customer_acc and can_view_cross_rep_charts:
        reps_bal, reps_ovd = _build_reps_sunburst_pair(cust_acc_qs, due_metrics_map=cust_due_metrics_map)
        charts_dict['reps_balance'] = reps_bal
        charts_dict['reps_overdue'] = reps_ovd
        available_chart_keys.extend(['reps_balance', 'reps_overdue'])

    charts_json = json.dumps(charts_dict, ensure_ascii=False)

    context = {
        'display_range': display_range,
        'start_date_str': start_date_str,
        'end_date_str': end_date_str,
        'period': active_preset,
        'kpi_cards': kpi_cards,
        'charts_json': charts_json,
        'available_charts': available_chart_keys,
        'is_super': is_super,
        'is_mgr': is_mgr,
        'is_acct': is_acct,
        'is_rep': is_rep,
        'can_view_sales': can_view_sales,
        'can_view_purchases': can_view_purchases,
        'can_view_collections': can_view_collections,
        'can_view_activities': can_view_activities,
        'can_view_customer_acc': can_view_customer_acc,
        'can_filter_area_brick': can_filter_area_brick,
        'selected_main_areas': selected_main_areas_chips,
        'selected_bricks': selected_bricks_chips,
        'eligible_reps': eligible_reps,
        'selected_rep': selected_rep,
        'recent_sales': recent_sales,
        'recent_purchases': recent_purchases,
    }
    return render(request, 'dashboard/home.html', context)


# ==========================================
# 1. COMPANY BRANDING SETTINGS (/settings/branding)
# ==========================================

@login_required
@require_permission('settings:branding/edit')
def branding_settings_view(request):
    from django.core.exceptions import ValidationError
    from django.db.models import Count, Q
    from hr.models import CompanyBranch, HRSettings
    from master_data.storage import R2StorageError

    def _build_branding_context(prof, f_vals=None):
        branches = list(
            CompanyBranch.objects.filter(is_active=True)
            .annotate(
                active_employees_count=Count(
                    'assigned_employees',
                    filter=Q(assigned_employees__employment_status__in=('active', 'on_leave')),
                )
            )
            .order_by('name')
        )
        hr_cfg = HRSettings.get_settings()
        branches_meta = {
            str(b.pk): {
                'id': b.pk,
                'code': b.code,
                'name': b.name,
                'address': b.address or '',
                'latitude': str(b.latitude) if b.latitude is not None else '',
                'longitude': str(b.longitude) if b.longitude is not None else '',
                'tolerance': str(b.gps_tolerance_meters) if b.gps_tolerance_meters is not None else '',
                'employees_count': b.active_employees_count,
            }
            for b in branches
        }
        sel_branch = prof.default_branch if (prof.default_branch_id and prof.default_branch and prof.default_branch.is_active) else None
        sel_emp_count = branches_meta.get(str(sel_branch.pk), {}).get('employees_count', 0) if sel_branch else 0
        ctx = {
            'profile': prof,
            'branches': branches,
            'branches_meta': branches_meta,
            'selected_branch': sel_branch,
            'selected_branch_employees_count': sel_emp_count,
            'default_attendance_tolerance_m': hr_cfg.default_attendance_gps_tolerance_m or 150,
        }
        if f_vals is not None:
            ctx['form_values'] = f_vals
        return ctx

    profile = SettingsService.get_company_profile()
    if request.method == 'POST':
        try:
            profile = SettingsService.update_company_profile(
                user=request.user,
                data=request.POST,
                files=request.FILES,
                request=request
            )
            messages.success(request, "تم حفظ إعدادات بيانات الشركة وموقع الفرع الافتراضي بنجاح.")
            return redirect('branding_settings')
        except R2StorageError:
            messages.error(request, "خدمة التخزين السحابي (Cloudflare R2) غير متاحة مؤقتاً. لم يتم حفظ الشعار؛ يرجى إعادة المحاولة.")
            return redirect('branding_settings')
        except ValidationError as e:
            msg = e.messages[0] if getattr(e, 'messages', None) else str(e)
            messages.error(request, msg)
            form_values = {
                'company_name': request.POST.get('company_name', ''),
                'commercial_registry': request.POST.get('commercial_registry', ''),
                'tax_id': request.POST.get('tax_id', ''),
                'phone': request.POST.get('phone', ''),
                'address': request.POST.get('address', ''),
                'email': request.POST.get('email', ''),
                'default_branch_id': request.POST.get('default_branch_id', ''),
                'default_branch_address': request.POST.get('default_branch_address', ''),
                'default_branch_lat': request.POST.get('default_branch_lat', ''),
                'default_branch_lng': request.POST.get('default_branch_lng', ''),
                'default_branch_tolerance_m': request.POST.get('default_branch_tolerance_m', ''),
                'default_branch_maps_url': request.POST.get('default_branch_maps_url', ''),
            }
            return render(
                request,
                'settings/branding_settings.html',
                _build_branding_context(profile, f_vals=form_values),
                status=400,
            )

    return render(request, 'settings/branding_settings.html', _build_branding_context(profile))


# ==========================================
# 2. LOCATION SETTINGS (/settings/location)
# ==========================================

@login_required
@require_permission('settings:location/manage')
def location_settings_view(request):
    """Location and GPS verification settings (role bypasses managed via Role Settings)."""
    loc_settings = SettingsService.get_location_settings()

    if request.method == 'POST':
        loc_settings = SettingsService.update_location_settings(
            user=request.user,
            data=request.POST,
            request=request
        )
        messages.success(request, "تم حفظ إعدادات الموقع والزيارات بنجاح.")
        return redirect('location_settings')

    return render(request, 'settings/location_settings.html', {
        'settings': loc_settings,
        'account_types': SettingsService.get_account_type_names(request=request),
        'selected_dup_account_types': list(loc_settings.duplicate_visit_account_types or []),
    })


@require_permission(['settings:location/manage', 'activities:visits/create', 'activities:visits/edit', 'activities:visits/view'])
def geofence_settings_api(request):
    """API endpoint returning geofence settings, matching /api/v1/geofence/settings."""
    loc_settings = SettingsService.get_location_settings()
    return JsonResponse({
        'settings': {
            'tolerance': loc_settings.tolerance,
            'auto_start_location_tracking_service': loc_settings.auto_start_location_tracking_service,
            'auto_set_customer_location_in_visit': loc_settings.auto_set_customer_location_in_visit,
            'max_verified_accuracy': loc_settings.max_verified_accuracy,
            'max_verified_warn_accuracy': loc_settings.max_verified_warn_accuracy,
            'verify_visits': loc_settings.verify_visits,
            'allow_template_distance_override': loc_settings.allow_template_distance_override,
            'verify_unplanned_visit_distance': loc_settings.verify_unplanned_visit_distance,
            'verify_end_visit_distance': loc_settings.verify_end_visit_distance,
            'bypass_reason_mandatory': loc_settings.bypass_reason_mandatory,
            'distance_bypass_requires_approval': loc_settings.distance_bypass_requires_approval,
            'can_user_bypass_creation': loc_settings.can_user_bypass_gps(request.user, 'start_unplanned'),
            'can_user_bypass_starting': loc_settings.can_user_bypass_gps(request.user, 'start_planned'),
            'can_user_bypass_ending': loc_settings.can_user_bypass_gps(request.user, 'end'),
        }
    })


# ==========================================
# 3. AREAS MANAGEMENT (/settings/areas)
# ==========================================

@login_required
@require_permission('settings:areas/manage')
def areas_settings_view(request):
    """
    Geographical areas tree representing Egypt's canonical governorates and subareas:
    Annotates subareas_count, excludes company internal locations, and renders responsive cards.
    """
    governorates = (
        Area.objects.filter(parent__isnull=True, is_company_area=False)
        .annotate(subareas_count=Count('subareas'))
        .prefetch_related('subareas')
        .order_by('code', 'name')
    )
    return render(request, 'settings/areas_settings.html', {'governorates': governorates})


@login_required
@require_permission('settings:areas/manage')
def area_create(request):
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        code = request.POST.get('code', '').strip()
        parent_id = request.POST.get('parent', '')

        if not name or not code:
            messages.error(request, "اسم المنطقة وكود المنطقة حقول إلزامية.")
            return redirect('areas_settings')

        if Area.objects.filter(code__iexact=code).exists():
            messages.error(request, f"كود المنطقة '{code}' مستخدم بالفعل.")
            return redirect('areas_settings')

        parent = None
        area_type = 'governorate'
        if parent_id:
            parent = Area.objects.filter(pk=parent_id).first()
            if parent:
                area_type = 'subarea'

        new_area = Area.objects.create(name=name, code=code, area_type=area_type, parent=parent, is_company_area=False)

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='AREA_CREATED',
            module='settings',
            actor=request.user,
            record_id=new_area.id,
            record_name=new_area.name,
            new_values={'name': new_area.name, 'code': new_area.code, 'type': area_type, 'parent': parent.name if parent else None},
            description=f"إضافة منطقة جديدة: {new_area.name} [{new_area.code}] ({'محافظة' if area_type == 'governorate' else 'منطقة فرعية'})",
            status='SUCCESS',
            request=request,
        )

        messages.success(request, f"تم إضافة المنطقة '{name}' بنجاح.")
        return redirect('areas_settings')

    return redirect('areas_settings')


@login_required
@require_permission('settings:areas/manage')
def area_edit(request, pk):
    area = get_object_or_404(Area, pk=pk)
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        code = request.POST.get('code', '').strip()

        if not name or not code:
            messages.error(request, "الاسم والكود حقول إلزامية.")
            return redirect('areas_settings')

        if Area.objects.filter(code__iexact=code).exclude(pk=area.pk).exists():
            messages.error(request, f"الكود '{code}' مستخدم لمنطقة أخرى.")
            return redirect('areas_settings')

        old_values = {'name': area.name, 'code': area.code}
        area.name = name
        area.code = code
        area.save()

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='AREA_UPDATED',
            module='settings',
            actor=request.user,
            record_id=area.id,
            record_name=area.name,
            previous_values=old_values,
            new_values={'name': area.name, 'code': area.code},
            description=f"تحديث بيانات المنطقة: {area.name} [{area.code}]",
            status='SUCCESS',
            request=request,
        )

        messages.success(request, f"تم تحديث بيانات المنطقة '{area.name}' بنجاح.")
        return redirect('areas_settings')

    return redirect('areas_settings')


@login_required
@require_POST
@require_permission('settings:areas/manage')
def area_delete(request, pk):
    area = get_object_or_404(Area, pk=pk)
    if area.subareas.exists():
        messages.error(request, f"لا يمكن حذف المنطقة '{area.name}' لأنها تحتوي على {area.subareas.count()} منطقة فرعية.")
        return redirect('areas_settings')

    linked_contacts = Contact.objects.filter(Q(area=area) | Q(brick=area)).count()
    linked_warehouses = Warehouse.objects.filter(area=area).count()
    linked_vaults = Vault.objects.filter(area=area).count()
    linked_users = get_user_model().objects.filter(assigned_areas=area).count()
    if linked_contacts or linked_warehouses or linked_vaults or linked_users:
        messages.error(
            request,
            f"لا يمكن حذف المنطقة '{area.name}' لارتباطها بسجلات قائمة "
            f"(عملاء: {linked_contacts}، مخازن: {linked_warehouses}، خزن: {linked_vaults}، مستخدمين: {linked_users})."
        )
        return redirect('areas_settings')

    name = area.name
    code = area.code
    area_id = area.id
    area.delete()

    from accounts.services import AuditLogService
    AuditLogService.log(
        action_type='AREA_DELETED',
        module='settings',
        actor=request.user,
        record_id=area_id,
        record_name=name,
        description=f"حذف المنطقة الجغرافية: {name} [{code}]",
        status='SUCCESS',
        request=request,
    )

    messages.success(request, f"تم حذف المنطقة '{name}' بنجاح.")
    return redirect('areas_settings')


# ==========================================
# 4-6. RETIRED LEGACY SETTINGS (Expenses, Tickets, Approval Request Types)
# Kept as controlled redirects (zero DB/model deletion, zero broken bookmarks).
# ==========================================

def _retired_settings_redirect(request, label: str):
    messages.info(request, f"شاشة إعدادات {label} غير مستخدمة حالياً وتمت إزالتها من قائمة الإعدادات.")
    if request.user.has_permission('settings:branding/edit'):
        return redirect('branding_settings')
    return redirect('home')


@login_required
@require_permission('settings:expenses/manage')
def expenses_settings_view(request):
    return _retired_settings_redirect(request, 'أنواع المصروفات')


@login_required
@require_permission('settings:expenses/manage')
def expense_create(request):
    return _retired_settings_redirect(request, 'أنواع المصروفات')


@login_required
@require_permission('settings:expenses/manage')
def expense_edit(request, pk):
    return _retired_settings_redirect(request, 'أنواع المصروفات')


@login_required
@require_POST
@require_permission('settings:expenses/manage')
def expense_delete(request, pk):
    return _retired_settings_redirect(request, 'أنواع المصروفات')


@login_required
@require_permission('settings:tickets/manage')
def tickets_settings_view(request):
    return _retired_settings_redirect(request, 'أنواع المهام')


@login_required
@require_permission('settings:tickets/manage')
def ticket_create(request):
    return _retired_settings_redirect(request, 'أنواع المهام')


@login_required
@require_permission('settings:tickets/manage')
def ticket_edit(request, pk):
    return _retired_settings_redirect(request, 'أنواع المهام')


@login_required
@require_POST
@require_permission('settings:tickets/manage')
def ticket_delete(request, pk):
    return _retired_settings_redirect(request, 'أنواع المهام')


@login_required
@require_permission('settings:requests/manage')
def requests_settings_view(request):
    return _retired_settings_redirect(request, 'أنواع الطلبات والموافقات')


@login_required
@require_permission('settings:requests/manage')
def request_type_create(request):
    return _retired_settings_redirect(request, 'أنواع الطلبات والموافقات')


@login_required
@require_permission('settings:requests/manage')
def request_type_edit(request, pk):
    return _retired_settings_redirect(request, 'أنواع الطلبات والموافقات')


@login_required
@require_POST
@require_permission('settings:requests/manage')
def request_type_delete(request, pk):
    return _retired_settings_redirect(request, 'أنواع الطلبات والموافقات')


# ==========================================
# 7. AGREEMENT SETTINGS (/settings/agreements)
#    Tab 1: Agreement Types | Tab 2: Position Options | Tab 3: Configurable Fields
# ==========================================

@login_required
@require_permission('settings:agreements/manage')
def agreements_settings_view(request):
    from activities.models import AgreementPositionOption
    active_tab = (request.GET.get('tab') or 'types').strip().lower()
    if active_tab not in ('types', 'positions', 'fields'):
        active_tab = 'types'

    agreements = AgreementType.objects.filter(is_active=True).annotate(
        usage_count=Count('agreements')
    ).order_by('id')
    positions = AgreementPositionOption.objects.annotate(
        usage_count=Count('agreements')
    ).order_by('order', 'id')
    field_settings = SettingsService.get_agreement_field_settings(force_refresh=True, request=request)

    return render(request, 'settings/agreements_settings.html', {
        'active_tab': active_tab,
        'agreements': agreements,
        'positions': positions,
        'field_settings': field_settings,
    })


@login_required
@require_permission('settings:agreements/manage')
def agreement_create(request):
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        if not name:
            messages.error(request, "نوع الاتفاقية حقل إلزامي.")
            return redirect('agreements_settings')

        if AgreementType.objects.filter(name__iexact=name).exists():
            messages.error(request, f"نوع الاتفاقية '{name}' موجود بالفعل.")
            return redirect('agreements_settings')

        obj = AgreementType.objects.create(name=name)
        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SETTINGS_UPDATED',
            module='settings',
            actor=request.user,
            record_id=obj.id,
            record_name=obj.name,
            new_values={'name': obj.name},
            description=f"إضافة نوع اتفاقية: {obj.name}",
            status='SUCCESS',
            request=request,
        )
        messages.success(request, f"تم إضافة نوع الاتفاقية '{name}' بنجاح.")
        return redirect('agreements_settings')

    return redirect('agreements_settings')


@login_required
@require_permission('settings:agreements/manage')
def agreement_edit(request, pk):
    agreement = get_object_or_404(AgreementType, pk=pk)
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        if not name:
            messages.error(request, "نوع الاتفاقية حقل إلزامي.")
            return redirect('agreements_settings')
        if AgreementType.objects.filter(name__iexact=name).exclude(pk=agreement.pk).exists():
            messages.error(request, f"نوع الاتفاقية '{name}' موجود بالفعل.")
            return redirect('agreements_settings')

        prev_name = agreement.name
        agreement.name = name
        agreement.save()
        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SETTINGS_UPDATED',
            module='settings',
            actor=request.user,
            record_id=agreement.id,
            record_name=agreement.name,
            previous_values={'name': prev_name},
            new_values={'name': agreement.name},
            description=f"تحديث نوع الاتفاقية: {prev_name} -> {agreement.name}",
            status='SUCCESS',
            request=request,
        )
        messages.success(request, f"تم تحديث نوع الاتفاقية '{name}' بنجاح.")
        return redirect('agreements_settings')

    return redirect('agreements_settings')


@login_required
@require_POST
@require_permission('settings:agreements/manage')
def agreement_delete(request, pk):
    agreement = get_object_or_404(AgreementType, pk=pk)
    name = agreement.name
    agr_id = agreement.id
    try:
        agreement.delete()
    except ProtectedError:
        messages.error(request, f"لا يمكن حذف نوع الاتفاقية '{name}' لارتباطه باتفاقيات قائمة.")
        return redirect('agreements_settings')

    from accounts.services import AuditLogService
    AuditLogService.log(
        action_type='SETTINGS_UPDATED',
        module='settings',
        actor=request.user,
        record_id=agr_id,
        record_name=name,
        description=f"حذف نوع الاتفاقية: {name}",
        status='SUCCESS',
        request=request,
    )
    messages.success(request, f"تم حذف نوع الاتفاقية '{name}' بنجاح.")
    return redirect('agreements_settings')


@login_required
@require_POST
@require_permission('settings:agreements/manage')
def agreement_position_create(request):
    from django.urls import reverse
    from django.utils.text import slugify
    from activities.models import AgreementPositionOption
    from accounts.services import AuditLogService

    name = (request.POST.get('name') or '').strip()
    if not name:
        messages.error(request, "اسم خيار موقف الاتفاقية مطلوب.")
        return redirect(f"{reverse('agreements_settings')}?tab=positions")
    if AgreementPositionOption.objects.filter(name__iexact=name).exists():
        messages.error(request, f"خيار موقف الاتفاقية '{name}' موجود بالفعل.")
        return redirect(f"{reverse('agreements_settings')}?tab=positions")

    raw_order = (request.POST.get('order') or '').strip()
    try:
        order_val = max(0, int(raw_order)) if raw_order else ((AgreementPositionOption.objects.count() + 1) * 10)
    except ValueError:
        order_val = (AgreementPositionOption.objects.count() + 1) * 10

    base_code = slugify(name, allow_unicode=False).replace('-', '_')[:45] or f"pos_{AgreementPositionOption.objects.count() + 1}"
    code = base_code
    idx = 2
    while AgreementPositionOption.objects.filter(code=code).exists():
        code = f"{base_code[:40]}_{idx}"
        idx += 1

    opt = AgreementPositionOption.objects.create(code=code, name=name, is_active=True, order=order_val)
    AuditLogService.log(
        action_type='SETTINGS_UPDATED',
        module='settings',
        actor=request.user,
        record_id=opt.id,
        record_name=opt.name,
        new_values={'code': opt.code, 'name': opt.name, 'order': opt.order, 'is_active': True},
        description=f"إضافة خيار موقف اتفاقية: {opt.name}",
        status='SUCCESS',
        request=request,
    )
    messages.success(request, f"تم إضافة خيار موقف الاتفاقية '{opt.name}' بنجاح.")
    return redirect(f"{reverse('agreements_settings')}?tab=positions")


@login_required
@require_POST
@require_permission('settings:agreements/manage')
def agreement_position_edit(request, pk):
    from django.urls import reverse
    from activities.models import AgreementPositionOption
    from accounts.services import AuditLogService

    opt = get_object_or_404(AgreementPositionOption, pk=pk)
    name = (request.POST.get('name') or '').strip()
    if not name:
        messages.error(request, "اسم خيار موقف الاتفاقية مطلوب.")
        return redirect(f"{reverse('agreements_settings')}?tab=positions")
    if AgreementPositionOption.objects.filter(name__iexact=name).exclude(pk=opt.pk).exists():
        messages.error(request, f"خيار موقف الاتفاقية '{name}' موجود بالفعل.")
        return redirect(f"{reverse('agreements_settings')}?tab=positions")

    raw_order = (request.POST.get('order') or '').strip()
    prev = {'name': opt.name, 'order': opt.order}
    opt.name = name
    if raw_order:
        try:
            opt.order = max(0, int(raw_order))
        except ValueError:
            pass
    opt.save()
    AuditLogService.log(
        action_type='SETTINGS_UPDATED',
        module='settings',
        actor=request.user,
        record_id=opt.id,
        record_name=opt.name,
        previous_values=prev,
        new_values={'name': opt.name, 'order': opt.order},
        description=f"تحديث خيار موقف الاتفاقية: {prev['name']} -> {opt.name}",
        status='SUCCESS',
        request=request,
    )
    messages.success(request, f"تم تحديث خيار موقف الاتفاقية '{opt.name}' بنجاح.")
    return redirect(f"{reverse('agreements_settings')}?tab=positions")


@login_required
@require_POST
@require_permission('settings:agreements/manage')
def agreement_position_toggle(request, pk):
    from django.urls import reverse
    from activities.models import AgreementPositionOption
    from accounts.services import AuditLogService

    opt = get_object_or_404(AgreementPositionOption, pk=pk)
    prev_state = opt.is_active
    opt.is_active = not opt.is_active
    opt.save(update_fields=['is_active', 'updated_at'])
    AuditLogService.log(
        action_type='SETTINGS_UPDATED',
        module='settings',
        actor=request.user,
        record_id=opt.id,
        record_name=opt.name,
        previous_values={'is_active': prev_state},
        new_values={'is_active': opt.is_active},
        description=f"{'تفعيل' if opt.is_active else 'تعطيل'} خيار موقف الاتفاقية: {opt.name}",
        status='SUCCESS',
        request=request,
    )
    messages.success(request, f"تم {'تفعيل' if opt.is_active else 'تعطيل'} خيار '{opt.name}' بنجاح (مع حفظ الاتفاقيات التاريخية).")
    return redirect(f"{reverse('agreements_settings')}?tab=positions")


@login_required
@require_POST
@require_permission('settings:agreements/manage')
def agreement_position_reorder(request, pk):
    from django.urls import reverse
    from activities.models import AgreementPositionOption
    from accounts.services import AuditLogService

    direction = (request.POST.get('direction') or '').strip().lower()
    items = list(AgreementPositionOption.objects.order_by('order', 'id'))
    idx = next((i for i, x in enumerate(items) if x.pk == pk), None)
    if idx is None or direction not in ('up', 'down'):
        return redirect(f"{reverse('agreements_settings')}?tab=positions")

    swap_idx = idx - 1 if direction == 'up' else idx + 1
    if 0 <= swap_idx < len(items):
        items[idx], items[swap_idx] = items[swap_idx], items[idx]
        for pos, obj in enumerate(items, start=1):
            new_ord = pos * 10
            if obj.order != new_ord:
                obj.order = new_ord
                obj.save(update_fields=['order', 'updated_at'])
        AuditLogService.log(
            action_type='SETTINGS_UPDATED',
            module='settings',
            actor=request.user,
            record_id=pk,
            record_name='agreement_positions_order',
            new_values={'ordered_ids': [o.pk for o in items]},
            description="تغيير ترتيب خيارات موقف الاتفاقية",
            status='SUCCESS',
            request=request,
        )
        messages.success(request, "تم تحديث ترتيب خيارات موقف الاتفاقية.")
    return redirect(f"{reverse('agreements_settings')}?tab=positions")


@login_required
@require_POST
@require_permission('settings:agreements/manage')
def agreement_position_delete(request, pk):
    from django.urls import reverse
    from activities.models import AgreementPositionOption
    from accounts.services import AuditLogService

    opt = get_object_or_404(AgreementPositionOption, pk=pk)
    name = opt.name
    opt_id = opt.id
    try:
        opt.delete()
    except ProtectedError:
        messages.error(request, f"لا يمكن حذف خيار '{name}' لارتباطه باتفاقيات قائمة. يمكنك تعطيله بدلاً من الحذف للحفاظ على السجل التاريخي.")
        return redirect(f"{reverse('agreements_settings')}?tab=positions")

    AuditLogService.log(
        action_type='SETTINGS_UPDATED',
        module='settings',
        actor=request.user,
        record_id=opt_id,
        record_name=name,
        description=f"حذف خيار موقف الاتفاقية: {name}",
        status='SUCCESS',
        request=request,
    )
    messages.success(request, f"تم حذف خيار موقف الاتفاقية '{name}' بنجاح.")
    return redirect(f"{reverse('agreements_settings')}?tab=positions")


@login_required
@require_POST
@require_permission('settings:agreements/manage')
def agreement_fields_save(request):
    from django.db import transaction
    from django.urls import reverse
    from accounts.services import AuditLogService

    fields = SettingsService.get_agreement_field_settings(force_refresh=True, request=request)
    prev_snapshot = {}
    new_snapshot = {}
    changes = []

    with transaction.atomic():
        for fs in fields:
            k = fs.field_key
            prev_row = {
                'label_ar': fs.label_ar,
                'help_text': fs.help_text,
                'is_enabled': fs.is_enabled,
                'is_required': fs.is_required,
                'order': fs.order,
            }
            new_label = (request.POST.get(f'label_{k}') or '').strip() or fs.label_ar
            new_help = (request.POST.get(f'help_{k}') or '').strip()[:255]
            raw_ord = (request.POST.get(f'order_{k}') or '').strip()
            try:
                new_order = max(0, int(raw_ord)) if raw_ord else fs.order
            except ValueError:
                new_order = fs.order

            if fs.is_core:
                new_enabled = True
                new_required = True
            else:
                new_enabled = request.POST.get(f'enabled_{k}') in ('1', 'on', 'true', 'yes')
                new_required = new_enabled and (request.POST.get(f'required_{k}') in ('1', 'on', 'true', 'yes'))

            new_row = {
                'label_ar': new_label[:120],
                'help_text': new_help,
                'is_enabled': new_enabled,
                'is_required': new_required,
                'order': new_order,
            }
            if prev_row != new_row:
                prev_snapshot[k] = prev_row
                new_snapshot[k] = new_row
                changes.append(k)
                fs.label_ar = new_row['label_ar']
                fs.help_text = new_row['help_text']
                fs.is_enabled = new_row['is_enabled']
                fs.is_required = new_row['is_required']
                fs.order = new_row['order']
                fs.updated_by = request.user
                fs.save()

    if changes:
        SettingsService.clear_cache()
        AuditLogService.log(
            action_type='SETTINGS_UPDATED',
            module='settings',
            actor=request.user,
            record_name='agreement_field_settings',
            previous_values=prev_snapshot,
            new_values=new_snapshot,
            description=f"تحديث إعدادات حقول الاتفاقيات ({', '.join(changes)})",
            status='SUCCESS',
            request=request,
        )
        messages.success(request, f"تم حفظ إعدادات حقول الاتفاقيات بنجاح ({len(changes)} حقول محدثة).")
    else:
        messages.info(request, "لم يتم إجراء أي تغييرات على إعدادات الحقول.")
    return redirect(f"{reverse('agreements_settings')}?tab=fields")


# ==========================================
# SETTINGS EXCEL EXPORTS (Areas, Expenses, Tickets, Requests, Agreements)
# ==========================================

@login_required
@require_permission(['settings:areas/export', 'settings:areas/manage'])
def areas_export(request):
    from .excel_utils import export_to_excel_response
    qs = Area.objects.select_related('parent').order_by('parent__name', 'name')
    q = request.GET.get('q', '').strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(parent__name__icontains=q))
    columns = [
        {'header': 'المعرف', 'key': 'id', 'width': 10, 'align': 'center'},
        {'header': 'اسم المنطقة / البريك', 'key': 'name', 'width': 30, 'align': 'right'},
        {'header': 'النوع', 'key': lambda a: 'منطقة فرعية (بريك)' if a.parent_id else 'منطقة رئيسية (محافظة)', 'width': 24, 'align': 'center'},
        {'header': 'المنطقة الرئيسية', 'key': lambda a: a.parent.name if a.parent else '-', 'width': 26, 'align': 'right'},
    ]
    return export_to_excel_response(qs, columns, filename='areas_export', sheet_title='المناطق والبريكات', report_title='دليل المناطق والبريكات', user=request.user)


@login_required
@require_permission('settings:expenses/manage')
def expenses_export(request):
    return _retired_settings_redirect(request, 'أنواع المصروفات')


@login_required
@require_permission('settings:tickets/manage')
def tickets_export(request):
    return _retired_settings_redirect(request, 'أنواع المهام')


@login_required
@require_permission('settings:requests/manage')
def requests_export(request):
    return _retired_settings_redirect(request, 'أنواع الطلبات والموافقات')


@login_required
@require_permission('settings:agreements/manage')
def agreements_types_export(request):
    from .excel_utils import export_to_excel_response
    qs = AgreementType.objects.all().order_by('id')
    columns = [
        {'header': 'المعرف', 'key': 'id', 'width': 10, 'align': 'center'},
        {'header': 'نوع الاتفاقية', 'key': 'name', 'width': 32, 'align': 'right'},
        {'header': 'الحالة', 'key': lambda x: 'مفعل' if getattr(x, 'is_active', True) else 'معطل', 'width': 14, 'align': 'center'},
    ]
    return export_to_excel_response(qs, columns, filename='agreement_types_export', sheet_title='أنواع الاتفاقيات', report_title='دليل أنواع الاتفاقيات', user=request.user)


# ==========================================
# 8. SALES SETTINGS (/settings/sales)
# ==========================================

@login_required
@require_permission('settings:sales/manage')
def sales_settings_view(request):
    sales_settings = SettingsService.get_sales_settings()
    if request.method == 'POST':
        sales_settings = SettingsService.update_sales_settings(
            user=request.user,
            data=request.POST,
            request=request
        )
        messages.success(request, "تم حفظ إعدادات المبيعات بنجاح.")
        return redirect('sales_settings')

    return render(request, 'settings/sales_settings.html', {'settings': sales_settings})


# ==========================================
# 9. PURCHASE SETTINGS (/settings/purchase)
# ==========================================

@login_required
@require_permission('settings:purchase/manage')
def purchase_settings_view(request):
    purchase_settings = SettingsService.get_purchase_settings()
    if request.method == 'POST':
        purchase_settings = SettingsService.update_purchase_settings(
            user=request.user,
            data=request.POST,
            request=request
        )
        messages.success(request, "تم حفظ إعدادات المشتريات بنجاح.")
        return redirect('purchase_settings')

    return render(request, 'settings/purchase_settings.html', {'settings': purchase_settings})


# ==========================================
# 10. INVENTORY SETTINGS (/settings/inventory)
# ==========================================

@login_required
@require_permission('settings:inventory/manage')
def inventory_settings_view(request):
    """Inventory batch & expiry policies (warehouse permissions managed via Role Settings)."""
    profile = SettingsService.get_company_profile()

    if request.method == 'POST':
        profile = SettingsService.update_inventory_settings(
            user=request.user,
            data=request.POST,
            request=request
        )
        messages.success(request, "تم حفظ إعدادات المخازن بنجاح.")
        return redirect('inventory_settings')

    return render(request, 'settings/inventory_settings.html', {
        'profile': profile,
    })




# ==========================================
# 13. GEOCODING & MAP PROXY APIS (/api/geocoding/*)
# ==========================================

@login_required
def geocoding_search_api(request):
    """
    Resilient Egyptian Geocoding Search Proxy (Requirement J):
    1. Pre-processes and normalizes Egyptian Arabic queries.
    2. Queries Google Maps Geocoding if configured.
    3. Primary fallback: OpenStreetMap Nominatim strictly constrained to Egypt (countrycodes=eg, Egypt bounding box, addressdetails=1).
    4. Secondary fallback: Photon Komoot API with Egypt filter.
    5. Tertiary fallback: Local database Area matching (261 Egyptian governorates & bricks).
    Returns JSON array of normalized results: [{'lat': float, 'lon': float, 'display_name': str, 'address': dict}].
    """
    raw_query = request.GET.get('q', '').strip()
    if len(raw_query) < 2:
        return JsonResponse({'results': []})

    # Clean query: strip repetitive Egyptian prefixes for higher geocoder accuracy
    query = raw_query
    for prefix in ['دكتور ', 'د/ ', 'د. ', 'صيدلية ', 'مستشفى ', 'مستشفي ', 'عيادة ']:
        if query.startswith(prefix):
            query = query[len(prefix):].strip()

    from django.conf import settings
    from django.core.cache import cache
    import hashlib

    # Cache normalized query results for 24h to avoid repeated blocking external calls
    norm_cache_key = "geo_search:" + hashlib.sha256(query.lower().encode('utf-8')).hexdigest()[:32]
    cached_results = cache.get(norm_cache_key)
    if cached_results is not None:
        return JsonResponse({'results': cached_results})

    # Per-user rate limit (30 uncached lookups / minute)
    rl_key = f"geo_rl:{getattr(request.user, 'id', 'anon')}"
    rl_count = cache.get(rl_key, 0)
    if rl_count >= 30:
        return JsonResponse({'results': [], 'rate_limited': True})
    cache.set(rl_key, rl_count + 1, 60)

    google_key = getattr(settings, 'GOOGLE_MAPS_API_KEY', '').strip()

    # 1. Try Google Maps Geocoding if key configured
    if google_key:
        try:
            params = urllib.parse.urlencode({
                'address': f"{query}, Egypt",
                'components': 'country:EG',
                'key': google_key,
                'language': 'ar'
            })
            url = f"https://maps.googleapis.com/maps/api/geocode/json?{params}"
            req = urllib.request.Request(url, headers={'User-Agent': 'WEAPharma-ERP/1.0'})
            with urllib.request.urlopen(req, timeout=2.5) as response:
                data = json.loads(response.read().decode('utf-8'))
                if data.get('status') == 'OK' and data.get('results'):
                    results = []
                    for item in data['results']:
                        loc = item.get('geometry', {}).get('location', {})
                        results.append({
                            'lat': float(loc.get('lat', 0)),
                            'lon': float(loc.get('lng', 0)),
                            'display_name': item.get('formatted_address', ''),
                            'address': {
                                'road': item.get('formatted_address', '').split(',')[0],
                            }
                        })
                    cache.set(norm_cache_key, results, 86400)
                    return JsonResponse({'results': results})
        except Exception:
            pass  # Fallback to OSM

    # 2. Fallback to OpenStreetMap Nominatim with strict Egyptian parameters
    try:
        # Egypt viewbox: 24.7 (west), 31.7 (north), 36.9 (east), 22.0 (south)
        params = urllib.parse.urlencode({
            'q': query,
            'format': 'json',
            'limit': 8,
            'countrycodes': 'eg',
            'viewbox': '24.7,31.7,36.9,22.0',
            'bounded': '0',
            'addressdetails': '1',
            'accept-language': 'ar,en'
        })
        url = f"https://nominatim.openstreetmap.org/search?{params}"
        req = urllib.request.Request(
            url,
            headers={'User-Agent': 'WEAPharma-ERP/1.0 (contact: admin@weapharma.com)'}
        )
        with urllib.request.urlopen(req, timeout=2.5) as response:
            data = json.loads(response.read().decode('utf-8'))
            if data and isinstance(data, list) and len(data) > 0:
                results = []
                for item in data:
                    results.append({
                        'lat': float(item.get('lat', 0)),
                        'lon': float(item.get('lon', 0)),
                        'display_name': item.get('display_name', ''),
                        'address': item.get('address', {})
                    })
                cache.set(norm_cache_key, results, 86400)
                return JsonResponse({'results': results})
    except Exception:
        pass  # Fallback to Photon

    # 3. Secondary Fallback: Photon Komoot Geocoder
    try:
        params = urllib.parse.urlencode({
            'q': query,
            'limit': 8,
            'lang': 'default'
        })
        url = f"https://photon.komoot.io/api/?{params}"
        req = urllib.request.Request(url, headers={'User-Agent': 'WEAPharma-ERP/1.0'})
        with urllib.request.urlopen(req, timeout=2.5) as response:
            p_data = json.loads(response.read().decode('utf-8'))
            features = p_data.get('features', [])
            results = []
            for feat in features:
                coords = feat.get('geometry', {}).get('coordinates', [])
                props = feat.get('properties', {})
                country = str(props.get('countrycode') or props.get('country') or '').upper()
                if country in ['EG', 'EGYPT', 'مصر', '']:
                    name_parts = [props.get('name'), props.get('city') or props.get('district'), props.get('state'), 'مصر']
                    disp = ', '.join([p for p in name_parts if p])
                    if len(coords) >= 2:
                        results.append({
                            'lat': float(coords[1]),
                            'lon': float(coords[0]),
                            'display_name': disp,
                            'address': {
                                'road': props.get('street') or props.get('name', ''),
                                'suburb': props.get('district') or props.get('suburb', ''),
                                'city': props.get('city', ''),
                                'state': props.get('state', ''),
                            }
                        })
            if results:
                cache.set(norm_cache_key, results, 86400)
                return JsonResponse({'results': results})
    except Exception:
        pass

    # 4. Tertiary Fallback: Local Database Area Matching
    from master_data.models import Area
    from contacts.models import ContactAddress
    matched_areas = Area.objects.filter(
        Q(name__icontains=query) | Q(name_en__icontains=query)
    ).select_related('parent')[:5]

    local_results = []
    GOV_COORDS = {
        'القاهرة': (30.0444, 31.2357),
        'الجيزة': (30.0131, 31.2089),
        'الإسكندرية': (31.2001, 29.9187),
        'الدقهلية': (31.0409, 31.3785),
        'الشرقية': (30.5877, 31.5020),
        'القليوبية': (30.4591, 31.1786),
        'الغربية': (30.7865, 31.0004),
        'المنوفية': (30.5972, 30.9876),
        'البحيرة': (31.0364, 30.4699),
        'كفر الشيخ': (31.1107, 30.9388),
        'دمياط': (31.4175, 31.8144),
        'بورسعيد': (31.2653, 32.3019),
        'الإسماعيلية': (30.5965, 32.2715),
        'السويس': (29.9668, 32.5498),
        'أسيوط': (27.1783, 31.1859),
        'سوهاج': (26.5569, 31.6948),
        'قنا': (26.1551, 32.7160),
        'الأقصر': (25.6872, 32.6396),
        'أسوان': (24.0889, 32.8998),
        'بني سويف': (29.0661, 31.0994),
        'الفيوم': (29.3084, 30.8428),
        'المنيا': (28.0871, 30.7618),
    }

    for a in matched_areas:
        root_name = a.parent.name if a.parent else a.name
        sample_addr = ContactAddress.objects.filter(
            Q(area=a) | Q(brick=a),
            latitude__isnull=False,
            longitude__isnull=False
        ).first()

        if sample_addr and sample_addr.latitude and sample_addr.longitude:
            lat = float(sample_addr.latitude)
            lon = float(sample_addr.longitude)
        else:
            clean_gov = root_name.replace('محافظة ', '').strip()
            base_coords = GOV_COORDS.get(clean_gov, (30.0444, 31.2357))
            lat, lon = base_coords

        disp = f"{a.name} ({a.parent.name})" if a.parent else f"{a.name}, مصر"
        local_results.append({
            'lat': lat,
            'lon': lon,
            'display_name': disp,
            'address': {
                'state': root_name,
                'suburb': a.name if a.parent else '',
                'city': a.name if not a.parent else a.parent.name,
                'country': 'مصر'
            }
        })

    return JsonResponse({'results': local_results})


@login_required
def geocoding_reverse_api(request):
    """
    Unified Reverse Geocoding Proxy:
    Takes 'lat' and 'lng' (or 'lon'), queries Google Maps Geocoding API if key is available,
    otherwise queries OpenStreetMap Nominatim with a valid custom User-Agent.
    Returns JSON: {'display_name': str, 'address': dict}.
    """
    lat = request.GET.get('lat')
    lng = request.GET.get('lng') or request.GET.get('lon')
    if not lat or not lng:
        return JsonResponse({'error': 'Missing coordinates', 'display_name': ''}, status=400)
    try:
        lat_f = float(lat)
        lng_f = float(lng)
        if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lng_f <= 180.0):
            return JsonResponse({'error': 'Coordinates out of range', 'display_name': ''}, status=400)
    except (TypeError, ValueError):
        return JsonResponse({'error': 'Invalid coordinates', 'display_name': ''}, status=400)

    from django.core.cache import cache
    cache_key = f"rev_geo:{round(lat_f, 4)}:{round(lng_f, 4)}"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse(cached)
    lat = str(lat_f)
    lng = str(lng_f)

    from django.conf import settings
    google_key = getattr(settings, 'GOOGLE_MAPS_API_KEY', '').strip()

    # 1. Try Google Maps Reverse Geocoding if key configured
    if google_key:
        try:
            params = urllib.parse.urlencode({'latlng': f"{lat},{lng}", 'key': google_key, 'language': 'ar'})
            url = f"https://maps.googleapis.com/maps/api/geocode/json?{params}"
            req = urllib.request.Request(url, headers={'User-Agent': 'WEAPharma-ERP/1.0'})
            with urllib.request.urlopen(req, timeout=5) as response:
                data = json.loads(response.read().decode('utf-8'))
                if data.get('status') == 'OK' and data.get('results'):
                    first_res = data['results'][0]
                    return JsonResponse({
                        'display_name': first_res.get('formatted_address', ''),
                        'address': {
                            'road': first_res.get('formatted_address', '').split(',')[0],
                        }
                    })
        except Exception:
            pass  # Fallback to OSM

    # 2. Fallback to OpenStreetMap Nominatim with valid enterprise User-Agent
    try:
        params = urllib.parse.urlencode({
            'lat': lat,
            'lon': lng,
            'format': 'json',
            'countrycodes': 'eg',
            'addressdetails': '1',
            'accept-language': 'ar,en'
        })
        url = f"https://nominatim.openstreetmap.org/reverse?{params}"
        req = urllib.request.Request(
            url,
            headers={'User-Agent': 'WEAPharma-ERP/1.0 (contact: admin@weapharma.com)'}
        )
        with urllib.request.urlopen(req, timeout=5) as response:
            data = json.loads(response.read().decode('utf-8'))
            return JsonResponse({
                'display_name': data.get('display_name', ''),
                'address': data.get('address', {})
            })
    except Exception:
        return JsonResponse({'display_name': '', 'address': {}})


# ==============================================================================
# CONFIGURABLE ACCOUNT-TYPE REPORT GROUPS SETTINGS (/settings/report-groups/)
# ==============================================================================

def _extract_group_account_types_from_post(post_data):
    raw_list = post_data.getlist('account_types')
    from master_data.models import AccountTypeReportGroup
    return AccountTypeReportGroup.normalize_account_types(raw_list)


@require_permission('settings:reportGroups/manage')
def report_groups_settings_view(request):
    from master_data.models import AccountTypeReportGroup
    from contacts.models import Contact

    groups = list(AccountTypeReportGroup.objects.all().order_by('display_order', 'id'))
    available_types = AccountTypeReportGroup.get_available_account_types()

    # Live active contact counts per account_type for compact admin visibility
    type_counts_raw = (
        Contact.objects.filter(is_customer=True)
        .exclude(status='inactive')
        .values('account_type')
        .annotate(cnt=Count('id'))
    )
    type_counts = {}
    for row in type_counts_raw:
        key = (row['account_type'] or '').strip()
        if key:
            type_counts[key.lower()] = row['cnt']

    active_assigned_map = {}
    for g in groups:
        if g.is_active:
            for t in (g.account_types or []):
                active_assigned_map[str(t).strip().lower()] = {
                    'group_id': g.id,
                    'group_name': g.name,
                }

    available_type_items = []
    unassigned_types = []
    for at in available_types:
        low = at.lower()
        assigned_info = active_assigned_map.get(low)
        cnt = type_counts.get(low, 0)
        item = {
            'name': at,
            'count': cnt,
            'assigned_group_id': assigned_info['group_id'] if assigned_info else None,
            'assigned_group_name': assigned_info['group_name'] if assigned_info else '',
        }
        available_type_items.append(item)
        if not assigned_info and cnt > 0:
            unassigned_types.append(item)

    groups_payload = [
        {
            'id': g.id,
            'name': g.name,
            'code': g.code,
            'account_types': g.account_types or [],
            'display_order': g.display_order,
            'icon': g.icon or 'category',
            'is_active': g.is_active,
            'default_selected': g.default_selected,
            'contacts_count': sum(type_counts.get(str(t).strip().lower(), 0) for t in (g.account_types or [])),
        }
        for g in groups
    ]

    from master_data.services import SettingsService
    company_profile = SettingsService.get_company_profile(request=request)

    return render(request, 'settings/report_groups_settings.html', {
        'groups': groups,
        'groups_payload': groups_payload,
        'groups_json': json.dumps(groups_payload, ensure_ascii=False),
        'available_type_items': available_type_items,
        'unassigned_types': unassigned_types,
        'unclassified_default_selected': bool(getattr(company_profile, 'unclassified_report_group_default_selected', True)),
        'icon_choices': AccountTypeReportGroup.ICON_CHOICES,
        'next_order': (max((g.display_order for g in groups), default=0) + 1),
    })


@require_permission('settings:reportGroups/manage')
def report_group_create(request):
    from django.core.exceptions import ValidationError
    from master_data.models import AccountTypeReportGroup
    from master_data.services import SettingsService
    from accounts.services import AuditLogService

    if request.method != 'POST':
        return redirect('report_groups_settings')

    name = (request.POST.get('name') or '').strip()
    icon = (request.POST.get('icon') or 'category').strip() or 'category'
    is_active = request.POST.get('is_active') in ('on', '1', 'true', 'True')
    default_selected = request.POST.get('default_selected') in ('on', '1', 'true', 'True')
    try:
        display_order = max(1, int(request.POST.get('display_order') or 1))
    except (TypeError, ValueError):
        display_order = 1
    account_types = _extract_group_account_types_from_post(request.POST)

    group = AccountTypeReportGroup(
        name=name,
        icon=icon,
        display_order=display_order,
        is_active=is_active,
        default_selected=default_selected,
        account_types=account_types,
    )
    try:
        group.full_clean()
        group.save()
        SettingsService.clear_cache()
        AuditLogService.log(
            action_type='REPORT_GROUP_CREATED',
            module='settings',
            actor=request.user,
            record_id=group.pk,
            record_name=group.name,
            new_values={
                'name': group.name,
                'account_types': group.account_types,
                'display_order': group.display_order,
                'is_active': group.is_active,
                'icon': group.icon,
            },
            description=f"إنشاء مجموعة تقارير حسابات جديدة: {group.name}",
            status='SUCCESS',
            request=request,
        )
        messages.success(request, f"تمت إضافة مجموعة التقارير '{group.name}' بنجاح.")
    except ValidationError as ve:
        for errs in ve.message_dict.values():
            for e in errs:
                messages.error(request, e)
    return redirect('report_groups_settings')


@require_permission('settings:reportGroups/manage')
def report_group_edit(request, pk):
    from django.core.exceptions import ValidationError
    from master_data.models import AccountTypeReportGroup
    from master_data.services import SettingsService
    from accounts.services import AuditLogService

    group = get_object_or_404(AccountTypeReportGroup, pk=pk)
    if request.method != 'POST':
        return redirect('report_groups_settings')

    old_values = {
        'name': group.name,
        'account_types': list(group.account_types or []),
        'display_order': group.display_order,
        'is_active': group.is_active,
        'icon': group.icon,
    }

    group.name = (request.POST.get('name') or '').strip()
    group.icon = (request.POST.get('icon') or 'category').strip() or 'category'
    group.is_active = request.POST.get('is_active') in ('on', '1', 'true', 'True')
    group.default_selected = request.POST.get('default_selected') in ('on', '1', 'true', 'True')
    try:
        group.display_order = max(1, int(request.POST.get('display_order') or group.display_order))
    except (TypeError, ValueError):
        pass
    group.account_types = _extract_group_account_types_from_post(request.POST)

    try:
        group.full_clean()
        group.save()
        SettingsService.clear_cache()
        AuditLogService.log(
            action_type='REPORT_GROUP_UPDATED',
            module='settings',
            actor=request.user,
            record_id=group.pk,
            record_name=group.name,
            previous_values=old_values,
            new_values={
                'name': group.name,
                'account_types': group.account_types,
                'display_order': group.display_order,
                'is_active': group.is_active,
                'icon': group.icon,
            },
            description=f"تحديث مجموعة تقارير الحسابات: {group.name}",
            status='SUCCESS',
            request=request,
        )
        messages.success(request, f"تم تحديث مجموعة التقارير '{group.name}' بنجاح.")
    except ValidationError as ve:
        for errs in ve.message_dict.values():
            for e in errs:
                messages.error(request, e)
    return redirect('report_groups_settings')


@require_permission('settings:reportGroups/manage')
def report_group_toggle_unclassified_default(request):
    from master_data.models import CompanyProfile
    from master_data.services import SettingsService
    from accounts.services import AuditLogService

    if request.method != 'POST':
        return redirect('report_groups_settings')

    profile, _ = CompanyProfile.objects.get_or_create(id=1)
    prev_val = bool(profile.unclassified_report_group_default_selected)
    if 'unclassified_default_selected' in request.POST:
        new_val = request.POST.get('unclassified_default_selected') in ('on', '1', 'true', 'True')
    else:
        new_val = not prev_val
    profile.unclassified_report_group_default_selected = new_val
    profile.save(update_fields=['unclassified_report_group_default_selected'])
    SettingsService.clear_cache()

    AuditLogService.log(
        action_type='REPORT_GROUP_UPDATED',
        module='settings',
        actor=request.user,
        record_id=profile.pk,
        record_name='أنواع أخرى غير مصنفة',
        previous_values={'unclassified_report_group_default_selected': prev_val},
        new_values={'unclassified_report_group_default_selected': new_val},
        description="تحديث التحديد الافتراضي لمجموعة (أنواع أخرى غير مصنفة) بالتقارير",
        status='SUCCESS',
        request=request,
    )
    messages.success(request, "تم تحديث إعداد التحديد الافتراضي لمجموعة (أنواع أخرى غير مصنفة).")
    return redirect('report_groups_settings')


@require_permission('settings:reportGroups/manage')
def report_group_toggle(request, pk):
    from django.core.exceptions import ValidationError
    from master_data.models import AccountTypeReportGroup
    from master_data.services import SettingsService
    from accounts.services import AuditLogService

    group = get_object_or_404(AccountTypeReportGroup, pk=pk)
    if request.method != 'POST':
        return redirect('report_groups_settings')

    prev_active = group.is_active
    group.is_active = not group.is_active
    try:
        group.full_clean()
        group.save(update_fields=['is_active', 'updated_at'])
        SettingsService.clear_cache()
        AuditLogService.log(
            action_type='REPORT_GROUP_TOGGLED',
            module='settings',
            actor=request.user,
            record_id=group.pk,
            record_name=group.name,
            previous_values={'is_active': prev_active},
            new_values={'is_active': group.is_active},
            description=f"{'تفعيل' if group.is_active else 'تعطيل'} مجموعة تقارير الحسابات: {group.name}",
            status='SUCCESS',
            request=request,
        )
        messages.success(request, f"تم {'تفعيل' if group.is_active else 'تعطيل'} المجموعة '{group.name}'.")
    except ValidationError as ve:
        for errs in ve.message_dict.values():
            for e in errs:
                messages.error(request, e)
    return redirect('report_groups_settings')


@require_permission('settings:reportGroups/manage')
def report_group_reorder(request, pk):
    from django.db import transaction
    from master_data.models import AccountTypeReportGroup
    from master_data.services import SettingsService
    from accounts.services import AuditLogService

    if request.method != 'POST':
        return redirect('report_groups_settings')

    direction = (request.POST.get('direction') or '').strip().lower()
    groups = list(AccountTypeReportGroup.objects.all().order_by('display_order', 'id'))
    idx = next((i for i, g in enumerate(groups) if g.pk == pk), None)
    if idx is None:
        return redirect('report_groups_settings')

    swap_idx = idx - 1 if direction == 'up' else (idx + 1 if direction == 'down' else None)
    if swap_idx is not None and 0 <= swap_idx < len(groups):
        groups[idx], groups[swap_idx] = groups[swap_idx], groups[idx]
        with transaction.atomic():
            for order_num, grp in enumerate(groups, start=1):
                if grp.display_order != order_num:
                    grp.display_order = order_num
                    grp.save(update_fields=['display_order', 'updated_at'])
        SettingsService.clear_cache()
        AuditLogService.log(
            action_type='REPORT_GROUP_REORDERED',
            module='settings',
            actor=request.user,
            record_id=pk,
            record_name=groups[swap_idx].name,
            new_values={'order': [g.id for g in groups]},
            description=f"إعادة ترتيب مجموعات تقارير الحسابات",
            status='SUCCESS',
            request=request,
        )
    return redirect('report_groups_settings')


@require_permission('settings:reportGroups/manage')
def report_group_delete(request, pk):
    from master_data.models import AccountTypeReportGroup
    from master_data.services import SettingsService
    from accounts.services import AuditLogService

    group = get_object_or_404(AccountTypeReportGroup, pk=pk)
    if request.method != 'POST':
        return redirect('report_groups_settings')

    snapshot = {
        'name': group.name,
        'account_types': list(group.account_types or []),
        'display_order': group.display_order,
    }
    group_name = group.name
    group_pk = group.pk
    group.delete()
    SettingsService.clear_cache()
    AuditLogService.log(
        action_type='REPORT_GROUP_DELETED',
        module='settings',
        actor=request.user,
        record_id=group_pk,
        record_name=group_name,
        previous_values=snapshot,
        description=f"حذف مجموعة تقارير الحسابات: {group_name}",
        status='SUCCESS',
        request=request,
    )
    messages.success(request, f"تم حذف المجموعة '{group_name}' بنجاح.")
    return redirect('report_groups_settings')


# ==============================================================================
# CONTACT CLASSIFICATIONS SETTINGS (SPECIALTIES & ACCOUNT TYPES)
# ==============================================================================

def _normalize_classification_kind(kind: str) -> str:
    k = (kind or '').strip().lower()
    if k in ('specialty', 'specialties'):
        return 'specialty'
    if k in ('account_type', 'account_types', 'account-type', 'account-types'):
        return 'account_type'
    return ''


@require_permission('settings:contactClassifications/manage')
def contact_classifications_settings_view(request):
    import json
    from django.db.models import Count
    from activities.models import VisitTemplate
    from contacts.models import Contact
    from master_data.classification_service import normalize_classification_key
    from master_data.models import AccountTypeReportGroup, ContactAccountType, ContactSpecialty

    active_tab = _normalize_classification_kind(request.GET.get('tab', 'specialty')) or 'specialty'

    specialties = list(ContactSpecialty.objects.all().order_by('display_order', 'name', 'id'))
    account_types = list(ContactAccountType.objects.all().order_by('display_order', 'name', 'id'))

    # Global reference counts (single GROUP BY query per field — zero N+1)
    spec_counts = {}
    for row in Contact.objects.exclude(specialty='').exclude(specialty__isnull=True).values('specialty').annotate(cnt=Count('id')):
        k = normalize_classification_key(row['specialty'])
        spec_counts[k] = spec_counts.get(k, 0) + row['cnt']

    at_counts = {}
    for row in Contact.objects.exclude(account_type='').exclude(account_type__isnull=True).values('account_type').annotate(cnt=Count('id')):
        k = normalize_classification_key(row['account_type'])
        at_counts[k] = at_counts.get(k, 0) + row['cnt']

    group_counts = {}
    for vals in AccountTypeReportGroup.objects.values_list('account_types', flat=True):
        seen = set()
        for v in (vals or []):
            k = normalize_classification_key(v)
            if k and k not in seen:
                seen.add(k)
                group_counts[k] = group_counts.get(k, 0) + 1

    tmpl_at_counts = {}
    tmpl_spec_counts = {}
    for at_vals, sp_vals in VisitTemplate.objects.values_list('restrict_account_types', 'specialties'):
        seen_at = set()
        for v in (at_vals or []):
            k = normalize_classification_key(v)
            if k and k not in seen_at:
                seen_at.add(k)
                tmpl_at_counts[k] = tmpl_at_counts.get(k, 0) + 1
        seen_sp = set()
        for v in (sp_vals or []):
            k = normalize_classification_key(v)
            if k and k not in seen_sp:
                seen_sp.add(k)
                tmpl_spec_counts[k] = tmpl_spec_counts.get(k, 0) + 1

    specialties_payload = [
        {
            'id': obj.id,
            'name': obj.name,
            'display_name_ar': obj.display_name_ar or '',
            'display_order': obj.display_order,
            'is_active': obj.is_active,
            'contacts_count': spec_counts.get(obj.name_normalized, 0),
            'templates_count': tmpl_spec_counts.get(obj.name_normalized, 0),
            'total_refs': spec_counts.get(obj.name_normalized, 0) + tmpl_spec_counts.get(obj.name_normalized, 0),
        }
        for obj in specialties
    ]

    account_types_payload = [
        {
            'id': obj.id,
            'name': obj.name,
            'display_name_ar': obj.display_name_ar or '',
            'display_order': obj.display_order,
            'is_active': obj.is_active,
            'contacts_count': at_counts.get(obj.name_normalized, 0),
            'report_groups_count': group_counts.get(obj.name_normalized, 0),
            'templates_count': tmpl_at_counts.get(obj.name_normalized, 0),
            'total_refs': (
                at_counts.get(obj.name_normalized, 0)
                + group_counts.get(obj.name_normalized, 0)
                + tmpl_at_counts.get(obj.name_normalized, 0)
            ),
        }
        for obj in account_types
    ]

    context = {
        'active_classification_tab': active_tab,
        'specialties_payload': specialties_payload,
        'account_types_payload': account_types_payload,
        'specialties_json': json.dumps(specialties_payload, ensure_ascii=False),
        'account_types_json': json.dumps(account_types_payload, ensure_ascii=False),
        'active_specialties_count': sum(1 for x in specialties_payload if x['is_active']),
        'total_specialties_count': len(specialties_payload),
        'active_account_types_count': sum(1 for x in account_types_payload if x['is_active']),
        'total_account_types_count': len(account_types_payload),
        'next_specialty_order': max((x['display_order'] for x in specialties_payload), default=0) + 1,
        'next_account_type_order': max((x['display_order'] for x in account_types_payload), default=0) + 1,
    }
    return render(request, 'settings/contact_classifications_settings.html', context)


@require_permission('settings:contactClassifications/manage')
@require_POST
def contact_classification_create(request, kind):
    from django.core.exceptions import ValidationError
    from django.urls import reverse
    from master_data.classification_service import create_classification

    norm_kind = _normalize_classification_kind(kind)
    if not norm_kind:
        messages.error(request, "نوع التصنيف غير صالح.")
        return redirect('contact_classifications_settings')

    name = (request.POST.get('name') or '').strip()
    display_name_ar = (request.POST.get('display_name_ar') or '').strip()
    is_active = request.POST.get('is_active') in ('on', '1', 'true', 'True')
    try:
        display_order = max(1, int(request.POST.get('display_order') or 1))
    except (TypeError, ValueError):
        display_order = None

    try:
        obj = create_classification(
            norm_kind,
            name=name,
            display_name_ar=display_name_ar,
            display_order=display_order,
            is_active=is_active,
            actor=request.user,
            request=request,
        )
        label_ar = "التخصص" if norm_kind == 'specialty' else "نوع الحساب"
        messages.success(request, f"تمت إضافة {label_ar} '{obj.name}' بنجاح.")
    except ValidationError as ve:
        if hasattr(ve, 'message_dict'):
            for errs in ve.message_dict.values():
                for e in errs:
                    messages.error(request, e)
        else:
            for e in ve.messages:
                messages.error(request, e)

    return redirect(f"{reverse('contact_classifications_settings')}?tab={norm_kind}")


@require_permission('settings:contactClassifications/manage')
@require_POST
def contact_classification_edit(request, kind, pk):
    from django.core.exceptions import ValidationError
    from django.urls import reverse
    from master_data.classification_service import update_classification
    from master_data.models import ContactAccountType, ContactSpecialty

    norm_kind = _normalize_classification_kind(kind)
    if not norm_kind:
        messages.error(request, "نوع التصنيف غير صالح.")
        return redirect('contact_classifications_settings')

    model_cls = ContactSpecialty if norm_kind == 'specialty' else ContactAccountType
    obj = get_object_or_404(model_cls, pk=pk)

    name = (request.POST.get('name') or '').strip()
    display_name_ar = (request.POST.get('display_name_ar') or '').strip()
    is_active = request.POST.get('is_active') in ('on', '1', 'true', 'True')
    try:
        display_order = max(1, int(request.POST.get('display_order') or obj.display_order))
    except (TypeError, ValueError):
        display_order = obj.display_order

    try:
        affected = update_classification(
            norm_kind,
            obj,
            name=name,
            display_name_ar=display_name_ar,
            display_order=display_order,
            is_active=is_active,
            actor=request.user,
            request=request,
        )
        label_ar = "التخصص" if norm_kind == 'specialty' else "نوع الحساب"
        if affected['contacts'] > 0:
            messages.success(
                request,
                f"تم تحديث {label_ar} إلى '{obj.name}' وتحديث {affected['contacts']} جهة اتصال مرتبطة تلقائياً.",
            )
        else:
            messages.success(request, f"تم تحديث {label_ar} '{obj.name}' بنجاح.")
    except ValidationError as ve:
        if hasattr(ve, 'message_dict'):
            for errs in ve.message_dict.values():
                for e in errs:
                    messages.error(request, e)
        else:
            for e in ve.messages:
                messages.error(request, e)

    return redirect(f"{reverse('contact_classifications_settings')}?tab={norm_kind}")


@require_permission('settings:contactClassifications/manage')
@require_POST
def contact_classification_toggle(request, kind, pk):
    from django.urls import reverse
    from master_data.classification_service import toggle_classification_active
    from master_data.models import ContactAccountType, ContactSpecialty

    norm_kind = _normalize_classification_kind(kind)
    if not norm_kind:
        return redirect('contact_classifications_settings')

    model_cls = ContactSpecialty if norm_kind == 'specialty' else ContactAccountType
    obj = get_object_or_404(model_cls, pk=pk)
    toggle_classification_active(norm_kind, obj, actor=request.user, request=request)
    label_ar = "التخصص" if norm_kind == 'specialty' else "نوع الحساب"
    messages.success(request, f"تم {'تفعيل' if obj.is_active else 'تعطيل'} {label_ar} '{obj.name}'.")
    return redirect(f"{reverse('contact_classifications_settings')}?tab={norm_kind}")


@require_permission('settings:contactClassifications/manage')
@require_POST
def contact_classification_reorder(request, kind, pk):
    from django.urls import reverse
    from master_data.classification_service import reorder_classification

    norm_kind = _normalize_classification_kind(kind)
    if not norm_kind:
        return redirect('contact_classifications_settings')

    direction = (request.POST.get('direction') or '').strip().lower()
    reorder_classification(norm_kind, pk, direction, actor=request.user, request=request)
    return redirect(f"{reverse('contact_classifications_settings')}?tab={norm_kind}")


@require_permission('settings:contactClassifications/manage')
@require_POST
def contact_classification_delete(request, kind, pk):
    from django.core.exceptions import ValidationError
    from django.urls import reverse
    from master_data.classification_service import delete_classification
    from master_data.models import ContactAccountType, ContactSpecialty

    norm_kind = _normalize_classification_kind(kind)
    if not norm_kind:
        return redirect('contact_classifications_settings')

    model_cls = ContactSpecialty if norm_kind == 'specialty' else ContactAccountType
    obj = get_object_or_404(model_cls, pk=pk)
    obj_name = obj.name
    try:
        delete_classification(norm_kind, obj, actor=request.user, request=request)
        label_ar = "التخصص" if norm_kind == 'specialty' else "نوع الحساب"
        messages.success(request, f"تم حذف {label_ar} '{obj_name}' بنجاح.")
    except ValidationError as ve:
        for e in ve.messages:
            messages.error(request, e)

    return redirect(f"{reverse('contact_classifications_settings')}?tab={norm_kind}")



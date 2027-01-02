"""
Scoped, permission-gated service builders for the Contact Detail experience.

Reuses authoritative WEA domain helpers:
- `accounts.permissions`: `has_perm_or_admin`, `get_scoped_queryset`, `can_user_access_object`
- `activities.services`: `apply_visits_ordering`, `preload_visit_qa_product_map`
- `reports.visit_analytics`: `COMPLETED_VISIT_Q`, `UNSUCCESSFUL_FINISHED_VISIT_Q`
- `reports.section_registry`: `extract_visit_notes`, `_visit_outcome_label`
- `sales.models.SalesOrder.objects.with_payment_totals()`
- `purchases.models.PurchaseOrder.objects.with_payment_totals()`
"""

from decimal import Decimal
from django.core.paginator import Paginator
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Max, Q, Sum
from django.urls import reverse
from django.utils import timezone

from accounts.permissions import (
    can_user_access_object,
    get_scoped_queryset,
    has_perm_or_admin,
)
from activities.models import Agreement, PlannedVisitItem, Visit
from activities.services import apply_visits_ordering, preload_visit_qa_product_map
from master_data.models import ContactFieldSetting
from purchases.models import PurchaseOrder, PurchaseReturnOrder
from reports.section_registry import _visit_outcome_label, extract_visit_notes
from reports.visit_analytics import COMPLETED_VISIT_Q, UNSUCCESSFUL_FINISHED_VISIT_Q
from sales.models import Collection, SalesOrder, SalesOrderItem, SalesReturnOrder
from treasury.models import VendorPayment


def get_contact_detail_permissions(user, contact):
    """Compute all permission & object-level access flags for Contact Detail in one place."""
    can_edit = (
        has_perm_or_admin(user, 'contacts:contacts/edit')
        and can_user_access_object(user, contact, 'edit')
    )
    can_delete = (
        has_perm_or_admin(user, 'contacts:contacts/delete')
        and can_user_access_object(user, contact, 'delete')
    )
    can_delete_address = (
        has_perm_or_admin(user, 'contacts:contacts/delete_address')
        and can_user_access_object(user, contact, 'delete')
    )
    can_manage_gold = (
        has_perm_or_admin(user, 'contacts:contacts/manage_gold')
        and can_user_access_object(user, contact, 'edit')
    )

    can_view_visits_list = has_perm_or_admin(user, 'activities:visits/list')
    can_view_visit_detail = has_perm_or_admin(user, 'activities:visits/view')
    can_view_planned_visits = has_perm_or_admin(user, 'activities:planned/list')
    can_view_agreements_list = has_perm_or_admin(user, 'activities:agreements/list')
    can_view_agreement_detail = has_perm_or_admin(user, 'activities:agreements/view')

    can_view_sales_orders = has_perm_or_admin(user, 'sales:orders/list')
    can_view_sales_order_detail = has_perm_or_admin(user, 'sales:orders/view')
    can_view_sales_returns = has_perm_or_admin(user, 'sales:returns/list')
    can_view_sales_return_detail = has_perm_or_admin(user, 'sales:returns/view')
    can_view_collections = has_perm_or_admin(user, 'sales:collections/list')
    can_view_customer_accounting = has_perm_or_admin(user, 'sales:customers/accounting')
    can_view_customer_transactions = has_perm_or_admin(user, 'sales:customers/transactions')
    can_view_customer_statement_pdf = has_perm_or_admin(user, 'sales:statements/pdf')

    can_view_purchase_orders = has_perm_or_admin(user, 'purchases:orders/list')
    can_view_purchase_order_detail = has_perm_or_admin(user, 'purchases:orders/view')
    can_view_purchase_returns = has_perm_or_admin(user, 'purchases:returns/list')
    can_view_purchase_return_detail = has_perm_or_admin(user, 'purchases:returns/view')
    can_view_vendor_payments = has_perm_or_admin(user, 'treasury:payments/list')
    can_view_vendor_accounting = has_perm_or_admin(user, 'treasury:vendors/accounting')
    can_view_vendor_transactions = has_perm_or_admin(user, 'treasury:vendors/transactions')
    can_view_vendor_statement_pdf = has_perm_or_admin(user, 'purchases:statements/pdf')

    can_create_visit = (
        contact.is_customer
        and contact.status == 'customer'
        and has_perm_or_admin(user, 'activities:visits/create')
    )

    can_see_visits_tab = can_view_visits_list or can_view_planned_visits
    can_see_sales_tab = contact.is_customer and (
        can_view_sales_orders
        or can_view_sales_returns
        or can_view_collections
        or can_view_customer_accounting
    )
    can_see_purchases_tab = contact.is_supplier and (
        can_view_purchase_orders
        or can_view_purchase_returns
        or can_view_vendor_payments
        or can_view_vendor_accounting
    )
    can_see_activities_tab = can_view_agreements_list or can_view_visits_list

    return {
        'can_edit_contact': can_edit,
        'can_delete_contact': can_delete,
        'can_delete_address': can_delete_address,
        'can_manage_gold': can_manage_gold,
        'can_create_visit': can_create_visit,
        'can_view_visits_list': can_view_visits_list,
        'can_view_visit_detail': can_view_visit_detail,
        'can_view_planned_visits': can_view_planned_visits,
        'can_view_agreements_list': can_view_agreements_list,
        'can_view_agreement_detail': can_view_agreement_detail,
        'can_view_sales_orders': can_view_sales_orders,
        'can_view_sales_order_detail': can_view_sales_order_detail,
        'can_view_sales_returns': can_view_sales_returns,
        'can_view_sales_return_detail': can_view_sales_return_detail,
        'can_view_collections': can_view_collections,
        'can_view_customer_accounting': can_view_customer_accounting,
        'can_view_customer_transactions': can_view_customer_transactions,
        'can_view_customer_statement_pdf': can_view_customer_statement_pdf,
        'can_view_purchase_orders': can_view_purchase_orders,
        'can_view_purchase_order_detail': can_view_purchase_order_detail,
        'can_view_purchase_returns': can_view_purchase_returns,
        'can_view_purchase_return_detail': can_view_purchase_return_detail,
        'can_view_vendor_payments': can_view_vendor_payments,
        'can_view_vendor_accounting': can_view_vendor_accounting,
        'can_view_vendor_transactions': can_view_vendor_transactions,
        'can_view_vendor_statement_pdf': can_view_vendor_statement_pdf,
        'can_view_gps_suspicion': has_perm_or_admin(user, 'activities:visits/view_gps_suspicion'),
        'can_see_visits_tab': can_see_visits_tab,
        'can_see_sales_tab': can_see_sales_tab,
        'can_see_purchases_tab': can_see_purchases_tab,
        'can_see_activities_tab': can_see_activities_tab,
    }


def get_scoped_branches_and_parent(user, contact):
    """Return strictly DataScope-filtered branches and authorized parent_org flag."""
    branches_qs = get_scoped_queryset(
        contact.branches.select_related('area', 'brick').order_by('name'),
        user,
        'contact',
    )
    can_view_parent_org = bool(
        contact.parent_org_id
        and can_user_access_object(user, contact.parent_org, 'view')
    )
    return list(branches_qs), can_view_parent_org


def get_active_custom_fields(contact):
    """Return formatted active ContactFieldSetting values stored in contact.custom_values."""
    raw_vals = contact.custom_values if isinstance(contact.custom_values, dict) else {}
    settings_qs = ContactFieldSetting.objects.filter(is_active=True).order_by('order', 'id')
    result = []
    for cfg in settings_qs:
        val = raw_vals.get(cfg.field_key)
        if cfg.field_type == 'boolean':
            if val in (None, ''):
                continue
            display_val = 'نعم' if bool(val) else 'لا'
        elif cfg.field_type == 'multi_choice':
            if not val:
                continue
            if isinstance(val, (list, tuple)):
                cleaned = [str(v).strip() for v in val if str(v).strip()]
                if not cleaned:
                    continue
                display_val = '، '.join(cleaned)
            else:
                display_val = str(val).strip()
                if not display_val:
                    continue
        else:
            if val is None:
                continue
            display_val = str(val).strip()
            if not display_val:
                continue

        result.append({
            'key': cfg.field_key,
            'label': cfg.display_name,
            'field_type': cfg.field_type,
            'value': display_val,
        })
    return result


def get_contact_kpis(user, contact, perms, customer_account=None, vendor_account=None, open_todos_count=0):
    """Lightweight aggregate KPI strip — 1 indexed query per authorized module, zero row hydration."""
    kpis = {
        'open_todos_count': open_todos_count,
        'visits': None,
        'sales': None,
        'collections': None,
        'customer_balance': None,
        'vendor_balance': None,
    }

    if perms['can_view_visits_list']:
        v_qs = get_scoped_queryset(Visit.objects.filter(contact=contact), user, 'visit')
        agg = v_qs.aggregate(
            total=Count('id'),
            qualifying=Count('id', filter=COMPLETED_VISIT_Q),
            unsuccessful=Count('id', filter=UNSUCCESSFUL_FINISHED_VISIT_Q),
            pending=Count('id', filter=Q(approval_status='pending')),
            last_visit_date=Max('date', filter=COMPLETED_VISIT_Q),
        )
        kpis['visits'] = agg

    if contact.is_customer and perms['can_view_sales_orders']:
        so_qs = get_scoped_queryset(
            SalesOrder.objects.filter(customer=contact).exclude(status='cancelled'),
            user,
            'salesorder',
        )
        so_agg = so_qs.aggregate(
            orders_count=Count('id'),
            gross_sales=Sum('grand_total'),
        )
        gross = so_agg['gross_sales'] or Decimal('0.00')
        returns_total = Decimal('0.00')
        returns_count = 0
        if perms['can_view_sales_returns']:
            sr_qs = get_scoped_queryset(
                SalesReturnOrder.objects.filter(customer=contact).exclude(status='cancelled'),
                user,
                'salesreturnorder',
            )
            sr_agg = sr_qs.aggregate(cnt=Count('id'), total=Sum('grand_total'))
            returns_total = sr_agg['total'] or Decimal('0.00')
            returns_count = sr_agg['cnt'] or 0
        kpis['sales'] = {
            'orders_count': so_agg['orders_count'] or 0,
            'gross_sales': gross,
            'returns_count': returns_count,
            'returns_total': returns_total,
            'net_sales': gross - returns_total,
        }

    if contact.is_customer and perms['can_view_collections']:
        col_qs = get_scoped_queryset(
            Collection.objects.filter(customer=contact, is_reversed=False),
            user,
            'collection',
        )
        col_agg = col_qs.aggregate(count=Count('id'), total=Sum('amount'))
        kpis['collections'] = {
            'count': col_agg['count'] or 0,
            'total': col_agg['total'] or Decimal('0.00'),
        }

    if contact.is_customer and customer_account is not None:
        from sales.services import CustomerAccountService
        cm = CustomerAccountService.compute_accounts_due_metrics([customer_account]).get(customer_account.id, {})
        bal = cm.get('effective_balance', customer_account.current_balance) or Decimal('0.00')
        ovd = cm.get('overdue_balance', getattr(customer_account, 'overdue_balance', Decimal('0.00'))) or Decimal('0.00')
        due_month = cm.get('due_this_month_balance', getattr(customer_account, 'due_this_month_balance', Decimal('0.00'))) or Decimal('0.00')
        credit_limit = contact.credit_limit or Decimal('0.00')
        is_exceeded = bool(credit_limit > 0 and bal > credit_limit)
        utilization_pct = (
            min(Decimal('999.9'), (bal / credit_limit * Decimal('100')).quantize(Decimal('0.1')))
            if credit_limit > 0
            else None
        )
        kpis['customer_balance'] = {
            'current_balance': bal,
            'overdue_balance': ovd,
            'due_this_month_balance': due_month,
            'credit_limit': credit_limit,
            'credit_period_days': contact.credit_period_days,
            'is_exceeded': is_exceeded,
            'utilization_pct': utilization_pct,
        }

    if contact.is_supplier and vendor_account is not None:
        from treasury.services import TreasuryService
        vm = TreasuryService.compute_vendor_due_metrics([vendor_account]).get(vendor_account.id, {})
        kpis['vendor_balance'] = {
            'current_balance': vm.get('effective_balance', vendor_account.current_balance) or Decimal('0.00'),
            'overdue_balance': vm.get('overdue_balance', vendor_account.overdue_balance) or Decimal('0.00'),
        }

    return kpis


def _format_visit_time_display(visit):
    """Human-readable visit time string without fabricating missing historical timestamps."""
    if visit.started_at and visit.ended_at:
        s_local = timezone.localtime(visit.started_at).strftime('%I:%M %p')
        e_local = timezone.localtime(visit.ended_at).strftime('%I:%M %p')
        return f"{s_local} - {e_local}"
    if visit.started_at:
        return timezone.localtime(visit.started_at).strftime('%I:%M %p')
    if visit.formatted_time:
        return visit.formatted_time
    if visit.visit_time:
        return timezone.localtime(visit.visit_time).strftime('%I:%M %p')
    return '—'


def _extract_visit_row_notes(visit):
    """Reuse canonical extract_visit_notes(visit) with planned_source_item.notes fallback."""
    notes = extract_visit_notes(visit)
    if notes == '—':
        planned_item = getattr(visit, 'planned_source_item', None)
        if planned_item and (planned_item.notes or '').strip():
            return planned_item.notes.strip()
    return notes


def get_contact_visits_page(
    user,
    contact,
    perms,
    *,
    page=1,
    per_page=15,
    status='',
    approval_status='',
    outcome='',
    date_from='',
    date_to='',
):
    """
    Paginated, DataScope-enforced Visits page for Contact Detail.
    Paginates first, then hydrates only the current page with batch Q&A product lookup (O(1) queries).
    """
    if not perms['can_view_visits_list']:
        return None

    qs = get_scoped_queryset(Visit.objects.filter(contact=contact), user, 'visit')
    qs = apply_visits_ordering(qs)

    def _norm_list(val, allowed):
        if not val:
            return []
        raw = [val] if isinstance(val, str) else list(val)
        out = []
        for item in raw:
            for part in str(item).split(','):
                p = part.strip()
                if p and p in allowed and p not in out:
                    out.append(p)
        return out

    status_list = _norm_list(status, {'planned', 'started', 'finished', 'cancelled'})
    approval_list = _norm_list(approval_status, {'pending', 'approved', 'disapproved'})
    outcome_list = _norm_list(outcome, {'counted', 'unsuccessful', 'unknown'})

    if status_list:
        qs = qs.filter(status__in=status_list)
    if approval_list:
        qs = qs.filter(approval_status__in=approval_list)
    if outcome_list:
        qs = qs.filter(status='finished', outcome_eligibility__in=outcome_list)
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)

    try:
        per_page_int = max(1, min(50, int(per_page)))
    except (TypeError, ValueError):
        per_page_int = 15

    paginator = Paginator(qs, per_page_int)
    page_obj = paginator.get_page(page)

    page_ids = [v.pk for v in page_obj.object_list]
    if page_ids:
        hydrated_by_id = {
            v.pk: v
            for v in Visit.objects.filter(pk__in=page_ids)
            .select_related(
                'template',
                'owner',
                'created_by',
                'contact_address',
                'contact_address__area',
                'contact_address__brick',
                'planned_source_item',
            )
            .prefetch_related('template__questions', 'detailed_products')
        }
        ordered_visits = [hydrated_by_id[vid] for vid in page_ids if vid in hydrated_by_id]
        preload_visit_qa_product_map(ordered_visits)

        can_view_detail = perms['can_view_visit_detail']
        for v in ordered_visits:
            v.display_time = _format_visit_time_display(v)
            v.display_notes = _extract_visit_row_notes(v)
            # Approved Decision 3: only finished visits get an outcome label
            if v.status == 'finished':
                v.display_outcome = _visit_outcome_label(v)
            else:
                v.display_outcome = '—'
            v.detail_url = reverse('visit_detail', args=[v.pk]) if can_view_detail else ''
        page_obj.object_list = ordered_visits

    return page_obj


def get_contact_planned_visits(user, contact, perms, limit=10):
    """Upcoming unexecuted PlannedVisitItem records for this contact (DataScope-enforced)."""
    if not perms['can_view_planned_visits']:
        return []
    today = timezone.localdate()
    qs = get_scoped_queryset(
        PlannedVisitItem.objects.filter(
            contact=contact,
            is_executed=False,
            plan_day__date__gte=today,
        ).select_related('plan_day', 'plan_day__assignee', 'template', 'plan')
        .order_by('plan_day__date', 'order', 'id'),
        user,
        'plannedvisititem',
    )
    return list(qs[:limit])


def get_contact_sales_bundle(
    user,
    contact,
    perms,
    *,
    orders_page=1,
    returns_page=1,
    collections_page=1,
    per_page=10,
):
    """Independently permission-gated & paginated Sales, Returns, Products Purchased, and Collections."""
    bundle = {
        'sales_orders_page': None,
        'sales_returns_page': None,
        'products_purchased': [],
        'collections_page': None,
    }
    if not contact.is_customer:
        return bundle

    if perms['can_view_sales_orders']:
        so_qs = get_scoped_queryset(
            SalesOrder.objects.filter(customer=contact)
            .select_related('created_by')
            .order_by('-order_date', '-id'),
            user,
            'salesorder',
        )
        so_page = Paginator(so_qs, per_page).get_page(orders_page)
        so_rows = list(so_page.object_list)
        SalesOrder.hydrate_payment_totals(so_rows)
        so_page.object_list = so_rows
        bundle['sales_orders_page'] = so_page

        # DB-level Products Purchased aggregation across scoped non-cancelled orders
        non_cancelled_orders = get_scoped_queryset(
            SalesOrder.objects.filter(customer=contact).exclude(status='cancelled'),
            user,
            'salesorder',
        )
        bundle['products_purchased'] = list(
            SalesOrderItem.objects.filter(order__in=non_cancelled_orders)
            .values('product_id', 'product__name', 'product__sku_code')
            .annotate(
                total_qty=Sum('quantity'),
                net_value=Sum(
                    ExpressionWrapper(
                        F('subtotal') - F('discount_amount') + F('tax_amount'),
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    )
                ),
                last_order_date=Max('order__order_date'),
                order_count=Count('order_id', distinct=True),
            )
            .order_by('-net_value', '-total_qty')[:25]
        )

    if perms['can_view_sales_returns']:
        sr_qs = get_scoped_queryset(
            SalesReturnOrder.objects.filter(customer=contact)
            .select_related('created_by', 'sales_order')
            .order_by('-order_date', '-id'),
            user,
            'salesreturnorder',
        )
        bundle['sales_returns_page'] = Paginator(sr_qs, per_page).get_page(returns_page)

    if perms['can_view_collections']:
        col_qs = get_scoped_queryset(
            Collection.objects.filter(customer=contact)
            .select_related('created_by', 'sales_order', 'vault')
            .order_by('-collection_date', '-id'),
            user,
            'collection',
        )
        bundle['collections_page'] = Paginator(col_qs, per_page).get_page(collections_page)

    return bundle


def get_contact_purchases_bundle(
    user,
    contact,
    perms,
    *,
    orders_page=1,
    returns_page=1,
    payments_page=1,
    per_page=10,
):
    """Independently permission-gated & paginated Purchase Orders, Returns, and Vendor Payments."""
    bundle = {
        'purchase_orders_page': None,
        'purchase_returns_page': None,
        'vendor_payments_page': None,
    }
    if not contact.is_supplier:
        return bundle

    if perms['can_view_purchase_orders']:
        po_qs = get_scoped_queryset(
            PurchaseOrder.objects.filter(supplier=contact)
            .select_related('created_by')
            .order_by('-order_date', '-id'),
            user,
            'purchaseorder',
        )
        po_page = Paginator(po_qs, per_page).get_page(orders_page)
        po_rows = list(po_page.object_list)
        PurchaseOrder.hydrate_payment_totals(po_rows)
        po_page.object_list = po_rows
        bundle['purchase_orders_page'] = po_page

    if perms['can_view_purchase_returns']:
        pr_qs = get_scoped_queryset(
            PurchaseReturnOrder.objects.filter(supplier=contact)
            .select_related('created_by', 'purchase_order')
            .order_by('-order_date', '-id'),
            user,
            'purchasereturnorder',
        )
        bundle['purchase_returns_page'] = Paginator(pr_qs, per_page).get_page(returns_page)

    if perms['can_view_vendor_payments']:
        vp_qs = get_scoped_queryset(
            VendorPayment.objects.filter(supplier=contact)
            .select_related('created_by', 'purchase_order', 'vault')
            .order_by('-payment_date', '-id'),
            user,
            'vendorpayment',
        )
        bundle['vendor_payments_page'] = Paginator(vp_qs, per_page).get_page(payments_page)

    return bundle


def get_contact_agreements_page(user, contact, perms, *, page=1, per_page=10):
    """Paginated, DataScope-enforced Agreements for this contact (primary or related_contacts)."""
    if not perms['can_view_agreements_list']:
        return None
    qs = get_scoped_queryset(
        Agreement.objects.filter(Q(customer=contact) | Q(related_contacts=contact))
        .select_related('type', 'position', 'created_by', 'approved_by')
        .distinct()
        .order_by('-date', '-id'),
        user,
        'agreement',
    )
    return Paginator(qs, per_page).get_page(page)

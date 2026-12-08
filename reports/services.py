import datetime
from decimal import Decimal
from django.db import models
from django.db.models import Sum, Count, Max, Min, Q, Avg, F, Case, When, Value, DecimalField, IntegerField
from django.utils import timezone
from django.http import HttpResponse

from accounts.permissions import get_scoped_queryset, get_visible_assignees_queryset
from accounts.scope_service import ScopeResolutionService
from contacts.models import Contact
from sales.models import SalesOrder, SalesOrderItem, SalesReturnOrder, SalesReturnOrderItem, Collection, CustomerAccount, CustomerTransaction
from purchases.models import PurchaseOrder, PurchaseOrderItem
from inventory.models import Warehouse, InventoryStock
from activities.models import Visit, PlannedVisitDay, PlannedVisitItem, Agreement, VisitSampleItem, VisitExpense
from reports.models import SalesTarget, CustomerCall, CoachingEvaluation
from master_data.models import Area
from master_data.date_filter_utils import PRESET_LABELS_AR, resolve_date_range
from master_data.services import SettingsService
from reports.visit_analytics import (
    ACTIVE_ELIGIBLE_ACCOUNT_Q,
    COMPLETED_VISIT_Q,
    PLANNED_COMPLETED_Q,
    PLANNED_INCOMPLETE_Q,
    UNLINKED_PLANNED_ITEM_Q,
    UNPLANNED_COMPLETED_Q,
    UNPLANNED_IN_PROGRESS_Q,
    UNCLASSIFIED_GROUP_CODE,
    UNCLASSIFIED_GROUP_NAME,
    VisitAnalyticsService,
    compute_prior_period,
    _apply_contact_filters,
    _build_rep_contacts_q,
)


def parse_date_range(period=None, start_date_str=None, end_date_str=None):
    """
    Unified date-range parser delegating to `master_data.date_filter_utils.resolve_date_range`
    (Africa/Cairo via `timezone.localdate()`, Saturday -> Friday weeks, full current month).
    Returns (start_date, end_date, prior_start_date, prior_end_date, period_label).
    """
    params = {}
    if period:
        params['period'] = str(period).strip()
    if start_date_str:
        params['start_date'] = str(start_date_str).strip()
    if end_date_str:
        params['end_date'] = str(end_date_str).strip()

    start_date, end_date, active_preset, start_s, end_s = resolve_date_range(
        params, default_preset='this_month'
    )
    if not start_date or not end_date:
        start_date, end_date, active_preset, start_s, end_s = resolve_date_range(
            {}, default_preset='this_month'
        )
    prior_start, prior_end = compute_prior_period(start_date, end_date, active_preset)
    if active_preset == 'custom':
        period_label = f"من {start_s} إلى {end_s}"
    else:
        period_label = PRESET_LABELS_AR.get(active_preset, 'الشهر الحالي')
    return start_date, end_date, prior_start, prior_end, period_label


def calculate_variance(current, prior):
    """Safely calculates percentage change between current and prior metric."""
    c = float(current or 0)
    p = float(prior or 0)
    if p == 0:
        return 100.0 if c > 0 else 0.0
    return round(((c - p) / p) * 100.0, 1)


def safe_div(numerator, denominator, precision=2, default=0.0):
    """Safely performs division without ZeroDivisionError."""
    num = float(numerator or 0)
    den = float(denominator or 0)
    if den == 0:
        return default
    return round(num / den, precision)


def calculate_expected_working_days(start_date, end_date):
    """Calculates official business days in date range (excluding Fridays & Saturdays)."""
    cur = start_date
    working_days = 0
    while cur <= end_date:
        # In Egypt: Friday=4, Saturday=5 in Python weekday() (Monday=0)
        if cur.weekday() not in (4, 5):
            working_days += 1
        cur += datetime.timedelta(days=1)
    return max(1, working_days)


# ==============================================================================
# PERFORMANCE AGGREGATION SERVICES
# ==============================================================================

def _normalize_legacy_filters(user, start_date, end_date, filters=None):
    """
    Normalize a legacy dict `filters` (or an already-resolved filter dict from
    `resolve_performance_filters`) into a strictly scope-validated filter dict.
    """
    filters = dict(filters or {})
    if 'unauthorized_filter' in filters and 'account_status' in filters:
        rf = dict(filters)
        rf['start_date'] = start_date
        rf['end_date'] = end_date
        return rf

    from accounts.models import User as AccUser
    unauthorized = False
    is_super = bool(user.is_superuser or getattr(user, 'is_super_admin', False))
    act_scope = 'all' if is_super else ScopeResolutionService.get_user_scope(user, 'activities', 'view')
    can_select_rep = is_super or act_scope in ('area', 'all')

    rep_ids = []
    selected_reps = []
    raw_reps = filters.get('rep_ids')
    if raw_reps is None and filters.get('rep_id') not in (None, '', 'all'):
        raw_reps = [filters.get('rep_id')]
    if raw_reps:
        parsed_pids = []
        for raw_r in (raw_reps if isinstance(raw_reps, (list, tuple, set)) else [raw_reps]):
            if raw_r in (None, '', 'all'):
                continue
            try:
                pid = int(raw_r)
                if pid not in parsed_pids:
                    parsed_pids.append(pid)
            except (TypeError, ValueError):
                continue
        if parsed_pids:
            allowed_ids = set(get_visible_assignees_queryset(user, module='activities').values_list('id', flat=True))
            allowed_ids.add(user.pk)
            if not can_select_rep:
                if all(pid == user.pk for pid in parsed_pids):
                    rep_ids = [user.pk]
                    selected_reps = [user]
                else:
                    unauthorized = True
            else:
                valid_pids = [pid for pid in parsed_pids if pid in allowed_ids]
                if len(valid_pids) != len(parsed_pids):
                    unauthorized = True
                if valid_pids:
                    rep_ids = valid_pids
                    fetched_reps = {
                        u.id: u
                        for u in AccUser.objects.prefetch_related('assigned_areas').filter(pk__in=rep_ids)
                    }
                    selected_reps = [fetched_reps[pid] for pid in rep_ids if pid in fetched_reps]
                else:
                    unauthorized = True
    rep_id = rep_ids[0] if len(rep_ids) == 1 else None
    selected_rep = selected_reps[0] if len(selected_reps) == 1 else None

    gov_act = ScopeResolutionService.get_scoped_choices(user, 'governorates', 'activities')
    gov_con = ScopeResolutionService.get_scoped_choices(user, 'governorates', 'contacts')
    auth_gov_ids = set(gov_act.values_list('id', flat=True)) | set(gov_con.values_list('id', flat=True))

    brick_act = ScopeResolutionService.get_scoped_choices(user, 'bricks', 'activities')
    brick_con = ScopeResolutionService.get_scoped_choices(user, 'bricks', 'contacts')
    auth_brick_ids = set(brick_act.values_list('id', flat=True)) | set(brick_con.values_list('id', flat=True))

    area_ids = []
    raw_areas = filters.get('area_ids') or ([filters['area_id']] if filters.get('area_id') else [])
    parsed_areas = []
    for a in raw_areas:
        try:
            parsed_areas.append(int(a))
        except (TypeError, ValueError):
            continue
    if parsed_areas:
        area_ids = [a for a in parsed_areas if a in auth_gov_ids]
        if not area_ids:
            unauthorized = True

    brick_ids = []
    raw_bricks = filters.get('brick_ids') or ([filters['brick_id']] if filters.get('brick_id') else [])
    parsed_bricks = []
    for b in raw_bricks:
        try:
            parsed_bricks.append(int(b))
        except (TypeError, ValueError):
            continue
    if parsed_bricks:
        brick_ids = [b for b in parsed_bricks if b in auth_brick_ids]
        if not brick_ids:
            unauthorized = True

    account_types = list(filters.get('account_types') or [])
    if filters.get('account_type') and filters['account_type'] not in account_types:
        account_types.append(str(filters['account_type']).strip())
    account_types = [t for t in account_types if t and t.lower() not in ('all', 'nan', 'none')]

    account_status = (filters.get('account_status') or 'customer').strip().lower()
    if account_status not in ('all', 'customer', 'lead'):
        account_status = 'customer'

    contact_id = None
    if filters.get('contact_id'):
        try:
            cid = int(filters['contact_id'])
        except (TypeError, ValueError):
            cid = None
        if cid is not None:
            if get_scoped_queryset(Contact.objects.filter(ACTIVE_ELIGIBLE_ACCOUNT_Q, pk=cid), user, 'contact').exists():
                contact_id = cid
            else:
                unauthorized = True

    return {
        'start_date': start_date,
        'end_date': end_date,
        'rep_id': rep_id,
        'rep_ids': rep_ids,
        'selected_rep': selected_rep,
        'selected_reps': selected_reps,
        'area_ids': area_ids,
        'brick_ids': brick_ids,
        'selected_group': filters.get('selected_group'),
        'selected_group_code': filters.get('selected_group_code', ''),
        'account_types': account_types,
        'account_status': account_status,
        'contact_id': contact_id,
        'unauthorized_filter': unauthorized,
        'active_groups': filters.get('active_groups') or SettingsService.get_account_type_report_groups(active_only=True),
    }


def get_performance_overview_data(user, start_date, end_date, prior_start, prior_end, filters=None):
    """
    Computes all Performance Overview KPIs, Visit Analytics Bundle (planned/unplanned,
    working days, avg visits/day, dynamic account-type groups, daily activity series,
    visited/unvisited accounts reconciliation), and commercial metrics.
    """
    rf_cur = _normalize_legacy_filters(user, start_date, end_date, filters)
    rf_prior = dict(rf_cur, start_date=prior_start, end_date=prior_end)

    cur_scoped = VisitAnalyticsService.build_scoped_querysets(user, rf_cur)
    prior_scoped = VisitAnalyticsService.build_scoped_querysets(user, rf_prior)

    cur_bundle = VisitAnalyticsService.get_analytics_bundle(
        user, rf_cur, include_daily_series=True, include_groups=True, precomputed_scoped=cur_scoped
    )
    prior_bundle = VisitAnalyticsService.get_analytics_bundle(
        user, rf_prior, include_daily_series=False, include_groups=False, precomputed_scoped=prior_scoped
    )

    from accounts.permissions import has_perm_or_admin
    can_view_orders = has_perm_or_admin(user, 'sales:orders/list')
    can_view_collections = has_perm_or_admin(user, 'sales:collections/list')

    # Commercial & Coaching scoped querysets
    if rf_cur.get('unauthorized_filter'):
        orders_qs = SalesOrder.objects.none()
        collections_qs = Collection.objects.none()
        expenses_qs = VisitExpense.objects.none()
        coaching_qs = CoachingEvaluation.objects.none()
        cur_completed_visits_qs = Visit.objects.none()
        prior_completed_visits_qs = Visit.objects.none()
    else:
        _, cur_period_visits, _, _ = cur_scoped
        _, prior_period_visits, _, _ = prior_scoped
        has_m2m_geo = bool(rf_cur.get('area_ids') or rf_cur.get('brick_ids') or rf_cur.get('rep_ids') or rf_cur.get('rep_id'))
        if has_m2m_geo:
            cur_completed_visits_qs = Visit.objects.filter(id__in=cur_period_visits.values('id')).filter(COMPLETED_VISIT_Q)
            prior_completed_visits_qs = Visit.objects.filter(id__in=prior_period_visits.values('id')).filter(COMPLETED_VISIT_Q)
        else:
            cur_completed_visits_qs = cur_period_visits.filter(COMPLETED_VISIT_Q)
            prior_completed_visits_qs = prior_period_visits.filter(COMPLETED_VISIT_Q)

        orders_qs = (
            get_scoped_queryset(SalesOrder.objects.exclude(status__in=['cancelled', 'rejected']), user, 'salesorder')
            if can_view_orders else SalesOrder.objects.none()
        )
        collections_qs = (
            get_scoped_queryset(Collection.objects.filter(is_reversed=False), user, 'collection')
            if can_view_collections else Collection.objects.none()
        )
        expenses_qs = get_scoped_queryset(VisitExpense.objects.all(), user, 'visitexpense')
        coaching_qs = get_scoped_queryset(CoachingEvaluation.objects.all(), user, 'coachingevaluation')

        effective_rep_ids = rf_cur.get('rep_ids') or ([rf_cur['rep_id']] if rf_cur.get('rep_id') else [])
        if effective_rep_ids:
            orders_qs = orders_qs.filter(created_by_id__in=effective_rep_ids)
            collections_qs = collections_qs.filter(created_by_id__in=effective_rep_ids)
            expenses_qs = expenses_qs.filter(visit__owner_id__in=effective_rep_ids)
            coaching_qs = coaching_qs.filter(rep_id__in=effective_rep_ids)
        if rf_cur.get('area_ids'):
            aids = rf_cur['area_ids']
            orders_qs = orders_qs.filter(Q(customer__area_id__in=aids) | Q(customer__brick__parent_id__in=aids))
            collections_qs = collections_qs.filter(Q(customer__area_id__in=aids) | Q(customer__brick__parent_id__in=aids))
            expenses_qs = expenses_qs.filter(Q(visit__contact__area_id__in=aids) | Q(visit__contact__brick__parent_id__in=aids))
        if rf_cur.get('brick_ids'):
            bids = rf_cur['brick_ids']
            orders_qs = orders_qs.filter(customer__brick_id__in=bids)
            collections_qs = collections_qs.filter(customer__brick_id__in=bids)
            expenses_qs = expenses_qs.filter(visit__contact__brick_id__in=bids)
        if rf_cur.get('contact_id'):
            cid = rf_cur['contact_id']
            orders_qs = orders_qs.filter(customer_id=cid)
            collections_qs = collections_qs.filter(customer_id=cid)
            expenses_qs = expenses_qs.filter(visit__contact_id=cid)

    def _build_period_dict(bundle, completed_v_qs, s_date, e_date):
        acc = bundle['accounts_summary']
        expected_days = calculate_expected_working_days(s_date, e_date)
        field_days = bundle['working_days']
        off_field_days = max(0, expected_days - field_days)

        det_agg = completed_v_qs.aggregate(
            det_cnt=Count('detailed_products'),
            det_vis=Count('id', filter=Q(detailed_products__isnull=False), distinct=True),
        )
        detailing_count = det_agg['det_cnt'] or 0
        visits_with_detailing = det_agg['det_vis'] or 0
        avg_detailing = safe_div(detailing_count, visits_with_detailing, 1)

        if can_view_orders:
            o_agg = orders_qs.filter(order_date__gte=s_date, order_date__lte=e_date).aggregate(
                cnt=Count('id', distinct=True), total=Sum('grand_total')
            )
        else:
            o_agg = {'cnt': 0, 'total': Decimal('0.00')}
        if can_view_collections:
            c_agg = collections_qs.filter(collection_date__gte=s_date, collection_date__lte=e_date).aggregate(
                cnt=Count('id', distinct=True), total=Sum('amount')
            )
        else:
            c_agg = {'cnt': 0, 'total': Decimal('0.00')}
        # Visit expenses intentionally include ALL finished non-disapproved visits (including unsuccessful),
        # because field expenses reflect actual money spent regardless of visit outcome.
        e_total = expenses_qs.filter(
            visit__date__gte=s_date, visit__date__lte=e_date, visit__status='finished'
        ).exclude(visit__approval_status='disapproved').aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
        assessments_count = coaching_qs.filter(date__gte=s_date, date__lte=e_date).count()

        freq = acc['visit_frequency']
        daily_rate = bundle['avg_visits_per_working_day']

        return {
            'total_contacts': acc['eligible_accounts'],
            'visited_contacts': acc['visited_accounts'],
            'unvisited_contacts': acc['unvisited_accounts'],
            'coverage_pct': acc['coverage_pct'],
            'total_visits': bundle['total_completed_visits'],
            'frequency': freq,
            'frequency_ach_pct': safe_div(freq * 100, 2.0, 1),
            'expected_days': expected_days,
            'calendar_days': bundle['calendar_days'],
            'field_days': field_days,
            'off_field_days': off_field_days,
            'daily_rate': daily_rate,
            'avg_visits_per_calendar_day': bundle['avg_visits_per_calendar_day'],
            'daily_rate_ach_pct': safe_div(daily_rate * 100, 10.0, 1),
            'smart_daily_rate': bundle['avg_visits_per_calendar_day'],
            'avg_visit_duration_mins': bundle['avg_visit_duration_mins'],
            'avg_working_hours': bundle['avg_working_hours'],
            'detailing_count': detailing_count,
            'avg_detailing': avg_detailing,
            'planned_visits': bundle['planned_completed'],
            'planned_completed': bundle['planned_completed'],
            'planned_incomplete': bundle['planned_incomplete'],
            'planned_total': bundle['planned_total'],
            'unplanned_visits': bundle['unplanned_completed'],
            'unplanned_in_progress': bundle['unplanned_in_progress'],
            'planned_pct': bundle['planned_share_pct'],
            'unplanned_pct': bundle['unplanned_share_pct'],
            'plan_ach_pct': bundle['plan_completion_pct'],
            'double_visits': bundle['double_visits'],
            'double_visits_pct': bundle['double_visits_pct'],
            'assessments_count': assessments_count,
            'expenses_total': e_total,
            'sales_count': o_agg['cnt'] or 0,
            'sales_total': o_agg['total'] or Decimal('0.00'),
            'collections_count': c_agg['cnt'] or 0,
            'collections_total': c_agg['total'] or Decimal('0.00'),
        }

    current = _build_period_dict(cur_bundle, cur_completed_visits_qs, start_date, end_date)
    prior = _build_period_dict(prior_bundle, prior_completed_visits_qs, prior_start, prior_end)

    kpis = {
        'coverage': {
            'value': current['coverage_pct'],
            'unit': '%',
            'label': 'نسبة التغطية',
            'variance': calculate_variance(current['coverage_pct'], prior['coverage_pct']),
            'icon': 'pie_chart',
            'detail': f"{current['visited_contacts']} مزار / {current['total_contacts']} مستهدف",
        },
        'plan_ach': {
            'value': current['plan_ach_pct'],
            'unit': '%',
            'label': 'تحقيق خطة الزيارات',
            'variance': calculate_variance(current['plan_ach_pct'], prior['plan_ach_pct']),
            'icon': 'event_available',
            'detail': f"{current['planned_completed']} من {current['planned_total']} مخططة",
        },
        'field_days': {
            'value': current['field_days'],
            'unit': 'يوم',
            'label': 'أيام العمل الفعلية',
            'variance': calculate_variance(current['field_days'], prior['field_days']),
            'icon': 'work_history',
            'detail': f"من {current['calendar_days']} يوم تقويمي",
        },
        'daily_rate': {
            'value': current['daily_rate'],
            'unit': 'زيارة/يوم',
            'label': 'متوسط الزيارات / يوم عمل',
            'variance': calculate_variance(current['daily_rate'], prior['daily_rate']),
            'icon': 'speed',
            'detail': f"تقويمي: {current['avg_visits_per_calendar_day']} / يوم",
        },
        'total_visits': {
            'value': current['total_visits'],
            'unit': 'زيارة',
            'label': 'إجمالي الزيارات المكتملة',
            'variance': calculate_variance(current['total_visits'], prior['total_visits']),
            'icon': 'verified',
            'detail': f"مخططة: {current['planned_completed']} | غير مخططة: {current['unplanned_visits']}",
        },
        'frequency': {
            'value': current['frequency'],
            'unit': '',
            'label': 'معدل التكرار (Frequency)',
            'variance': calculate_variance(current['frequency'], prior['frequency']),
            'icon': 'sync',
            'detail': 'متوسط الزيارات لكل حساب مزار',
        },
        'avg_visit_duration': {
            'value': current['avg_visit_duration_mins'],
            'unit': 'دقيقة',
            'label': 'متوسط مدة الزيارة',
            'variance': calculate_variance(current['avg_visit_duration_mins'], prior['avg_visit_duration_mins']),
            'icon': 'timer',
            'detail': f"ساعات اليوم: {current['avg_working_hours']} س",
        },
        'detailing_count': {
            'value': current['detailing_count'],
            'unit': 'مرة',
            'label': 'شرح المنتجات (Detailing)',
            'variance': calculate_variance(current['detailing_count'], prior['detailing_count']),
            'icon': 'medical_services',
            'detail': f"متوسط: {current['avg_detailing']} بالزيارة",
        },
        'double_visits': {
            'value': current['double_visits'],
            'unit': 'زيارة',
            'label': 'الزيارات المزدوجة',
            'variance': calculate_variance(current['double_visits'], prior['double_visits']),
            'icon': 'groups',
            'detail': f"نسبة: {current['double_visits_pct']}% من المكتملة",
        },
        'assessments_count': {
            'value': current['assessments_count'],
            'unit': 'تقييم',
            'label': 'تقييمات الكوتشينج',
            'variance': calculate_variance(current['assessments_count'], prior['assessments_count']),
            'icon': 'rate_review',
            'detail': 'جلسات تقييم المشرفين',
        },
        'expenses_total': {
            'value': float(current['expenses_total']),
            'unit': 'ج.م',
            'label': 'المصروفات الميدانية',
            'variance': calculate_variance(current['expenses_total'], prior['expenses_total']),
            'icon': 'receipt_long',
            'detail': 'إجمالي نفقات الزيارات',
        },
        'sales_total': {
            'value': float(current['sales_total']),
            'unit': 'ج.م',
            'label': 'قيمة أوامر البيع',
            'variance': calculate_variance(current['sales_total'], prior['sales_total']),
            'icon': 'shopping_bag',
            'detail': f"{current['sales_count']} أمر بيع",
        },
        'collections_total': {
            'value': float(current['collections_total']),
            'unit': 'ج.م',
            'label': 'إجمالي التحصيلات',
            'variance': calculate_variance(current['collections_total'], prior['collections_total']),
            'icon': 'payments',
            'detail': f"{current['collections_count']} سند تحصيل",
        },
    }

    # Top Detailed Products (qualifying completed visits only)
    top_products_raw = (
        cur_completed_visits_qs.filter(detailed_products__isnull=False)
        .order_by()
        .values('detailed_products__id', 'detailed_products__name', 'detailed_products__sku_code')
        .annotate(count=Count('detailed_products__id'))
        .order_by('-count')[:10]
    )
    total_det = current['detailing_count'] or 1
    top_detailed_products = [
        {
            'id': p['detailed_products__id'],
            'name': p['detailed_products__name'],
            'code': p['detailed_products__sku_code'],
            'count': p['count'],
            'share_pct': safe_div(p['count'] * 100, total_det, 1),
        }
        for p in top_products_raw if p['detailed_products__id']
    ]

    return {
        'kpis': kpis,
        'current': current,
        'prior': prior,
        'analytics': cur_bundle,
        'prior_analytics': prior_bundle,
        'top_detailed_products': top_detailed_products,
    }

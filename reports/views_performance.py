import json
from master_data.formatting import get_currency_symbol as _curr

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from accounts.permissions import get_scoped_queryset, has_perm_or_admin, require_permission
from accounts.services import AuditLogService
from contacts.models import Contact
from master_data.excel_utils import export_structured_report_excel
from master_data.pagination_utils import paginate_queryset
from master_data.pdf_builder import pdf_http_response, render_report_payload_to_pdf
from reports.section_registry import (
    _handle_account_groups,
    _handle_coverage_list,
    _handle_daily_activity,
    _handle_planned_vs_unplanned,
    _handle_unsuccessful_visits,
    _handle_visit_history,
    extract_visit_notes,
)
from reports.services import calculate_variance, get_performance_overview_data
from reports.visit_analytics import (
    ACTIVE_ELIGIBLE_ACCOUNT_Q,
    VisitAnalyticsService,
    resolve_performance_filters,
)


MAX_EXPORT_RANGE_DAYS = 732

EXPORT_SECTION_CHOICES = [
    ('summary', 'ملخص مؤشرات الأداء والزيارات'),
    ('planned_unplanned', 'الزيارات المخططة مقابل غير المخططة'),
    ('groups', 'إحصائيات مجموعات أنواع الحسابات'),
    ('daily', 'النشاط اليومي للزيارات'),
    ('coverage_list', 'قائمة التغطية والحسابات (حسب المجموعات)'),
    ('visit_details', 'تفاصيل الزيارات على مستوى الحساب'),
    ('unsuccessful_visits', 'الزيارات المنتهية غير الناجحة'),
]
DEFAULT_EXPORT_SECTIONS = [
    'summary',
    'planned_unplanned',
    'groups',
    'daily',
    'coverage_list',
    'visit_details',
    'unsuccessful_visits',
]
VALID_EXPORT_SECTIONS = {k for k, _ in EXPORT_SECTION_CHOICES} | {'visited_accounts', 'unvisited_accounts'}


def _visit_outcome_label(v):
    elig = getattr(v, 'outcome_eligibility', '') or ''
    if elig == 'unsuccessful':
        return 'غير ناجحة'
    if elig == 'counted':
        return 'ناجحة'
    if getattr(v, 'status', '') == 'finished':
        return 'مكتملة'
    return '—'


def _extract_visit_notes(v):
    return extract_visit_notes(v)


def _serialize_unsuccessful_visit_row(v, responsible_name='—'):
    area_name = '–'
    brick_name = '–'
    if v.contact:
        area_name = v.contact.area.name if v.contact.area else (v.contact.brick.parent.name if (v.contact.brick and v.contact.brick.parent) else '–')
        brick_name = v.contact.brick.name if v.contact.brick else '–'
    rep_name = (v.owner.name or v.owner.username) if v.owner else '–'
    template_name = (v.template.display_name_ar or v.template.name) if v.template else '–'
    return {
        'id': v.id,
        'serial_num': v.serial_num,
        'visit_url': reverse('visit_detail', args=[v.pk]),
        'date': v.date.isoformat() if v.date else '—',
        'contact_name': v.contact.name if v.contact else '–',
        'contact_code': (v.contact.code or f"#{v.contact.serial_num}") if v.contact else '',
        'contact_url': reverse('contact_detail', args=[v.contact_id]) if v.contact_id else '',
        'account_type': (v.contact.account_type or 'غير مصنف') if v.contact else '–',
        'area_name': area_name,
        'brick_name': brick_name,
        'rep_name': rep_name,
        'responsible_name': responsible_name or '—',
        'template_name': template_name,
        'is_planned': 'مخططة' if v.is_planned else 'غير مخططة',
        'duration_mins': round((v.duration or 0) / 60.0, 1),
        'notes': _extract_visit_notes(v),
    }


def _serialize_account_row(c, responsible_name='—'):
    area_name = c.area.name if c.area else (c.brick.parent.name if (c.brick and c.brick.parent) else '–')
    brick_name = c.brick.name if c.brick else '–'
    last_d = getattr(c, 'last_qualifying_visit_date', None)
    status_ar = 'عميل فعلي' if c.status == 'customer' else ('عميل محتمل' if c.status == 'lead' else c.status_label)
    resp_val = responsible_name or '—'
    return {
        'id': c.id,
        'serial_num': c.serial_num,
        'code': c.code or f"#{c.serial_num}",
        'name': c.name,
        'detail_url': reverse('contact_detail', args=[c.pk]),
        'account_type': c.account_type or 'غير مصنف',
        'status': c.status,
        'status_ar': status_ar,
        'area_name': area_name,
        'brick_name': brick_name,
        'responsible_name': resp_val,
        'rep_name': resp_val,
        'completed_visits': int(getattr(c, 'period_completed_visits', 0) or 0),
        'incomplete_planned': int(getattr(c, 'period_incomplete_planned', 0) or 0),
        'last_visit_date': last_d.isoformat() if last_d else '—',
    }


def _serialize_accounts_batch(contacts_list, viewer, rf=None):
    from django.db.models import Count
    from contacts.responsibility_service import (
        format_responsible_with_visit_counts,
        resolve_responsible_map_for_contacts,
        resolve_responsible_users_map_for_contacts,
    )
    from reports.visit_analytics import COMPLETED_VISIT_Q, VisitAnalyticsService

    if rf is not None and contacts_list:
        cids = [c.id for c in contacts_list if getattr(c, 'id', None) is not None]
        resp_users_map = resolve_responsible_users_map_for_contacts(
            contacts_list, viewer=viewer, module='contacts'
        )
        _, period_visits_qs, _, _ = VisitAnalyticsService.build_scoped_querysets(viewer, rf)
        resp_visit_counts = {}
        if cids:
            for row in (
                period_visits_qs.filter(COMPLETED_VISIT_Q, contact_id__in=cids, owner_id__isnull=False)
                .order_by()
                .values('contact_id', 'owner_id')
                .annotate(cnt=Count('id'))
            ):
                resp_visit_counts[(row['contact_id'], row['owner_id'])] = int(row['cnt'] or 0)
        resp_map = format_responsible_with_visit_counts(
            resp_users_map, resp_visit_counts, empty_value='—'
        )
    else:
        resp_map = resolve_responsible_map_for_contacts(
            contacts_list, viewer=viewer, module='contacts', empty_value='—'
        )
    return [_serialize_account_row(c, responsible_name=resp_map.get(c.id, '—')) for c in contacts_list]


def _serialize_unsuccessful_visits_batch(visits_list, viewer):
    from contacts.responsibility_service import resolve_responsible_map_for_contacts
    contacts_for_map = list({v.contact_id: v.contact for v in visits_list if v.contact_id and v.contact}.values())
    resp_map = resolve_responsible_map_for_contacts(
        contacts_for_map, viewer=viewer, module='contacts', empty_value='—'
    )
    return [
        _serialize_unsuccessful_visit_row(v, responsible_name=resp_map.get(v.contact_id, '—') if v.contact_id else '—')
        for v in visits_list
    ]


@login_required
@require_permission('performance:overview/view')
def performance_overview(request):
    """
    Unified Field Performance & Visit Analytics workspace:
    - Confirmed KPI cards (Working Days, Completed/Planned/Incomplete/Unplanned Visits, Avg/Day, Coverage)
    - Configurable Account-Type Group cards (+ trailing unclassified reconciliation)
    - Bundled ECharts daily visit activity timeline across every calendar day in range
    - AJAX-paginated Visited / Unvisited / All Eligible accounts drill-down
    - Combinable scoped filters + Selective Excel & PDF export with Account Group selection
    """
    rf = resolve_performance_filters(request, default_preset='this_month')
    data = get_performance_overview_data(
        request.user,
        rf['start_date'],
        rf['end_date'],
        rf['prior_start'],
        rf['prior_end'],
        filters=rf,
    )
    analytics = data['analytics']

    initial_tab = (request.GET.get('accounts_tab') or 'visited').strip().lower()
    if initial_tab not in ('visited', 'unvisited', 'all', 'unsuccessful'):
        initial_tab = 'visited'
    if initial_tab == 'unsuccessful':
        initial_accounts_qs = VisitAnalyticsService.get_unsuccessful_visits_queryset(request.user, rf)
        acc_paginator, acc_page = paginate_queryset(request, initial_accounts_qs, default_per_page=15, max_per_page=100)
        initial_accounts = []
        initial_unsuccessful_visits = _serialize_unsuccessful_visits_batch(list(acc_page.object_list), request.user)
    else:
        initial_accounts_qs = VisitAnalyticsService.get_accounts_drilldown_queryset(
            request.user, rf, tab=initial_tab
        )
        acc_paginator, acc_page = paginate_queryset(request, initial_accounts_qs, default_per_page=15, max_per_page=100)
        initial_accounts = _serialize_accounts_batch(list(acc_page.object_list), request.user, rf=rf)
        initial_unsuccessful_visits = []

    can_view_orders = has_perm_or_admin(request.user, 'sales:orders/list') or has_perm_or_admin(request.user, 'sales:orders/view')
    can_view_collections = has_perm_or_admin(request.user, 'sales:collections/list')
    can_view_sales = can_view_orders or can_view_collections
    can_export_overview = has_perm_or_admin(request.user, 'performance:overview/export')
    can_manage_report_groups = has_perm_or_admin(request.user, 'settings:reportGroups/manage')

    # Per-Representative breakdown (Decision 1: shown automatically when >1 rep qualifies)
    acc_s = analytics.get('accounts_summary', {})
    per_rep_stats = VisitAnalyticsService.get_per_rep_statistics(
        request.user,
        rf,
        overall_kpis={
            'completed_visits': analytics.get('total_completed_visits', 0),
            'planned_visits': analytics.get('planned_total', 0),
            'unplanned_visits': analytics.get('unplanned_completed', 0),
            'unsuccessful_visits': analytics.get('unsuccessful_finished_visits', 0),
            'working_days': analytics.get('working_days', 0),
            'avg_visits_per_working_day': analytics.get('avg_visits_per_working_day', 0.0),
            'eligible_accounts': acc_s.get('eligible_accounts', 0),
            'visited_accounts': acc_s.get('visited_accounts', 0),
            'unvisited_accounts': acc_s.get('unvisited_accounts', 0),
            'coverage_pct': acc_s.get('coverage_pct', 0.0),
            'plan_adherence_pct': analytics.get('plan_completion_pct', 0.0),
        },
    )
    from reports.section_registry import build_financial_per_rep_breakdown
    financial_per_rep = build_financial_per_rep_breakdown(request.user, rf) if can_view_sales else None

    chart_payload = {
        'daily_series': analytics['daily_series'],
        'avg_working_day': analytics['avg_visits_per_working_day'],
        'calendar_days': analytics['calendar_days'],
        'start_date': rf['start_date_str'],
        'end_date': rf['end_date_str'],
    }

    # Exportable groups list (active groups + unclassified if present) with counts
    export_group_choices = [
        {
            'key': str(g['id']) if not g.get('is_unclassified') else 'unclassified',
            'name': g['name'],
            'eligible': g['eligible_accounts'],
            'visited': g['visited_accounts'],
            'unvisited': g['unvisited_accounts'],
        }
        for g in (analytics.get('all_group_rows') or [])
    ]

    context = {
        'rf': rf,
        'period': rf['period'],
        'period_label': rf['period_label'],
        'start_date': rf['start_date_str'],
        'end_date': rf['end_date_str'],
        'selected_rep': rf['rep_id'] or '',
        'selected_rep_ids': rf.get('selected_rep_ids') or [],
        'selected_rep_items': rf.get('selected_rep_items') or [],
        'rep_options': rf.get('rep_options') or [],
        'selected_area': rf['area_ids'][0] if len(rf['area_ids']) == 1 else '',
        'selected_area_ids': rf['area_ids'],
        'selected_area_id_strs': rf.get('selected_area_ids') or [],
        'selected_area_items': rf.get('selected_area_items') or [],
        'area_options': rf.get('area_options') or [],
        'selected_brick_ids': rf['brick_ids'],
        'selected_brick_id_strs': rf.get('selected_brick_ids') or [],
        'selected_brick_items': rf.get('selected_brick_items') or [],
        'brick_options': rf.get('brick_options') or [],
        'selected_group_code': rf['selected_group_code'],
        'selected_group_codes': rf.get('selected_group_codes') or [],
        'group_options': (
            [{'value': str(g.id), 'label': g.name} for g in rf['active_groups']]
            + [{'value': 'unclassified', 'label': 'أنواع أخرى غير مصنفة'}]
        ),
        'selected_account_types': rf['account_types'],
        'selected_account_type': rf['account_types'][0] if rf['account_types'] else '',
        'selected_account_status': rf['account_status'],
        'selected_contact': rf['selected_contact'],
        'can_select_rep': rf['can_select_rep'],
        'reps': rf['reps_qs'],
        'areas': rf['areas_qs'],
        'bricks': rf['bricks_qs'],
        'active_groups': rf['active_groups'],
        'available_account_types': rf['available_account_types'],
        'active_filters': rf['active_filters'],
        'active_filters_count': len(rf['active_filters']),
        'kpis': data['kpis'],
        'current': data['current'],
        'prior': data['prior'],
        'analytics': analytics,
        'top_detailed_products': data['top_detailed_products'],
        'chart_payload_json': json.dumps(chart_payload, ensure_ascii=False),
        'initial_tab': initial_tab,
        'initial_accounts': initial_accounts,
        'initial_unsuccessful_visits': initial_unsuccessful_visits,
        'initial_accounts_total': acc_paginator.count,
        'initial_accounts_pages': acc_paginator.num_pages,
        'export_section_choices': EXPORT_SECTION_CHOICES,
        'default_export_sections': DEFAULT_EXPORT_SECTIONS,
        'export_group_choices': export_group_choices,
        'can_view_sales': can_view_sales,
        'can_view_orders': can_view_orders,
        'can_view_collections': can_view_collections,
        'per_rep_stats': per_rep_stats,
        'financial_per_rep': financial_per_rep,
        'can_export_overview': can_export_overview,
        'can_manage_report_groups': can_manage_report_groups,
    }
    return render(request, 'performance/overview.html', context)


@login_required
@require_permission('performance:overview/view')
def performance_overview_accounts_api(request):
    """
    Strictly scoped AJAX endpoint powering the Visited / Unvisited / All Eligible
    accounts drill-down table with server-side pagination, search, and sorting.
    """
    rf = resolve_performance_filters(request, default_preset='this_month', include_ui_options=False)
    tab = (request.GET.get('tab') or 'visited').strip().lower()
    if tab not in ('visited', 'unvisited', 'all'):
        tab = 'visited'
    search_q = (request.GET.get('q') or '').strip()
    sort_by = (request.GET.get('sort') or '').strip()

    qs = VisitAnalyticsService.get_accounts_drilldown_queryset(
        request.user, rf, tab=tab, search_q=search_q, sort_by=sort_by
    )
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=15, max_per_page=100)
    rows = _serialize_accounts_batch(list(page_obj.object_list), request.user, rf=rf)

    return JsonResponse({
        'success': True,
        'tab': tab,
        'page': page_obj.number,
        'num_pages': paginator.num_pages,
        'per_page': paginator.per_page,
        'total_count': paginator.count,
        'has_previous': page_obj.has_previous(),
        'has_next': page_obj.has_next(),
        'rows': rows,
    })


@login_required
@require_permission('performance:overview/view')
def performance_overview_unsuccessful_visits_api(request):
    """
    Strictly scoped AJAX endpoint returning completed unsuccessful visits
    (`UNSUCCESSFUL_FINISHED_VISIT_Q`) for the active period and filters.
    """
    rf = resolve_performance_filters(request, default_preset='this_month', include_ui_options=False)
    search_q = (request.GET.get('q') or '').strip()

    qs = VisitAnalyticsService.get_unsuccessful_visits_queryset(
        request.user, rf, search_q=search_q
    )
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=15, max_per_page=100)
    rows = _serialize_unsuccessful_visits_batch(list(page_obj.object_list), request.user)

    return JsonResponse({
        'success': True,
        'tab': 'unsuccessful',
        'page': page_obj.number,
        'num_pages': paginator.num_pages,
        'per_page': paginator.per_page,
        'total_count': paginator.count,
        'has_previous': page_obj.has_previous(),
        'has_next': page_obj.has_next(),
        'rows': rows,
    })


@login_required
@require_permission('performance:overview/view')
def performance_contacts_search_api(request):
    """
    Scoped live account search for Performance Overview & Reports customer pickers.
    Never exposes inactive or out-of-scope contacts.
    """
    q = (request.GET.get('q') or '').strip()
    qs = get_scoped_queryset(
        Contact.objects.filter(ACTIVE_ELIGIBLE_ACCOUNT_Q).select_related('area', 'brick'),
        request.user,
        'contact',
    )
    if q:
        from master_data.search_utils import filter_by_arabic_search
        qs = filter_by_arabic_search(
            qs,
            ['name', 'code', 'mobile', 'account_type'],
            q,
            raw_fields=['code', 'mobile'],
            numeric_id_field='serial_num',
        ).distinct()
    results = []
    for c in qs.order_by('name')[:30]:
        loc = c.brick.name if c.brick else (c.area.name if c.area else '')
        results.append({
            'id': c.id,
            'name': c.name,
            'code': c.code or f"#{c.serial_num}",
            'account_type': c.account_type or '',
            'status': c.status,
            'location': loc,
        })
    return JsonResponse({'results': results})


def build_performance_overview_export_payload(
    user,
    rf,
    ordered_sections=None,
    coverage_tab='all',
    selected_group_keys=None,
):
    """
    Canonical report payload builder for Performance Overview exports.
    Reuses `reports.section_registry` handlers directly so `performance/overview/`
    and `reports/` routes share ONE single source of truth for data, columns,
    groupings, totals, and unsuccessful-visit classification, and BOTH PDF and
    Excel renderers consume this exact payload verbatim.
    """
    if not ordered_sections:
        ordered_sections = list(DEFAULT_EXPORT_SECTIONS)
    if coverage_tab not in ('visited', 'unvisited', 'all'):
        coverage_tab = 'all'

    data = get_performance_overview_data(
        user,
        rf['start_date'],
        rf['end_date'],
        rf['prior_start'],
        rf['prior_end'],
        filters=rf,
    )
    analytics = data['analytics']
    cur = data['current']
    prior = data['prior']
    acc_sum = analytics['accounts_summary']

    shared_ctx = {
        'analytics': analytics,
        'coverage_tab': coverage_tab,
        'selected_export_groups': selected_group_keys,
    }
    sections_payload = []

    if 'summary' in ordered_sections:
        prior_an = data.get('prior_analytics') or {}
        prior_acc = prior_an.get('accounts_summary') or {}

        def _srow(metric, cur_v, pri_v, note):
            var = calculate_variance(cur_v, pri_v)
            return {'metric': metric, 'val': cur_v, 'prior': pri_v, 'variance': f"{var}%", 'note': note}

        summary_rows = [
            _srow('أيام العمل الفعلية', analytics['working_days'], prior_an.get('working_days', 0), f"من {analytics['calendar_days']} يوم تقويمي"),
            _srow('إجمالي الزيارات المكتملة', analytics['total_completed_visits'], prior_an.get('total_completed_visits', 0), f"مخططة: {analytics['planned_completed']} ({analytics['planned_share_pct']}%) | غير مخططة: {analytics['unplanned_completed']} ({analytics['unplanned_share_pct']}%)"),
            _srow('الزيارات المنتهية غير الناجحة', analytics.get('unsuccessful_finished_visits', 0), prior_an.get('unsuccessful_finished_visits', 0), 'إحصائية منفصلة غير محتسبة ضمن الزيارات الناجحة أو التغطية'),
            {
                'metric': 'نسبة المخطط مقابل غير المخطط',
                'val': f"{analytics['planned_share_pct']}% / {analytics['unplanned_share_pct']}%",
                'prior': f"{prior_an.get('planned_share_pct', 0.0)}% / {prior_an.get('unplanned_share_pct', 0.0)}%",
                'variance': '—',
                'note': f"مخططة {analytics['planned_share_pct']}% مقابل غير مخططة {analytics['unplanned_share_pct']}% من المكتملة",
            },
            _srow('الزيارات المخططة المكتملة', analytics['planned_completed'], prior_an.get('planned_completed', 0), f"نسبة تحقيق الخطة: {analytics['plan_completion_pct']}%"),
            _srow('الزيارات المخططة غير المكتملة', analytics['planned_incomplete'], prior_an.get('planned_incomplete', 0), 'المخططة غير المبدوءة والجارية غير المنتهية'),
            _srow('إجمالي الزيارات المخططة', analytics['planned_total'], prior_an.get('planned_total', 0), 'مكتملة + غير مكتملة'),
            _srow('الزيارات غير المخططة (المكتملة)', analytics['unplanned_completed'], prior_an.get('unplanned_completed', 0), f"جارية الآن: {analytics['unplanned_in_progress']}"),
            _srow('متوسط الزيارات / يوم عمل', analytics['avg_visits_per_working_day'], prior_an.get('avg_visits_per_working_day', 0.0), 'المكتملة ÷ أيام العمل الفعلية'),
            _srow('متوسط الزيارات / يوم تقويمي', analytics['avg_visits_per_calendar_day'], prior_an.get('avg_visits_per_calendar_day', 0.0), 'المكتملة ÷ أيام الفترة'),
            _srow('إجمالي الحسابات المستهدفة', acc_sum['eligible_accounts'], prior_acc.get('eligible_accounts', 0), 'الحسابات النشطة ضمن النطاق والفلاتر'),
            _srow('الحسابات المزارة', acc_sum['visited_accounts'], prior_acc.get('visited_accounts', 0), f"نسبة التغطية: {acc_sum['coverage_pct']}%"),
            *([_srow('الحسابات غير المزارة', acc_sum['unvisited_accounts'], prior_acc.get('unvisited_accounts', 0), 'المستهدفة − المزارة')] if not rf.get('contact_id') else []),
            _srow('معدل التكرار (Frequency)', acc_sum['visit_frequency'], prior_acc.get('visit_frequency', 0.0), 'متوسط الزيارات لكل حساب مزار'),
            _srow('متوسط مدة الزيارة (دقيقة)', analytics['avg_visit_duration_mins'], prior_an.get('avg_visit_duration_mins', 0.0), f"متوسط ساعات اليوم: {analytics['avg_working_hours']} س"),
            _srow('الزيارات المزدوجة', analytics['double_visits'], prior_an.get('double_visits', 0), f"{analytics['double_visits_pct']}%"),
            _srow('مرات شرح المنتجات (Detailing)', cur['detailing_count'], prior['detailing_count'], f"متوسط: {cur['avg_detailing']}"),
            _srow(f'المصروفات الميدانية ({_curr()})', float(cur['expenses_total']), float(prior['expenses_total']), 'إجمالي نفقات الزيارات'),
        ]
        if has_perm_or_admin(user, 'sales:orders/list'):
            summary_rows.append(_srow(f'قيمة أوامر البيع ({_curr()})', float(cur['sales_total']), float(prior['sales_total']), f"{cur['sales_count']} أمر بيع"))
        if has_perm_or_admin(user, 'sales:collections/list'):
            summary_rows.append(_srow(f'إجمالي التحصيلات ({_curr()})', float(cur['collections_total']), float(prior['collections_total']), f"{cur['collections_count']} سند تحصيل"))

        sections_payload.append({
            'key': 'summary',
            'kind': 'table',
            'sheet_title': 'ملخص الأداء',
            'title': 'ملخص مؤشرات الأداء والزيارات',
            'columns': [
                {'header': 'المؤشر', 'key': 'metric', 'width': 32, 'align': 'right'},
                {'header': 'الفترة الحالية', 'key': 'val', 'width': 16, 'align': 'center'},
                {'header': 'الفترة السابقة', 'key': 'prior', 'width': 16, 'align': 'center'},
                {'header': 'نسبة التغير %', 'key': 'variance', 'width': 15, 'align': 'center'},
                {'header': 'التفاصيل / الملاحظة', 'key': 'note', 'width': 42, 'align': 'right'},
            ],
            'rows': summary_rows,
        })

        # Inject Per-Representative statistics right after Executive Summary when >1 rep qualifies
        acc_s = analytics.get('accounts_summary', {})
        per_rep_visits = VisitAnalyticsService.get_per_rep_statistics(
            user,
            rf,
            overall_kpis={
                'completed_visits': analytics.get('total_completed_visits', 0),
                'planned_visits': analytics.get('planned_total', 0),
                'unplanned_visits': analytics.get('unplanned_completed', 0),
                'unsuccessful_visits': analytics.get('unsuccessful_finished_visits', 0),
                'working_days': analytics.get('working_days', 0),
                'avg_visits_per_working_day': analytics.get('avg_visits_per_working_day', 0.0),
                'eligible_accounts': acc_s.get('eligible_accounts', 0),
                'visited_accounts': acc_s.get('visited_accounts', 0),
                'unvisited_accounts': acc_s.get('unvisited_accounts', 0),
                'coverage_pct': acc_s.get('coverage_pct', 0.0),
                'plan_adherence_pct': analytics.get('plan_completion_pct', 0.0),
            },
        )
        if per_rep_visits:
            sections_payload.append({
                'key': 'per_rep_statistics',
                'sheet_title': 'إحصائيات المناديب',
                'kind': 'table',
                'title': 'إحصائيات الأداء لكل مندوب',
                'columns': per_rep_visits['columns'],
                'rows': per_rep_visits['rows'],
                'summary_row': per_rep_visits['summary_row'],
                'footnote': per_rep_visits['footnote'],
                'rep_count': per_rep_visits['rep_count'],
            })

        from reports.section_registry import _handle_top_detailed_products, build_financial_per_rep_breakdown
        fin_per_rep = build_financial_per_rep_breakdown(user, rf)
        if fin_per_rep:
            sections_payload.append(fin_per_rep)

        top_prod_sec = _handle_top_detailed_products(user, rf, shared_ctx)
        if top_prod_sec and top_prod_sec.get('rows'):
            sections_payload.append(top_prod_sec)

    if 'planned_unplanned' in ordered_sections:
        sections_payload.append(_handle_planned_vs_unplanned(user, rf, shared_ctx))

    if 'groups' in ordered_sections:
        sections_payload.append(_handle_account_groups(user, rf, shared_ctx))

    if 'daily' in ordered_sections:
        sections_payload.append(_handle_daily_activity(user, rf, shared_ctx))

    validated_groups_logged = []
    if 'coverage_list' in ordered_sections:
        cov_sec = _handle_coverage_list(user, rf, shared_ctx)
        validated_groups_logged = cov_sec.get('selected_group_keys') or []
        sections_payload.append(cov_sec)

    # Backward compatibility for callers requesting legacy visited_accounts / unvisited_accounts keys
    if 'visited_accounts' in ordered_sections and 'coverage_list' not in ordered_sections:
        cov_v = _handle_coverage_list(user, rf, {
            **shared_ctx,
            'coverage_tab': 'visited',
            'coverage_sheet_title': 'الحسابات المزارة',
            'coverage_section_key': 'visited_accounts',
        })
        cov_v['title'] = f"الحسابات المزارة ({cov_v['total_accounts']})"
        validated_groups_logged = cov_v.get('selected_group_keys') or validated_groups_logged
        sections_payload.append(cov_v)

    if 'unvisited_accounts' in ordered_sections and 'coverage_list' not in ordered_sections:
        cov_u = _handle_coverage_list(user, rf, {
            **shared_ctx,
            'coverage_tab': 'unvisited',
            'coverage_sheet_title': 'الحسابات غير المزارة',
            'coverage_section_key': 'unvisited_accounts',
        })
        cov_u['title'] = f"الحسابات غير المزارة ({cov_u['total_accounts']})"
        validated_groups_logged = cov_u.get('selected_group_keys') or validated_groups_logged
        sections_payload.append(cov_u)

    if 'visit_details' in ordered_sections:
        sections_payload.append(_handle_visit_history(user, rf, shared_ctx))

    if 'unsuccessful_visits' in ordered_sections:
        sections_payload.append(_handle_unsuccessful_visits(user, rf, shared_ctx))

    payload = {
        'slug': 'performance-overview',
        'title': 'تقرير الأداء الميداني وتغطية الزيارات',
        'period_label': f"{rf['period_label']} ({rf['start_date_str']} → {rf['end_date_str']})",
        'filter_summary': rf['filter_summary'],
        'filename_prefix': f"performance_overview_{rf['start_date_str']}_to_{rf['end_date_str']}",
        'date_range': {'start_date': rf['start_date_str'], 'end_date': rf['end_date_str']},
        'applied_filters': {
            'rep_ids': list(rf.get('rep_ids') or []),
            'area_ids': list(rf.get('area_ids') or []),
            'brick_ids': list(rf.get('brick_ids') or []),
            'account_status': rf.get('account_status'),
            'contact_id': rf.get('contact_id'),
            'group_code': rf.get('selected_group_code') or '',
            'coverage_tab': coverage_tab,
            'selected_groups': validated_groups_logged,
        },
        'sections': sections_payload,
    }
    return payload, validated_groups_logged


@login_required
@require_permission('performance:overview/export')
def performance_overview_export(request):
    """
    Selective multi-section RTL Excel (.xlsx) & PDF export for Performance Overview.
    Uses `build_performance_overview_export_payload` so PDF & Excel consume ONE
    identical canonical payload backed by the same `reports.section_registry`
    handlers as `/reports/`.
    """
    rf = resolve_performance_filters(request, default_preset='this_month', include_ui_options=False)
    span_days = (rf['end_date'] - rf['start_date']).days + 1
    if span_days > MAX_EXPORT_RANGE_DAYS:
        msg = f"لا يمكن تصدير فترة تزيد عن {MAX_EXPORT_RANGE_DAYS} يوماً في ملف واحد. يرجى تضييق النطاق الزمني."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': msg}, status=400)
        messages.error(request, msg)
        return redirect('performance_overview')

    export_format = (request.GET.get('export_format') or request.GET.get('format') or 'excel').strip().lower()
    if export_format not in ('excel', 'pdf'):
        export_format = 'excel'

    raw_sections = request.GET.getlist('sections')
    if not raw_sections and request.GET.get('sections'):
        raw_sections = [s.strip() for s in request.GET.get('sections', '').split(',') if s.strip()]
    else:
        expanded = []
        for s in raw_sections:
            for part in str(s).split(','):
                part = part.strip()
                if part:
                    expanded.append(part)
        raw_sections = expanded

    selective_mode = request.GET.get('selective') in ('1', 'true', 'yes')
    ordered_sections = []
    for s in raw_sections:
        if s in VALID_EXPORT_SECTIONS and s not in ordered_sections:
            ordered_sections.append(s)

    if selective_mode and not ordered_sections:
        msg = "يرجى اختيار قسم واحد على الأقل للتصدير."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': msg}, status=400)
        messages.error(request, msg)
        return redirect('performance_overview')

    if not ordered_sections:
        ordered_sections = list(DEFAULT_EXPORT_SECTIONS)

    coverage_tab = (request.GET.get('coverage_tab') or 'all').strip().lower()
    if coverage_tab not in ('visited', 'unvisited', 'all'):
        coverage_tab = 'all'

    # Parse optional selected Account Groups (server-validated against active groups + unclassified)
    raw_groups = request.GET.getlist('export_groups')
    group_filter_submitted = request.GET.get('groups_selective') in ('1', 'true', 'yes') or bool(raw_groups)
    selected_group_keys = None
    if group_filter_submitted:
        expanded_g = []
        for g in raw_groups:
            for part in str(g).split(','):
                part = part.strip()
                if part:
                    expanded_g.append(part)
        selected_group_keys = expanded_g

    payload, validated_groups_logged = build_performance_overview_export_payload(
        request.user,
        rf,
        ordered_sections=ordered_sections,
        coverage_tab=coverage_tab,
        selected_group_keys=selected_group_keys,
    )

    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='reports',
        actor=request.user,
        record_name='performance_overview',
        new_values={
            'format': export_format,
            'sections': ordered_sections,
            'coverage_tab': coverage_tab,
            'selected_groups': validated_groups_logged,
            'start_date': rf['start_date_str'],
            'end_date': rf['end_date_str'],
        },
        description=f"تصدير نظرة عامة على الأداء ({export_format.upper()}) للفترة {rf['start_date_str']} → {rf['end_date_str']}",
        status='SUCCESS',
        request=request,
    )

    if export_format == 'pdf':
        pdf_bytes, pdf_name = render_report_payload_to_pdf(
            payload, user=request.user, orientation='auto', include_company_legal_info=False
        )
        return pdf_http_response(request, pdf_bytes, pdf_name)

    return export_structured_report_excel(
        payload, filename=payload['filename_prefix'], user=request.user, include_company_legal_info=False
    )

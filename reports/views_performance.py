import json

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
]
DEFAULT_EXPORT_SECTIONS = [
    'summary',
    'planned_unplanned',
    'groups',
    'daily',
    'coverage_list',
]
VALID_EXPORT_SECTIONS = {k for k, _ in EXPORT_SECTION_CHOICES} | {'visited_accounts', 'unvisited_accounts'}


def _serialize_account_row(c):
    team_all = list(c.assigned_team.all())
    rep = team_all[0] if team_all else c.created_by
    rep_name = (rep.name or rep.username) if rep else '–'
    area_name = c.area.name if c.area else (c.brick.parent.name if (c.brick and c.brick.parent) else '–')
    brick_name = c.brick.name if c.brick else '–'
    last_d = getattr(c, 'last_qualifying_visit_date', None)
    status_ar = 'عميل فعلي' if c.status == 'customer' else ('عميل محتمل' if c.status == 'lead' else c.status_label)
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
        'rep_name': rep_name,
        'completed_visits': int(getattr(c, 'period_completed_visits', 0) or 0),
        'incomplete_planned': int(getattr(c, 'period_incomplete_planned', 0) or 0),
        'last_visit_date': last_d.isoformat() if last_d else '—',
    }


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
    if initial_tab not in ('visited', 'unvisited', 'all'):
        initial_tab = 'visited'
    initial_accounts_qs = VisitAnalyticsService.get_accounts_drilldown_queryset(
        request.user, rf, tab=initial_tab
    )
    acc_paginator, acc_page = paginate_queryset(request, initial_accounts_qs, default_per_page=15, max_per_page=100)
    initial_accounts = [_serialize_account_row(c) for c in acc_page.object_list]

    can_view_sales = has_perm_or_admin(request.user, 'sales:orders/list') or has_perm_or_admin(request.user, 'sales:collections/list')
    can_export_overview = has_perm_or_admin(request.user, 'performance:overview/export')
    can_manage_report_groups = has_perm_or_admin(request.user, 'settings:reportGroups/manage')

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
        'selected_area': rf['area_ids'][0] if len(rf['area_ids']) == 1 else '',
        'selected_area_ids': rf['area_ids'],
        'selected_brick_ids': rf['brick_ids'],
        'selected_group_code': rf['selected_group_code'],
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
        'initial_accounts_total': acc_paginator.count,
        'initial_accounts_pages': acc_paginator.num_pages,
        'export_section_choices': EXPORT_SECTION_CHOICES,
        'default_export_sections': DEFAULT_EXPORT_SECTIONS,
        'export_group_choices': export_group_choices,
        'can_view_sales': can_view_sales,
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
    rows = [_serialize_account_row(c) for c in page_obj.object_list]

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


@login_required
@require_permission('performance:overview/export')
def performance_overview_export(request):
    """
    Selective multi-section RTL Excel (.xlsx) & PDF export for Performance Overview.
    Supports dynamic Account Group selection for Coverage List with 100% DataScope parity,
    single-sheet grouped Excel layout (Decision 1), visually grouped PDF layout,
    date-range safeguard, and SecurityAuditLog recording.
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

    data = get_performance_overview_data(
        request.user,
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
            _srow('المصروفات الميدانية (ج.م)', float(cur['expenses_total']), float(prior['expenses_total']), 'إجمالي نفقات الزيارات'),
        ]
        if has_perm_or_admin(request.user, 'sales:orders/list'):
            summary_rows.append(_srow('قيمة أوامر البيع (ج.م)', float(cur['sales_total']), float(prior['sales_total']), f"{cur['sales_count']} أمر بيع"))
        if has_perm_or_admin(request.user, 'sales:collections/list'):
            summary_rows.append(_srow('إجمالي التحصيلات (ج.م)', float(cur['collections_total']), float(prior['collections_total']), f"{cur['collections_count']} سند تحصيل"))

        sections_payload.append({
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

    if 'planned_unplanned' in ordered_sections:
        pu_rows = [
            {'cat': 'الزيارات المخططة', 'sub': 'مخططة مكتملة', 'cnt': analytics['planned_completed'], 'pct': f"{analytics['plan_completion_pct']}% من المخطط"},
            {'cat': 'الزيارات المخططة', 'sub': 'مخططة غير مكتملة', 'cnt': analytics['planned_incomplete'], 'pct': f"{round(100.0 - analytics['plan_completion_pct'], 1) if analytics['planned_total'] else 0.0}% من المخطط"},
            {'cat': 'الزيارات المخططة', 'sub': 'إجمالي الزيارات المخططة', 'cnt': analytics['planned_total'], 'pct': '100%'},
            {'cat': 'الزيارات غير المخططة', 'sub': 'غير مخططة مكتملة', 'cnt': analytics['unplanned_completed'], 'pct': f"{analytics['unplanned_share_pct']}% من المكتملة"},
            {'cat': 'الزيارات غير المخططة', 'sub': 'غير مخططة جارية الآن', 'cnt': analytics['unplanned_in_progress'], 'pct': 'خارج إجمالي المكتملة'},
            {'cat': 'الإجمالي العام', 'sub': 'إجمالي الزيارات المكتملة (مخططة + غير مخططة)', 'cnt': analytics['total_completed_visits'], 'pct': '100%'},
        ]
        sections_payload.append({
            'kind': 'table',
            'sheet_title': 'المخطط وغير المخطط',
            'title': 'تحليل الزيارات المخططة مقابل غير المخططة',
            'columns': [
                {'header': 'التصنيف', 'key': 'cat', 'width': 24, 'align': 'right'},
                {'header': 'البند', 'key': 'sub', 'width': 38, 'align': 'right'},
                {'header': 'العدد', 'key': 'cnt', 'width': 14, 'align': 'center'},
                {'header': 'النسبة / الملاحظة', 'key': 'pct', 'width': 26, 'align': 'center'},
            ],
            'rows': pu_rows,
        })

    if 'groups' in ordered_sections:
        grp_rows = [
            {
                'name': g['name'],
                'types': '، '.join(g['account_types']) if g['account_types'] else 'غير محدد',
                'planned_completed': g['planned_completed'],
                'planned_incomplete': g['planned_incomplete'],
                'planned_total': g['planned_total'],
                'plan_pct': g['plan_completion_pct'],
                'unplanned_completed': g['unplanned_completed'],
                'total_completed': g['total_completed'],
                'eligible': g['eligible_accounts'],
                'visited': g['visited_accounts'],
                'unvisited': g['unvisited_accounts'],
                'cov_pct': g['coverage_pct'],
            }
            for g in analytics['all_group_rows']
        ]
        sections_payload.append({
            'kind': 'table',
            'sheet_title': 'مجموعات الحسابات',
            'title': 'إحصائيات مجموعات أنواع الحسابات',
            'columns': [
                {'header': 'المجموعة', 'key': 'name', 'width': 22, 'align': 'right'},
                {'header': 'الأنواع المشمولة', 'key': 'types', 'width': 26, 'align': 'right'},
                {'header': 'مخطط مكتمل', 'key': 'planned_completed', 'width': 13, 'align': 'center'},
                {'header': 'مخطط غير مكتمل', 'key': 'planned_incomplete', 'width': 14, 'align': 'center'},
                {'header': 'إجمالي المخطط', 'key': 'planned_total', 'width': 13, 'align': 'center'},
                {'header': 'تحقيق الخطة %', 'key': 'plan_pct', 'width': 13, 'align': 'center', 'format': '0.0', 'pdf_format': 'percent'},
                {'header': 'غير مخطط', 'key': 'unplanned_completed', 'width': 12, 'align': 'center'},
                {'header': 'المكتملة', 'key': 'total_completed', 'width': 12, 'align': 'center'},
                {'header': 'المستهدفة', 'key': 'eligible', 'width': 12, 'align': 'center'},
                {'header': 'المزارة', 'key': 'visited', 'width': 11, 'align': 'center'},
                {'header': 'غير المزارة', 'key': 'unvisited', 'width': 12, 'align': 'center'},
                {'header': 'التغطية %', 'key': 'cov_pct', 'width': 12, 'align': 'center', 'format': '0.0', 'pdf_format': 'percent'},
            ],
            'rows': grp_rows,
        })

    if 'daily' in ordered_sections:
        sections_payload.append({
            'kind': 'table',
            'sheet_title': 'النشاط اليومي',
            'title': 'النشاط اليومي للزيارات خلال الفترة المحددة',
            'columns': [
                {'header': 'التاريخ', 'key': 'date', 'width': 14, 'align': 'center'},
                {'header': 'اليوم', 'key': 'weekday_ar', 'width': 14, 'align': 'center'},
                {'header': 'مخططة مكتملة', 'key': 'planned_completed', 'width': 16, 'align': 'center'},
                {'header': 'غير مخططة مكتملة', 'key': 'unplanned_completed', 'width': 18, 'align': 'center'},
                {'header': 'إجمالي المكتملة', 'key': 'total_completed', 'width': 16, 'align': 'center'},
                {'header': 'مخططة غير مكتملة', 'key': 'planned_incomplete', 'width': 18, 'align': 'center'},
                {'header': 'إجمالي المخططة', 'key': 'total_planned', 'width': 15, 'align': 'center'},
            ],
            'rows': analytics['daily_series'],
        })

    account_cols = [
        {'header': 'الكود', 'key': 'code', 'width': 12, 'align': 'center'},
        {'header': 'اسم الحساب', 'key': 'name', 'width': 30, 'align': 'right'},
        {'header': 'نوع الحساب', 'key': 'account_type', 'width': 16, 'align': 'center'},
        {'header': 'الحالة', 'key': 'status_ar', 'width': 13, 'align': 'center'},
        {'header': 'المحافظة', 'key': 'area_name', 'width': 16, 'align': 'right'},
        {'header': 'الخط الجغرافي', 'key': 'brick_name', 'width': 16, 'align': 'right'},
        {'header': 'المندوب', 'key': 'rep_name', 'width': 18, 'align': 'right'},
        {'header': 'التغطية', 'key': 'visit_status_ar', 'width': 12, 'align': 'center'},
        {'header': 'الزيارات المكتملة', 'key': 'completed_visits', 'width': 14, 'align': 'center'},
        {'header': 'آخر زيارة', 'key': 'last_visit_date', 'width': 14, 'align': 'center'},
    ]

    validated_groups_logged = []
    if 'coverage_list' in ordered_sections:
        cov_bundle = VisitAnalyticsService.get_grouped_coverage_accounts(
            request.user, rf, tab=coverage_tab, selected_group_keys=selected_group_keys
        )
        validated_groups_logged = cov_bundle['selected_group_keys']
        tab_lbl = {'visited': 'الحسابات المزارة', 'unvisited': 'الحسابات غير المزارة', 'all': 'كافة الحسابات المستهدفة'}[coverage_tab]
        sections_payload.append({
            'kind': 'grouped_table',
            'sheet_title': 'قائمة التغطية',
            'title': f"قائمة التغطية والحسابات — {tab_lbl}",
            'columns': account_cols,
            'groups': cov_bundle['groups'],
            'empty_message': 'لا توجد حسابات مطابقة في المجموعات والفلاتر المحددة.',
        })

    # Backward compatibility for callers requesting legacy visited_accounts / unvisited_accounts keys
    if 'visited_accounts' in ordered_sections and 'coverage_list' not in ordered_sections:
        cov_v = VisitAnalyticsService.get_grouped_coverage_accounts(
            request.user, rf, tab='visited', selected_group_keys=selected_group_keys
        )
        sections_payload.append({
            'kind': 'grouped_table',
            'sheet_title': 'الحسابات المزارة',
            'title': f"الحسابات المزارة ({cov_v['total_accounts']})",
            'columns': account_cols,
            'groups': cov_v['groups'],
        })
    if 'unvisited_accounts' in ordered_sections and 'coverage_list' not in ordered_sections:
        cov_u = VisitAnalyticsService.get_grouped_coverage_accounts(
            request.user, rf, tab='unvisited', selected_group_keys=selected_group_keys
        )
        sections_payload.append({
            'kind': 'grouped_table',
            'sheet_title': 'الحسابات غير المزارة',
            'title': f"الحسابات غير المزارة ({cov_u['total_accounts']})",
            'columns': account_cols,
            'groups': cov_u['groups'],
        })

    if 'visit_details' in ordered_sections:
        details_qs = VisitAnalyticsService.get_account_visit_details_queryset(request.user, rf)
        visit_rows = [
            {
                'date': v.date.isoformat() if v.date else '',
                'contact_name': v.contact.name if v.contact else '–',
                'account_type': (v.contact.account_type or 'غير مصنف') if v.contact else '–',
                'rep_name': (v.owner.name or v.owner.username) if v.owner else '–',
                'is_planned': 'مخططة' if v.is_planned else 'غير مخططة',
                'status_ar': v.get_status_display(),
                'duration_mins': round((v.duration or 0) / 60.0, 1),
            }
            for v in details_qs.iterator(chunk_size=500)
        ]
        sections_payload.append({
            'kind': 'table',
            'sheet_title': 'تفاصيل الزيارات',
            'title': 'سجل الزيارات التفصيلي على مستوى الحساب',
            'columns': [
                {'header': 'التاريخ', 'key': 'date', 'width': 13, 'align': 'center'},
                {'header': 'الحساب', 'key': 'contact_name', 'width': 28, 'align': 'right'},
                {'header': 'نوع الحساب', 'key': 'account_type', 'width': 16, 'align': 'center'},
                {'header': 'المندوب', 'key': 'rep_name', 'width': 20, 'align': 'right'},
                {'header': 'النوع', 'key': 'is_planned', 'width': 13, 'align': 'center'},
                {'header': 'الحالة', 'key': 'status_ar', 'width': 14, 'align': 'center'},
                {'header': 'المدة (دقيقة)', 'key': 'duration_mins', 'width': 14, 'align': 'center'},
            ],
            'rows': visit_rows,
        })

    payload = {
        'title': 'تقرير الأداء الميداني وتغطية الزيارات',
        'period_label': f"{rf['period_label']} ({rf['start_date_str']} → {rf['end_date_str']})",
        'filter_summary': rf['filter_summary'],
        'filename_prefix': f"performance_overview_{rf['start_date_str']}_to_{rf['end_date_str']}",
        'sections': sections_payload,
    }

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
        pdf_bytes, pdf_name = render_report_payload_to_pdf(payload, user=request.user, orientation='auto')
        return pdf_http_response(request, pdf_bytes, pdf_name)

    return export_structured_report_excel(payload, filename=payload['filename_prefix'], user=request.user)

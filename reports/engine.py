"""
Centralized Report Execution Engine for WEA Pharma ERP.

Executes any active `ReportDefinition` (built-in or admin-created) through:
1. Report definition validation (active state, allowlisted filters & sections).
2. Input resolution & DataScope validation via `resolve_performance_filters`.
3. Required-filter validation (graceful prompt state on screen; 400 on export).
4. Independent per-section permission checks via `section_registry.execute_section`.
5. Unified structured payload reused verbatim by HTML, PDF, and Excel exports.
"""

from django.http import QueryDict

from reports.filter_registry import FILTER_MAP
from reports.section_registry import SECTION_MAP, execute_section
from reports.visit_analytics import VisitAnalyticsService, resolve_performance_filters


def _build_effective_request(request, report_def):
    """
    Overlay `report_def.default_filters` ONLY for keys not explicitly provided
    in `request.GET`, returning a lightweight proxy whose `.GET` and `.user`
    can be passed cleanly into `resolve_performance_filters`.
    """
    defaults = report_def.default_filters or {}
    merged = QueryDict('', mutable=True)
    for k, v in defaults.items():
        if k not in request.GET and v not in (None, ''):
            merged[k] = str(v)
    for k in request.GET.keys():
        merged.setlist(k, request.GET.getlist(k))

    class _ReqProxy:
        def __init__(self, orig, get_qd):
            self.user = orig.user
            self.GET = get_qd
            self.headers = orig.headers
            self.META = orig.META

    return _ReqProxy(request, merged)


def execute_report(request, report_def):
    """
    Execute `report_def` for `request.user` and return a structured result dict:
    - `ready`: True if all required inputs are satisfied (False -> show input prompt)
    - `missing_filters`: list of Arabic labels for missing required filters
    - `rf`: resolved scoped filter context
    - `filter_specs`: enabled filter metadata for rendering the report form
    - `payload`: structured report document (`title`, `subtitle`, `period_label`,
                 `filter_summary`, `slug`, `sections`) consumable by HTML, PDF, and Excel.
    """
    eff_req = _build_effective_request(request, report_def)
    default_period = (report_def.default_filters or {}).get('period') or 'this_month'
    rf = resolve_performance_filters(eff_req, default_preset=default_period)

    filter_specs = []
    enabled_filter_keys = set()
    missing_filters = []

    for f_cfg in (report_def.filter_config or []):
        fkey = f_cfg.get('key')
        if fkey not in FILTER_MAP:
            continue
        is_req = bool(f_cfg.get('required', False))
        enabled_filter_keys.add(fkey)
        meta = dict(FILTER_MAP[fkey])
        meta['required'] = is_req
        filter_specs.append(meta)

        if is_req:
            if fkey == 'rep':
                # Reps with OWN scope auto-default to themselves
                if not rf['can_select_rep'] and not rf.get('rep_ids'):
                    rf['rep_ids'] = [request.user.pk]
                    rf['selected_reps'] = [request.user]
                    rf['selected_rep_ids'] = [str(request.user.pk)]
                    rf['rep_id'] = request.user.pk
                    rf['selected_rep'] = request.user
                elif not rf.get('rep_ids'):
                    missing_filters.append(meta['label'])
            elif fkey == 'customer' and not rf.get('contact_id'):
                missing_filters.append(meta['label'])
            elif fkey == 'area' and not rf.get('area_ids'):
                missing_filters.append(meta['label'])
            elif fkey == 'brick' and not rf.get('brick_ids'):
                missing_filters.append(meta['label'])
            elif fkey == 'account_status' and not rf.get('account_status'):
                missing_filters.append(meta['label'])

    # Coverage list tab & multi-group selection (for reports containing coverage_list)
    coverage_tab = (request.GET.get('coverage_tab') or 'all').strip().lower()
    if coverage_tab not in ('visited', 'unvisited', 'all'):
        coverage_tab = 'all'

    raw_groups = request.GET.getlist('export_groups') or request.GET.getlist('account_groups')
    has_explicit_group_selection = bool(
        raw_groups or request.GET.get('groups_selective') in ('1', 'true', 'yes')
    )
    selected_export_groups = None
    if has_explicit_group_selection:
        expanded = []
        for g in raw_groups:
            for part in str(g).split(','):
                part = part.strip()
                if part:
                    expanded.append(part)
        selected_export_groups = expanded
    elif 'account_groups' in enabled_filter_keys:
        # Apply configured default_selected groups from AccountTypeReportGroup + unclassified default
        default_keys = list(rf.get('default_group_keys') or [])
        all_possible_keys = [str(g.id) for g in (rf.get('active_groups') or [])] + ['unclassified']
        selected_export_groups = default_keys
        if set(default_keys) != set(all_possible_keys):
            rf['export_group_keys'] = default_keys
            rf['export_groups_selective'] = True
            rf['export_groups_empty'] = len(default_keys) == 0
            # Keep filter_summary accurate when defaults restrict the groups
            if rf['export_groups_empty']:
                suffix = "مجموعات الحسابات: لا يوجد (0 محددة)"
            else:
                g_map = {str(g.id): g.name for g in (rf.get('active_groups') or [])}
                g_map['unclassified'] = 'أنواع أخرى غير مصنفة'
                suffix = "مجموعات الحسابات: " + "، ".join(g_map.get(k, k) for k in default_keys)
            rf['filter_summary'] = f"{rf['filter_summary']} | {suffix}" if rf.get('filter_summary') else suffix

    sections_out = []
    ready = len(missing_filters) == 0

    if ready:
        from master_data.module_registry import is_module_enabled
        ctx = {
            'coverage_tab': coverage_tab,
            'selected_export_groups': selected_export_groups,
        }
        visit_sec_keys = {
            'visit_kpis', 'planned_vs_unplanned', 'account_groups', 'daily_activity',
            'coverage_list', 'visit_history', 'unsuccessful_visits', 'top_detailed_products',
        }
        sales_sec_keys = {'sales_and_returns', 'collections_summary', 'account_balance', 'credit_info'}
        raw_enabled_list = list(report_def.enabled_sections or [])
        enabled_list = []
        for sk in raw_enabled_list:
            if sk in visit_sec_keys and not is_module_enabled('activities'):
                continue
            if sk in sales_sec_keys and not is_module_enabled('sales'):
                continue
            if sk == 'top_detailed_products' and not is_module_enabled('catalog'):
                continue
            enabled_list.append(sk)
        ctx['has_visit_sections'] = any(k in visit_sec_keys for k in enabled_list)
        for sec_key in enabled_list:
            if sec_key not in SECTION_MAP:
                continue
            sec_data = execute_section(sec_key, request.user, rf, ctx)
            if sec_data is not None:
                sections_out.append(sec_data)

        # Auto-inject Per-Representative Visit Statistics whenever report has visit/coverage sections and >1 rep
        per_rep_visit_keys = {'visit_kpis', 'account_groups', 'coverage_list', 'visit_history', 'unsuccessful_visits'}
        if any(k in per_rep_visit_keys for k in enabled_list):
            an_cached = ctx.get('analytics')
            overall_kpis = None
            if an_cached:
                acc_s = an_cached.get('accounts_summary', {})
                overall_kpis = {
                    'completed_visits': an_cached.get('total_completed_visits', 0),
                    'planned_visits': an_cached.get('planned_total', 0),
                    'unplanned_visits': an_cached.get('unplanned_completed', 0),
                    'unsuccessful_visits': an_cached.get('unsuccessful_finished_visits', 0),
                    'working_days': an_cached.get('working_days', 0),
                    'avg_visits_per_working_day': an_cached.get('avg_visits_per_working_day', 0.0),
                    'eligible_accounts': acc_s.get('eligible_accounts', 0),
                    'visited_accounts': acc_s.get('visited_accounts', 0),
                    'unvisited_accounts': acc_s.get('unvisited_accounts', 0),
                    'coverage_pct': acc_s.get('coverage_pct', 0.0),
                    'plan_adherence_pct': an_cached.get('plan_completion_pct', 0.0),
                }
            per_rep_visits = VisitAnalyticsService.get_per_rep_statistics(
                request.user, rf, precomputed_scoped=ctx.get('scoped'), overall_kpis=overall_kpis
            )
            if per_rep_visits:
                per_rep_sec = {
                    'key': 'per_rep_statistics',
                    'sheet_title': 'إحصائيات المناديب',
                    'kind': 'table',
                    'title': 'إحصائيات الأداء لكل مندوب',
                    'columns': per_rep_visits['columns'],
                    'rows': per_rep_visits['rows'],
                    'summary_row': per_rep_visits['summary_row'],
                    'footnote': per_rep_visits['footnote'],
                    'rep_count': per_rep_visits['rep_count'],
                }
                insert_idx = next(
                    (i + 1 for i, s in enumerate(sections_out) if s.get('key') == 'visit_kpis'),
                    0,
                )
                sections_out.insert(insert_idx, per_rep_sec)

        # Auto-inject Per-Representative Financial Breakdown whenever report has financial sections and >1 rep
        fin_sec_keys = {'sales_and_returns', 'collections_summary', 'account_balance', 'credit_info'}
        if any(k in fin_sec_keys for k in enabled_list):
            from reports.section_registry import build_financial_per_rep_breakdown
            fin_per_rep = build_financial_per_rep_breakdown(request.user, rf)
            if fin_per_rep:
                insert_idx = next(
                    (i + 1 for i, s in enumerate(sections_out) if s.get('key') in ('sales_and_returns', 'collections_summary')),
                    len(sections_out),
                )
                sections_out.insert(insert_idx, fin_per_rep)

    payload = {
        'slug': report_def.slug,
        'filename_prefix': f"report_{report_def.slug}_{rf['start_date_str']}_to_{rf['end_date_str']}",
        'title': report_def.name,
        'subtitle': report_def.description or '',
        'period_label': f"{rf['period_label']} ({rf['start_date_str']} → {rf['end_date_str']})",
        'filter_summary': rf['filter_summary'],
        'date_range': {'start_date': rf['start_date_str'], 'end_date': rf['end_date_str']},
        'applied_filters': {
            'rep_ids': list(rf.get('rep_ids') or []),
            'area_ids': list(rf.get('area_ids') or []),
            'brick_ids': list(rf.get('brick_ids') or []),
            'account_status': rf.get('account_status'),
            'contact_id': rf.get('contact_id'),
            'group_code': rf.get('selected_group_code') or '',
            'coverage_tab': coverage_tab,
            'selected_groups': selected_export_groups,
        },
        'sections': sections_out,
    }

    return {
        'ready': ready,
        'missing_filters': missing_filters,
        'rf': rf,
        'filter_specs': filter_specs,
        'enabled_filter_keys': enabled_filter_keys,
        'coverage_tab': coverage_tab,
        'selected_export_groups': selected_export_groups,
        'payload': payload,
    }

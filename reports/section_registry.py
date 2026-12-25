"""
Strict allowlisted Section Registry for the WEA Pharma ERP Reports Engine.

Every section declares:
- `key`, `label`, `category` ('field' | 'financial' | 'profile'), `icon`
- `required_perms`: tuple of permission codenames (ANY-of when tuple inside, ALL-of top-level)
  enforced independently on HTML, PDF, and Excel exports regardless of ReportDefinition config.
- `handler(user, rf, context)` -> structured section dict consumable by HTML, PDF, and Excel.
"""

from decimal import Decimal
from master_data.formatting import get_currency_symbol as _curr
from django.db.models import Count, Q, Sum
from django.urls import reverse

from accounts.permissions import get_scoped_queryset, has_perm_or_admin
from sales.models import Collection, CustomerAccount, SalesOrder, SalesReturnOrder
from reports.visit_analytics import (
    COMPLETED_VISIT_Q,
    VisitAnalyticsService,
    _apply_contact_filters,
    _build_reps_contacts_q,
    safe_div,
)


def extract_visit_notes(visit):
    """Extract clean human-readable notes from a Visit without accessing non-existent fields."""
    notes_val = (getattr(visit, 'approval_notes', '') or '').strip() or (getattr(visit, 'bypass_reason', '') or '').strip()
    if not notes_val and isinstance(getattr(visit, 'questionnaire_answers', None), dict):
        for ans_v in visit.questionnaire_answers.values():
            if isinstance(ans_v, str):
                s = ans_v.strip()
                if s and s.lower() not in ('successful', 'unsuccessful', 'yes', 'no', 'true', 'false'):
                    notes_val = s
                    break
    return notes_val or '—'


def _visit_outcome_label(visit):
    elig = getattr(visit, 'outcome_eligibility', '') or ''
    if elig == 'unsuccessful':
        return 'غير ناجحة'
    if elig == 'counted':
        return 'ناجحة'
    if getattr(visit, 'status', '') == 'finished':
        return 'مكتملة'
    return '—'


def _user_has_any_perm(user, perms):
    if not perms:
        return True
    return any(has_perm_or_admin(user, p) for p in perms)


def _restricted_section(sec_meta):
    return {
        'key': sec_meta['key'],
        'kind': 'restricted',
        'title': sec_meta['label'],
        'message': f"لا تملك الصلاحية المطلوبة لعرض قسم «{sec_meta['label']}».",
    }


def _get_scoped_cached(user, rf, ctx):
    if 'scoped' not in ctx:
        ctx['scoped'] = VisitAnalyticsService.build_scoped_querysets(user, rf)
    return ctx['scoped']


def _get_analytics_cached(user, rf, ctx):
    if 'analytics' not in ctx:
        ctx['analytics'] = VisitAnalyticsService.get_analytics_bundle(user, rf, include_daily_series=True)
    return ctx['analytics']


def _scoped_customer_financial_filter(qs, rf, customer_field='customer_id'):
    if rf.get('unauthorized_filter'):
        return qs.none()
    rel = customer_field[:-3] if customer_field.endswith('_id') else customer_field
    qs = _apply_contact_filters(qs, rf, prefix=f"{rel}__", active_groups=rf.get('active_groups'))
    rep_ids = list(rf.get('rep_ids') or [])
    if not rep_ids and rf.get('rep_id'):
        rep_ids = [rf['rep_id']]
    if rep_ids:
        qs = qs.filter(created_by_id__in=rep_ids)
    return qs.distinct()


def _scoped_customer_account_filter(qs, rf):
    if rf.get('unauthorized_filter'):
        return qs.none()
    qs = _apply_contact_filters(qs, rf, prefix='customer__', active_groups=rf.get('active_groups'))
    selected_reps = rf.get('selected_reps') or ([rf['selected_rep']] if rf.get('selected_rep') else [])
    if selected_reps:
        from contacts.models import Contact
        rep_contact_ids = Contact.objects.filter(_build_reps_contacts_q(selected_reps)).values('id')
        qs = qs.filter(customer_id__in=rep_contact_ids)
    return qs.distinct()


def build_financial_per_rep_breakdown(user, rf):
    """
    O(1)-query set-based per-representative financial breakdown (Sales Orders & Collections)
    grouped by `created_by_id` (NULL -> 'غير محدد'), respecting independent permissions
    (`sales:orders/list` vs `sales:collections/list`) and Decision 1 population rules.
    Returns `None` when <= 1 rep qualifies or user lacks both financial permissions.
    """
    if rf.get('unauthorized_filter'):
        return None
    can_orders = has_perm_or_admin(user, 'sales:orders/list') or has_perm_or_admin(user, 'sales:orders/view')
    can_collections = has_perm_or_admin(user, 'sales:collections/list')
    if not can_orders and not can_collections:
        return None

    from accounts.models import User
    start_d, end_d = rf['start_date'], rf['end_date']
    orders_by_rep = {}
    colls_by_rep = {}

    if can_orders:
        orders_qs = get_scoped_queryset(
            SalesOrder.objects.exclude(status__in=['cancelled', 'rejected']).filter(
                order_date__gte=start_d, order_date__lte=end_d
            ),
            user,
            'salesorder',
        )
        orders_qs = _scoped_customer_financial_filter(orders_qs, rf)
        flat_orders = SalesOrder.objects.filter(id__in=orders_qs.values('id'))
        for row in flat_orders.order_by().values('created_by_id').annotate(
            cnt=Count('id'), total=Sum('grand_total')
        ):
            orders_by_rep[row['created_by_id']] = {
                'count': int(row['cnt'] or 0),
                'total': row['total'] or Decimal('0.00'),
            }

    if can_collections:
        colls_qs = get_scoped_queryset(
            Collection.objects.filter(
                is_reversed=False, collection_date__gte=start_d, collection_date__lte=end_d
            ),
            user,
            'collection',
        )
        colls_qs = _scoped_customer_financial_filter(colls_qs, rf)
        flat_colls = Collection.objects.filter(id__in=colls_qs.values('id'))
        for row in flat_colls.order_by().values('created_by_id').annotate(
            cnt=Count('id'), total=Sum('amount')
        ):
            colls_by_rep[row['created_by_id']] = {
                'count': int(row['cnt'] or 0),
                'total': row['total'] or Decimal('0.00'),
            }

    explicit_rep_ids = list(rf.get('rep_ids') or [])
    if explicit_rep_ids:
        target_ids = list(explicit_rep_ids)
    else:
        target_ids = list({*orders_by_rep.keys(), *colls_by_rep.keys()})

    if len(target_ids) <= 1:
        return None

    non_null_ids = [uid for uid in target_ids if uid is not None]
    users_map = {
        u.id: (u.name or u.username)
        for u in User.objects.filter(pk__in=non_null_ids).only('id', 'name', 'username')
    }

    rows = []
    tot_orders_cnt = 0
    tot_orders_val = Decimal('0.00')
    tot_colls_cnt = 0
    tot_colls_val = Decimal('0.00')

    for uid in target_ids:
        o_m = orders_by_rep.get(uid, {'count': 0, 'total': Decimal('0.00')})
        c_m = colls_by_rep.get(uid, {'count': 0, 'total': Decimal('0.00')})
        tot_orders_cnt += o_m['count']
        tot_orders_val += o_m['total']
        tot_colls_cnt += c_m['count']
        tot_colls_val += c_m['total']
        row_dict = {
            'rep_id': uid,
            'rep_name': users_map.get(uid, 'غير محدد') if uid is not None else 'غير محدد',
        }
        if can_orders:
            row_dict['orders_count'] = o_m['count']
            row_dict['orders_total'] = float(o_m['total'])
        if can_collections:
            row_dict['collections_count'] = c_m['count']
            row_dict['collections_total'] = float(c_m['total'])
        if can_orders and can_collections:
            row_dict['collection_rate_pct'] = safe_div(float(c_m['total']) * 100, float(o_m['total']), 1)
        rows.append(row_dict)

    rows.sort(key=lambda r: (-(r.get('orders_total', r.get('collections_total', 0))), r['rep_name']))

    columns = [{'header': 'المندوب / المنشئ', 'key': 'rep_name', 'width': 24, 'align': 'right'}]
    summary_row = {'rep_name': f"الإجمالي العام ({len(rows)} مندوب)"}
    if can_orders:
        columns.extend([
            {'header': 'عدد أوامر البيع', 'key': 'orders_count', 'width': 15, 'align': 'center', 'format': '#,##0'},
            {'header': f'إجمالي المبيعات ({_curr()})', 'key': 'orders_total', 'width': 20, 'align': 'center', 'format': '#,##0.00'},
        ])
        summary_row['orders_count'] = tot_orders_cnt
        summary_row['orders_total'] = float(tot_orders_val)
    if can_collections:
        columns.extend([
            {'header': 'عدد التحصيلات', 'key': 'collections_count', 'width': 15, 'align': 'center', 'format': '#,##0'},
            {'header': f'إجمالي التحصيلات ({_curr()})', 'key': 'collections_total', 'width': 20, 'align': 'center', 'format': '#,##0.00'},
        ])
        summary_row['collections_count'] = tot_colls_cnt
        summary_row['collections_total'] = float(tot_colls_val)
    if can_orders and can_collections:
        columns.append({'header': 'نسبة التحصيل %', 'key': 'collection_rate_pct', 'width': 15, 'align': 'center', 'format': '0.0"%"'})
        summary_row['collection_rate_pct'] = safe_div(float(tot_colls_val) * 100, float(tot_orders_val), 1)

    return {
        'key': 'financial_per_rep_statistics',
        'sheet_title': 'المالية لكل مندوب',
        'kind': 'table',
        'title': 'الإحصائيات المالية لكل مندوب',
        'columns': columns,
        'rows': rows,
        'summary_row': summary_row,
        'rep_count': len(rows),
    }


# ==============================================================================
# SECTION HANDLERS
# ==============================================================================

def _handle_customer_profile(user, rf, ctx):
    contact = rf.get('selected_contact')
    if not contact:
        return {
            'key': 'customer_profile',
            'kind': 'callout',
            'title': 'بطاقة بيانات الحساب',
            'message': 'يرجى اختيار عميل / حساب محدد لعرض بطاقة البيانات.',
            'tone': 'slate',
        }
    area_name = contact.area.name if contact.area else (contact.brick.parent.name if (contact.brick and contact.brick.parent) else '—')
    brick_name = contact.brick.name if contact.brick else '—'
    status_ar = 'عميل فعلي' if contact.status == 'customer' else ('عميل محتمل' if contact.status == 'lead' else contact.status)
    from contacts.responsibility_service import (
        format_responsible_with_visit_counts,
        resolve_responsible_map_for_contacts,
        resolve_responsible_users_map_for_contacts,
    )
    if ctx.get('has_visit_sections'):
        _, period_visits, _, _ = _get_scoped_cached(user, rf, ctx)
        resp_users_map = resolve_responsible_users_map_for_contacts([contact], viewer=user, module='contacts')
        resp_visit_counts = {}
        for row in (
            period_visits.filter(COMPLETED_VISIT_Q, contact_id=contact.id, owner_id__isnull=False)
            .order_by()
            .values('contact_id', 'owner_id')
            .annotate(cnt=Count('id'))
        ):
            resp_visit_counts[(row['contact_id'], row['owner_id'])] = int(row['cnt'] or 0)
        responsible_map = format_responsible_with_visit_counts(
            resp_users_map, resp_visit_counts, empty_value='—'
        )
    else:
        responsible_map = resolve_responsible_map_for_contacts([contact], viewer=user, module='contacts', empty_value='—')
    responsible_name = responsible_map.get(contact.id, '—')
    return {
        'key': 'customer_profile',
        'sheet_title': 'بطاقة الحساب',
        'kind': 'key_value',
        'title': 'بطاقة بيانات الحساب',
        'cols': 2,
        'items': [
            {'label': 'اسم الحساب', 'value': contact.name},
            {'label': 'الكود / المسلسل', 'value': contact.code or f"#{contact.serial_num}"},
            {'label': 'نوع الحساب', 'value': contact.account_type or 'غير مصنف'},
            {'label': 'حالة الحساب', 'value': status_ar},
            {'label': 'المحافظة', 'value': area_name},
            {'label': 'الخط الجغرافي', 'value': brick_name},
            {'label': 'مسؤول', 'value': responsible_name},
            {'label': 'الهاتف / الموبايل', 'value': contact.mobile or contact.phone or '—'},
        ],
    }


def _handle_visit_kpis(user, rf, ctx):
    an = _get_analytics_cached(user, rf, ctx)
    acc = an['accounts_summary']
    is_single_customer = bool(rf.get('contact_id'))
    cards = [
        {'label': 'أيام العمل الفعلية', 'value': an['working_days'], 'sub': f"من {an['calendar_days']} يوم تقويمي", 'tone': 'teal'},
        {
            'label': 'الزيارات المكتملة',
            'value': an['total_completed_visits'],
            'sub': f"مخططة: {an['planned_completed']} ({an['planned_share_pct']}%) | غير مخططة: {an['unplanned_completed']} ({an['unplanned_share_pct']}%)",
            'tone': 'emerald',
        },
        {
            'label': 'الزيارات المنتهية غير الناجحة',
            'value': an.get('unsuccessful_finished_visits', 0),
            'sub': 'غير محتسبة ضمن الزيارات الناجحة أو التغطية',
            'tone': 'rose',
        },
        {
            'label': 'نسبة المخطط مقابل غير المخطط',
            'value': f"{an['planned_share_pct']}% / {an['unplanned_share_pct']}%",
            'sub': f"مخططة {an['planned_share_pct']}% | غير مخططة {an['unplanned_share_pct']}%",
            'tone': 'teal',
        },
        {'label': 'نسبة تحقيق الخطة', 'value': an['plan_completion_pct'], 'format': 'percent', 'sub': f"{an['planned_completed']} من {an['planned_total']} مخططة", 'tone': 'indigo'},
        {'label': 'متوسط الزيارات / يوم عمل', 'value': an['avg_visits_per_working_day'], 'sub': f"تقويمي: {an['avg_visits_per_calendar_day']} / يوم", 'tone': 'slate'},
        {'label': 'الحسابات المستهدفة', 'value': acc['eligible_accounts'], 'sub': 'الحسابات النشطة ضمن النطاق', 'tone': 'slate'},
        {'label': 'الحسابات المزارة', 'value': acc['visited_accounts'], 'sub': f"نسبة التغطية: {acc['coverage_pct']}%", 'tone': 'emerald'},
    ]
    if not is_single_customer:
        cards.append({'label': 'الحسابات غير المزارة', 'value': acc['unvisited_accounts'], 'sub': 'المستهدفة − المزارة', 'tone': 'rose'})
    cards.append({'label': 'معدل التكرار (Frequency)', 'value': acc['visit_frequency'], 'sub': f"متوسط المدة: {an['avg_visit_duration_mins']} دقيقة", 'tone': 'amber'})
    return {
        'key': 'visit_kpis',
        'sheet_title': 'مؤشرات الزيارات',
        'kind': 'kpi_grid',
        'title': 'ملخص مؤشرات الزيارات والأداء',
        'cols': 4,
        'cards': cards,
    }


def _handle_planned_vs_unplanned(user, rf, ctx):
    an = _get_analytics_cached(user, rf, ctx)
    rows = [
        {'cat': 'الزيارات المخططة', 'sub': 'مخططة مكتملة', 'cnt': an['planned_completed'], 'pct': f"{an['plan_completion_pct']}% من المخطط"},
        {'cat': 'الزيارات المخططة', 'sub': 'مخططة غير مكتملة', 'cnt': an['planned_incomplete'], 'pct': f"{round(100.0 - an['plan_completion_pct'], 1) if an['planned_total'] else 0.0}% من المخطط"},
        {'cat': 'الزيارات المخططة', 'sub': 'إجمالي الزيارات المخططة', 'cnt': an['planned_total'], 'pct': '100%'},
        {'cat': 'الزيارات غير المخططة', 'sub': 'غير مخططة مكتملة', 'cnt': an['unplanned_completed'], 'pct': f"{an['unplanned_share_pct']}% من المكتملة"},
        {'cat': 'الزيارات غير المخططة', 'sub': 'غير مخططة جارية الآن', 'cnt': an['unplanned_in_progress'], 'pct': 'خارج إجمالي المكتملة'},
        {'cat': 'الإجمالي العام', 'sub': 'إجمالي الزيارات المكتملة', 'cnt': an['total_completed_visits'], 'pct': '100%'},
    ]
    return {
        'key': 'planned_vs_unplanned',
        'sheet_title': 'المخطط وغير المخطط',
        'kind': 'table',
        'title': 'تحليل الزيارات المخططة مقابل غير المخططة',
        'columns': [
            {'header': 'التصنيف', 'key': 'cat', 'width': 22, 'align': 'right'},
            {'header': 'البند', 'key': 'sub', 'width': 34, 'align': 'right'},
            {'header': 'العدد', 'key': 'cnt', 'width': 14, 'align': 'center'},
            {'header': 'النسبة / الملاحظة', 'key': 'pct', 'width': 24, 'align': 'center'},
        ],
        'rows': rows,
    }


def _handle_account_groups(user, rf, ctx):
    an = _get_analytics_cached(user, rf, ctx)
    rows = [
        {
            'key': str(g['id']) if not g.get('is_unclassified') else 'unclassified',
            'name': g['name'],
            'types': '، '.join(g['account_types']) if g.get('account_types') else 'غير محدد',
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
        for g in (an.get('all_group_rows') or [])
    ]
    tot_pc = sum(r['planned_completed'] for r in rows)
    tot_pi = sum(r['planned_incomplete'] for r in rows)
    tot_pt = sum(r['planned_total'] for r in rows)
    tot_uc = sum(r['unplanned_completed'] for r in rows)
    tot_tc = sum(r['total_completed'] for r in rows)
    tot_el = sum(r['eligible'] for r in rows)
    tot_vi = sum(r['visited'] for r in rows)
    tot_uv = sum(r['unvisited'] for r in rows)
    summary_row = {
        'name': 'الإجمالي العام',
        'types': f"{len(rows)} مجموعة",
        'planned_completed': tot_pc,
        'planned_incomplete': tot_pi,
        'planned_total': tot_pt,
        'plan_pct': safe_div(tot_pc * 100, tot_pt, 1),
        'unplanned_completed': tot_uc,
        'total_completed': tot_tc,
        'eligible': tot_el,
        'visited': tot_vi,
        'unvisited': tot_uv,
        'cov_pct': min(100.0, safe_div(tot_vi * 100, tot_el, 1)),
    } if rows else None

    return {
        'key': 'account_groups',
        'sheet_title': 'مجموعات الحسابات',
        'kind': 'table',
        'title': 'إحصائيات مجموعات أنواع الحسابات',
        'columns': [
            {'header': 'المجموعة', 'key': 'name', 'width': 22, 'align': 'right'},
            {'header': 'الأنواع المشمولة', 'key': 'types', 'width': 24, 'align': 'right'},
            {'header': 'مخطط مكتمل', 'key': 'planned_completed', 'width': 13, 'align': 'center'},
            {'header': 'مخطط غير مكتمل', 'key': 'planned_incomplete', 'width': 14, 'align': 'center'},
            {'header': 'إجمالي المخطط', 'key': 'planned_total', 'width': 13, 'align': 'center'},
            {'header': 'تحقيق الخطة %', 'key': 'plan_pct', 'width': 13, 'align': 'center', 'format': '0.0"%"', 'pdf_format': 'percent'},
            {'header': 'غير مخطط', 'key': 'unplanned_completed', 'width': 12, 'align': 'center'},
            {'header': 'المكتملة', 'key': 'total_completed', 'width': 12, 'align': 'center'},
            {'header': 'المستهدفة', 'key': 'eligible', 'width': 12, 'align': 'center'},
            {'header': 'المزارة', 'key': 'visited', 'width': 11, 'align': 'center'},
            {'header': 'غير المزارة', 'key': 'unvisited', 'width': 12, 'align': 'center'},
            {'header': 'التغطية %', 'key': 'cov_pct', 'width': 12, 'align': 'center', 'format': '0.0"%"', 'pdf_format': 'percent'},
        ],
        'rows': rows,
        'summary_row': summary_row,
        'empty_message': 'لا توجد مجموعات حسابات مطابقة للفترة والفلاتر المحددة.',
    }


def _handle_daily_activity(user, rf, ctx):
    an = _get_analytics_cached(user, rf, ctx)
    rows = [d for d in (an.get('daily_series') or []) if d['total_completed'] > 0 or d['total_planned'] > 0]
    summary_row = {
        'date': 'الإجمالي',
        'weekday_ar': f"{len(rows)} يوم نشط",
        'planned_completed': sum(int(d.get('planned_completed') or 0) for d in rows),
        'unplanned_completed': sum(int(d.get('unplanned_completed') or 0) for d in rows),
        'total_completed': sum(int(d.get('total_completed') or 0) for d in rows),
        'planned_incomplete': sum(int(d.get('planned_incomplete') or 0) for d in rows),
        'total_planned': sum(int(d.get('total_planned') or 0) for d in rows),
    } if rows else None
    return {
        'key': 'daily_activity',
        'sheet_title': 'النشاط اليومي',
        'kind': 'table',
        'title': 'النشاط اليومي للزيارات (الأيام النشطة)',
        'columns': [
            {'header': 'التاريخ', 'key': 'date', 'width': 14, 'align': 'center'},
            {'header': 'اليوم', 'key': 'weekday_ar', 'width': 14, 'align': 'center'},
            {'header': 'مخططة مكتملة', 'key': 'planned_completed', 'width': 15, 'align': 'center'},
            {'header': 'غير مخططة مكتملة', 'key': 'unplanned_completed', 'width': 16, 'align': 'center'},
            {'header': 'إجمالي المكتملة', 'key': 'total_completed', 'width': 15, 'align': 'center'},
            {'header': 'مخططة غير مكتملة', 'key': 'planned_incomplete', 'width': 16, 'align': 'center'},
            {'header': 'إجمالي المخططة', 'key': 'total_planned', 'width': 15, 'align': 'center'},
        ],
        'rows': rows,
        'summary_row': summary_row,
        'empty_message': 'لا توجد زيارات مسجلة خلال الأيام المحددة.',
    }


def _handle_coverage_list(user, rf, ctx):
    cov_tab = ctx.get('coverage_tab') or 'all'
    if cov_tab not in ('visited', 'unvisited', 'all'):
        cov_tab = 'all'
    selected_groups = ctx.get('selected_export_groups')
    cov_bundle = VisitAnalyticsService.get_grouped_coverage_accounts(
        user, rf, tab=cov_tab, selected_group_keys=selected_groups
    )
    gt = cov_bundle.get('grand_totals') or {
        'total_accounts': cov_bundle['total_accounts'],
        'visited_count': sum(g.get('visited_count', 0) for g in cov_bundle['groups']),
        'unvisited_count': sum(g.get('unvisited_count', 0) for g in cov_bundle['groups']),
        'coverage_pct': 0.0,
        'completed_visits_sum': sum(g.get('completed_visits_sum', 0) for g in cov_bundle['groups']),
    }
    tab_lbl = {'visited': 'الحسابات المزارة', 'unvisited': 'الحسابات غير المزارة', 'all': 'كافة الحسابات المستهدفة'}[cov_tab]
    sheet_title = ctx.get('coverage_sheet_title') or 'قائمة التغطية'
    grand_summary_row = {
        'group_name': 'الإجمالي العام',
        'code': 'الإجمالي',
        'name': f"{gt['total_accounts']} حساب ({gt['visited_count']} مزار / {gt['unvisited_count']} غير مزار)",
        'visit_status_ar': f"{gt['coverage_pct']}%",
        'completed_visits': gt['completed_visits_sum'],
    } if gt['total_accounts'] else None

    return {
        'key': ctx.get('coverage_section_key') or 'coverage_list',
        'sheet_title': sheet_title,
        'kind': 'grouped_table',
        'title': f"قائمة التغطية والحسابات — {tab_lbl}",
        'columns': [
            {'header': 'الكود', 'key': 'code', 'width': 12, 'align': 'center'},
            {'header': 'اسم الحساب', 'key': 'name', 'width': 28, 'align': 'right'},
            {'header': 'نوع الحساب', 'key': 'account_type', 'width': 15, 'align': 'center'},
            {'header': 'الحالة', 'key': 'status_ar', 'width': 13, 'align': 'center'},
            {'header': 'المحافظة', 'key': 'area_name', 'width': 15, 'align': 'right'},
            {'header': 'الخط الجغرافي', 'key': 'brick_name', 'width': 15, 'align': 'right'},
            {'header': 'مسؤول', 'key': 'responsible_name', 'width': 20, 'align': 'right'},
            {'header': 'التغطية', 'key': 'visit_status_ar', 'width': 12, 'align': 'center'},
            {'header': 'الزيارات المكتملة', 'key': 'completed_visits', 'width': 14, 'align': 'center'},
            {'header': 'آخر زيارة', 'key': 'last_visit_date', 'width': 13, 'align': 'center'},
        ],
        'groups': cov_bundle['groups'],
        'summary_rows': cov_bundle['summary_rows'],
        'summary_row': grand_summary_row,
        'grand_totals': gt,
        'total_accounts': cov_bundle['total_accounts'],
        'selected_group_keys': cov_bundle['selected_group_keys'],
        'empty_message': 'لا توجد حسابات مطابقة ضمن المجموعات والفلاتر المحددة.',
    }


def _handle_visit_history(user, rf, ctx):
    from contacts.responsibility_service import resolve_responsible_map_for_contacts

    qs = VisitAnalyticsService.get_account_visit_details_queryset(user, rf)
    visits = list(qs)
    contacts_for_map = list({v.contact_id: v.contact for v in visits if v.contact_id and v.contact}.values())
    responsible_map = resolve_responsible_map_for_contacts(
        contacts_for_map, viewer=user, module='contacts', empty_value='—'
    )
    rows = []
    total_duration_mins = 0.0
    for v in visits:
        dur_m = round((v.duration or 0) / 60.0, 1)
        total_duration_mins += dur_m
        rows.append({
            'id': v.id,
            'date': v.date.isoformat() if v.date else '—',
            'contact_name': v.contact.name if v.contact else '—',
            'account_type': (v.contact.account_type or 'غير مصنف') if v.contact else '—',
            'rep_name': (v.owner.name or v.owner.username) if v.owner else '—',
            'responsible_name': responsible_map.get(v.contact_id, '—') if v.contact_id else '—',
            'template_name': (v.template.display_name_ar or v.template.name) if v.template else '—',
            'is_planned': 'مخططة' if v.is_planned else 'غير مخططة',
            'status_ar': v.get_status_display(),
            'outcome_ar': _visit_outcome_label(v),
            'duration_mins': dur_m,
            'visit_url': reverse('visit_detail', args=[v.pk]),
            'contact_url': reverse('contact_detail', args=[v.contact_id]) if v.contact_id else '',
        })
    summary_row = {
        'date': 'الإجمالي',
        'contact_name': f"{len(rows)} زيارة",
        'duration_mins': round(total_duration_mins, 1),
    } if rows else None
    return {
        'key': 'visit_history',
        'sheet_title': 'سجل الزيارات',
        'kind': 'table',
        'title': 'سجل الزيارات التفصيلي',
        'columns': [
            {'header': 'التاريخ', 'key': 'date', 'width': 13, 'align': 'center'},
            {'header': 'الحساب', 'key': 'contact_name', 'width': 26, 'align': 'right'},
            {'header': 'نوع الحساب', 'key': 'account_type', 'width': 15, 'align': 'center'},
            {'header': 'المندوب', 'key': 'rep_name', 'width': 18, 'align': 'right'},
            {'header': 'مسؤول', 'key': 'responsible_name', 'width': 20, 'align': 'right'},
            {'header': 'القالب', 'key': 'template_name', 'width': 20, 'align': 'right'},
            {'header': 'النوع', 'key': 'is_planned', 'width': 12, 'align': 'center'},
            {'header': 'الحالة', 'key': 'status_ar', 'width': 13, 'align': 'center'},
            {'header': 'نتيجة الزيارة', 'key': 'outcome_ar', 'width': 13, 'align': 'center'},
            {'header': 'المدة (د)', 'key': 'duration_mins', 'width': 11, 'align': 'center', 'format': '0.0'},
        ],
        'rows': rows,
        'summary_row': summary_row,
        'empty_message': 'لا توجد زيارات مسجلة خلال الفترة المحددة.',
    }


def _handle_unsuccessful_visits(user, rf, ctx):
    from contacts.responsibility_service import resolve_responsible_map_for_contacts

    qs = VisitAnalyticsService.get_unsuccessful_visits_queryset(user, rf)
    visits = list(qs)
    contacts_for_map = list({v.contact_id: v.contact for v in visits if v.contact_id and v.contact}.values())
    responsible_map = resolve_responsible_map_for_contacts(
        contacts_for_map, viewer=user, module='contacts', empty_value='—'
    )
    rows = []
    total_duration_mins = 0.0
    for v in visits:
        area_name = ''
        brick_name = ''
        if v.contact:
            area_name = v.contact.area.name if v.contact.area else (v.contact.brick.parent.name if (v.contact.brick and v.contact.brick.parent) else '')
            brick_name = v.contact.brick.name if v.contact.brick else ''
        location = ' / '.join(p for p in [area_name, brick_name] if p) or '—'
        dur_m = round((v.duration or 0) / 60.0, 1)
        total_duration_mins += dur_m
        rows.append({
            'id': v.id,
            'date': v.date.isoformat() if v.date else '—',
            'contact_name': v.contact.name if v.contact else '—',
            'account_type': (v.contact.account_type or 'غير مصنف') if v.contact else '—',
            'location': location,
            'rep_name': (v.owner.name or v.owner.username) if v.owner else '—',
            'responsible_name': responsible_map.get(v.contact_id, '—') if v.contact_id else '—',
            'template_name': (v.template.display_name_ar or v.template.name) if v.template else '—',
            'is_planned': 'مخططة' if v.is_planned else 'غير مخططة',
            'duration_mins': dur_m,
            'notes': extract_visit_notes(v),
            'visit_url': reverse('visit_detail', args=[v.pk]),
            'contact_url': reverse('contact_detail', args=[v.contact_id]) if v.contact_id else '',
        })
    summary_row = {
        'date': 'الإجمالي',
        'contact_name': f"{len(rows)} زيارة غير ناجحة",
        'duration_mins': round(total_duration_mins, 1),
    } if rows else None
    return {
        'key': 'unsuccessful_visits',
        'sheet_title': 'الزيارات غير الناجحة',
        'kind': 'table',
        'title': 'الزيارات المنتهية غير الناجحة (غير محتسبة في التغطية)',
        'columns': [
            {'header': 'التاريخ', 'key': 'date', 'width': 13, 'align': 'center'},
            {'header': 'الحساب', 'key': 'contact_name', 'width': 26, 'align': 'right'},
            {'header': 'نوع الحساب', 'key': 'account_type', 'width': 15, 'align': 'center'},
            {'header': 'المحافظة / الخط', 'key': 'location', 'width': 22, 'align': 'right'},
            {'header': 'المندوب', 'key': 'rep_name', 'width': 18, 'align': 'right'},
            {'header': 'مسؤول', 'key': 'responsible_name', 'width': 20, 'align': 'right'},
            {'header': 'القالب', 'key': 'template_name', 'width': 20, 'align': 'right'},
            {'header': 'النوع', 'key': 'is_planned', 'width': 12, 'align': 'center'},
            {'header': 'المدة (د)', 'key': 'duration_mins', 'width': 11, 'align': 'center', 'format': '0.0'},
            {'header': 'ملاحظات', 'key': 'notes', 'width': 28, 'align': 'right'},
        ],
        'rows': rows,
        'summary_row': summary_row,
        'empty_message': 'لا توجد زيارات منتهية غير ناجحة خلال الفترة والفلاتر المحددة.',
    }


def _handle_top_detailed_products(user, rf, ctx):
    from activities.models import Visit
    _, period_visits, _, _ = _get_scoped_cached(user, rf, ctx)
    # Flatten period_visits by ID first so M2M contact__addresses joins never multiply detailing counts
    completed = Visit.objects.filter(id__in=period_visits.values('id')).filter(COMPLETED_VISIT_Q)
    raw = list(
        completed.filter(detailed_products__isnull=False)
        .order_by()
        .values('detailed_products__id', 'detailed_products__name', 'detailed_products__sku_code')
        .annotate(count=Count('detailed_products__id'))
        .order_by('-count')[:15]
    )
    total = sum(r['count'] for r in raw) or 1
    rows = [
        {
            'id': r['detailed_products__id'],
            'code': r['detailed_products__sku_code'] or '—',
            'name': r['detailed_products__name'] or '—',
            'count': r['count'],
            'share_pct': safe_div(r['count'] * 100, total, 1),
        }
        for r in raw if r['detailed_products__id']
    ]
    summary_row = {
        'code': 'الإجمالي',
        'name': f"{len(rows)} صنف",
        'count': sum(r['count'] for r in rows),
        'share_pct': 100.0 if rows else 0.0,
    } if rows else None
    return {
        'key': 'top_detailed_products',
        'sheet_title': 'الأصناف المشروحة',
        'kind': 'table',
        'title': 'أكثر الأصناف شرحاً في الزيارات (Detailing)',
        'columns': [
            {'header': 'الكود', 'key': 'code', 'width': 14, 'align': 'center'},
            {'header': 'اسم الصنف', 'key': 'name', 'width': 36, 'align': 'right'},
            {'header': 'عدد مرات الشرح', 'key': 'count', 'width': 16, 'align': 'center'},
            {'header': 'النسبة %', 'key': 'share_pct', 'width': 14, 'align': 'center', 'format': '0.0"%"', 'pdf_format': 'percent'},
        ],
        'rows': rows,
        'summary_row': summary_row,
        'empty_message': 'لا توجد بيانات شرح أصناف خلال الفترة المحددة.',
    }


def _handle_sales_and_returns(user, rf, ctx):
    from contacts.responsibility_service import resolve_responsible_map_for_contacts
    start_d, end_d = rf['start_date'], rf['end_date']
    orders_qs = get_scoped_queryset(
        SalesOrder.objects.filter(
            status__in=['delivered', 'invoiced'],
            order_date__gte=start_d,
            order_date__lte=end_d,
        ).select_related('customer', 'customer__brick'),
        user,
        'salesorder',
    )
    orders_qs = _scoped_customer_financial_filter(orders_qs, rf)

    returns_qs = get_scoped_queryset(
        SalesReturnOrder.objects.filter(
            status__in=['delivered', 'settled', 'approved'],
            order_date__gte=start_d,
            order_date__lte=end_d,
        ).select_related('customer', 'customer__brick'),
        user,
        'salesreturnorder',
    )
    returns_qs = _scoped_customer_financial_filter(returns_qs, rf)

    o_agg = orders_qs.aggregate(total=Sum('grand_total'), cnt=Count('id'))
    r_agg = returns_qs.aggregate(total=Sum('grand_total'), cnt=Count('id'))
    gross_sales = o_agg['total'] or Decimal('0.00')
    returns_val = r_agg['total'] or Decimal('0.00')
    net_sales = gross_sales - returns_val

    orders_list = list(orders_qs.order_by('-order_date', '-id'))
    returns_list = list(returns_qs.order_by('-order_date', '-id'))
    fin_customers = {}
    for o in orders_list:
        if o.customer_id and o.customer:
            fin_customers[o.customer_id] = o.customer
    for r in returns_list:
        if r.customer_id and r.customer:
            fin_customers[r.customer_id] = r.customer
    responsible_map = resolve_responsible_map_for_contacts(
        list(fin_customers.values()), viewer=user, module='contacts', empty_value='—'
    )

    rows = []
    for o in orders_list:
        rows.append({
            'id': f"so:{o.id}",
            'doc_type': 'أمر بيع',
            'order_number': o.order_number,
            'order_date': o.order_date.isoformat() if o.order_date else '—',
            'customer_name': o.customer.name if o.customer else '—',
            'responsible_name': responsible_map.get(o.customer_id, '—') if o.customer_id else '—',
            'status': o.get_status_display(),
            'amount': float(o.grand_total or 0),
        })
    for r in returns_list:
        rows.append({
            'id': f"sr:{r.id}",
            'doc_type': 'مرتجع مبيعات',
            'order_number': r.order_number,
            'order_date': r.order_date.isoformat() if r.order_date else '—',
            'customer_name': r.customer.name if r.customer else '—',
            'responsible_name': responsible_map.get(r.customer_id, '—') if r.customer_id else '—',
            'status': r.get_status_display(),
            'amount': -float(r.grand_total or 0),
        })
    rows.sort(key=lambda x: (x['order_date'], x['order_number']), reverse=True)

    return {
        'key': 'sales_and_returns',
        'sheet_title': 'المبيعات والمرتجعات',
        'kind': 'table',
        'title': f"المبيعات والمرتجعات (صافي: {net_sales:,.2f} {_curr()})",
        'columns': [
            {'header': 'النوع', 'key': 'doc_type', 'width': 15, 'align': 'center'},
            {'header': 'رقم المستند', 'key': 'order_number', 'width': 16, 'align': 'center'},
            {'header': 'التاريخ', 'key': 'order_date', 'width': 14, 'align': 'center'},
            {'header': 'العميل', 'key': 'customer_name', 'width': 28, 'align': 'right'},
            {'header': 'مسؤول', 'key': 'responsible_name', 'width': 20, 'align': 'right'},
            {'header': 'الحالة', 'key': 'status', 'width': 15, 'align': 'center'},
            {'header': f'القيمة ({_curr()})', 'key': 'amount', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
        ],
        'rows': rows,
        'summary_row': {
            'doc_type': 'الإجمالي',
            'order_number': f"{o_agg['cnt'] or 0} بيع / {r_agg['cnt'] or 0} مرتجع",
            'amount': float(net_sales),
        },
        'empty_message': 'لا توجد أوامر بيع أو مرتجعات محققة خلال الفترة المحددة.',
    }


def _handle_collections_summary(user, rf, ctx):
    from contacts.responsibility_service import resolve_responsible_map_for_contacts

    start_d, end_d = rf['start_date'], rf['end_date']
    cols_qs = get_scoped_queryset(
        Collection.objects.filter(
            is_reversed=False,
            collection_date__gte=start_d,
            collection_date__lte=end_d,
        ).select_related('customer', 'customer__brick', 'vault'),
        user,
        'collection',
    )
    cols_qs = _scoped_customer_financial_filter(cols_qs, rf)
    agg = cols_qs.aggregate(total=Sum('amount'), cnt=Count('id'))
    total_col = agg['total'] or Decimal('0.00')

    cols_list = list(cols_qs.order_by('-collection_date', '-id'))
    col_customers = list({c.customer_id: c.customer for c in cols_list if c.customer_id and c.customer}.values())
    responsible_map = resolve_responsible_map_for_contacts(
        col_customers, viewer=user, module='contacts', empty_value='—'
    )

    rows = [
        {
            'id': c.id,
            'collection_date': c.collection_date.isoformat() if c.collection_date else '—',
            'customer_name': c.customer.name if c.customer else '—',
            'responsible_name': responsible_map.get(c.customer_id, '—') if c.customer_id else '—',
            'vault_name': c.vault.name if c.vault else '—',
            'payment_method': c.get_payment_method_display(),
            'amount': float(c.amount or 0),
        }
        for c in cols_list
    ]
    return {
        'key': 'collections_summary',
        'sheet_title': 'التحصيلات',
        'kind': 'table',
        'title': f"التحصيلات النقدية والبنكية (الإجمالي: {total_col:,.2f} {_curr()})",
        'columns': [
            {'header': 'التاريخ', 'key': 'collection_date', 'width': 14, 'align': 'center'},
            {'header': 'العميل', 'key': 'customer_name', 'width': 28, 'align': 'right'},
            {'header': 'مسؤول', 'key': 'responsible_name', 'width': 20, 'align': 'right'},
            {'header': 'الخزينة / الحساب', 'key': 'vault_name', 'width': 22, 'align': 'right'},
            {'header': 'طريقة السداد', 'key': 'payment_method', 'width': 16, 'align': 'center'},
            {'header': f'المبلغ ({_curr()})', 'key': 'amount', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
        ],
        'rows': rows,
        'summary_row': {
            'collection_date': 'الإجمالي',
            'customer_name': f"{agg['cnt'] or 0} سند تحصيل",
            'amount': float(total_col),
        },
        'empty_message': 'لا توجد تحصيلات مسجلة خلال الفترة المحددة.',
    }


def _handle_account_balance(user, rf, ctx):
    qs = get_scoped_queryset(
        CustomerAccount.objects.select_related('customer'),
        user,
        'customeraccount',
    )
    qs = _scoped_customer_account_filter(qs, rf)

    from sales.services import CustomerAccountService
    acc_objs = list(qs.only('id', 'customer_id', 'current_balance', 'overdue_balance', 'due_this_month_balance'))
    due_map = CustomerAccountService.compute_accounts_due_metrics(acc_objs)
    bal = sum((m['effective_balance'] for m in due_map.values()), Decimal('0.00'))
    ovd = sum((m['overdue_balance'] for m in due_map.values() if m['overdue_balance'] > Decimal('0.00')), Decimal('0.00'))
    due_m = sum((m['due_this_month_balance'] for m in due_map.values() if m['due_this_month_balance'] > Decimal('0.00')), Decimal('0.00'))
    cnt = len(acc_objs)
    ovd_pct = safe_div(float(ovd) * 100, float(bal), 1) if bal > 0 else 0.0

    return {
        'key': 'account_balance',
        'sheet_title': 'الرصيد والمديونية',
        'kind': 'kpi_grid',
        'title': 'ملخص الرصيد والمديونية القائمة',
        'cols': 4,
        'cards': [
            {'label': f'إجمالي الرصيد القائم ({_curr()})', 'value': float(bal), 'format': 'money', 'sub': f"{cnt} حساب", 'tone': 'teal'},
            {'label': f'الرصيد المتأخر ({_curr()})', 'value': float(ovd), 'format': 'money', 'sub': f"نسبة المتأخرات: {ovd_pct}%", 'tone': 'rose'},
            {'label': f'مستحق خلال الشهر ({_curr()})', 'value': float(due_m), 'format': 'money', 'sub': 'استحقاق الشهر الحالي', 'tone': 'amber'},
            {'label': f'الرصيد غير المتأخر ({_curr()})', 'value': float(max(Decimal('0.00'), bal - ovd)), 'format': 'money', 'sub': 'ضمن فترة الائتمان', 'tone': 'emerald'},
        ],
    }


def _handle_credit_info(user, rf, ctx):
    # Strictly require an explicit customer selection to avoid leaking an arbitrary first customer's credit data
    if not rf.get('contact_id'):
        return {
            'key': 'credit_info',
            'sheet_title': 'الحد الائتماني',
            'kind': 'callout',
            'title': 'بيانات الائتمان وفترة السداد',
            'message': 'يرجى تحديد عميل محدد لعرض بيانات الحد الائتماني وفترة السداد.',
            'tone': 'slate',
        }
    qs = get_scoped_queryset(
        CustomerAccount.objects.select_related('customer'),
        user,
        'customeraccount',
    )
    qs = _scoped_customer_account_filter(qs, rf)

    acc = qs.first()
    if not acc:
        return {
            'key': 'credit_info',
            'sheet_title': 'الحد الائتماني',
            'kind': 'callout',
            'title': 'بيانات الائتمان وفترة السداد',
            'message': 'لا توجد بطاقة حساب ائتماني مطابقة ضمن النطاق المحدد.',
            'tone': 'slate',
        }
    limit_val = acc.credit_limit or Decimal('0.00')
    bal_val = acc.current_balance or Decimal('0.00')
    util_pct = safe_div(float(bal_val) * 100, float(limit_val), 1) if limit_val > 0 else 0.0
    available = max(Decimal('0.00'), limit_val - bal_val)
    return {
        'key': 'credit_info',
        'sheet_title': 'الحد الائتماني',
        'kind': 'key_value',
        'title': 'بيانات الائتمان وفترة السداد',
        'cols': 2,
        'items': [
            {'label': f'الحد الائتماني المعتمد ({_curr()})', 'value': float(limit_val), 'format': 'money'},
            {'label': f'المتاح من الحد الائتماني ({_curr()})', 'value': float(available), 'format': 'money'},
            {'label': 'نسبة استهلاك الحد الائتماني', 'value': f"{util_pct}%"},
            {'label': 'فترة الائتمان المسموحة', 'value': f"{acc.credit_period_days} يوم"},
            {'label': 'آخر حركة على الحساب', 'value': acc.last_transaction_date.isoformat() if acc.last_transaction_date else '—'},
        ],
    }


# ==============================================================================
# AUTHORITATIVE SECTION REGISTRY
# ==============================================================================

VISIT_SECTION_PERMS = ('performance:overview/view', 'activities:visits/view')

SECTION_REGISTRY = [
    {
        'key': 'customer_profile',
        'label': 'بطاقة بيانات الحساب',
        'category': 'profile',
        'category_label': 'بيانات الحساب',
        'icon': 'badge',
        'required_any_perms': ('contacts:contacts/view', 'performance:overview/view', 'activities:visits/view', 'reports:hub/view'),
        'handler': _handle_customer_profile,
    },
    {
        'key': 'visit_kpis',
        'label': 'ملخص مؤشرات الزيارات والأداء',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'speed',
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_visit_kpis,
    },
    {
        'key': 'planned_vs_unplanned',
        'label': 'الزيارات المخططة مقابل غير المخططة',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'event_available',
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_planned_vs_unplanned,
    },
    {
        'key': 'account_groups',
        'label': 'إحصائيات مجموعات أنواع الحسابات',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'workspaces',
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_account_groups,
    },
    {
        'key': 'daily_activity',
        'label': 'النشاط اليومي للزيارات',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'calendar_view_day',
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_daily_activity,
    },
    {
        'key': 'coverage_list',
        'label': 'قائمة التغطية والحسابات (مجموعات)',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'fact_check',
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_coverage_list,
    },
    {
        'key': 'visit_history',
        'label': 'سجل الزيارات التفصيلي',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'history',
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_visit_history,
    },
    {
        'key': 'unsuccessful_visits',
        'label': 'الزيارات المنتهية غير الناجحة',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'cancel',
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_unsuccessful_visits,
    },
    {
        'key': 'top_detailed_products',
        'label': 'أكثر الأصناف شرحاً في الزيارات',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'medical_services',
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_top_detailed_products,
    },
    {
        'key': 'sales_and_returns',
        'label': 'المبيعات والمرتجعات',
        'category': 'financial',
        'category_label': 'البيانات المالية والمبيعات',
        'icon': 'shopping_bag',
        'required_any_perms': ('sales:orders/list',),
        'handler': _handle_sales_and_returns,
    },
    {
        'key': 'collections_summary',
        'label': 'التحصيلات النقدية والبنكية',
        'category': 'financial',
        'category_label': 'البيانات المالية والمبيعات',
        'icon': 'payments',
        'required_any_perms': ('sales:collections/list',),
        'handler': _handle_collections_summary,
    },
    {
        'key': 'account_balance',
        'label': 'الرصيد والمديونية القائمة',
        'category': 'financial',
        'category_label': 'البيانات المالية والمبيعات',
        'icon': 'account_balance',
        'required_any_perms': ('sales:customers/accounting',),
        'handler': _handle_account_balance,
    },
    {
        'key': 'credit_info',
        'label': 'بيانات الائتمان وفترة السداد',
        'category': 'financial',
        'category_label': 'البيانات المالية والمبيعات',
        'icon': 'credit_score',
        'required_any_perms': ('sales:customers/accounting',),
        'handler': _handle_credit_info,
    },
]

SECTION_MAP = {s['key']: s for s in SECTION_REGISTRY}
VALID_SECTION_KEYS = frozenset(SECTION_MAP.keys())


def normalize_enabled_sections(raw_sections):
    """Validate and deduplicate ordered section keys against `VALID_SECTION_KEYS`."""
    if not isinstance(raw_sections, list):
        raise ValueError("أقسام التقرير يجب أن تكون قائمة صالحة.")
    seen = set()
    cleaned = []
    for k in raw_sections:
        ks = str(k or '').strip()
        if ks not in VALID_SECTION_KEYS:
            raise ValueError(f"قسم غير مصرح به: {ks}")
        if ks not in seen:
            seen.add(ks)
            cleaned.append(ks)
    return cleaned


def execute_section(section_key, user, rf, ctx):
    """
    Execute an allowlisted section handler while strictly enforcing its independent
    module permissions. Never exposes restricted data on HTML, PDF, or Excel.
    """
    meta = SECTION_MAP.get(section_key)
    if not meta:
        return None
    if not _user_has_any_perm(user, meta.get('required_any_perms')):
        return _restricted_section(meta)
    return meta['handler'](user, rf, ctx)

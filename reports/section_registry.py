"""
Strict allowlisted Section Registry for the Commercial ERP/CRM Reports Engine.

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
    returns_by_rep = {}
    pending_by_rep = {}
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
        realized_q = Q(status__in=['delivered', 'invoiced'])
        pending_q = Q(status__in=['pending', 'confirmed', 'preparing', 'manager_approval'])
        for row in flat_orders.order_by().values('created_by_id').annotate(
            cnt=Count('id', filter=realized_q),
            total=Sum('grand_total', filter=realized_q),
            pending_cnt=Count('id', filter=pending_q),
            pending_total=Sum('grand_total', filter=pending_q),
        ):
            orders_by_rep[row['created_by_id']] = {
                'count': int(row['cnt'] or 0),
                'total': row['total'] or Decimal('0.00'),
            }
            if int(row['pending_cnt'] or 0) > 0:
                pending_by_rep[row['created_by_id']] = {
                    'count': int(row['pending_cnt'] or 0),
                    'total': row['pending_total'] or Decimal('0.00'),
                }

        returns_qs = get_scoped_queryset(
            SalesReturnOrder.objects.filter(
                status__in=['delivered', 'settled', 'approved'],
                order_date__gte=start_d,
                order_date__lte=end_d,
            ),
            user,
            'salesreturnorder',
        )
        returns_qs = _scoped_customer_financial_filter(returns_qs, rf)
        flat_returns = SalesReturnOrder.objects.filter(id__in=returns_qs.values('id'))
        for row in flat_returns.order_by().values('created_by_id').annotate(
            total=Sum('grand_total')
        ):
            returns_by_rep[row['created_by_id']] = row['total'] or Decimal('0.00')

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
        target_ids = list({*orders_by_rep.keys(), *returns_by_rep.keys(), *pending_by_rep.keys(), *colls_by_rep.keys()})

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
    tot_pending_val = Decimal('0.00')
    tot_pending_cnt = 0
    tot_colls_cnt = 0
    tot_colls_val = Decimal('0.00')
    has_any_pending = bool(pending_by_rep)

    for uid in target_ids:
        o_m = orders_by_rep.get(uid, {'count': 0, 'total': Decimal('0.00')})
        ret_val = returns_by_rep.get(uid, Decimal('0.00'))
        net_sales = o_m['total'] - ret_val
        p_m = pending_by_rep.get(uid, {'count': 0, 'total': Decimal('0.00')})
        c_m = colls_by_rep.get(uid, {'count': 0, 'total': Decimal('0.00')})
        tot_orders_cnt += o_m['count']
        tot_orders_val += net_sales
        tot_pending_cnt += p_m['count']
        tot_pending_val += p_m['total']
        tot_colls_cnt += c_m['count']
        tot_colls_val += c_m['total']
        row_dict = {
            'rep_id': uid,
            'rep_name': users_map.get(uid, 'غير محدد') if uid is not None else 'غير محدد',
        }
        if can_orders:
            row_dict['orders_count'] = o_m['count']
            row_dict['orders_total'] = float(net_sales)
            if has_any_pending:
                row_dict['pending_orders_total'] = float(p_m['total'])
        if can_collections:
            row_dict['collections_count'] = c_m['count']
            row_dict['collections_total'] = float(c_m['total'])
        if can_orders and can_collections:
            row_dict['collection_rate_pct'] = safe_div(float(c_m['total']) * 100, float(net_sales), 1)
        rows.append(row_dict)

    rows.sort(key=lambda r: (-(r.get('orders_total', r.get('collections_total', 0))), r['rep_name']))

    columns = [{'header': 'المندوب / المنشئ', 'key': 'rep_name', 'width': 24, 'align': 'right'}]
    summary_row = {'rep_name': f"الإجمالي العام ({len(rows)} مندوب)"}
    if can_orders:
        columns.extend([
            {'header': 'أوامر محققة', 'key': 'orders_count', 'width': 15, 'align': 'center', 'format': '#,##0'},
            {'header': f'صافي المبيعات المحققة ({_curr()})', 'key': 'orders_total', 'width': 22, 'align': 'center', 'format': '#,##0.00', 'pdf_format': 'money'},
        ])
        summary_row['orders_count'] = tot_orders_cnt
        summary_row['orders_total'] = float(tot_orders_val)
        if has_any_pending:
            columns.append(
                {'header': f'طلبات معلقة (غير مضافة) ({_curr()})', 'key': 'pending_orders_total', 'width': 22, 'align': 'center', 'format': '#,##0.00', 'pdf_format': 'money'}
            )
            summary_row['pending_orders_total'] = float(tot_pending_val)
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

    pending_qs = get_scoped_queryset(
        SalesOrder.objects.filter(
            status__in=['pending', 'confirmed', 'preparing', 'manager_approval'],
            order_date__gte=start_d,
            order_date__lte=end_d,
        ),
        user,
        'salesorder',
    )
    pending_qs = _scoped_customer_financial_filter(pending_qs, rf)
    pending_agg = pending_qs.aggregate(total=Sum('grand_total'), cnt=Count('id'))
    pending_cnt = int(pending_agg['cnt'] or 0)
    pending_val = pending_agg['total'] or Decimal('0.00')
    pending_footnote = (
        f"أوامر بيع قيد الانتظار/التجهيز (غير مضافة لصافي المبيعات المحققة): {pending_cnt} أمر بقيمة {pending_val:,.2f} {_curr()}."
        if pending_cnt > 0
        else ''
    )

    return {
        'key': 'sales_and_returns',
        'sheet_title': 'المبيعات والمرتجعات',
        'kind': 'table',
        'title': f"المبيعات والمرتجعات المحققة (صافي: {net_sales:,.2f} {_curr()})",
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
        'pending_orders_count': pending_cnt,
        'pending_orders_total': float(pending_val),
        'footnote': pending_footnote,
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
# COMMERCIAL ERP REPORT SECTION HANDLERS (P1-07)
# ==============================================================================

def _handle_inventory_valuation_and_lots(user, rf, ctx):
    from datetime import timedelta
    from django.utils import timezone
    from inventory.models import InventoryStock

    today = timezone.localdate()
    near_expiry_cutoff = today + timedelta(days=90)
    qs = get_scoped_queryset(
        InventoryStock.objects.select_related('warehouse', 'warehouse__area', 'product', 'product__category')
        .prefetch_related('lots')
        .order_by('warehouse__name', 'product__name'),
        user,
        'inventorystock',
    )
    if rf.get('unauthorized_filter'):
        qs = qs.none()
    else:
        area_ids = list(rf.get('area_ids') or [])
        brick_ids = list(rf.get('brick_ids') or [])
        if area_ids:
            qs = qs.filter(Q(warehouse__area_id__in=area_ids) | Q(warehouse__area__parent_id__in=area_ids))
        if brick_ids:
            qs = qs.filter(warehouse__area_id__in=brick_ids)

    rows = []
    tot_on_hand = Decimal('0.00')
    tot_available = Decimal('0.00')
    tot_valuation = Decimal('0.00')
    low_stock_cnt = 0

    for st in qs:
        qty_on_hand = Decimal(str(st.qty_on_hand or 0))
        qty_avail = st.qty_available
        unit_cost = Decimal(str(st.product_cost or 0))
        valuation = (qty_on_hand * unit_cost).quantize(Decimal('0.01'))
        tot_on_hand += qty_on_hand
        tot_available += qty_avail
        tot_valuation += valuation

        if qty_avail <= Decimal('0.00'):
            status_lbl = 'نفد المخزون'
            low_stock_cnt += 1
        elif qty_avail <= Decimal('5.00'):
            status_lbl = 'منخفض (≤ 5)'
            low_stock_cnt += 1
        else:
            status_lbl = 'متوفر'

        active_lots = [lt for lt in st.lots.all() if (lt.quantity or Decimal('0.00')) > Decimal('0.00')]
        lot_parts = []
        for lt in sorted(active_lots, key=lambda x: (x.expiry_date is None, x.expiry_date or today, x.id)):
            exp_str = lt.expiry_date.isoformat() if lt.expiry_date else 'بدون صلاحية'
            flag = ''
            if lt.expiry_date and lt.expiry_date < today:
                flag = ' [منتهية]'
            elif lt.expiry_date and lt.expiry_date <= near_expiry_cutoff:
                flag = ' [قريبة الانتهاء]'
            lot_parts.append(f"{lt.batch_number} ({lt.quantity:,.0f} | {exp_str}){flag}")

        rows.append({
            'id': st.pk,
            'warehouse_name': st.warehouse.name if st.warehouse else '—',
            'sku_code': (st.product.sku_code or '—') if st.product else '—',
            'product_name': st.product.name if st.product else '—',
            'category_name': (st.product.category.name if (st.product and st.product.category) else '—'),
            'qty_on_hand': float(qty_on_hand),
            'qty_available': float(qty_avail),
            'unit_cost': float(unit_cost),
            'valuation': float(valuation),
            'stock_status': status_lbl,
            'lots_summary': ' ؛ '.join(lot_parts) if lot_parts else '—',
        })

    return {
        'key': 'inventory_valuation_and_lots',
        'sheet_title': 'تقييم المخزون والتشغيلات',
        'kind': 'table',
        'title': f"تقييم المخزون والتشغيلات والصلاحية (الإجمالي: {tot_valuation:,.2f} {_curr()})",
        'columns': [
            {'header': 'المخزن', 'key': 'warehouse_name', 'width': 20, 'align': 'right'},
            {'header': 'الكود', 'key': 'sku_code', 'width': 13, 'align': 'center'},
            {'header': 'الصنف', 'key': 'product_name', 'width': 26, 'align': 'right'},
            {'header': 'التصنيف', 'key': 'category_name', 'width': 18, 'align': 'right'},
            {'header': 'الرصيد الفعلي', 'key': 'qty_on_hand', 'width': 13, 'align': 'center', 'format': '#,##0.##'},
            {'header': 'المتاح', 'key': 'qty_available', 'width': 12, 'align': 'center', 'format': '#,##0.##'},
            {'header': f'متوسط التكلفة ({_curr()})', 'key': 'unit_cost', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'التقييم ({_curr()})', 'key': 'valuation', 'width': 17, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': 'الحالة', 'key': 'stock_status', 'width': 14, 'align': 'center'},
            {'header': 'التشغيلات وتواريخ الصلاحية', 'key': 'lots_summary', 'width': 38, 'align': 'right'},
        ],
        'rows': rows,
        'summary_row': {
            'warehouse_name': 'الإجمالي',
            'product_name': f"{len(rows)} بند ({low_stock_cnt} منخفض/نفد)",
            'qty_on_hand': float(tot_on_hand),
            'qty_available': float(tot_available),
            'valuation': float(tot_valuation),
        } if rows else None,
        'empty_message': 'لا توجد أرصدة مخزون مطابقة للفلاتر المحددة.',
    }


def _handle_sales_margin_breakdown(user, rf, ctx):
    from inventory.models import InventoryMemoItem, InventoryStock
    from sales.models import SalesOrderItem, SalesReturnOrderItem

    start_d, end_d = rf['start_date'], rf['end_date']
    orders_qs = get_scoped_queryset(
        SalesOrder.objects.filter(
            status__in=['delivered', 'invoiced'],
            order_date__gte=start_d,
            order_date__lte=end_d,
        ).select_related('customer', 'memo'),
        user,
        'salesorder',
    )
    orders_qs = _scoped_customer_financial_filter(orders_qs, rf)
    orders_list = list(orders_qs)
    order_ids = [o.id for o in orders_list]

    returns_qs = get_scoped_queryset(
        SalesReturnOrder.objects.filter(
            status__in=['delivered', 'settled', 'approved'],
            order_date__gte=start_d,
            order_date__lte=end_d,
        ).select_related('customer', 'memo'),
        user,
        'salesreturnorder',
    )
    returns_qs = _scoped_customer_financial_filter(returns_qs, rf)
    returns_list = list(returns_qs)
    return_ids = [r.id for r in returns_list]

    # Preload memo unit costs per (memo_id, product_id)
    memo_ids = [o.memo_id for o in orders_list if o.memo_id] + [r.memo_id for r in returns_list if r.memo_id]
    memo_cost_map = {}
    if memo_ids:
        for mi in InventoryMemoItem.objects.filter(memo_id__in=memo_ids).only('memo_id', 'product_id', 'unit_cost', 'quantity'):
            key = (mi.memo_id, mi.product_id)
            prev_cost, prev_qty = memo_cost_map.get(key, (Decimal('0.00'), Decimal('0.00')))
            q_val = Decimal(str(mi.quantity or 0))
            c_val = Decimal(str(mi.unit_cost or 0))
            memo_cost_map[key] = (prev_cost + (q_val * c_val), prev_qty + q_val)

    # Preload warehouse WAC fallback
    wh_ids = {o.source_warehouse_id for o in orders_list if o.source_warehouse_id} | {
        r.target_warehouse_id for r in returns_list if r.target_warehouse_id
    }
    stock_wac = {}
    if wh_ids:
        for st in InventoryStock.objects.filter(warehouse_id__in=wh_ids).only('warehouse_id', 'product_id', 'product_cost'):
            stock_wac[(st.warehouse_id, st.product_id)] = Decimal(str(st.product_cost or 0))

    def _unit_cost(memo_id, wh_id, prod):
        if memo_id and (memo_id, prod.id) in memo_cost_map:
            tot_c, tot_q = memo_cost_map[(memo_id, prod.id)]
            if tot_q > 0 and tot_c > 0:
                return (tot_c / tot_q).quantize(Decimal('0.01'))
        w = stock_wac.get((wh_id, prod.id), Decimal('0.00'))
        if w > 0:
            return w
        return Decimal(str(getattr(prod, 'default_purchase_cost', 0) or 0))

    by_prod = {}
    by_cat = {}
    by_cust = {}

    def _acc(bucket, key, label, qty, sales_val, cogs_val):
        entry = bucket.setdefault(key, {'label': label, 'qty': Decimal('0.00'), 'sales': Decimal('0.00'), 'cogs': Decimal('0.00')})
        entry['qty'] += qty
        entry['sales'] += sales_val
        entry['cogs'] += cogs_val

    order_map = {o.id: o for o in orders_list}
    if order_ids:
        so_items = list(
            SalesOrderItem.objects.filter(order_id__in=order_ids)
            .select_related('product', 'product__category')
        )
        # Allocate order-level custom discount proportionally across items
        order_line_totals = {}
        for it in so_items:
            order_line_totals[it.order_id] = order_line_totals.get(it.order_id, Decimal('0.00')) + Decimal(str(it.net_total or 0))

        for it in so_items:
            o = order_map[it.order_id]
            qty = Decimal(str(it.quantity or 0))
            line_gross = Decimal(str(it.net_total or 0))
            o_disc = Decimal(str(o.custom_discount_amount or 0))
            denom = order_line_totals.get(it.order_id) or Decimal('0.00')
            disc_share = (o_disc * line_gross / denom).quantize(Decimal('0.01')) if (o_disc > 0 and denom > 0) else Decimal('0.00')
            net_line = max(Decimal('0.00'), line_gross - disc_share)
            cogs_line = (qty * _unit_cost(o.memo_id, o.source_warehouse_id, it.product)).quantize(Decimal('0.01'))

            cat_id = it.product.category_id or 0
            cat_name = it.product.category.name if it.product.category else 'غير مصنف'
            cust_id = o.customer_id or 0
            cust_name = o.customer.name if o.customer else '—'

            _acc(by_prod, it.product_id, f"{it.product.name} ({it.product.sku_code or '-'})", qty, net_line, cogs_line)
            _acc(by_cat, cat_id, cat_name, qty, net_line, cogs_line)
            _acc(by_cust, cust_id, cust_name, qty, net_line, cogs_line)

    ret_map = {r.id: r for r in returns_list}
    if return_ids:
        for it in SalesReturnOrderItem.objects.filter(order_id__in=return_ids).select_related('product', 'product__category'):
            r = ret_map[it.order_id]
            qty = Decimal(str(it.quantity or 0))
            ret_val = Decimal(str(it.total or 0))
            # Only resalable returns reverse COGS; damaged returns remain a cost
            cogs_rev = (
                (qty * _unit_cost(r.memo_id, r.target_warehouse_id, it.product)).quantize(Decimal('0.01'))
                if getattr(it, 'condition', 'resalable') == 'resalable'
                else Decimal('0.00')
            )
            cat_id = it.product.category_id or 0
            cat_name = it.product.category.name if it.product.category else 'غير مصنف'
            cust_id = r.customer_id or 0
            cust_name = r.customer.name if r.customer else '—'

            _acc(by_prod, it.product_id, f"{it.product.name} ({it.product.sku_code or '-'})", -qty, -ret_val, -cogs_rev)
            _acc(by_cat, cat_id, cat_name, -qty, -ret_val, -cogs_rev)
            _acc(by_cust, cust_id, cust_name, -qty, -ret_val, -cogs_rev)

    def _build_margin_group(g_key, g_title, bucket):
        rows = []
        t_qty = Decimal('0.00')
        t_sales = Decimal('0.00')
        t_cogs = Decimal('0.00')
        for item in bucket.values():
            gp = item['sales'] - item['cogs']
            margin_pct = safe_div(float(gp) * 100.0, float(item['sales']), 1) if item['sales'] > 0 else 0.0
            t_qty += item['qty']
            t_sales += item['sales']
            t_cogs += item['cogs']
            rows.append({
                'label': item['label'],
                'net_qty': float(item['qty']),
                'net_sales': float(item['sales']),
                'cogs': float(item['cogs']),
                'gross_profit': float(gp),
                'margin_pct': margin_pct,
            })
        rows.sort(key=lambda x: (-x['gross_profit'], x['label']))
        t_gp = t_sales - t_cogs
        t_margin = safe_div(float(t_gp) * 100.0, float(t_sales), 1) if t_sales > 0 else 0.0
        return {
            'key': g_key,
            'title': g_title,
            'count': len(rows),
            'rows': rows,
            'summary_row': {
                'label': f"الإجمالي ({len(rows)})",
                'net_qty': float(t_qty),
                'net_sales': float(t_sales),
                'cogs': float(t_cogs),
                'gross_profit': float(t_gp),
                'margin_pct': t_margin,
            } if rows else None,
        }

    groups = [
        _build_margin_group('by_product', 'تحليل الربحية حسب المنتج', by_prod),
        _build_margin_group('by_category', 'تحليل الربحية حسب التصنيف', by_cat),
        _build_margin_group('by_customer', 'تحليل الربحية حسب العميل', by_cust),
    ]
    total_sales_all = sum((v['sales'] for v in by_prod.values()), Decimal('0.00'))
    total_gp_all = sum((v['sales'] - v['cogs'] for v in by_prod.values()), Decimal('0.00'))
    overall_margin = safe_div(float(total_gp_all) * 100.0, float(total_sales_all), 1) if total_sales_all > 0 else 0.0

    return {
        'key': 'sales_margin_breakdown',
        'sheet_title': 'ربحية المبيعات',
        'kind': 'grouped_table',
        'title': f"تحليل المبيعات وتكلفة البضاعة ومجمل الربح (هامش الربح: {overall_margin:.1f}%)",
        'columns': [
            {'header': 'البند', 'key': 'label', 'width': 32, 'align': 'right'},
            {'header': 'الكمية الصافية', 'key': 'net_qty', 'width': 14, 'align': 'center', 'format': '#,##0.##'},
            {'header': f'صافي المبيعات ({_curr()})', 'key': 'net_sales', 'width': 18, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'تكلفة المبيعات COGS ({_curr()})', 'key': 'cogs', 'width': 18, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'مجمل الربح ({_curr()})', 'key': 'gross_profit', 'width': 18, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': 'هامش الربح %', 'key': 'margin_pct', 'width': 14, 'align': 'center', 'format': '0.0"%"', 'pdf_format': 'percent'},
        ],
        'groups': groups,
        'empty_message': 'لا توجد مبيعات محققة لحساب الهوامش خلال الفترة المحددة.',
    }


def _compute_aging_buckets(open_docs, eff_balance, fallback_date, as_of_date):
    """Distribute positive balance across 0-30, 31-60, 61-90, and 90+ day buckets."""
    zero = Decimal('0.00')
    b = {'b0_30': zero, 'b31_60': zero, 'b61_90': zero, 'b90_plus': zero}

    def _add(age_days, amt):
        if amt <= zero:
            return
        if age_days <= 30:
            b['b0_30'] += amt
        elif age_days <= 60:
            b['b31_60'] += amt
        elif age_days <= 90:
            b['b61_90'] += amt
        else:
            b['b90_plus'] += amt

    total_docs = sum((d['remaining'] for d in open_docs), zero)
    unalloc_credit = max(zero, total_docs - eff_balance)
    allocated = zero
    for doc in open_docs:
        rem = doc['remaining']
        if unalloc_credit > zero:
            applied = min(rem, unalloc_credit)
            rem -= applied
            unalloc_credit -= applied
        if rem > zero:
            ref_dt = doc['ref_date'] or as_of_date
            age = max(0, (as_of_date - ref_dt).days)
            _add(age, rem)
            allocated += rem
    remainder = max(zero, eff_balance - allocated)
    if remainder > zero:
        ref_dt = fallback_date or as_of_date
        age = max(0, (as_of_date - ref_dt).days)
        _add(age, remainder)
    return b


def _handle_ar_ap_aging_buckets(user, rf, ctx):
    from django.utils import timezone
    from master_data.module_registry import is_module_enabled
    from purchases.models import PurchaseOrder, PurchaseReturnOrder
    from treasury.models import VendorAccount, VendorPayment

    as_of = rf.get('end_date') or timezone.localdate()
    zero = Decimal('0.00')
    groups = []

    # 1. Customer Accounts Receivable Aging (AR)
    if is_module_enabled('sales') and has_perm_or_admin(user, 'sales:customers/accounting'):
        ar_accs = list(
            _scoped_customer_account_filter(
                get_scoped_queryset(
                    CustomerAccount.objects.filter(current_balance__gt=zero).select_related('customer'),
                    user,
                    'customeraccount',
                ),
                rf,
            )
        )
        cust_ids = [a.customer_id for a in ar_accs]
        docs_by_cust = {}
        if cust_ids:
            so_rows = list(
                SalesOrder.objects.filter(
                    customer_id__in=cust_ids,
                    status__in=['delivered', 'invoiced'],
                    grand_total__gt=zero,
                )
                .values('id', 'customer_id', 'grand_total', 'due_date', 'order_date')
                .order_by('order_date', 'id')
            )
            so_ids = [o['id'] for o in so_rows]
            paid_map = dict(
                Collection.objects.filter(sales_order_id__in=so_ids, is_reversed=False)
                .values('sales_order_id').annotate(t=Sum('amount')).values_list('sales_order_id', 't')
            ) if so_ids else {}
            ret_map = dict(
                SalesReturnOrder.objects.filter(
                    SalesOrder.eligible_return_q(), sales_order_id__in=so_ids
                ).values('sales_order_id').annotate(t=Sum('grand_total')).values_list('sales_order_id', 't')
            ) if so_ids else {}
            for o in so_rows:
                rem = max(zero, (o['grand_total'] or zero) - (paid_map.get(o['id']) or zero) - (ret_map.get(o['id']) or zero))
                if rem > zero:
                    docs_by_cust.setdefault(o['customer_id'], []).append({
                        'ref_date': o['due_date'] or o['order_date'],
                        'remaining': rem,
                    })

        ar_rows = []
        ar_tot = {'total_balance': zero, 'bucket_0_30': zero, 'bucket_31_60': zero, 'bucket_61_90': zero, 'bucket_90_plus': zero}
        for acc in ar_accs:
            bal = (acc.current_balance or zero).quantize(Decimal('0.01'))
            b = _compute_aging_buckets(docs_by_cust.get(acc.customer_id, []), bal, acc.last_transaction_date, as_of)
            ar_tot['total_balance'] += bal
            ar_tot['bucket_0_30'] += b['b0_30']
            ar_tot['bucket_31_60'] += b['b31_60']
            ar_tot['bucket_61_90'] += b['b61_90']
            ar_tot['bucket_90_plus'] += b['b90_plus']
            ar_rows.append({
                'contact_name': acc.customer.name if acc.customer else '—',
                'total_balance': float(bal),
                'bucket_0_30': float(b['b0_30']),
                'bucket_31_60': float(b['b31_60']),
                'bucket_61_90': float(b['b61_90']),
                'bucket_90_plus': float(b['b90_plus']),
            })
        ar_rows.sort(key=lambda r: (-r['total_balance'], r['contact_name']))
        groups.append({
            'key': 'ar_aging',
            'title': f"أعمار مديونية العملاء AR (الإجمالي: {ar_tot['total_balance']:,.2f} {_curr()})",
            'count': len(ar_rows),
            'rows': ar_rows,
            'summary_row': {
                'contact_name': f"إجمالي العملاء ({len(ar_rows)})",
                **{k: float(v) for k, v in ar_tot.items()},
            } if ar_rows else None,
        })

    # 2. Supplier Accounts Payable Aging (AP)
    if (is_module_enabled('treasury') or is_module_enabled('purchases')) and has_perm_or_admin(user, 'treasury:vendors/accounting'):
        ap_qs = get_scoped_queryset(
            VendorAccount.objects.filter(current_balance__gt=zero).select_related('supplier'),
            user,
            'vendoraccount',
        )
        if rf.get('unauthorized_filter'):
            ap_qs = ap_qs.none()
        else:
            ap_qs = _apply_contact_filters(ap_qs, rf, prefix='supplier__', active_groups=rf.get('active_groups')).distinct()
        ap_accs = list(ap_qs)
        supp_ids = [a.supplier_id for a in ap_accs]
        docs_by_supp = {}
        if supp_ids:
            po_rows = list(
                PurchaseOrder.objects.filter(
                    supplier_id__in=supp_ids,
                    status__in=['picked', 'settled'],
                    grand_total__gt=zero,
                )
                .values('id', 'supplier_id', 'grand_total', 'due_date', 'order_date')
                .order_by('order_date', 'id')
            )
            po_ids = [o['id'] for o in po_rows]
            paid_map = dict(
                VendorPayment.objects.filter(purchase_order_id__in=po_ids, status='cleared', is_reversed=False)
                .values('purchase_order_id').annotate(t=Sum('amount')).values_list('purchase_order_id', 't')
            ) if po_ids else {}
            ret_map = dict(
                PurchaseReturnOrder.objects.filter(
                    PurchaseOrder.eligible_return_q(), purchase_order_id__in=po_ids
                ).values('purchase_order_id').annotate(t=Sum('grand_total')).values_list('purchase_order_id', 't')
            ) if po_ids else {}
            for o in po_rows:
                rem = max(zero, (o['grand_total'] or zero) - (paid_map.get(o['id']) or zero) - (ret_map.get(o['id']) or zero))
                if rem > zero:
                    docs_by_supp.setdefault(o['supplier_id'], []).append({
                        'ref_date': o['due_date'] or o['order_date'],
                        'remaining': rem,
                    })

        ap_rows = []
        ap_tot = {'total_balance': zero, 'bucket_0_30': zero, 'bucket_31_60': zero, 'bucket_61_90': zero, 'bucket_90_plus': zero}
        for acc in ap_accs:
            bal = (acc.current_balance or zero).quantize(Decimal('0.01'))
            b = _compute_aging_buckets(docs_by_supp.get(acc.supplier_id, []), bal, acc.last_transaction_date, as_of)
            ap_tot['total_balance'] += bal
            ap_tot['bucket_0_30'] += b['b0_30']
            ap_tot['bucket_31_60'] += b['b31_60']
            ap_tot['bucket_61_90'] += b['b61_90']
            ap_tot['bucket_90_plus'] += b['b90_plus']
            ap_rows.append({
                'contact_name': acc.supplier.name if acc.supplier else '—',
                'total_balance': float(bal),
                'bucket_0_30': float(b['b0_30']),
                'bucket_31_60': float(b['b31_60']),
                'bucket_61_90': float(b['b61_90']),
                'bucket_90_plus': float(b['b90_plus']),
            })
        ap_rows.sort(key=lambda r: (-r['total_balance'], r['contact_name']))
        groups.append({
            'key': 'ap_aging',
            'title': f"أعمار مستحقات الموردين AP (الإجمالي: {ap_tot['total_balance']:,.2f} {_curr()})",
            'count': len(ap_rows),
            'rows': ap_rows,
            'summary_row': {
                'contact_name': f"إجمالي الموردين ({len(ap_rows)})",
                **{k: float(v) for k, v in ap_tot.items()},
            } if ap_rows else None,
        })

    return {
        'key': 'ar_ap_aging_buckets',
        'sheet_title': 'أعمار الديون AR-AP',
        'kind': 'grouped_table',
        'title': f"تحليل أعمار الديون والمستحقات حتى {as_of.isoformat()}",
        'columns': [
            {'header': 'العميل / المورد', 'key': 'contact_name', 'width': 28, 'align': 'right'},
            {'header': f'الرصيد القائم ({_curr()})', 'key': 'total_balance', 'width': 18, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'0 - 30 يوم ({_curr()})', 'key': 'bucket_0_30', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'31 - 60 يوم ({_curr()})', 'key': 'bucket_31_60', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'61 - 90 يوم ({_curr()})', 'key': 'bucket_61_90', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'+90 يوم ({_curr()})', 'key': 'bucket_90_plus', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
        ],
        'groups': groups,
        'empty_message': 'لا توجد أرصدة مدينة أو دائنة قائمة مطابقة للفلاتر.',
    }


def _handle_purchases_vendor_summary(user, rf, ctx):
    from contacts.models import Contact
    from purchases.models import PurchaseOrder, PurchaseReturnOrder
    from treasury.models import VendorAccount, VendorPayment

    start_d, end_d = rf['start_date'], rf['end_date']
    zero = Decimal('0.00')

    po_qs = get_scoped_queryset(
        PurchaseOrder.objects.filter(
            status__in=['picked', 'settled'],
            order_date__gte=start_d,
            order_date__lte=end_d,
        ),
        user,
        'purchaseorder',
    )
    pr_qs = get_scoped_queryset(
        PurchaseReturnOrder.objects.filter(
            status__in=['delivered', 'settled', 'approved'],
            order_date__gte=start_d,
            order_date__lte=end_d,
        ),
        user,
        'purchasereturnorder',
    )
    vp_qs = get_scoped_queryset(
        VendorPayment.objects.filter(
            is_reversed=False,
            status='cleared',
            payment_date__gte=start_d,
            payment_date__lte=end_d,
        ),
        user,
        'vendorpayment',
    )

    if rf.get('unauthorized_filter'):
        po_qs = po_qs.none()
        pr_qs = pr_qs.none()
        vp_qs = vp_qs.none()
    else:
        po_qs = _apply_contact_filters(po_qs, rf, prefix='supplier__', active_groups=rf.get('active_groups')).distinct()
        pr_qs = _apply_contact_filters(pr_qs, rf, prefix='supplier__', active_groups=rf.get('active_groups')).distinct()
        vp_qs = _apply_contact_filters(vp_qs, rf, prefix='supplier__', active_groups=rf.get('active_groups')).distinct()

    po_by_supp = {
        r['supplier_id']: {'cnt': int(r['cnt'] or 0), 'total': r['total'] or zero}
        for r in PurchaseOrder.objects.filter(id__in=po_qs.values('id')).values('supplier_id').annotate(
            cnt=Count('id'), total=Sum('grand_total')
        )
    }
    pr_by_supp = {
        r['supplier_id']: (r['total'] or zero)
        for r in PurchaseReturnOrder.objects.filter(id__in=pr_qs.values('id')).values('supplier_id').annotate(
            total=Sum('grand_total')
        )
    }
    vp_by_supp = {
        r['supplier_id']: (r['total'] or zero)
        for r in VendorPayment.objects.filter(id__in=vp_qs.values('id')).values('supplier_id').annotate(
            total=Sum('amount')
        )
    }

    supp_ids = list({*po_by_supp.keys(), *pr_by_supp.keys(), *vp_by_supp.keys()})
    supp_map = {c.id: c.name for c in Contact.objects.filter(id__in=supp_ids).only('id', 'name')}
    bal_map = {
        va.supplier_id: (va.current_balance or zero)
        for va in VendorAccount.objects.filter(supplier_id__in=supp_ids).only('supplier_id', 'current_balance')
    }

    rows = []
    tot_po_cnt = 0
    tot_gross = zero
    tot_ret = zero
    tot_net = zero
    tot_paid = zero
    tot_rem = zero
    for sid in supp_ids:
        po_m = po_by_supp.get(sid, {'cnt': 0, 'total': zero})
        ret_v = pr_by_supp.get(sid, zero)
        net_v = po_m['total'] - ret_v
        paid_v = vp_by_supp.get(sid, zero)
        rem_v = bal_map.get(sid, zero)
        tot_po_cnt += po_m['cnt']
        tot_gross += po_m['total']
        tot_ret += ret_v
        tot_net += net_v
        tot_paid += paid_v
        tot_rem += rem_v
        rows.append({
            'supplier_name': supp_map.get(sid, f"مورد #{sid}"),
            'po_count': po_m['cnt'],
            'gross_purchases': float(po_m['total']),
            'returns_total': float(ret_v),
            'net_spend': float(net_v),
            'payments_total': float(paid_v),
            'remaining_balance': float(rem_v),
        })
    rows.sort(key=lambda r: (-r['net_spend'], r['supplier_name']))

    return {
        'key': 'purchases_vendor_summary',
        'sheet_title': 'ملخص المشتريات والموردين',
        'kind': 'table',
        'title': f"ملخص المشتريات ومدفوعات الموردين (صافي المشتريات: {tot_net:,.2f} {_curr()})",
        'columns': [
            {'header': 'المورد', 'key': 'supplier_name', 'width': 28, 'align': 'right'},
            {'header': 'عدد الأوامر', 'key': 'po_count', 'width': 13, 'align': 'center', 'format': '#,##0'},
            {'header': f'إجمالي المشتريات ({_curr()})', 'key': 'gross_purchases', 'width': 18, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'المرتجعات ({_curr()})', 'key': 'returns_total', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'صافي المشتريات ({_curr()})', 'key': 'net_spend', 'width': 18, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'المدفوعات ({_curr()})', 'key': 'payments_total', 'width': 17, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'الرصيد المتبقي ({_curr()})', 'key': 'remaining_balance', 'width': 18, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
        ],
        'rows': rows,
        'summary_row': {
            'supplier_name': f"الإجمالي ({len(rows)} مورد)",
            'po_count': tot_po_cnt,
            'gross_purchases': float(tot_gross),
            'returns_total': float(tot_ret),
            'net_spend': float(tot_net),
            'payments_total': float(tot_paid),
            'remaining_balance': float(tot_rem),
        } if rows else None,
        'empty_message': 'لا توجد مشتريات أو مدفوعات موردين خلال الفترة المحددة.',
    }


def _handle_hr_attendance_payroll_summary(user, rf, ctx):
    from hr.models import AttendanceRecord, Employee, LeaveRequest, PayrollEntry

    start_d, end_d = rf['start_date'], rf['end_date']
    zero = Decimal('0.00')
    can_view_payroll = has_perm_or_admin(user, 'hr:payroll/view')

    emp_qs = get_scoped_queryset(
        Employee.objects.select_related('department', 'assigned_branch'),
        user,
        'employee',
    )
    if rf.get('unauthorized_filter'):
        emp_qs = emp_qs.none()
    else:
        area_ids = rf.get('area_ids') or []
        brick_ids = rf.get('brick_ids') or []
        rep_ids = rf.get('rep_ids') or []
        if area_ids:
            emp_qs = emp_qs.filter(
                Q(region_id__in=area_ids)
                | Q(brick__parent_id__in=area_ids)
                | Q(assigned_branch__area_id__in=area_ids)
                | Q(branches__area_id__in=area_ids)
            ).distinct()
        if brick_ids:
            emp_qs = emp_qs.filter(
                Q(brick_id__in=brick_ids)
                | Q(assigned_branch__brick_id__in=brick_ids)
                | Q(branches__brick_id__in=brick_ids)
            ).distinct()
        if rep_ids:
            emp_qs = emp_qs.filter(user_id__in=rep_ids).distinct()

    employees = list(emp_qs)
    emp_ids = [e.id for e in employees]

    att_by_emp = {}
    leave_days_by_emp = {}
    payroll_by_emp = {}

    if emp_ids:
        for row in AttendanceRecord.objects.filter(
            employee_id__in=emp_ids, work_date__gte=start_d, work_date__lte=end_d
        ).values('employee_id').annotate(
            total_rec=Count('id'),
            present_cnt=Count('id', filter=Q(status__in=['present', 'late', 'partial'])),
            late_cnt=Count('id', filter=Q(status='late')),
            absent_cnt=Count('id', filter=Q(status='absent')),
        ):
            att_by_emp[row['employee_id']] = row

        for lr in LeaveRequest.objects.filter(
            employee_id__in=emp_ids,
            status='approved',
            start_date__lte=end_d,
            end_date__gte=start_d,
        ).only('employee_id', 'start_date', 'end_date', 'days_count'):
            overlap_start = max(lr.start_date, start_d)
            overlap_end = min(lr.end_date, end_d)
            days = Decimal(str(max(0, (overlap_end - overlap_start).days + 1)))
            leave_days_by_emp[lr.employee_id] = leave_days_by_emp.get(lr.employee_id, zero) + days

        if can_view_payroll:
            for row in PayrollEntry.objects.filter(
                employee_id__in=emp_ids,
                payroll_run__period_start__lte=end_d,
                payroll_run__period_end__gte=start_d,
                payroll_run__status__in=('approved', 'partially_paid', 'paid'),
            ).values('employee_id').annotate(
                gross=Sum('gross_earnings'),
                net=Sum('net_salary'),
            ):
                payroll_by_emp[row['employee_id']] = {
                    'gross': row['gross'] or zero,
                    'net': row['net'] or zero,
                }

    def _aggregate_hr_group(g_key, g_title, key_fn):
        buckets = {}
        for emp in employees:
            bk_id, bk_name = key_fn(emp)
            b = buckets.setdefault(bk_id, {
                'group_name': bk_name,
                'employees_count': 0,
                'total_rec': 0,
                'present_cnt': 0,
                'late_count': 0,
                'absent_count': 0,
                'approved_leave_days': zero,
                'gross_payroll': zero,
                'net_payroll': zero,
            })
            b['employees_count'] += 1
            a = att_by_emp.get(emp.id)
            if a:
                b['total_rec'] += int(a['total_rec'] or 0)
                b['present_cnt'] += int(a['present_cnt'] or 0)
                b['late_count'] += int(a['late_cnt'] or 0)
                b['absent_count'] += int(a['absent_cnt'] or 0)
            b['approved_leave_days'] += leave_days_by_emp.get(emp.id, zero)
            if can_view_payroll:
                p = payroll_by_emp.get(emp.id)
                if p:
                    b['gross_payroll'] += p['gross']
                    b['net_payroll'] += p['net']

        rows = []
        tot_emp = 0
        tot_rec = 0
        tot_pres = 0
        tot_late = 0
        tot_abs = 0
        tot_leave = zero
        tot_gross = zero
        tot_net = zero
        for b in buckets.values():
            att_rate = safe_div(b['present_cnt'] * 100.0, b['total_rec'], 1) if b['total_rec'] > 0 else 0.0
            tot_emp += b['employees_count']
            tot_rec += b['total_rec']
            tot_pres += b['present_cnt']
            tot_late += b['late_count']
            tot_abs += b['absent_count']
            tot_leave += b['approved_leave_days']
            row_dict = {
                'group_name': b['group_name'],
                'employees_count': b['employees_count'],
                'attendance_rate_pct': att_rate,
                'late_count': b['late_count'],
                'absent_count': b['absent_count'],
                'approved_leave_days': float(b['approved_leave_days']),
            }
            if can_view_payroll:
                tot_gross += b['gross_payroll']
                tot_net += b['net_payroll']
                row_dict['gross_payroll'] = float(b['gross_payroll'])
                row_dict['net_payroll'] = float(b['net_payroll'])
            rows.append(row_dict)

        if can_view_payroll:
            rows.sort(key=lambda r: (-r['net_payroll'], r['group_name']))
        else:
            rows.sort(key=lambda r: (-r['employees_count'], r['group_name']))

        summary_row = None
        if rows:
            summary_row = {
                'group_name': f"الإجمالي ({len(rows)})",
                'employees_count': tot_emp,
                'attendance_rate_pct': safe_div(tot_pres * 100.0, tot_rec, 1) if tot_rec > 0 else 0.0,
                'late_count': tot_late,
                'absent_count': tot_abs,
                'approved_leave_days': float(tot_leave),
            }
            if can_view_payroll:
                summary_row['gross_payroll'] = float(tot_gross)
                summary_row['net_payroll'] = float(tot_net)

        return {
            'key': g_key,
            'title': g_title,
            'count': len(rows),
            'rows': rows,
            'summary_row': summary_row,
        }

    dept_title = 'ملخص الحضور والرواتب حسب القسم' if can_view_payroll else 'ملخص الحضور والإجازات حسب القسم'
    branch_title = 'ملخص الحضور والرواتب حسب الفرع' if can_view_payroll else 'ملخص الحضور والإجازات حسب الفرع'
    groups = [
        _aggregate_hr_group(
            'by_department',
            dept_title,
            lambda e: (e.department_id or 0, e.department.name if e.department else 'بدون قسم'),
        ),
        _aggregate_hr_group(
            'by_branch',
            branch_title,
            lambda e: (e.assigned_branch_id or 0, e.assigned_branch.name if e.assigned_branch else 'بدون فرع'),
        ),
    ]

    columns = [
        {'header': 'القسم / الفرع', 'key': 'group_name', 'width': 26, 'align': 'right'},
        {'header': 'الموظفون', 'key': 'employees_count', 'width': 12, 'align': 'center', 'format': '#,##0'},
        {'header': 'نسبة الحضور %', 'key': 'attendance_rate_pct', 'width': 15, 'align': 'center', 'format': '0.0"%"', 'pdf_format': 'percent'},
        {'header': 'تأخير', 'key': 'late_count', 'width': 11, 'align': 'center', 'format': '#,##0'},
        {'header': 'غياب', 'key': 'absent_count', 'width': 11, 'align': 'center', 'format': '#,##0'},
        {'header': 'أيام الإجازات', 'key': 'approved_leave_days', 'width': 14, 'align': 'center', 'format': '#,##0.0'},
    ]
    if can_view_payroll:
        columns.extend([
            {'header': f'إجمالي الرواتب ({_curr()})', 'key': 'gross_payroll', 'width': 18, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
            {'header': f'صافي الرواتب ({_curr()})', 'key': 'net_payroll', 'width': 18, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
        ])

    return {
        'key': 'hr_attendance_payroll_summary',
        'sheet_title': 'الحضور والرواتب HR' if can_view_payroll else 'الحضور والإجازات HR',
        'kind': 'grouped_table',
        'title': 'ملخص الحضور والإجازات وتكلفة الرواتب (حسب القسم والفرع)' if can_view_payroll else 'ملخص الحضور والإجازات (حسب القسم والفرع)',
        'columns': columns,
        'groups': groups,
        'empty_message': 'لا توجد بيانات موظفين أو حضور أو رواتب خلال الفترة المحددة.' if can_view_payroll else 'لا توجد بيانات موظفين أو حضور خلال الفترة المحددة.',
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
        'required_modules': ('contacts',),
        'required_any_perms': ('contacts:contacts/view', 'performance:overview/view', 'activities:visits/view', 'reports:hub/view'),
        'handler': _handle_customer_profile,
    },
    {
        'key': 'visit_kpis',
        'label': 'ملخص مؤشرات الزيارات والأداء',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'speed',
        'required_modules': ('activities',),
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_visit_kpis,
    },
    {
        'key': 'planned_vs_unplanned',
        'label': 'الزيارات المخططة مقابل غير المخططة',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'event_available',
        'required_modules': ('activities',),
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_planned_vs_unplanned,
    },
    {
        'key': 'account_groups',
        'label': 'إحصائيات مجموعات أنواع الحسابات',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'workspaces',
        'required_modules': ('activities',),
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_account_groups,
    },
    {
        'key': 'daily_activity',
        'label': 'النشاط اليومي للزيارات',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'calendar_view_day',
        'required_modules': ('activities',),
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_daily_activity,
    },
    {
        'key': 'coverage_list',
        'label': 'قائمة التغطية والحسابات (مجموعات)',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'fact_check',
        'required_modules': ('activities',),
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_coverage_list,
    },
    {
        'key': 'visit_history',
        'label': 'سجل الزيارات التفصيلي',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'history',
        'required_modules': ('activities',),
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_visit_history,
    },
    {
        'key': 'unsuccessful_visits',
        'label': 'الزيارات المنتهية غير الناجحة',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'cancel',
        'required_modules': ('activities',),
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_unsuccessful_visits,
    },
    {
        'key': 'top_detailed_products',
        'label': 'أكثر الأصناف شرحاً في الزيارات',
        'category': 'field',
        'category_label': 'الأداء الميداني والزيارات',
        'icon': 'medical_services',
        'required_modules': ('activities', 'catalog'),
        'required_any_perms': VISIT_SECTION_PERMS,
        'handler': _handle_top_detailed_products,
    },
    {
        'key': 'sales_and_returns',
        'label': 'المبيعات والمرتجعات',
        'category': 'financial',
        'category_label': 'البيانات المالية والمبيعات',
        'icon': 'shopping_bag',
        'required_modules': ('sales',),
        'required_any_perms': ('sales:orders/list',),
        'handler': _handle_sales_and_returns,
    },
    {
        'key': 'collections_summary',
        'label': 'التحصيلات النقدية والبنكية',
        'category': 'financial',
        'category_label': 'البيانات المالية والمبيعات',
        'icon': 'payments',
        'required_modules': ('sales',),
        'required_any_perms': ('sales:collections/list',),
        'handler': _handle_collections_summary,
    },
    {
        'key': 'account_balance',
        'label': 'الرصيد والمديونية القائمة',
        'category': 'financial',
        'category_label': 'البيانات المالية والمبيعات',
        'icon': 'account_balance',
        'required_modules': ('sales',),
        'required_any_perms': ('sales:customers/accounting',),
        'handler': _handle_account_balance,
    },
    {
        'key': 'credit_info',
        'label': 'بيانات الائتمان وفترة السداد',
        'category': 'financial',
        'category_label': 'البيانات المالية والمبيعات',
        'icon': 'credit_score',
        'required_modules': ('sales',),
        'required_any_perms': ('sales:customers/accounting',),
        'handler': _handle_credit_info,
    },
    {
        'key': 'inventory_valuation_and_lots',
        'label': 'تقييم المخزون والتشغيلات والصلاحية',
        'category': 'commercial',
        'category_label': 'التقارير التجارية والموارد',
        'icon': 'inventory_2',
        'required_modules': ('inventory',),
        'required_any_perms': ('inventory:stocks/view',),
        'handler': _handle_inventory_valuation_and_lots,
    },
    {
        'key': 'sales_margin_breakdown',
        'label': 'تحليل المبيعات وتكلفة البضاعة ومجمل الربح',
        'category': 'commercial',
        'category_label': 'التقارير التجارية والموارد',
        'icon': 'trending_up',
        'required_modules': ('sales', 'inventory'),
        'required_any_perms': ('sales:customers/accounting', 'accounting:reports/view'),
        'handler': _handle_sales_margin_breakdown,
    },
    {
        'key': 'ar_ap_aging_buckets',
        'label': 'تحليل أعمار الديون والمستحقات (AR/AP)',
        'category': 'commercial',
        'category_label': 'التقارير التجارية والموارد',
        'icon': 'hourglass_bottom',
        'any_required_modules': ('sales', 'treasury', 'purchases'),
        'required_any_perms': ('sales:customers/accounting', 'treasury:vendors/accounting'),
        'handler': _handle_ar_ap_aging_buckets,
    },
    {
        'key': 'purchases_vendor_summary',
        'label': 'ملخص المشتريات ومدفوعات الموردين',
        'category': 'commercial',
        'category_label': 'التقارير التجارية والموارد',
        'icon': 'local_shipping',
        'required_modules': ('purchases', 'treasury'),
        'required_any_perms': ('treasury:payments/list', 'treasury:vendors/accounting', 'accounting:reports/view'),
        'handler': _handle_purchases_vendor_summary,
    },
    {
        'key': 'hr_attendance_payroll_summary',
        'label': 'ملخص الحضور والإجازات وتكلفة الرواتب',
        'category': 'commercial',
        'category_label': 'التقارير التجارية والموارد',
        'icon': 'groups',
        'required_modules': ('hr',),
        'required_any_perms': ('hr:attendance/list', 'hr:payroll/view', 'hr:employees/list'),
        'handler': _handle_hr_attendance_payroll_summary,
    },
]

SECTION_MAP = {s['key']: s for s in SECTION_REGISTRY}
VALID_SECTION_KEYS = frozenset(SECTION_MAP.keys())


def is_section_module_enabled(section_key):
    """Return True iff the commercial module(s) required by `section_key` are enabled."""
    from master_data.module_registry import is_module_enabled
    meta = SECTION_MAP.get(section_key)
    if not meta:
        return False
    req_all = meta.get('required_modules') or ()
    if req_all and not all(is_module_enabled(m) for m in req_all):
        return False
    req_any = meta.get('any_required_modules') or ()
    if req_any and not any(is_module_enabled(m) for m in req_any):
        return False
    return True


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


def user_can_access_section(user, section_key) -> bool:
    """Return True iff `section_key` is module-enabled AND `user` holds any required permission."""
    meta = SECTION_MAP.get(section_key)
    if not meta:
        return False
    if not is_section_module_enabled(section_key):
        return False
    return _user_has_any_perm(user, meta.get('required_any_perms'))


def execute_section(section_key, user, rf, ctx):
    """
    Execute an allowlisted section handler while strictly enforcing module entitlements
    and independent module permissions. Never exposes restricted data on HTML, PDF, or Excel.
    """
    meta = SECTION_MAP.get(section_key)
    if not meta or not is_section_module_enabled(section_key):
        return None
    if not _user_has_any_perm(user, meta.get('required_any_perms')):
        return _restricted_section(meta)
    return meta['handler'](user, rf, ctx)

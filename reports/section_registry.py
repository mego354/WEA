"""
Strict allowlisted Section Registry for the WEA Pharma ERP Reports Engine.

Every section declares:
- `key`, `label`, `category` ('field' | 'financial' | 'profile'), `icon`
- `required_perms`: tuple of permission codenames (ANY-of when tuple inside, ALL-of top-level)
  enforced independently on HTML, PDF, and Excel exports regardless of ReportDefinition config.
- `handler(user, rf, context)` -> structured section dict consumable by HTML, PDF, and Excel.
"""

from decimal import Decimal
from django.db.models import Count, Sum

from accounts.permissions import get_scoped_queryset, has_perm_or_admin
from sales.models import Collection, CustomerAccount, SalesOrder, SalesReturnOrder
from reports.visit_analytics import (
    COMPLETED_VISIT_Q,
    VisitAnalyticsService,
    safe_div,
)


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


def _get_analytics_cached(user, rf, ctx):
    if 'analytics' not in ctx:
        ctx['analytics'] = VisitAnalyticsService.get_analytics_bundle(user, rf, include_daily_series=True)
    return ctx['analytics']


def _scoped_customer_financial_filter(qs, rf, customer_field='customer_id'):
    if rf.get('unauthorized_filter'):
        return qs.none()
    if rf.get('contact_id'):
        qs = qs.filter(**{customer_field: rf['contact_id']})
    if rf.get('rep_id'):
        qs = qs.filter(created_by_id=rf['rep_id'])
    area_ids = rf.get('area_ids') or []
    if area_ids:
        qs = qs.filter(**{f"{customer_field.replace('_id', '')}__area_id__in": area_ids})
    return qs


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
    team = list(contact.assigned_team.all())
    rep = team[0] if team else contact.created_by
    rep_name = (rep.name or rep.username) if rep else '—'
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
            {'label': 'المندوب المسؤول', 'value': rep_name},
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
            'name': g['name'],
            'planned_completed': g['planned_completed'],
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
    return {
        'key': 'account_groups',
        'sheet_title': 'مجموعات الحسابات',
        'kind': 'table',
        'title': 'إحصائيات مجموعات أنواع الحسابات',
        'columns': [
            {'header': 'المجموعة', 'key': 'name', 'width': 22, 'align': 'right'},
            {'header': 'مخطط مكتمل', 'key': 'planned_completed', 'width': 13, 'align': 'center'},
            {'header': 'إجمالي المخطط', 'key': 'planned_total', 'width': 13, 'align': 'center'},
            {'header': 'تحقيق الخطة %', 'key': 'plan_pct', 'width': 13, 'align': 'center', 'format': '0.0', 'pdf_format': 'percent'},
            {'header': 'غير مخطط', 'key': 'unplanned_completed', 'width': 12, 'align': 'center'},
            {'header': 'المكتملة', 'key': 'total_completed', 'width': 12, 'align': 'center'},
            {'header': 'المستهدفة', 'key': 'eligible', 'width': 12, 'align': 'center'},
            {'header': 'المزارة', 'key': 'visited', 'width': 11, 'align': 'center'},
            {'header': 'غير المزارة', 'key': 'unvisited', 'width': 12, 'align': 'center'},
            {'header': 'التغطية %', 'key': 'cov_pct', 'width': 12, 'align': 'center', 'format': '0.0', 'pdf_format': 'percent'},
        ],
        'rows': rows,
        'empty_message': 'لا توجد مجموعات حسابات مطابقة للفترة والفلاتر المحددة.',
    }


def _handle_daily_activity(user, rf, ctx):
    an = _get_analytics_cached(user, rf, ctx)
    rows = [d for d in (an.get('daily_series') or []) if d['total_completed'] > 0 or d['total_planned'] > 0]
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
        ],
        'rows': rows,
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
    tab_lbl = {'visited': 'المزارة', 'unvisited': 'غير المزارة', 'all': 'الكل'}[cov_tab]
    return {
        'key': 'coverage_list',
        'sheet_title': 'قائمة التغطية',
        'kind': 'grouped_table',
        'title': f"قائمة التغطية والحسابات ({tab_lbl})",
        'columns': [
            {'header': 'الكود', 'key': 'code', 'width': 12, 'align': 'center'},
            {'header': 'اسم الحساب', 'key': 'name', 'width': 28, 'align': 'right'},
            {'header': 'نوع الحساب', 'key': 'account_type', 'width': 15, 'align': 'center'},
            {'header': 'الحالة', 'key': 'status_ar', 'width': 13, 'align': 'center'},
            {'header': 'المحافظة', 'key': 'area_name', 'width': 15, 'align': 'right'},
            {'header': 'الخط الجغرافي', 'key': 'brick_name', 'width': 15, 'align': 'right'},
            {'header': 'المندوب', 'key': 'rep_name', 'width': 18, 'align': 'right'},
            {'header': 'التغطية', 'key': 'visit_status_ar', 'width': 12, 'align': 'center'},
            {'header': 'الزيارات', 'key': 'completed_visits', 'width': 11, 'align': 'center'},
            {'header': 'آخر زيارة', 'key': 'last_visit_date', 'width': 13, 'align': 'center'},
        ],
        'groups': cov_bundle['groups'],
        'summary_rows': cov_bundle['summary_rows'],
        'total_accounts': cov_bundle['total_accounts'],
        'empty_message': 'لا توجد حسابات مطابقة ضمن المجموعات والفلاتر المحددة.',
    }


def _handle_visit_history(user, rf, ctx):
    qs = VisitAnalyticsService.get_account_visit_details_queryset(user, rf)
    rows = [
        {
            'date': v.date.isoformat() if v.date else '—',
            'contact_name': v.contact.name if v.contact else '—',
            'rep_name': (v.owner.name or v.owner.username) if v.owner else '—',
            'template_name': (v.template.display_name_ar or v.template.name) if v.template else '—',
            'is_planned': 'مخططة' if v.is_planned else 'غير مخططة',
            'status_ar': v.get_status_display(),
            'duration_mins': round((v.duration or 0) / 60.0, 1),
        }
        for v in qs[:500]
    ]
    return {
        'key': 'visit_history',
        'sheet_title': 'سجل الزيارات',
        'kind': 'table',
        'title': 'سجل الزيارات التفصيلي',
        'columns': [
            {'header': 'التاريخ', 'key': 'date', 'width': 13, 'align': 'center'},
            {'header': 'الحساب', 'key': 'contact_name', 'width': 26, 'align': 'right'},
            {'header': 'المندوب', 'key': 'rep_name', 'width': 20, 'align': 'right'},
            {'header': 'القالب', 'key': 'template_name', 'width': 22, 'align': 'right'},
            {'header': 'النوع', 'key': 'is_planned', 'width': 12, 'align': 'center'},
            {'header': 'الحالة', 'key': 'status_ar', 'width': 13, 'align': 'center'},
            {'header': 'المدة (د)', 'key': 'duration_mins', 'width': 11, 'align': 'center'},
        ],
        'rows': rows,
        'empty_message': 'لا توجد زيارات مسجلة خلال الفترة المحددة.',
    }


def _handle_top_detailed_products(user, rf, ctx):
    _, period_visits, _, _ = VisitAnalyticsService.build_scoped_querysets(user, rf)
    completed = period_visits.filter(COMPLETED_VISIT_Q)
    raw = list(
        completed.filter(detailed_products__isnull=False)
        .values('detailed_products__id', 'detailed_products__name', 'detailed_products__sku_code')
        .annotate(count=Count('detailed_products__id'))
        .order_by('-count')[:15]
    )
    total = sum(r['count'] for r in raw) or 1
    rows = [
        {
            'code': r['detailed_products__sku_code'] or '—',
            'name': r['detailed_products__name'] or '—',
            'count': r['count'],
            'share_pct': safe_div(r['count'] * 100, total, 1),
        }
        for r in raw if r['detailed_products__id']
    ]
    return {
        'key': 'top_detailed_products',
        'sheet_title': 'الأصناف المشروحة',
        'kind': 'table',
        'title': 'أكثر الأصناف شرحاً في الزيارات (Detailing)',
        'columns': [
            {'header': 'الكود', 'key': 'code', 'width': 14, 'align': 'center'},
            {'header': 'اسم الصنف', 'key': 'name', 'width': 36, 'align': 'right'},
            {'header': 'عدد مرات الشرح', 'key': 'count', 'width': 16, 'align': 'center'},
            {'header': 'النسبة %', 'key': 'share_pct', 'width': 14, 'align': 'center', 'format': '0.0', 'pdf_format': 'percent'},
        ],
        'rows': rows,
        'empty_message': 'لا توجد بيانات شرح أصناف خلال الفترة المحددة.',
    }


def _handle_sales_and_returns(user, rf, ctx):
    start_d, end_d = rf['start_date'], rf['end_date']
    orders_qs = get_scoped_queryset(
        SalesOrder.objects.filter(
            status__in=['delivered', 'invoiced'],
            order_date__gte=start_d,
            order_date__lte=end_d,
        ).select_related('customer'),
        user,
        'salesorder',
    )
    orders_qs = _scoped_customer_financial_filter(orders_qs, rf)

    returns_qs = get_scoped_queryset(
        SalesReturnOrder.objects.filter(
            status__in=['delivered', 'settled', 'approved'],
            order_date__gte=start_d,
            order_date__lte=end_d,
        ).select_related('customer'),
        user,
        'salesreturnorder',
    )
    returns_qs = _scoped_customer_financial_filter(returns_qs, rf)

    o_agg = orders_qs.aggregate(total=Sum('grand_total'), cnt=Count('id'))
    r_agg = returns_qs.aggregate(total=Sum('grand_total'), cnt=Count('id'))
    gross_sales = o_agg['total'] or Decimal('0.00')
    returns_val = r_agg['total'] or Decimal('0.00')
    net_sales = gross_sales - returns_val

    rows = []
    for o in orders_qs.order_by('-order_date', '-id')[:300]:
        rows.append({
            'doc_type': 'أمر بيع',
            'order_number': o.order_number,
            'order_date': o.order_date.isoformat() if o.order_date else '—',
            'customer_name': o.customer.name if o.customer else '—',
            'status': o.get_status_display(),
            'amount': float(o.grand_total or 0),
        })
    for r in returns_qs.order_by('-order_date', '-id')[:200]:
        rows.append({
            'doc_type': 'مرتجع مبيعات',
            'order_number': r.order_number,
            'order_date': r.order_date.isoformat() if r.order_date else '—',
            'customer_name': r.customer.name if r.customer else '—',
            'status': r.get_status_display(),
            'amount': -float(r.grand_total or 0),
        })
    rows.sort(key=lambda x: x['order_date'], reverse=True)

    return {
        'key': 'sales_and_returns',
        'sheet_title': 'المبيعات والمرتجعات',
        'kind': 'table',
        'title': f"المبيعات والمرتجعات (صافي: {net_sales:,.2f} ج.م)",
        'columns': [
            {'header': 'النوع', 'key': 'doc_type', 'width': 15, 'align': 'center'},
            {'header': 'رقم المستند', 'key': 'order_number', 'width': 16, 'align': 'center'},
            {'header': 'التاريخ', 'key': 'order_date', 'width': 14, 'align': 'center'},
            {'header': 'العميل', 'key': 'customer_name', 'width': 28, 'align': 'right'},
            {'header': 'الحالة', 'key': 'status', 'width': 15, 'align': 'center'},
            {'header': 'القيمة (ج.م)', 'key': 'amount', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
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
    start_d, end_d = rf['start_date'], rf['end_date']
    cols_qs = get_scoped_queryset(
        Collection.objects.filter(
            is_reversed=False,
            collection_date__gte=start_d,
            collection_date__lte=end_d,
        ).select_related('customer', 'vault'),
        user,
        'collection',
    )
    cols_qs = _scoped_customer_financial_filter(cols_qs, rf)
    agg = cols_qs.aggregate(total=Sum('amount'), cnt=Count('id'))
    total_col = agg['total'] or Decimal('0.00')

    rows = [
        {
            'collection_date': c.collection_date.isoformat() if c.collection_date else '—',
            'customer_name': c.customer.name if c.customer else '—',
            'vault_name': c.vault.name if c.vault else '—',
            'payment_method': c.get_payment_method_display(),
            'amount': float(c.amount or 0),
        }
        for c in cols_qs.order_by('-collection_date', '-id')[:300]
    ]
    return {
        'key': 'collections_summary',
        'sheet_title': 'التحصيلات',
        'kind': 'table',
        'title': f"التحصيلات النقدية والبنكية (الإجمالي: {total_col:,.2f} ج.م)",
        'columns': [
            {'header': 'التاريخ', 'key': 'collection_date', 'width': 14, 'align': 'center'},
            {'header': 'العميل', 'key': 'customer_name', 'width': 28, 'align': 'right'},
            {'header': 'الخزينة / الحساب', 'key': 'vault_name', 'width': 22, 'align': 'right'},
            {'header': 'طريقة السداد', 'key': 'payment_method', 'width': 16, 'align': 'center'},
            {'header': 'المبلغ (ج.م)', 'key': 'amount', 'width': 16, 'align': 'left', 'format': '#,##0.00', 'pdf_format': 'money'},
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
    if rf.get('unauthorized_filter'):
        qs = qs.none()
    elif rf.get('contact_id'):
        qs = qs.filter(customer_id=rf['contact_id'])
    elif rf.get('area_ids'):
        qs = qs.filter(customer__area_id__in=rf['area_ids'])

    agg = qs.aggregate(
        total_balance=Sum('current_balance'),
        total_overdue=Sum('overdue_balance'),
        total_due_month=Sum('due_this_month_balance'),
        cnt=Count('id'),
    )
    bal = agg['total_balance'] or Decimal('0.00')
    ovd = agg['total_overdue'] or Decimal('0.00')
    due_m = agg['total_due_month'] or Decimal('0.00')
    ovd_pct = safe_div(float(ovd) * 100, float(bal), 1) if bal > 0 else 0.0

    return {
        'key': 'account_balance',
        'sheet_title': 'الرصيد والمديونية',
        'kind': 'kpi_grid',
        'title': 'ملخص الرصيد والمديونية القائمة',
        'cols': 4,
        'cards': [
            {'label': 'إجمالي الرصيد القائم (ج.م)', 'value': float(bal), 'format': 'money', 'sub': f"{agg['cnt'] or 0} حساب", 'tone': 'teal'},
            {'label': 'الرصيد المتأخر (ج.م)', 'value': float(ovd), 'format': 'money', 'sub': f"نسبة المتأخرات: {ovd_pct}%", 'tone': 'rose'},
            {'label': 'مستحق خلال الشهر (ج.م)', 'value': float(due_m), 'format': 'money', 'sub': 'استحقاق الشهر الحالي', 'tone': 'amber'},
            {'label': 'الرصيد غير المتأخر (ج.م)', 'value': float(max(Decimal('0.00'), bal - ovd)), 'format': 'money', 'sub': 'ضمن فترة الائتمان', 'tone': 'emerald'},
        ],
    }


def _handle_credit_info(user, rf, ctx):
    qs = get_scoped_queryset(
        CustomerAccount.objects.select_related('customer'),
        user,
        'customeraccount',
    )
    if rf.get('unauthorized_filter'):
        qs = qs.none()
    elif rf.get('contact_id'):
        qs = qs.filter(customer_id=rf['contact_id'])
    elif rf.get('area_ids'):
        qs = qs.filter(customer__area_id__in=rf['area_ids'])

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
            {'label': 'الحد الائتماني المعتمد (ج.م)', 'value': float(limit_val), 'format': 'money'},
            {'label': 'المتاح من الحد الائتماني (ج.م)', 'value': float(available), 'format': 'money'},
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
        'required_any_perms': ('contacts:customers/view', 'performance:overview/view', 'activities:visits/view', 'reports:hub/view'),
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

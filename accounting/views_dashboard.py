"""
Unified 7-Source Financial Dashboard (`/finance/dashboard/`),
Coded-Column Dashboard Excel/PDF Exports (`/finance/dashboard/export/`),
and Accounting Settings Hub (`/settings/accounting/`).
"""

from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.permissions import has_perm_or_admin, require_permission
from accounts.scope_service import ScopeResolutionService
from accounts.services import AuditLogService
from accounting.dashboard_service import EXPORT_TABLE_COLUMNS, FinancialDashboardService
from accounting.models import Account, AccountingSettings
from accounting.posting_service import AccountingSeedService
from master_data.excel_utils import export_structured_report_excel
from master_data.models import ExpenseType
from master_data.pdf_builder import pdf_http_response, render_report_payload_to_pdf
from master_data.validation_utils import parse_decimal_input


@require_permission(['accounting:dashboard/view', 'accounting:reports/view'])
def accounting_dashboard(request):
    AccountingSeedService.ensure_chart_of_accounts()
    data = FinancialDashboardService.get_dashboard_data(request)
    f = data['filters']

    # Reuse already-fetched scoped vaults & users from FinancialDashboardService.parse_filters
    vaults = f['scoped_vaults']
    responsible_users = f['scoped_users']
    expense_types = ExpenseType.objects.filter(is_active=True).order_by('display_order', 'id')

    can_export = (
        has_perm_or_admin(request.user, 'accounting:dashboard/export')
        or has_perm_or_admin(request.user, 'accounting:reports/export')
    )

    kpis = dict(data['kpis'])

    from urllib.parse import urlencode
    date_start_end_params = [
        ('preset', f['date_ctx']['preset']),
        ('start_date', f['date_ctx']['start_str']),
        ('end_date', f['date_ctx']['end_str']),
    ]
    date_from_to_params = [
        ('preset', f['date_ctx']['preset']),
        ('date_from', f['date_ctx']['start_str']),
        ('date_to', f['date_ctx']['end_str']),
    ]
    geo_params = []
    for aid in f['area_ids']:
        geo_params.append(('main_area', str(aid)))
    for bid in f['brick_ids']:
        geo_params.append(('brick', str(bid)))

    # Expenses drill-down (preserve multi-value geo, vaults, responsible users, search)
    exp_base_no_type = list(date_start_end_params) + list(geo_params)
    for vid in f['vault_ids']:
        exp_base_no_type.append(('vault', str(vid)))
    for uid in f['responsible_user_ids']:
        exp_base_no_type.append(('responsible_user', str(uid)))
    if f['search']:
        exp_base_no_type.append(('search', f['search']))

    exp_base_with_type = list(exp_base_no_type)
    for etid in f['expense_type_ids']:
        exp_base_with_type.append(('expense_type', str(etid)))

    # Collections drill-down: dashboard filters collections by created_by_id__in (NOT role-scope responsible_user)
    col_params = list(date_from_to_params) + list(geo_params)
    for vid in f['vault_ids']:
        col_params.append(('vault', str(vid)))
    for uid in f['responsible_user_ids']:
        col_params.append(('created_by', str(uid)))
    if f['search']:
        col_params.append(('search', f['search']))

    # Vendor payments drill-down
    vp_params = list(date_from_to_params)
    for vid in f['vault_ids']:
        vp_params.append(('vault', str(vid)))
    for uid in f['responsible_user_ids']:
        vp_params.append(('responsible_user', str(uid)))
    if f['search']:
        vp_params.append(('search', f['search']))

    # Payroll drill-downs (period-matched for paid cash-out; multi-status for unpaid liabilities)
    payroll_params = []
    sd_val, ed_val = f['start_date'], f['end_date']
    if sd_val.year == ed_val.year:
        payroll_params.append(('year', str(sd_val.year)))
        if sd_val.month == ed_val.month:
            payroll_params.append(('month', str(sd_val.month)))
    if f['search']:
        payroll_params.append(('search', f['search']))
    unpaid_payroll_params = [('status', 'approved'), ('status', 'partially_paid')]
    if f['search']:
        unpaid_payroll_params.append(('search', f['search']))

    # Advances drill-downs:
    # - Disbursed cash-out filters payout_mode=vault_disbursement + search (and dates)
    # - Cash repayments filters payout_mode=vault_disbursement + search
    # - Outstanding Advances is a live point-in-time snapshot -> NO date restriction!
    adv_disbursed_params = list(date_from_to_params) + [('payout_mode', 'vault_disbursement')]
    if f['search']:
        adv_disbursed_params.append(('search', f['search']))
    adv_repayments_params = [('payout_mode', 'vault_disbursement')]
    if f['search']:
        adv_repayments_params.append(('search', f['search']))
    adv_outstanding_params = [('search', f['search'])] if f['search'] else []

    # Adjustments drill-down
    adj_params = list(date_from_to_params) + ([('search', f['search'])] if f['search'] else [])

    # AR / AP / Vaults drill-downs
    # /sales/customers/accounts/ uses eligible representative (`Role.is_rep=True`) responsible_user filtering.
    # Forward only selected Finance Dashboard users who are eligible reps so filtering by an Accountant/Manager
    # on the Finance Dashboard never causes the AR drill-down to fail closed with zero rows.
    ar_params = list(geo_params)
    if f['responsible_user_ids']:
        from contacts.responsibility_service import get_eligible_responsible_users_queryset
        eligible_ar_rep_ids = set(
            get_eligible_responsible_users_queryset(viewer=request.user, module='sales')
            .filter(id__in=f['responsible_user_ids'])
            .values_list('id', flat=True)
        )
        for uid in f['responsible_user_ids']:
            if uid in eligible_ar_rep_ids:
                ar_params.append(('responsible_user', str(uid)))
    if f['search']:
        ar_params.append(('search', f['search']))

    ap_params = list(geo_params) + ([('search', f['search'])] if f['search'] else [])

    vaults_params = list(geo_params)
    for uid in f['responsible_user_ids']:
        vaults_params.append(('assigned_user', str(uid)))
    if f['search']:
        vaults_params.append(('search', f['search']))

    # Base query string for Section D monthly breakdown links (preserves all non-date active filters)
    month_preserve_params = []
    if f['sources_submitted']:
        month_preserve_params.append(('sources_submitted', '1'))
    for src_code in f['selected_sources']:
        month_preserve_params.append(('source', src_code))
    month_preserve_params.extend(geo_params)
    for uid in f['responsible_user_ids']:
        month_preserve_params.append(('responsible_user', str(uid)))
    for vid in f['vault_ids']:
        month_preserve_params.append(('vault', str(vid)))
    for etid in f['expense_type_ids']:
        month_preserve_params.append(('expense_type', str(etid)))
    if f['search']:
        month_preserve_params.append(('search', f['search']))

    expenses_drilldown_base = urlencode(exp_base_with_type)
    expenses_drilldown_base_no_type = urlencode(exp_base_no_type)
    collections_drilldown_qs = urlencode(col_params)
    vendor_payments_drilldown_qs = urlencode(vp_params)
    payroll_drilldown_qs = urlencode(payroll_params)
    unpaid_payroll_drilldown_qs = urlencode(unpaid_payroll_params)
    advances_drilldown_qs = urlencode(adv_disbursed_params)
    advances_repayments_drilldown_qs = urlencode(adv_repayments_params)
    advances_outstanding_drilldown_qs = urlencode(adv_outstanding_params)
    adjustments_drilldown_qs = urlencode(adj_params)
    ar_drilldown_qs = urlencode(ar_params)
    ap_drilldown_qs = urlencode(ap_params)
    vaults_drilldown_qs = urlencode(vaults_params)
    month_link_base_qs = urlencode(month_preserve_params)

    # Multi-select option payloads for choice_multiselect in Filter Drawer
    selected_resp_strs = [str(u) for u in f['responsible_user_ids']]
    selected_vault_strs = [str(v) for v in f['vault_ids']]
    selected_et_strs = [str(e) for e in f['expense_type_ids']]
    responsible_user_options = [
        {'id': str(u.id), 'name': (u.name or u.username)} for u in responsible_users
    ]
    selected_responsible_items = [
        o for o in responsible_user_options if o['id'] in selected_resp_strs
    ]
    vault_options = [{'id': str(v.id), 'name': v.name} for v in vaults]
    selected_vault_items = [o for o in vault_options if o['id'] in selected_vault_strs]
    expense_type_options = [{'id': str(et.id), 'name': et.name} for et in expense_types]
    selected_expense_type_items = [
        o for o in expense_type_options if o['id'] in selected_et_strs
    ]

    can_view_vaults = (
        has_perm_or_admin(request.user, 'treasury:vaults/view')
        or has_perm_or_admin(request.user, 'treasury:treasury/view')
    )
    can_view_expenses = has_perm_or_admin(request.user, 'accounting:expenses/list')

    return render(request, 'accounting/dashboard.html', {
        'kpis': kpis,
        'expenses_drilldown_base': expenses_drilldown_base,
        'expenses_drilldown_base_no_type': expenses_drilldown_base_no_type,
        'collections_drilldown_qs': collections_drilldown_qs,
        'vendor_payments_drilldown_qs': vendor_payments_drilldown_qs,
        'payroll_drilldown_qs': payroll_drilldown_qs,
        'unpaid_payroll_drilldown_qs': unpaid_payroll_drilldown_qs,
        'advances_drilldown_qs': advances_drilldown_qs,
        'advances_repayments_drilldown_qs': advances_repayments_drilldown_qs,
        'advances_outstanding_drilldown_qs': advances_outstanding_drilldown_qs,
        'adjustments_drilldown_qs': adjustments_drilldown_qs,
        'ar_drilldown_qs': ar_drilldown_qs,
        'ap_drilldown_qs': ap_drilldown_qs,
        'vaults_drilldown_qs': vaults_drilldown_qs,
        'month_link_base_qs': month_link_base_qs,
        'can_view_vaults': can_view_vaults,
        'can_view_expenses': can_view_expenses,
        'source_definitions': data['source_definitions'],
        'effective_sources': data['effective_sources'],
        'has_active_sources': bool(f['active_sources']),
        'sources_submitted': f['sources_submitted'],
        'is_truncated': data['is_truncated'],
        'page_obj': data['page_obj'],
        'trend_series_data': data['trend_series'],
        'expense_categories_data': data['expense_categories'],
        'expense_category_rows': data['expense_category_rows'],
        'monthly_breakdown': data['monthly_breakdown'],
        'warnings': data['warnings'],
        'export_columns': EXPORT_TABLE_COLUMNS,
        'date_ctx': f['date_ctx'],
        'geo': f['geo'],
        'selected_main_areas_chips': f['geo']['selected_areas_chips'],
        'selected_bricks_chips': f['geo']['selected_bricks_chips'],
        'active_filters': f['active_filters'],
        'vaults': vaults,
        'responsible_users': responsible_users,
        'expense_types': expense_types,
        'responsible_user_options': responsible_user_options,
        'selected_responsible_items': selected_responsible_items,
        'vault_options': vault_options,
        'selected_vault_items': selected_vault_items,
        'expense_type_options': expense_type_options,
        'selected_expense_type_items': selected_expense_type_items,
        'selected_sources': f['selected_sources'],
        'selected_vaults': selected_vault_strs,
        'selected_expense_types': selected_et_strs,
        'selected_responsible_users': selected_resp_strs,
        'search': f['search'],
        'can_export': can_export,
    })


@require_permission(['accounting:dashboard/view', 'accounting:expenses/list', 'accounting:reports/view'])
def accounting_search_areas_api(request):
    """Union-scoped Governorate autocomplete API for Financial Dashboard & Expenses."""
    from master_data.search_utils import filter_by_arabic_search

    q = (request.GET.get('q') or '').strip()
    gov_qs, _ = FinancialDashboardService.get_finance_geo_choices(request.user)
    if q:
        gov_qs = filter_by_arabic_search(gov_qs, q, ['name', 'code'])
    results = [{'id': a.id, 'name': a.name, 'code': a.code or ''} for a in gov_qs[:100]]
    return JsonResponse({'results': results})


@require_permission(['accounting:dashboard/view', 'accounting:expenses/list', 'accounting:reports/view'])
def accounting_search_bricks_api(request):
    """Union-scoped Brick autocomplete API for Financial Dashboard & Expenses."""
    from master_data.filter_utils import parse_multi_int
    from master_data.search_utils import filter_by_arabic_search

    q = (request.GET.get('q') or '').strip()
    main_area_ids = parse_multi_int(request.GET, 'main_area', 'main_area[]', 'area_id', 'area_id[]')
    gov_qs, brick_qs = FinancialDashboardService.get_finance_geo_choices(request.user)
    if main_area_ids:
        auth_gov_ids = set(gov_qs.values_list('id', flat=True))
        valid_main_ids = [aid for aid in main_area_ids if aid in auth_gov_ids]
        if valid_main_ids:
            brick_qs = brick_qs.filter(parent_id__in=valid_main_ids)
        else:
            return JsonResponse({'results': []})
    if q:
        brick_qs = filter_by_arabic_search(brick_qs, q, ['name', 'code'])
    results = [
        {
            'id': b.id,
            'name': b.name,
            'code': b.code or '',
            'parent_id': b.parent_id,
            'parent_name': b.parent.name if b.parent else '',
        }
        for b in brick_qs[:150]
    ]
    return JsonResponse({'results': results})


@require_permission(['accounting:dashboard/export', 'accounting:reports/export'])
def accounting_dashboard_export(request):
    if not (
        has_perm_or_admin(request.user, 'accounting:dashboard/view')
        or has_perm_or_admin(request.user, 'accounting:reports/view')
    ):
        raise PermissionDenied("ليس لديك صلاحية عرض لوحة المعلومات المالية.")

    fmt = request.GET.get('format', 'excel').strip().lower()
    raw_cols = request.GET.getlist('cols')
    selected_cols = []
    for item in raw_cols:
        for part in str(item).split(','):
            if part.strip():
                selected_cols.append(part.strip())

    payload = FinancialDashboardService.build_export_payload(
        request, selected_col_keys=selected_cols or None
    )
    today_str = timezone.localdate().isoformat()

    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='accounting',
        actor=request.user,
        record_name='accounting_dashboard',
        new_values={'format': fmt, 'cols': selected_cols},
        description=f"تصدير لوحة المعلومات المالية الموحدة ({fmt.upper()})",
        request=request,
    )

    from master_data.formatting import get_export_prefix
    prefix = get_export_prefix()
    if fmt == 'pdf':
        pdf_bytes, _pdf_name = render_report_payload_to_pdf(payload, user=request.user)
        return pdf_http_response(request, pdf_bytes, filename=f"{prefix}_Financial_Dashboard_{today_str}.pdf")

    return export_structured_report_excel(
        payload=payload,
        filename=f"{prefix}_Financial_Dashboard_{today_str}",
        user=request.user,
    )


def _get_allowed_expense_type_accounts():
    """Return active manual-posting COA expense accounts eligible for ExpenseType mapping
    (excluding header/control/COGS accounts 5000, 5100, 6000).
    """
    return (
        Account.objects.filter(
            account_type='expense',
            is_control_account=False,
            allow_manual_posting=True,
            is_active=True,
        )
        .exclude(code__in=('5000', '5100', '6000'))
        .order_by('code')
    )


GL_MAPPING_FIELD_SPECS = [
    ('sales_revenue_account', 'حساب إيرادات المبيعات (4100)', 'revenue'),
    ('sales_returns_account', 'حساب مرتجعات المبيعات (4110)', 'revenue'),
    ('other_revenue_account', 'حساب الإيرادات الأخرى (4200)', 'revenue'),
    ('cogs_account', 'حساب تكلفة البضاعة المباعة COGS (5100)', 'expense'),
    ('inventory_account', 'حساب المخزون السلعي (1300)', 'asset'),
    ('inventory_adjustment_account', 'حساب فروق وتسويات المخزون (5300)', 'expense'),
    ('ar_account', 'حساب العملاء AR (1200)', 'asset'),
    ('ap_account', 'حساب الموردين AP (2100)', 'liability'),
    ('tax_payable_account', 'حساب الضرائب المستحقة (2220)', 'liability'),
    ('default_cash_account', 'حساب الخزن النقدية الافتراضي (1110)', 'asset'),
    ('default_bank_account', 'حساب البنوك والمحافظ الافتراضي (1120)', 'asset'),
    ('rep_custody_account', 'حساب عهدة تحصيلات المناديب (1130)', 'asset'),
    ('salaries_expense_account', 'حساب مصروف المرتبات والحوافز (6100)', 'expense'),
    ('salaries_payable_account', 'حساب مرتبات مستحقة (2200)', 'liability'),
    ('employee_advances_account', 'حساب سلف العاملين (1400)', 'asset'),
    ('insurance_payable_account', 'حساب التأمينات المستحقة (2210)', 'liability'),
    ('mobile_recovery_account', 'حساب استرداد خطوط الموبايل (6200)', 'expense'),
    ('accrued_expenses_account', 'حساب المصروفات المستحقة (2300)', 'liability'),
    ('settlement_expense_account', 'حساب تسويات الحسابات والديون المعدومة (6800)', 'expense'),
    ('opening_balance_equity_account', 'حساب الأرصدة الافتتاحية (3300)', 'equity'),
    ('retained_earnings_account', 'حساب الأرباح المرحلة (3200)', 'equity'),
    ('owner_drawings_account', 'حساب جاري الشركاء والمسحوبات (3400)', 'equity'),
]


@require_permission('settings:accounting/manage')
def accounting_settings_view(request):
    from datetime import date as _date
    AccountingSeedService.ensure_chart_of_accounts()
    cfg = AccountingSettings.get_settings()
    tab = request.GET.get('tab', 'general')

    if request.method == 'POST':
        section = request.POST.get('section', 'general')
        try:
            if section == 'general':
                cfg.auto_post_operational_entries = request.POST.get('auto_post_operational_entries') == 'on'
                thresh_raw = (request.POST.get('require_expense_approval_above') or '').strip()
                parsed_thresh = parse_decimal_input(thresh_raw, required=False) if thresh_raw else Decimal('0.00')
                cfg.require_expense_approval_above = parsed_thresh if parsed_thresh is not None else Decimal('0.00')
                if cfg.require_expense_approval_above < Decimal('0.00'):
                    raise ValidationError("حد اعتماد المصروفات لا يمكن أن يكون سالباً.")
                cutover_raw = (request.POST.get('cutover_date') or '').strip()
                if cutover_raw:
                    try:
                        cfg.cutover_date = _date.fromisoformat(cutover_raw[:10])
                    except ValueError:
                        raise ValidationError("صيغة تاريخ القطع المحاسبي غير صالحة (YYYY-MM-DD).")
                cfg.save()
                AuditLogService.log(
                    action_type='SETTINGS_UPDATED',
                    module='accounting',
                    actor=request.user,
                    record_id=cfg.pk,
                    record_name='AccountingSettings',
                    new_values={
                        'auto_post_operational_entries': cfg.auto_post_operational_entries,
                        'require_expense_approval_above': str(cfg.require_expense_approval_above),
                        'cutover_date': cfg.cutover_date.isoformat() if cfg.cutover_date else None,
                    },
                    description='تحديث إعدادات المحاسبة والمصروفات وتاريخ القطع',
                    request=request,
                )
                messages.success(request, "تم حفظ إعدادات المحاسبة بنجاح.")
                return redirect(f"{reverse('accounting_settings')}?tab=general")

            elif section == 'gl_mappings':
                active_acc_map = {a.id: a for a in Account.objects.filter(is_active=True)}
                updated_fields = {}
                for field_name, field_label, expected_type in GL_MAPPING_FIELD_SPECS:
                    raw_val = (request.POST.get(field_name) or '').strip()
                    if not raw_val:
                        continue
                    if not raw_val.isdigit() or int(raw_val) not in active_acc_map:
                        raise ValidationError(f"الحساب المحدد لحقل ({field_label}) غير صالح أو معطّل.")
                    acc_obj = active_acc_map[int(raw_val)]
                    if acc_obj.account_type != expected_type:
                        raise ValidationError(
                            f"الحساب ({acc_obj.code} - {acc_obj.name}) لا يطابق النوع المطلوب لحقل ({field_label})."
                        )
                    if getattr(cfg, f"{field_name}_id") != acc_obj.id:
                        setattr(cfg, field_name, acc_obj)
                        updated_fields[field_name] = acc_obj.code
                cfg.save()
                AuditLogService.log(
                    action_type='SETTINGS_UPDATED',
                    module='accounting',
                    actor=request.user,
                    record_id=cfg.pk,
                    record_name='AccountingSettings:GLMappings',
                    new_values=updated_fields,
                    description='تحديث ربط حسابات الأستاذ العام الافتراضية',
                    request=request,
                )
                messages.success(request, "تم حفظ ربط حسابات الأستاذ العام بنجاح.")
                return redirect(f"{reverse('accounting_settings')}?tab=gl_mappings")

            elif section == 'expense_type_save':
                et_id = request.POST.get('et_id')
                name = (request.POST.get('name') or '').strip()
                if not name:
                    raise ValidationError("اسم بند المصروف مطلوب.")
                gl_id = (request.POST.get('gl_account') or '').strip()
                gl_obj = None
                if gl_id:
                    if not gl_id.isdigit():
                        raise ValidationError("الحساب المحاسبي المحدد غير صالح.")
                    gl_obj = _get_allowed_expense_type_accounts().filter(pk=int(gl_id)).first()
                    if not gl_obj:
                        raise ValidationError("الحساب المحاسبي المحدد غير موجود أو غير مسموح بربطه كبند مصروف تشغيلي.")
                et_data = {
                    'name': name,
                    'category': request.POST.get('category', 'general'),
                    'gl_account': gl_obj,
                    'display_order': int(request.POST.get('display_order') or 0),
                    'is_active': request.POST.get('is_active') == 'on',
                }
                if et_id:
                    et = get_object_or_404(ExpenseType, pk=et_id)
                    for k, v in et_data.items():
                        setattr(et, k, v)
                    et.save()
                    messages.success(request, f"تم تحديث بند المصروف ({et.name}).")
                else:
                    et = ExpenseType.objects.create(**et_data)
                    messages.success(request, f"تم إضافة بند المصروف ({et.name}).")
                AuditLogService.log(
                    action_type='SETTINGS_UPDATED',
                    module='accounting',
                    actor=request.user,
                    record_id=et.pk,
                    record_name=et.name,
                    new_values={'gl_account': gl_obj.code if gl_obj else None, 'is_active': et.is_active},
                    description=f"حفظ بند المصروف ({et.name})",
                    request=request,
                )
                return redirect(f"{reverse('accounting_settings')}?tab=categories")

            elif section == 'expense_type_delete':
                from django.db import transaction
                from django.db.models.deletion import ProtectedError
                from accounting.models import ExpenseVoucher, VendorBill
                et = get_object_or_404(ExpenseType, pk=request.POST.get('et_id'))
                reassign_raw = (request.POST.get('reassign_to') or '').strip()
                active_vouchers_qs = ExpenseVoucher.objects.filter(expense_type=et).exclude(status='reversed')
                active_bills_qs = VendorBill.objects.filter(expense_type=et).exclude(status='reversed')
                vouchers_cnt = active_vouchers_qs.count()
                bills_cnt = active_bills_qs.count()
                has_active_refs = (vouchers_cnt + bills_cnt) > 0

                if has_active_refs and reassign_raw.isdigit():
                    target_et = ExpenseType.objects.filter(pk=int(reassign_raw)).exclude(pk=et.pk).first()
                    if not target_et:
                        raise ValidationError("بند المصروف البديل المختار غير صالح.")
                    with transaction.atomic():
                        et_name, et_pk = et.name, et.pk
                        active_vouchers_qs.update(expense_type=target_et)
                        active_bills_qs.update(expense_type=target_et)
                        rev_v_del = ExpenseVoucher.objects.filter(expense_type=et, status='reversed').delete()[0]
                        rev_b_del = VendorBill.objects.filter(expense_type=et, status='reversed').delete()[0]
                        et.delete()
                        AuditLogService.log(
                            action_type='SETTINGS_UPDATED', module='accounting', actor=request.user,
                            record_id=et_pk, record_name=et_name,
                            new_values={
                                'deleted': True,
                                'reassigned_to': target_et.name,
                                'vouchers_moved': vouchers_cnt,
                                'bills_moved': bills_cnt,
                                'reversed_vouchers_deleted': rev_v_del,
                                'reversed_bills_deleted': rev_b_del,
                            },
                            description=f"نقل {vouchers_cnt + bills_cnt} سجل نشط إلى ({target_et.name}) وحذف بند المصروف ({et_name}) مع السندات المعكوسة",
                            request=request,
                        )
                    messages.success(request, f"تم نقل السجلات المرتبطة إلى ({target_et.name}) وحذف بند المصروف ({et_name}) بنجاح.")
                elif has_active_refs:
                    et.is_active = False
                    et.save(update_fields=['is_active'])
                    AuditLogService.log(
                        action_type='SETTINGS_UPDATED', module='accounting', actor=request.user,
                        record_id=et.pk, record_name=et.name,
                        description=f"تعطيل بند المصروف ({et.name}) بدلاً من حذفه لوجود سندات مصروفات نشطة مرتبطة به",
                        request=request,
                    )
                    messages.warning(request, f"تم تعطيل بند المصروف ({et.name}) بدلاً من حذفه لوجود {vouchers_cnt + bills_cnt} سجل نشط مرتبط. للحذف اختر بنداً بديلاً لنقل السندات.")
                else:
                    try:
                        with transaction.atomic():
                            et_name, et_pk = et.name, et.pk
                            rev_v_del = ExpenseVoucher.objects.filter(expense_type=et, status='reversed').delete()[0]
                            rev_b_del = VendorBill.objects.filter(expense_type=et, status='reversed').delete()[0]
                            et.delete()
                            AuditLogService.log(
                                action_type='SETTINGS_UPDATED', module='accounting', actor=request.user,
                                record_id=et_pk, record_name=et_name,
                                new_values={
                                    'deleted': True,
                                    'reversed_vouchers_deleted': rev_v_del,
                                    'reversed_bills_deleted': rev_b_del,
                                },
                                description=f"حذف بند المصروف ({et_name}) مع {rev_v_del} سند معكوس",
                                request=request,
                            )
                        messages.success(request, f"تم حذف بند المصروف ({et_name}) بنجاح.")
                    except ProtectedError:
                        et.is_active = False
                        et.save(update_fields=['is_active'])
                        messages.warning(request, f"تم تعطيل بند المصروف ({et.name}) بدلاً من حذفه لارتباطه بسجلات قائمة.")
                return redirect(f"{reverse('accounting_settings')}?tab=categories")
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    from django.db.models import Count, Q
    expense_types_qs = list(
        ExpenseType.objects.select_related('gl_account')
        .annotate(
            vouchers_cnt=Count('expense_vouchers', filter=~Q(expense_vouchers__status='reversed'), distinct=True),
            bills_cnt=Count('vendor_bills', filter=~Q(vendor_bills__status='reversed'), distinct=True),
        )
        .order_by('display_order', 'id')
    )
    for et_row in expense_types_qs:
        et_row.refs_count = (et_row.vouchers_cnt or 0) + (et_row.bills_cnt or 0)

    active_accounts = list(Account.objects.filter(is_active=True).order_by('code'))
    accounts_by_type = {}
    for a in active_accounts:
        accounts_by_type.setdefault(a.account_type, []).append(a)
    gl_mapping_rows = [
        {
            'field_name': fname,
            'label': flabel,
            'expected_type': ftype,
            'current_id': getattr(cfg, f"{fname}_id", None),
            'options': accounts_by_type.get(ftype, []),
        }
        for fname, flabel, ftype in GL_MAPPING_FIELD_SPECS
    ]

    return render(request, 'accounting/settings_accounting.html', {
        'tab': tab,
        'cfg': cfg,
        'expense_types': expense_types_qs,
        'expense_accounts': _get_allowed_expense_type_accounts(),
        'gl_mapping_rows': gl_mapping_rows,
    })


@require_permission('settings:accounting/manage')
def accounting_expense_type_form(request, pk=None):
    """Dedicated Create/Edit page for Operating Expense Types (/settings/accounting/categories/create|edit)."""
    AccountingSeedService.ensure_chart_of_accounts()
    et = get_object_or_404(ExpenseType, pk=pk) if pk else None
    expense_accounts = _get_allowed_expense_type_accounts()
    if request.method == 'POST':
        try:
            name = (request.POST.get('name') or '').strip()
            if not name:
                raise ValidationError("اسم بند المصروف مطلوب.")
            gl_id = (request.POST.get('gl_account') or '').strip()
            gl_obj = None
            if gl_id:
                if not gl_id.isdigit():
                    raise ValidationError("الحساب المحاسبي المحدد غير صالح.")
                gl_obj = expense_accounts.filter(pk=int(gl_id)).first()
                if not gl_obj:
                    raise ValidationError("الحساب المحاسبي المحدد غير موجود أو غير مسموح بربطه كبند مصروف تشغيلي.")
            display_order_raw = (request.POST.get('display_order') or '0').strip()
            display_order = int(display_order_raw) if display_order_raw else 0
            if display_order < 0:
                raise ValidationError("ترتيب العرض لا يمكن أن يكون سالباً.")
            et_data = {
                'name': name,
                'category': request.POST.get('category', 'general'),
                'gl_account': gl_obj,
                'display_order': display_order,
                'is_active': request.POST.get('is_active') == 'on',
            }
            if et is not None:
                for k, v in et_data.items():
                    setattr(et, k, v)
                et.save()
                messages.success(request, f"تم تحديث بند المصروف ({et.name}).")
            else:
                et = ExpenseType.objects.create(**et_data)
                messages.success(request, f"تم إضافة بند المصروف ({et.name}).")
            AuditLogService.log(
                action_type='SETTINGS_UPDATED',
                module='accounting',
                actor=request.user,
                record_id=et.pk,
                record_name=et.name,
                new_values={'gl_account': gl_obj.code if gl_obj else None, 'is_active': et.is_active},
                description=f"حفظ بند المصروف ({et.name})",
                request=request,
            )
            return redirect(f"{reverse('accounting_settings')}?tab=categories")
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
            return render(request, 'accounting/expense_type_form.html', {
                'is_edit': et is not None,
                'et': et,
                'form_data': request.POST,
                'expense_accounts': expense_accounts,
            })
    return render(request, 'accounting/expense_type_form.html', {
        'is_edit': et is not None,
        'et': et,
        'expense_accounts': expense_accounts,
    })

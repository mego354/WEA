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
    drill_params = [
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
        drill_params.append(('main_area', str(aid)))
        geo_params.append(('main_area', str(aid)))
    for bid in f['brick_ids']:
        drill_params.append(('brick', str(bid)))
        geo_params.append(('brick', str(bid)))
    if len(f['vault_ids']) == 1:
        drill_params.append(('vault', str(f['vault_ids'][0])))
        date_from_to_params.append(('vault', str(f['vault_ids'][0])))
    if len(f['responsible_user_ids']) == 1:
        drill_params.append(('responsible_user', str(f['responsible_user_ids'][0])))
        date_from_to_params.append(('responsible_user', str(f['responsible_user_ids'][0])))
        geo_params.append(('responsible_user', str(f['responsible_user_ids'][0])))
    if len(f['expense_type_ids']) == 1:
        drill_params.append(('expense_type', str(f['expense_type_ids'][0])))
    if f['search']:
        drill_params.append(('search', f['search']))
        date_from_to_params.append(('search', f['search']))
        geo_params.append(('search', f['search']))

    expenses_drilldown_base = urlencode(drill_params)
    collections_drilldown_qs = urlencode(date_from_to_params + [(k, v) for k, v in geo_params if k in ('main_area', 'brick')])
    vendor_payments_drilldown_qs = urlencode(date_from_to_params)
    advances_drilldown_qs = urlencode([('preset', f['date_ctx']['preset']), ('date_from', f['date_ctx']['start_str']), ('date_to', f['date_ctx']['end_str'])] + ([('search', f['search'])] if f['search'] else []))
    adjustments_drilldown_qs = urlencode([('preset', f['date_ctx']['preset']), ('date_from', f['date_ctx']['start_str']), ('date_to', f['date_ctx']['end_str'])] + ([('search', f['search'])] if f['search'] else []))
    ar_drilldown_qs = urlencode(geo_params)
    ap_drilldown_qs = urlencode([(k, v) for k, v in geo_params if k in ('main_area', 'brick', 'search')])

    return render(request, 'accounting/dashboard.html', {
        'kpis': kpis,
        'expenses_drilldown_base': expenses_drilldown_base,
        'collections_drilldown_qs': collections_drilldown_qs,
        'vendor_payments_drilldown_qs': vendor_payments_drilldown_qs,
        'advances_drilldown_qs': advances_drilldown_qs,
        'adjustments_drilldown_qs': adjustments_drilldown_qs,
        'ar_drilldown_qs': ar_drilldown_qs,
        'ap_drilldown_qs': ap_drilldown_qs,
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
        'selected_sources': f['selected_sources'],
        'selected_vaults': [str(v) for v in f['vault_ids']],
        'selected_expense_types': [str(v) for v in f['expense_type_ids']],
        'selected_responsible_users': [str(v) for v in f['responsible_user_ids']],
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

    if fmt == 'pdf':
        pdf_bytes, _pdf_name = render_report_payload_to_pdf(payload, user=request.user)
        return pdf_http_response(request, pdf_bytes, filename=f"WEA_Financial_Dashboard_{today_str}.pdf")

    return export_structured_report_excel(
        payload=payload,
        filename=f"WEA_Financial_Dashboard_{today_str}",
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


@require_permission('settings:accounting/manage')
def accounting_settings_view(request):
    AccountingSeedService.ensure_chart_of_accounts()
    cfg = AccountingSettings.get_settings()
    tab = request.GET.get('tab', 'general')

    if request.method == 'POST':
        section = request.POST.get('section', 'general')
        try:
            if section == 'general':
                cfg.auto_post_operational_entries = request.POST.get('auto_post_operational_entries') == 'on'
                cfg.payroll_expense_presentation = request.POST.get('payroll_expense_presentation', 'gross')
                thresh_raw = (request.POST.get('require_expense_approval_above') or '').strip()
                parsed_thresh = parse_decimal_input(thresh_raw, required=False) if thresh_raw else Decimal('0.00')
                cfg.require_expense_approval_above = parsed_thresh if parsed_thresh is not None else Decimal('0.00')
                if cfg.require_expense_approval_above < Decimal('0.00'):
                    raise ValidationError("حد اعتماد المصروفات لا يمكن أن يكون سالباً.")
                cfg.save()
                AuditLogService.log(
                    action_type='SETTINGS_UPDATED',
                    module='accounting',
                    actor=request.user,
                    record_id=cfg.pk,
                    record_name='AccountingSettings',
                    description='تحديث إعدادات المحاسبة والمصروفات',
                    request=request,
                )
                messages.success(request, "تم حفظ إعدادات المحاسبة بنجاح.")
                return redirect(f"{reverse('accounting_settings')}?tab=general")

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

    return render(request, 'accounting/settings_accounting.html', {
        'tab': tab,
        'cfg': cfg,
        'expense_types': expense_types_qs,
        'expense_accounts': _get_allowed_expense_type_accounts(),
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

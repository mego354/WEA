from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import (
    can_user_access_object,
    get_scoped_queryset,
    has_perm_or_admin,
    require_permission,
)
from accounts.scope_service import ScopeResolutionService
from accounts.services import AuditLogService
from accounting.models import (
    ExpenseVoucher,
    JournalEntry,
)
from accounting.posting_service import (
    AccountingSeedService,
)
from accounting.services import (
    ExpenseService,
)
from accounting.reporting_service import FinancialReportingService
from master_data.date_filter_utils import resolve_date_range
from master_data.excel_utils import export_to_excel_response
from master_data.filter_utils import build_active_filters, resolve_scoped_area_brick_filters
from master_data.media_service import store_attachment
from master_data.models import ERPAttachment, ExpenseType
from master_data.pagination_utils import paginate_queryset
from master_data.validation_utils import parse_decimal_input
from treasury.models import VendorTransaction


def _export_excel_rows(headers, rows, filename, title, user):
    columns = [{'header': h, 'key': f'c{i}'} for i, h in enumerate(headers)]
    data = [{f'c{i}': v for i, v in enumerate(r)} for r in rows]
    return export_to_excel_response(
        data=data,
        columns=columns,
        filename=filename.removesuffix('.xlsx'),
        sheet_title=title[:31],
        report_title=title,
        user=user,
    )


def _filter_expenses_queryset(request, qs):
    expense_type_id = request.GET.get('expense_type', '').strip()
    status = request.GET.get('status', '').strip()
    payment_mode = request.GET.get('payment_mode', '').strip()
    vault_id = request.GET.get('vault', '').strip()
    resp_id = request.GET.get('responsible_user', '').strip()
    supplier_id = request.GET.get('supplier', '').strip()
    customer_id = request.GET.get('customer', '').strip()
    contact_kind = request.GET.get('contact_kind', '').strip()
    search = request.GET.get('search', '').strip()

    # Date range via shared date_filter_utils
    start_dt, end_dt, preset, start_str, end_str = resolve_date_range(request, default_preset='')
    if start_dt:
        qs = qs.filter(expense_date__gte=start_dt)
    if end_dt:
        qs = qs.filter(expense_date__lte=end_dt)

    # Scoped cascading Governorate -> Brick filter (financial union scope, aligned with accounting_search_areas_api)
    from accounting.dashboard_service import FinancialDashboardService
    selected_area_ids, selected_brick_ids, selected_areas_chips, selected_bricks_chips = (
        FinancialDashboardService._resolve_finance_geo_filters(
            request, FinancialDashboardService.get_authorized_sources(request.user)
        )
    )
    if selected_area_ids:
        qs = qs.filter(Q(area_id__in=selected_area_ids) | Q(brick__parent_id__in=selected_area_ids))
    if selected_brick_ids:
        qs = qs.filter(brick_id__in=selected_brick_ids)

    # Validate vault & responsible_user against DataScope
    scoped_vaults = list(ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'view'))
    scoped_vault_map = {v.id: v for v in scoped_vaults}
    scoped_users = list(ScopeResolutionService.get_scoped_choices(request.user, 'users', 'accounting', 'view'))
    scoped_user_map = {u.id: u for u in scoped_users}
    scoped_suppliers = list(ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases', 'view'))
    scoped_supplier_map = {s.id: s for s in scoped_suppliers}
    selected_customer_obj = None

    extra_chips = []
    if expense_type_id.isdigit():
        et_obj = ExpenseType.objects.filter(pk=int(expense_type_id)).first()
        qs = qs.filter(expense_type_id=int(expense_type_id))
        if et_obj:
            extra_chips.append({'label': 'بند المصروف', 'value': et_obj.name, 'param': 'expense_type', 'remove_value': ''})
    if status:
        qs = qs.filter(status=status)
        st_lbl = dict(ExpenseVoucher.STATUS_CHOICES).get(status, status)
        extra_chips.append({'label': 'الحالة', 'value': st_lbl, 'param': 'status', 'remove_value': ''})
    if payment_mode:
        qs = qs.filter(payment_mode=payment_mode)
        pm_lbl = dict(ExpenseVoucher.PAYMENT_MODES).get(payment_mode, payment_mode)
        extra_chips.append({'label': 'طريقة السداد', 'value': pm_lbl, 'param': 'payment_mode', 'remove_value': ''})
    if vault_id.isdigit():
        vid = int(vault_id)
        if vid in scoped_vault_map:
            qs = qs.filter(vault_id=vid)
            extra_chips.append({'label': 'الخزنة', 'value': scoped_vault_map[vid].name, 'param': 'vault', 'remove_value': ''})
        else:
            qs = qs.none()
    if resp_id.isdigit():
        uid = int(resp_id)
        if uid in scoped_user_map:
            qs = qs.filter(Q(responsible_user_id=uid) | Q(responsible_user__isnull=True, created_by_id=uid))
            u_obj = scoped_user_map[uid]
            extra_chips.append({'label': 'المسؤول', 'value': u_obj.name or u_obj.username, 'param': 'responsible_user', 'remove_value': ''})
        else:
            qs = qs.none()
    if supplier_id.isdigit():
        sid = int(supplier_id)
        if sid in scoped_supplier_map:
            qs = qs.filter(supplier_id=sid)
            extra_chips.append({'label': 'المورد', 'value': scoped_supplier_map[sid].name, 'param': 'supplier', 'remove_value': ''})
        else:
            qs = qs.none()
    if customer_id.isdigit():
        cid = int(customer_id)
        scoped_cust = ScopeResolutionService.get_scoped_choices(request.user, 'customers', 'contacts', 'view').filter(pk=cid).first()
        if scoped_cust:
            selected_customer_obj = scoped_cust
            qs = qs.filter(customer_id=cid)
            extra_chips.append({'label': 'العميل', 'value': scoped_cust.name, 'param': 'customer', 'remove_value': ''})
        else:
            qs = qs.none()
    if contact_kind in ('supplier', 'customer', 'general'):
        kind_labels = {'supplier': 'مرتبط بمورد', 'customer': 'مرتبط بعميل', 'general': 'عام (بدون جهة)'}
        if contact_kind == 'supplier':
            qs = qs.filter(supplier__isnull=False)
        elif contact_kind == 'customer':
            qs = qs.filter(customer__isnull=False)
        else:
            qs = qs.filter(supplier__isnull=True, customer__isnull=True)
        extra_chips.append({'label': 'نوع الجهة', 'value': kind_labels[contact_kind], 'param': 'contact_kind', 'remove_value': ''})
    if search:
        qs = qs.filter(
            Q(voucher_number__icontains=search)
            | Q(description__icontains=search)
            | Q(reference_number__icontains=search)
            | Q(expense_type__name__icontains=search)
            | Q(responsible_user__name__icontains=search)
            | Q(supplier__name__icontains=search)
            | Q(customer__name__icontains=search)
        )

    active_filters = build_active_filters(
        search=search,
        date_preset=preset or '',
        default_date_preset='',
        start_str=start_str or '',
        end_str=end_str or '',
        start_param='start_date',
        end_param='end_date',
        selected_areas_chips=selected_areas_chips,
        area_param='main_area',
        selected_bricks_chips=selected_bricks_chips,
        brick_param='brick',
        extra_chips=extra_chips,
    )

    return qs, {
        'selected_expense_type': expense_type_id,
        'selected_status': status,
        'selected_payment_mode': payment_mode,
        'selected_vault': vault_id,
        'selected_responsible_user': resp_id,
        'selected_supplier': supplier_id,
        'selected_customer': customer_id,
        'selected_customer_obj': selected_customer_obj,
        'selected_contact_kind': contact_kind,
        'date_preset': preset or '',
        'start_date': start_str or '',
        'end_date': end_str or '',
        'search': search,
        'selected_main_areas_chips': selected_areas_chips,
        'selected_bricks_chips': selected_bricks_chips,
        'active_filters': active_filters,
        'vaults': scoped_vaults,
        'responsible_users': scoped_users,
        'suppliers': scoped_suppliers,
    }


@require_permission(['accounting:expenses/create', 'accounting:expenses/list'])
def accounting_customers_search_api(request):
    from master_data.search_utils import filter_by_arabic_search, parse_search_limit, serialize_contact_option

    q = (request.GET.get('q') or request.GET.get('search') or '').strip()
    limit = parse_search_limit(request)
    qs = ScopeResolutionService.get_scoped_choices(request.user, 'customers', 'contacts', 'view')
    if q:
        qs = filter_by_arabic_search(
            qs,
            ['name', 'area__name', 'brick__name'],
            q,
            raw_fields=['code', 'mobile', 'serial_num'],
            numeric_id_field='serial_num',
        )
    total_count = qs.count()
    results = [serialize_contact_option(c) for c in qs[:limit]]
    return JsonResponse({'results': results, 'count': len(results), 'total_count': total_count})


@require_permission('accounting:expenses/list')
def expenses_list(request):
    AccountingSeedService.ensure_chart_of_accounts()
    qs = get_scoped_queryset(
        ExpenseVoucher.objects.select_related('expense_type', 'gl_account', 'vault', 'area', 'brick', 'responsible_user', 'journal_entry', 'created_by', 'supplier', 'customer'),
        request.user, 'expensevoucher', 'view'
    )
    qs, filter_ctx = _filter_expenses_queryset(request, qs)
    posted_qs = qs.filter(status='posted')
    total_posted = posted_qs.aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
    total_posted_supplier = posted_qs.filter(supplier__isnull=False).aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
    total_posted_customer = posted_qs.filter(customer__isnull=False).aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
    total_posted_general = posted_qs.filter(supplier__isnull=True, customer__isnull=True).aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
    total_pending = qs.filter(status='pending_approval').aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    ctx = {
        'expense_types': ExpenseType.objects.filter(is_active=True).order_by('display_order', 'id'),
        'page_obj': page_obj,
        'total_posted': total_posted,
        'total_posted_supplier': total_posted_supplier,
        'total_posted_customer': total_posted_customer,
        'total_posted_general': total_posted_general,
        'total_pending': total_pending,
        'status_choices': ExpenseVoucher.STATUS_CHOICES,
        'payment_modes': ExpenseVoucher.PAYMENT_MODES,
        'can_create': has_perm_or_admin(request.user, 'accounting:expenses/create'),
        'can_approve': has_perm_or_admin(request.user, 'accounting:expenses/approve'),
        'can_reverse': has_perm_or_admin(request.user, 'accounting:expenses/reverse'),
        'can_export': has_perm_or_admin(request.user, 'accounting:expenses/export'),
    }
    ctx.update(filter_ctx)
    return render(request, 'accounting/expenses_list.html', ctx)


@require_permission('accounting:expenses/export')
def expenses_export(request):
    qs = get_scoped_queryset(
        ExpenseVoucher.objects.select_related('expense_type', 'gl_account', 'vault', 'area', 'brick', 'responsible_user', 'supplier', 'customer'),
        request.user, 'expensevoucher', 'view'
    )
    qs, _ = _filter_expenses_queryset(request, qs)
    headers = ['رقم السند', 'التاريخ', 'البند', 'الحساب المحاسبي', 'البيان', 'المورد', 'العميل', 'المحافظة / الخط', 'المسؤول', 'القيمة (ج.م)', 'السداد', 'الخزنة / البنك', 'الحالة']
    rows = [
        [
            v.voucher_number,
            str(v.expense_date),
            v.expense_type.name,
            f"{v.gl_account.code} - {v.gl_account.name}",
            v.description,
            v.supplier.name if v.supplier else '-',
            v.customer.name if v.customer else '-',
            v.brick.name if v.brick else (v.area.name if v.area else '-'),
            (v.responsible_user.name or v.responsible_user.username) if v.responsible_user else '-',
            float(v.amount),
            v.get_payment_mode_display(),
            v.vault.name if v.vault else 'مستحق',
            v.get_status_display(),
        ]
        for v in qs
    ]
    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='accounting',
        actor=request.user,
        record_name='WEA_Expenses',
        new_values={'row_count': len(rows)},
        description=f"تصدير سجل المصروفات التشغيلية ({len(rows)} سجل)",
        request=request,
    )
    return _export_excel_rows(
        filename=f"WEA_Expenses_{timezone.localdate()}",
        headers=headers,
        rows=rows,
        title="سجل المصروفات التشغيلية",
        user=request.user,
    )


@require_permission('accounting:expenses/create')
def expense_create(request):
    from accounts.permissions import has_explicit_role_permission
    AccountingSeedService.ensure_chart_of_accounts()
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', 'view')
    bricks = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts', 'view')
    responsible_users = ScopeResolutionService.get_scoped_choices(request.user, 'users', 'accounting', 'view')
    suppliers = ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases', 'view')
    scoped_customers = ScopeResolutionService.get_scoped_choices(request.user, 'customers', 'contacts', 'view')
    expense_types = ExpenseType.objects.filter(is_active=True).select_related('gl_account').order_by('display_order', 'id')
    can_exceed_vault_balance = has_explicit_role_permission(
        request.user, ExpenseService.VAULT_BALANCE_EXCEEDING_PERM
    )
    selected_customer = None

    if request.method == 'POST':
        try:
            exp_date = date.fromisoformat(request.POST.get('expense_date') or str(timezone.localdate()))
            et = get_object_or_404(ExpenseType, pk=request.POST.get('expense_type'))
            amount = parse_decimal_input(request.POST.get('amount'), required=True)
            payment_mode = request.POST.get('payment_mode', 'paid_vault')
            payment_method = request.POST.get('payment_method', 'cash')
            vault = get_object_or_404(vaults, pk=request.POST.get('vault')) if payment_mode == 'paid_vault' and request.POST.get('vault') else None
            raw_supplier = (request.POST.get('supplier') or '').strip()
            supplier = None
            if raw_supplier:
                supplier = suppliers.filter(pk=raw_supplier).first() if raw_supplier.isdigit() else None
                if supplier is None:
                    raise ValidationError("المورد المحدد غير صالح أو خارج نطاق صلاحياتك.")
            raw_customer = (request.POST.get('customer') or '').strip()
            customer = None
            if raw_customer:
                customer = scoped_customers.filter(pk=raw_customer).first() if raw_customer.isdigit() else None
                if customer is None:
                    raise ValidationError("العميل المحدد غير صالح أو خارج نطاق صلاحياتك.")
                selected_customer = customer
            area = areas.filter(pk=request.POST.get('area')).first() if request.POST.get('area') else None
            brick = bricks.filter(pk=request.POST.get('brick')).first() if request.POST.get('brick') else None
            resp_user = responsible_users.filter(pk=request.POST.get('responsible_user')).first() if request.POST.get('responsible_user') else request.user
            voucher = ExpenseService.create_expense(
                expense_date=exp_date,
                expense_type=et,
                amount=amount,
                description=request.POST.get('description', ''),
                user=request.user,
                payment_mode=payment_mode,
                payment_method=payment_method,
                vault=vault,
                supplier=supplier,
                customer=customer,
                area=area,
                brick=brick,
                responsible_user=resp_user,
                reference_number=request.POST.get('reference_number', ''),
                request=request,
                allow_negative_vault_balance=can_exceed_vault_balance,
            )
            from master_data.storage import R2StorageError
            for uploaded in request.FILES.getlist('attachments'):
                try:
                    store_attachment(voucher, uploaded, request.user)
                except (ValidationError, R2StorageError) as att_exc:
                    err_txt = ' '.join(att_exc.messages) if hasattr(att_exc, 'messages') else str(att_exc)
                    messages.warning(request, f"تم حفظ السند ولكن تعذر رفع المرفق: {err_txt}")
            messages.success(request, f"تم تسجيل سند المصروف {voucher.voucher_number} بنجاح.")
            return redirect('accounting_expenses_list')
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    return render(request, 'accounting/expense_create.html', {
        'voucher': None,
        'is_edit': False,
        'form_data': request.POST if request.method == 'POST' else None,
        'expense_types': expense_types,
        'vaults': vaults,
        'areas': areas,
        'bricks': bricks,
        'responsible_users': responsible_users,
        'suppliers': suppliers,
        'selected_customer': selected_customer,
        'payment_modes': [m for m in ExpenseVoucher.PAYMENT_MODES if m[0] != 'accrued'],
        'payment_methods': ExpenseVoucher.PAYMENT_METHODS,
        'can_exceed_vault_balance': can_exceed_vault_balance,
        'today': timezone.localdate(),
    })


@require_permission('accounting:expenses/create')
def expense_edit(request, pk):
    from accounts.permissions import has_explicit_role_permission
    scoped = get_scoped_queryset(ExpenseVoucher.objects.select_related('supplier', 'customer'), request.user, 'expensevoucher', 'manage')
    voucher = get_object_or_404(scoped, pk=pk)
    if voucher.status == 'reversed':
        messages.error(request, "لا يمكن تعديل سند مصروف معكوس.")
        return redirect('accounting_expenses_list')

    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', 'view')
    bricks = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts', 'view')
    responsible_users = ScopeResolutionService.get_scoped_choices(request.user, 'users', 'accounting', 'view')
    suppliers = ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases', 'view')
    scoped_customers = ScopeResolutionService.get_scoped_choices(request.user, 'customers', 'contacts', 'view')
    expense_types = ExpenseType.objects.filter(is_active=True).select_related('gl_account').order_by('display_order', 'id')
    can_exceed_vault_balance = has_explicit_role_permission(
        request.user, ExpenseService.VAULT_BALANCE_EXCEEDING_PERM
    )
    selected_customer = voucher.customer

    if request.method == 'POST':
        try:
            exp_date = date.fromisoformat(request.POST.get('expense_date') or str(voucher.expense_date))
            et = get_object_or_404(ExpenseType, pk=request.POST.get('expense_type'))
            amount = parse_decimal_input(request.POST.get('amount'), required=True)
            payment_mode = request.POST.get('payment_mode', voucher.payment_mode)
            payment_method = request.POST.get('payment_method', voucher.payment_method)
            vault = get_object_or_404(vaults, pk=request.POST.get('vault')) if payment_mode == 'paid_vault' and request.POST.get('vault') else None
            raw_supplier = (request.POST.get('supplier') or '').strip()
            supplier = None
            if raw_supplier:
                if voucher.supplier_id and raw_supplier.isdigit() and int(raw_supplier) == voucher.supplier_id:
                    supplier = voucher.supplier
                else:
                    supplier = suppliers.filter(pk=raw_supplier).first() if raw_supplier.isdigit() else None
                    if supplier is None:
                        raise ValidationError("المورد المحدد غير صالح أو خارج نطاق صلاحياتك.")
            raw_customer = (request.POST.get('customer') or '').strip()
            customer = None
            if raw_customer:
                if voucher.customer_id and raw_customer.isdigit() and int(raw_customer) == voucher.customer_id:
                    customer = voucher.customer
                else:
                    customer = scoped_customers.filter(pk=raw_customer).first() if raw_customer.isdigit() else None
                    if customer is None:
                        raise ValidationError("العميل المحدد غير صالح أو خارج نطاق صلاحياتك.")
            selected_customer = customer
            area = areas.filter(pk=request.POST.get('area')).first() if request.POST.get('area') else None
            brick = bricks.filter(pk=request.POST.get('brick')).first() if request.POST.get('brick') else None
            resp_user = responsible_users.filter(pk=request.POST.get('responsible_user')).first() if request.POST.get('responsible_user') else voucher.responsible_user
            ExpenseService.update_expense(
                voucher,
                user=request.user,
                expense_date=exp_date,
                expense_type=et,
                amount=amount,
                description=request.POST.get('description', ''),
                payment_mode=payment_mode,
                payment_method=payment_method,
                vault=vault,
                supplier=supplier,
                customer=customer,
                area=area,
                brick=brick,
                responsible_user=resp_user,
                reference_number=request.POST.get('reference_number', ''),
                request=request,
                allow_negative_vault_balance=can_exceed_vault_balance,
            )
            from master_data.storage import R2StorageError
            for uploaded in request.FILES.getlist('attachments'):
                try:
                    store_attachment(voucher, uploaded, request.user)
                except (ValidationError, R2StorageError) as att_exc:
                    err_txt = ' '.join(att_exc.messages) if hasattr(att_exc, 'messages') else str(att_exc)
                    messages.warning(request, f"تم تحديث السند ولكن تعذر رفع المرفق: {err_txt}")
            messages.success(request, f"تم تحديث سند المصروف {voucher.voucher_number} بنجاح.")
            return redirect('accounting_expenses_list')
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    return render(request, 'accounting/expense_create.html', {
        'voucher': voucher,
        'is_edit': True,
        'form_data': request.POST if request.method == 'POST' else None,
        'expense_types': expense_types,
        'vaults': vaults,
        'areas': areas,
        'bricks': bricks,
        'responsible_users': responsible_users,
        'suppliers': suppliers,
        'selected_customer': selected_customer,
        'payment_modes': [m for m in ExpenseVoucher.PAYMENT_MODES if m[0] != 'accrued'],
        'payment_methods': ExpenseVoucher.PAYMENT_METHODS,
        'can_exceed_vault_balance': can_exceed_vault_balance,
        'edit_old_vault_id': voucher.vault_id if voucher.status == 'posted' else None,
        'edit_old_amount': voucher.amount if voucher.status == 'posted' else Decimal('0.00'),
        'today': timezone.localdate(),
    })


@require_POST
@require_permission(['accounting:expenses/create', 'accounting:expenses/approve'])
def expense_cancel(request, pk):
    scoped = get_scoped_queryset(ExpenseVoucher.objects.all(), request.user, 'expensevoucher', 'manage')
    voucher = get_object_or_404(scoped, pk=pk)
    try:
        ExpenseService.cancel_pending_expense(voucher, request.user, reason=request.POST.get('reason', ''), request=request)
        messages.success(request, f"تم إلغاء طلب المصروف {voucher.voucher_number}.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_expenses_list')


@require_POST
@require_permission('accounting:expenses/approve')
def expense_approve(request, pk):
    from accounts.permissions import has_explicit_role_permission
    scoped = get_scoped_queryset(ExpenseVoucher.objects.all(), request.user, 'expensevoucher', 'manage')
    voucher = get_object_or_404(scoped, pk=pk)
    can_exceed_vault_balance = has_explicit_role_permission(
        request.user, ExpenseService.VAULT_BALANCE_EXCEEDING_PERM
    )
    try:
        ExpenseService.approve_expense(
            voucher,
            request.user,
            request=request,
            allow_negative_vault_balance=can_exceed_vault_balance,
        )
        messages.success(request, f"تم اعتماد وترحيل سند المصروف {voucher.voucher_number}.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_expenses_list')


@require_POST
@require_permission('accounting:expenses/reverse')
def expense_reverse(request, pk):
    scoped = get_scoped_queryset(ExpenseVoucher.objects.all(), request.user, 'expensevoucher', 'manage')
    voucher = get_object_or_404(scoped, pk=pk)
    reason = (request.POST.get('reason') or '').strip()
    try:
        ExpenseService.reverse_expense(voucher, request.user, reason=reason, request=request)
        messages.success(request, f"تم عكس سند المصروف {voucher.voucher_number}.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_expenses_list')


@require_POST
@require_permission('accounting:expenses/reverse')
def expense_delete(request, pk):
    scoped = get_scoped_queryset(ExpenseVoucher.objects.all(), request.user, 'expensevoucher', 'manage')
    voucher = get_object_or_404(scoped, pk=pk)
    try:
        v_num = ExpenseService.delete_reversed_expense(voucher, request.user, request=request)
        messages.success(request, f"تم حذف السند المعكوس {v_num} بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_expenses_list')


@require_permission(['accounting:reports/view', 'treasury:vendors/accounting'])
def supplier_statement(request, supplier_id):
    suppliers = ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases', 'view')
    supplier = get_object_or_404(suppliers, pk=supplier_id)
    start_str = request.GET.get('start_date', '').strip()
    end_str = request.GET.get('end_date', '').strip()
    reason = request.GET.get('reason', '').strip()
    search = request.GET.get('search', '').strip()
    start_dt = end_dt = None
    if start_str:
        try:
            start_dt = date.fromisoformat(start_str)
        except ValueError:
            pass
    if end_str:
        try:
            end_dt = date.fromisoformat(end_str)
        except ValueError:
            pass

    stmt = FinancialReportingService.get_supplier_statement(
        supplier, start_date=start_dt, end_date=end_dt, reason=reason, search=search
    )
    if request.GET.get('export') == 'excel':
        if not (
            has_perm_or_admin(request.user, 'accounting:reports/export')
            or has_perm_or_admin(request.user, 'treasury:vendors/accounting_export')
        ):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied("ليس لديك صلاحية التصدير.")
        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='REPORT_EXPORTED',
            module='accounting',
            actor=request.user,
            record_id=supplier.pk,
            record_name=f'supplier_statement:{supplier.name}',
            new_values={'supplier_id': supplier.pk, 'format': 'excel', 'start_date': start_str, 'end_date': end_str},
            description=f"تصدير كشف حساب المورد {supplier.name}",
            request=request,
        )
        headers = ['التاريخ', 'نوع المستند', 'البيان', 'مدين (سداد / مرتجع)', 'دائن (فواتير)', 'الرصيد (ج.م)']
        rows = [
            [
                str(r['date']), r['doc_type'], r['tx'].description,
                float(r['debit']), float(r['credit']), float(r['running_balance']),
            ]
            for r in stmt['rows']
        ]
        return _export_excel_rows(
            headers=headers, rows=rows,
            filename=f"WEA_Supplier_Statement_{supplier.pk}_{timezone.localdate()}",
            title=f"كشف حساب مورد - {supplier.name}",
            user=request.user,
        )

    return render(request, 'accounting/supplier_statement.html', {
        'stmt': stmt,
        'suppliers': suppliers,
        'reason_choices': VendorTransaction.REASONS,
        'selected_reason': reason,
        'start_date': start_str,
        'end_date': end_str,
        'search': search,
        'can_export': (
            has_perm_or_admin(request.user, 'accounting:reports/export')
            or has_perm_or_admin(request.user, 'treasury:vendors/accounting_export')
        ),
    })


def _parse_operational_statement_filters(request):
    """Shared filter parser for operational cash-basis statement HTML, PDF, and Excel (DRY)."""
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import get_visible_user_filter_data, resolve_scoped_area_brick_filters

    today = timezone.localdate()
    try:
        year = int(request.GET.get('year') or today.year)
    except (TypeError, ValueError):
        year = today.year

    # Support explicit start_date/end_date, presets, or year shortcut
    raw_start = (request.GET.get('start_date') or '').strip()
    raw_end = (request.GET.get('end_date') or '').strip()
    raw_preset = (request.GET.get('preset') or '').strip()
    if raw_preset and raw_preset != 'custom':
        parsed_from, parsed_to, active_preset, _, _ = resolve_date_range(request, default_preset='this_year')
        start_date = parsed_from or date(year, 1, 1)
        end_date = parsed_to or today
    elif raw_start or raw_end:
        try:
            start_date = date.fromisoformat(raw_start) if raw_start else date(year, 1, 1)
        except ValueError:
            start_date = date(year, 1, 1)
        try:
            end_date = date.fromisoformat(raw_end) if raw_end else today
        except ValueError:
            end_date = today
        active_preset = 'custom'
    elif request.GET.get('year'):
        start_date = date(year, 1, 1)
        end_date = date(year, 12, 31)
        active_preset = 'custom'
    else:
        start_date = date(year, 1, 1)
        end_date = today
        active_preset = 'this_year'

    pnl_categories = FinancialReportingService.get_pnl_expense_categories()
    valid_cat_ids = {et.id for et in pnl_categories}
    selected_category_ids = [
        int(c) for c in request.GET.getlist('categories')
        if str(c).strip().isdigit() and int(c) in valid_cat_ids
    ]

    scoped_vaults = list(ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'view'))
    valid_vault_ids = {v.id for v in scoped_vaults}
    selected_vault_ids = [
        int(v) for v in request.GET.getlist('vault')
        if str(v).strip().isdigit() and int(v) in valid_vault_ids
    ]

    _, visible_users_map, user_options, can_filter_users = get_visible_user_filter_data(
        request.user, 'accounting', include_role_label=True
    )
    selected_resp_ids = [
        int(u) for u in request.GET.getlist('responsible_user')
        if str(u).strip().isdigit() and int(u) in visible_users_map
    ]

    area_ids, brick_ids, area_chips, brick_chips = resolve_scoped_area_brick_filters(
        request, 'accounting',
        area_params=('main_area', 'area_id'),
        brick_params=('brick', 'brick_id'),
    )
    search = (request.GET.get('search') or '').strip()

    return {
        'year': year,
        'start_date': start_date,
        'end_date': end_date,
        'active_preset': active_preset,
        'pnl_categories': pnl_categories,
        'selected_category_ids': selected_category_ids,
        'scoped_vaults': scoped_vaults,
        'selected_vault_ids': selected_vault_ids,
        'user_options': user_options,
        'can_filter_users': can_filter_users,
        'selected_resp_ids': selected_resp_ids,
        'area_ids': area_ids,
        'brick_ids': brick_ids,
        'area_chips': area_chips,
        'brick_chips': brick_chips,
        'search': search,
    }


@require_permission('accounting:reports/view')
def accounting_statements(request):
    from urllib.parse import urlencode
    from django.core.exceptions import PermissionDenied
    if ScopeResolutionService.get_user_scope(request.user, 'accounting', 'view') != 'all':
        raise PermissionDenied("عرض القوائم المالية يتطلب نطاق عرض شامل (ALL) لموديول الحسابات.")
    today = timezone.localdate()
    tab = request.GET.get('tab', 'operational').strip()
    if tab not in ('operational', 'pnl', 'annual_summary', 'trial_balance', 'balance_sheet', 'cash_flow', 'reconciliation'):
        tab = 'operational'

    f = _parse_operational_statement_filters(request)
    year = f['year']
    start_date = f['start_date']
    end_date = f['end_date']
    selected_category_ids = f['selected_category_ids']

    # Build export query string preserving all active filters
    export_params = [
        ('tab', tab),
        ('year', str(year)),
        ('start_date', start_date.isoformat()),
        ('end_date', end_date.isoformat()),
    ]
    if f['active_preset']:
        export_params.append(('preset', f['active_preset']))
    for cid in selected_category_ids:
        export_params.append(('categories', str(cid)))
    for vid in f['selected_vault_ids']:
        export_params.append(('vault', str(vid)))
    for uid in f['selected_resp_ids']:
        export_params.append(('responsible_user', str(uid)))
    for aid in f['area_ids']:
        export_params.append(('main_area', str(aid)))
    for bid in f['brick_ids']:
        export_params.append(('brick', str(bid)))
    if f['search']:
        export_params.append(('search', f['search']))
    export_qs = urlencode(export_params)

    # Drill-down base URLs preserving date/vault/user/area/search filters
    common_drill = [('date_from', start_date.isoformat()), ('date_to', end_date.isoformat())]
    exp_drill = [('start_date', start_date.isoformat()), ('end_date', end_date.isoformat()), ('status', 'posted'), ('payment_mode', 'paid_vault')]
    if len(f['selected_vault_ids']) == 1:
        common_drill.append(('vault', str(f['selected_vault_ids'][0])))
        exp_drill.append(('vault', str(f['selected_vault_ids'][0])))
    if len(f['selected_resp_ids']) == 1:
        common_drill.append(('responsible_user', str(f['selected_resp_ids'][0])))
        exp_drill.append(('responsible_user', str(f['selected_resp_ids'][0])))
    if len(selected_category_ids) == 1:
        exp_drill.append(('expense_type', str(selected_category_ids[0])))
    if f['search']:
        common_drill.append(('search', f['search']))
        exp_drill.append(('search', f['search']))

    context = {
        'tab': tab,
        'year': year,
        'start_date': start_date,
        'end_date': end_date,
        'active_preset': f['active_preset'],
        'pnl_categories': f['pnl_categories'],
        'selected_category_ids': selected_category_ids,
        'selected_category_ids_str': [str(cid) for cid in selected_category_ids],
        'scoped_vaults': f['scoped_vaults'],
        'selected_vault_ids': f['selected_vault_ids'],
        'user_options': f['user_options'],
        'can_filter_users': f['can_filter_users'],
        'selected_resp_ids': f['selected_resp_ids'],
        'selected_main_areas_chips': f['area_chips'],
        'selected_bricks_chips': f['brick_chips'],
        'search_query': f['search'],
        'export_qs': export_qs,
        'collections_drill_qs': urlencode(common_drill),
        'vendor_payments_drill_qs': urlencode(common_drill),
        'expenses_drill_qs': urlencode(exp_drill),
        'can_export': has_perm_or_admin(request.user, 'accounting:reports/export'),
    }
    if tab == 'operational':
        context['operational'] = FinancialReportingService.get_operational_profit_statement(
            request.user,
            start_date=start_date,
            end_date=end_date,
            category_ids=selected_category_ids or None,
            responsible_user_ids=f['selected_resp_ids'] or None,
            area_ids=f['area_ids'] or None,
            brick_ids=f['brick_ids'] or None,
            vault_ids=f['selected_vault_ids'] or None,
            search=f['search'],
        )
    elif tab in ('pnl', 'annual_summary'):
        context['pnl'] = FinancialReportingService.get_monthly_pnl(
            year, category_ids=selected_category_ids or None
        )
    elif tab == 'trial_balance':
        context['trial_balance'] = FinancialReportingService.get_trial_balance(start_date, end_date)
    elif tab == 'balance_sheet':
        context['balance_sheet'] = FinancialReportingService.get_balance_sheet(end_date)
    elif tab == 'cash_flow':
        context['cash_flow'] = FinancialReportingService.get_cash_flow(start_date, end_date)
    elif tab == 'reconciliation':
        context['reconciliation'] = FinancialReportingService.get_subledger_reconciliation()

    return render(request, 'accounting/statements.html', context)


@require_permission('accounting:reports/export')
def accounting_statements_export(request):
    from django.core.exceptions import PermissionDenied
    if not has_perm_or_admin(request.user, 'accounting:reports/view'):
        raise PermissionDenied("تصدير القوائم المالية يتطلب صلاحية عرض القوائم المالية.")
    if ScopeResolutionService.get_user_scope(request.user, 'accounting', 'view') != 'all':
        raise PermissionDenied("تصدير القوائم المالية يتطلب نطاق عرض شامل (ALL) لموديول الحسابات.")
    from accounts.services import AuditLogService
    from master_data.pdf_builder import pdf_http_response, render_report_payload_to_pdf

    today = timezone.localdate()
    tab = request.GET.get('tab', 'operational').strip()
    fmt = request.GET.get('format', 'excel').strip().lower()
    f = _parse_operational_statement_filters(request)
    year = f['year']
    start_date = f['start_date']
    end_date = f['end_date']

    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='accounting',
        actor=request.user,
        record_name=f'statements:{tab}',
        new_values={'tab': tab, 'format': fmt, 'year': year, 'start_date': str(start_date), 'end_date': str(end_date)},
        description=f"تصدير القائمة المالية ({tab}) بصيغة {fmt.upper()}",
        request=request,
    )

    if tab == 'operational':
        op = FinancialReportingService.get_operational_profit_statement(
            request.user,
            start_date=start_date,
            end_date=end_date,
            category_ids=f['selected_category_ids'] or None,
            responsible_user_ids=f['selected_resp_ids'] or None,
            area_ids=f['area_ids'] or None,
            brick_ids=f['brick_ids'] or None,
            vault_ids=f['selected_vault_ids'] or None,
            search=f['search'],
        )
        t = op['totals']
        if fmt == 'pdf':
            m_cols = [
                {'header': 'الشهر', 'key': 'month', 'pdf_weight': 1.4, 'align': 'right'},
                {'header': 'التحصيلات (+)', 'key': 'coll', 'pdf_weight': 1.2, 'align': 'center', 'format': 'money'},
                {'header': 'مدفوعات الموردين (−)', 'key': 'vp', 'pdf_weight': 1.2, 'align': 'center', 'format': 'money'},
                {'header': 'المصروفات النقدية (−)', 'key': 'exp', 'pdf_weight': 1.2, 'align': 'center', 'format': 'money'},
                {'header': 'صرف المرتبات (−)', 'key': 'pd', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'صافي الفائض النقدي', 'key': 'net', 'pdf_weight': 1.3, 'align': 'center', 'format': 'money'},
                {'header': 'الهامش %', 'key': 'margin', 'pdf_weight': 0.8, 'align': 'center'},
            ]
            m_rows = [
                {
                    'month': m['month_label'],
                    'coll': m['collections'],
                    'vp': m['vendor_payments'],
                    'exp': m['expenses'],
                    'pd': m['payroll_disbursements'],
                    'net': m['cash_surplus'],
                    'margin': f"{m['margin_pct']}%",
                }
                for m in op['months']
            ]
            m_summary = {
                'month': 'الإجمالي',
                'coll': t['collections'],
                'vp': t['vendor_payments'],
                'exp': t['expenses'],
                'pd': t['payroll_disbursements'],
                'net': t['cash_surplus'],
                'margin': f"{t['margin_pct']}%",
            }
            sections = [
                {
                    'kind': 'kpi_grid',
                    'title': 'ملخص قائمة الدخل التشغيلية (الأساس النقدي)',
                    'cols': 4,
                    'cards': [
                        {'label': 'تحصيلات العملاء (+)', 'value': t['collections'], 'format': 'money', 'tone': 'emerald'},
                        {'label': 'مدفوعات الموردين (−)', 'value': t['vendor_payments'], 'format': 'money', 'tone': 'amber'},
                        {'label': 'المصروفات التشغيلية المدفوعة (−)', 'value': t['expenses'], 'format': 'money', 'tone': 'rose'},
                        {'label': 'صافي الفائض النقدي التشغيلي', 'value': t['cash_surplus'], 'format': 'money', 'tone': 'emerald' if t['cash_surplus'] >= Decimal('0.00') else 'rose'},
                    ],
                },
                {
                    'kind': 'table',
                    'title': 'التفصيل الشهري للتدفقات التشغيلية',
                    'columns': m_cols,
                    'rows': m_rows,
                    'summary_row': m_summary,
                },
            ]
            if op['category_breakdown']:
                cat_cols = [
                    {'header': 'بند المصروف', 'key': 'label', 'pdf_weight': 2.5, 'align': 'right'},
                    {'header': 'العدد', 'key': 'count', 'pdf_weight': 0.8, 'align': 'center'},
                    {'header': 'المبلغ (ج.م)', 'key': 'amount', 'pdf_weight': 1.4, 'align': 'center', 'format': 'money'},
                    {'header': 'النسبة %', 'key': 'pct', 'pdf_weight': 1.0, 'align': 'center'},
                ]
                cat_rows = [
                    {'label': c['label'], 'count': c['count'], 'amount': c['amount'], 'pct': f"{c['pct']}%"}
                    for c in op['category_breakdown']
                ]
                sections.append({
                    'kind': 'table',
                    'title': 'توزيع المصروفات التشغيلية المدفوعة حسب البنود',
                    'columns': cat_cols,
                    'rows': cat_rows,
                    'summary_row': {
                        'label': 'إجمالي المصروفات المحددة',
                        'count': t['expenses_count'],
                        'amount': t['expenses'],
                        'pct': '100.0%' if t['expenses'] > Decimal('0.00') else '0.0%',
                    },
                })
            payload = {
                'title': 'قائمة الدخل التشغيلية (الأساس النقدي الفعلي)',
                'subtitle': 'التحصيلات − مدفوعات الموردين − المصروفات المدفوعة − صرف المرتبات (منفصلة عن قائمة الأستاذ العام GL / WAC)',
                'period_label': f"{start_date} إلى {end_date}",
                'filter_summary': ' | '.join(op['reconciliation']['warnings']) if op['reconciliation']['warnings'] else '',
                'sections': sections,
            }
            pdf_bytes, _ = render_report_payload_to_pdf(payload, user=request.user)
            return pdf_http_response(request, pdf_bytes, filename=f"WEA_Operational_Cash_Statement_{start_date}_{end_date}.pdf")

        headers = [
            'الشهر', 'تحصيلات العملاء (+)', 'مدفوعات الموردين (−)',
            'المصروفات التشغيلية المدفوعة (−)', 'صرف المرتبات النقدية (−)',
            'إجمالي التدفقات الخارجة', 'صافي الفائض النقدي التشغيلي', 'الهامش %',
        ]
        rows = [
            [
                m['month_label'], float(m['collections']), float(m['vendor_payments']),
                float(m['expenses']), float(m['payroll_disbursements']),
                float(m['total_outflows']), float(m['cash_surplus']), float(m['margin_pct']),
            ]
            for m in op['months']
        ] + [[
            'الإجمالي', float(t['collections']), float(t['vendor_payments']),
            float(t['expenses']), float(t['payroll_disbursements']),
            float(t['total_outflows']), float(t['cash_surplus']), float(t['margin_pct']),
        ]]
        return _export_excel_rows(
            filename=f"WEA_Operational_Cash_Statement_{start_date}_{end_date}",
            headers=headers,
            rows=rows,
            title=f"قائمة الدخل التشغيلية النقدية ({start_date} إلى {end_date})",
            user=request.user,
        )

    if tab == 'trial_balance':
        tb = FinancialReportingService.get_trial_balance(start_date, end_date)
        if fmt == 'pdf':
            cols = [
                {'header': 'الكود', 'key': 'code', 'pdf_weight': 0.8, 'align': 'center'},
                {'header': 'الحساب', 'key': 'name', 'pdf_weight': 2.2, 'align': 'right'},
                {'header': 'افتتاحي مدين', 'key': 'open_dr', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'افتتاحي دائن', 'key': 'open_cr', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'حركة مدين', 'key': 'mov_dr', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'حركة دائن', 'key': 'mov_cr', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'ختامي مدين', 'key': 'close_dr', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'ختامي دائن', 'key': 'close_cr', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
            ]
            pdf_rows = [
                {
                    'code': r['account'].code, 'name': r['account'].name,
                    'open_dr': r['open_dr'], 'open_cr': r['open_cr'],
                    'mov_dr': r['mov_dr'], 'mov_cr': r['mov_cr'],
                    'close_dr': r['close_dr'], 'close_cr': r['close_cr'],
                }
                for r in tb['rows']
            ]
            totals = tb.get('totals') or {}
            summary_row = {
                'code': '', 'name': 'الإجمالي',
                'open_dr': totals.get('open_dr', sum((r['open_dr'] for r in tb['rows']), Decimal('0.00'))),
                'open_cr': totals.get('open_cr', sum((r['open_cr'] for r in tb['rows']), Decimal('0.00'))),
                'mov_dr': totals.get('mov_dr', sum((r['mov_dr'] for r in tb['rows']), Decimal('0.00'))),
                'mov_cr': totals.get('mov_cr', sum((r['mov_cr'] for r in tb['rows']), Decimal('0.00'))),
                'close_dr': totals.get('close_dr', sum((r['close_dr'] for r in tb['rows']), Decimal('0.00'))),
                'close_cr': totals.get('close_cr', sum((r['close_cr'] for r in tb['rows']), Decimal('0.00'))),
            }
            payload = {
                'title': 'ميزان المراجعة (Trial Balance)',
                'subtitle': 'محسوب مباشرة من قيود الأستاذ العام المرحلة',
                'period_label': f"{start_date.isoformat()} ← {end_date.isoformat()}",
                'sections': [{'kind': 'table', 'title': 'تفصيل أرصدة الحسابات', 'columns': cols, 'rows': pdf_rows, 'summary_row': summary_row}],
            }
            pdf_bytes, _ = render_report_payload_to_pdf(payload, user=request.user)
            return pdf_http_response(request, pdf_bytes, filename=f"WEA_TrialBalance_{start_date}_{end_date}.pdf")
        headers = ['كود الحساب', 'اسم الحساب', 'افتتاحي مدين', 'افتتاحي دائن', 'حركة مدين', 'حركة دائن', 'ختامي مدين', 'ختامي دائن']
        rows = [
            [
                r['account'].code, r['account'].name,
                float(r['open_dr']), float(r['open_cr']),
                float(r['mov_dr']), float(r['mov_cr']),
                float(r['close_dr']), float(r['close_cr']),
            ]
            for r in tb['rows']
        ]
        return _export_excel_rows(
            filename=f"WEA_TrialBalance_{start_date}_{end_date}",
            headers=headers, rows=rows, title="ميزان المراجعة", user=request.user,
        )
    elif tab == 'balance_sheet':
        bs = FinancialReportingService.get_balance_sheet(end_date)
        if fmt == 'pdf':
            cols = [
                {'header': 'التصنيف', 'key': 'cat', 'pdf_weight': 1.1, 'align': 'right'},
                {'header': 'كود الحساب', 'key': 'code', 'pdf_weight': 0.9, 'align': 'center'},
                {'header': 'اسم الحساب', 'key': 'name', 'pdf_weight': 2.5, 'align': 'right'},
                {'header': 'الرصيد (ج.م)', 'key': 'balance', 'pdf_weight': 1.3, 'align': 'center', 'format': 'money'},
            ]
            pdf_rows = (
                [{'cat': 'أصول', 'code': r['code'], 'name': r['name'], 'balance': r['balance']} for r in bs['assets']]
                + [{'cat': 'التزامات', 'code': r['code'], 'name': r['name'], 'balance': r['balance']} for r in bs['liabilities']]
                + [{'cat': 'حقوق ملكية', 'code': r['code'], 'name': r['name'], 'balance': r['balance']} for r in bs['equity']]
                + [{'cat': 'حقوق ملكية', 'code': '-', 'name': 'صافي ربح/خسارة الفترة', 'balance': bs['current_net_income']}]
            )
            payload = {
                'title': 'الميزانية العمومية (Balance Sheet)',
                'subtitle': 'المركز المالي كما في تاريخ التقرير',
                'period_label': f"حتى {end_date.isoformat()}",
                'sections': [
                    {
                        'kind': 'kpi_grid',
                        'title': 'ملخص المركز المالي',
                        'cols': 3,
                        'cards': [
                            {'label': 'إجمالي الأصول', 'value': bs.get('total_assets', Decimal('0.00')), 'format': 'money', 'tone': 'emerald'},
                            {'label': 'إجمالي الالتزامات', 'value': bs.get('total_liabilities', Decimal('0.00')), 'format': 'money', 'tone': 'rose'},
                            {'label': 'إجمالي حقوق الملكية', 'value': bs.get('total_equity_with_income', bs.get('total_equity', Decimal('0.00'))), 'format': 'money', 'tone': 'indigo'},
                        ],
                    },
                    {'kind': 'table', 'title': 'بنود الميزانية العمومية', 'columns': cols, 'rows': pdf_rows},
                ],
            }
            pdf_bytes, _ = render_report_payload_to_pdf(payload, user=request.user)
            return pdf_http_response(request, pdf_bytes, filename=f"WEA_BalanceSheet_{end_date}.pdf")
        headers = ['التصنيف', 'كود الحساب', 'اسم الحساب', 'الرصيد (ج.م)']
        rows = (
            [['أصول', r['code'], r['name'], float(r['balance'])] for r in bs['assets']]
            + [['التزامات', r['code'], r['name'], float(r['balance'])] for r in bs['liabilities']]
            + [['حقوق ملكية', r['code'], r['name'], float(r['balance'])] for r in bs['equity']]
            + [['حقوق ملكية', '-', 'صافي ربح/خسارة الفترة', float(bs['current_net_income'])]]
        )
        return _export_excel_rows(
            filename=f"WEA_BalanceSheet_{end_date}",
            headers=headers, rows=rows, title="الميزانية العمومية", user=request.user,
        )
    elif tab == 'cash_flow':
        cf = FinancialReportingService.get_cash_flow(start_date, end_date)
        source_labels = dict(JournalEntry.SOURCE_TYPES)
        if fmt == 'pdf':
            cols = [
                {'header': 'مصدر التدفق', 'key': 'src', 'pdf_weight': 2.2, 'align': 'right'},
                {'header': 'التدفقات الداخلة (ج.م)', 'key': 'inflow', 'pdf_weight': 1.2, 'align': 'center', 'format': 'money'},
                {'header': 'التدفقات الخارجة (ج.م)', 'key': 'outflow', 'pdf_weight': 1.2, 'align': 'center', 'format': 'money'},
                {'header': 'صافي التدفق (ج.م)', 'key': 'net', 'pdf_weight': 1.2, 'align': 'center', 'format': 'money'},
            ]
            pdf_rows = [
                {'src': source_labels.get(b['source_type'], b['source_type']), 'inflow': b['inflow'], 'outflow': b['outflow'], 'net': b['net']}
                for b in cf['breakdown']
            ]
            payload = {
                'title': 'قائمة التدفقات النقدية (Cash Flow)',
                'subtitle': 'حركة النقدية والخزائن من الأستاذ العام',
                'period_label': f"{start_date.isoformat()} ← {end_date.isoformat()}",
                'sections': [
                    {
                        'kind': 'kpi_grid',
                        'title': 'ملخص النقدية',
                        'cols': 4,
                        'cards': [
                            {'label': 'الرصيد الافتتاحي', 'value': cf['opening_cash'], 'format': 'money', 'tone': 'slate'},
                            {'label': 'إجمالي الداخل', 'value': cf['total_inflows'], 'format': 'money', 'tone': 'emerald'},
                            {'label': 'إجمالي الخارج', 'value': cf['total_outflows'], 'format': 'money', 'tone': 'rose'},
                            {'label': 'الرصيد الختامي', 'value': cf['closing_cash'], 'format': 'money', 'tone': 'teal'},
                        ],
                    },
                    {'kind': 'table', 'title': 'تحليل التدفقات حسب المصدر', 'columns': cols, 'rows': pdf_rows},
                ],
            }
            pdf_bytes, _ = render_report_payload_to_pdf(payload, user=request.user)
            return pdf_http_response(request, pdf_bytes, filename=f"WEA_CashFlow_{start_date}_{end_date}.pdf")
        headers = ['مصدر التدفق', 'التدفقات الداخلة (ج.م)', 'التدفقات الخارجة (ج.م)', 'صافي التدفق (ج.م)']
        rows = [
            ['رصيد النقدية الافتتاحي', float(cf['opening_cash']), 0.0, float(cf['opening_cash'])]
        ] + [
            [source_labels.get(b['source_type'], b['source_type']), float(b['inflow']), float(b['outflow']), float(b['net'])]
            for b in cf['breakdown']
        ] + [
            ['رصيد النقدية الختامي', float(cf['total_inflows']), float(cf['total_outflows']), float(cf['closing_cash'])]
        ]
        return _export_excel_rows(
            filename=f"WEA_CashFlow_{start_date}_{end_date}",
            headers=headers, rows=rows, title="قائمة التدفقات النقدية", user=request.user,
        )
    elif tab == 'reconciliation':
        rec = FinancialReportingService.get_subledger_reconciliation()
        if fmt == 'pdf':
            cols = [
                {'header': 'حساب المراقبة', 'key': 'label', 'pdf_weight': 2.0, 'align': 'right'},
                {'header': 'رصيد الأستاذ العام', 'key': 'gl', 'pdf_weight': 1.3, 'align': 'center', 'format': 'money'},
                {'header': 'رصيد الأستاذ المساعد', 'key': 'sub', 'pdf_weight': 1.3, 'align': 'center', 'format': 'money'},
                {'header': 'الفرق', 'key': 'var', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'الحالة', 'key': 'status', 'pdf_weight': 1.0, 'align': 'center'},
            ]
            pdf_rows = [
                {'label': r['label'], 'gl': r['gl_balance'], 'sub': r['subledger_balance'], 'var': r['variance'], 'status': 'متطابق' if r['is_matched'] else 'يوجد فرق'}
                for r in rec
            ]
            payload = {
                'title': 'تقرير مطابقة الأستاذ العام بالأستاذ المساعد',
                'subtitle': 'التحقق من تطابق حسابات المراقبة مع الخزائن والعملاء والموردين والمخزون',
                'period_label': f"بتاريخ {today.isoformat()}",
                'sections': [{'kind': 'table', 'title': 'نتائج المطابقة', 'columns': cols, 'rows': pdf_rows}],
            }
            pdf_bytes, _ = render_report_payload_to_pdf(payload, user=request.user)
            return pdf_http_response(request, pdf_bytes, filename=f"WEA_Subledger_Reconciliation_{today}.pdf")
        headers = ['حساب المراقبة', 'رصيد الأستاذ العام', 'رصيد الأستاذ المساعد', 'الفرق', 'الحالة']
        rows = [
            [r['label'], float(r['gl_balance']), float(r['subledger_balance']), float(r['variance']), 'متطابق' if r['is_matched'] else 'يوجد فرق']
            for r in rec
        ]
        return _export_excel_rows(
            filename=f"WEA_Subledger_Reconciliation_{today}",
            headers=headers, rows=rows, title="مطابقة الأستاذ العام بالمساعد", user=request.user,
        )
    elif tab in ('annual_summary', 'pnl'):
        pnl_categories = FinancialReportingService.get_pnl_expense_categories()
        valid_cat_ids = {et.id for et in pnl_categories}
        selected_category_ids = [
            int(c) for c in request.GET.getlist('categories')
            if str(c).strip().isdigit() and int(c) in valid_cat_ids
        ]
        pnl = FinancialReportingService.get_monthly_pnl(
            year, category_ids=selected_category_ids or None
        )
        auto_notice = pnl.get('effective_notice') or pnl.get('auto_post_notice') or ''
        subtitle_txt = 'محسوبة من قيود الأستاذ العام المرحلة على أساس الاستحقاق'
        if auto_notice:
            subtitle_txt = f"{subtitle_txt} — {auto_notice}"
        if fmt == 'pdf':
            cols = [
                {'header': 'الشهر', 'key': 'month', 'pdf_weight': 1.0, 'align': 'right'},
                {'header': 'إيرادات المبيعات', 'key': 'sales_rev', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'مرتجعات المبيعات', 'key': 'sales_ret', 'pdf_weight': 1.0, 'align': 'center', 'format': 'money'},
                {'header': 'إيرادات أخرى', 'key': 'other_rev', 'pdf_weight': 1.0, 'align': 'center', 'format': 'money'},
                {'header': 'صافي الإيرادات', 'key': 'rev', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'تكلفة البضاعة', 'key': 'cogs', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'مجمل الربح', 'key': 'gp', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'المصروفات التشغيلية', 'key': 'exp', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'صافي الربح', 'key': 'net', 'pdf_weight': 1.1, 'align': 'center', 'format': 'money'},
                {'header': 'الهامش %', 'key': 'margin', 'pdf_weight': 0.75, 'align': 'center'},
            ]
            pdf_rows = [
                {
                    'month': m['month_name'],
                    'sales_rev': m['sales_revenue'],
                    'sales_ret': m['sales_returns'],
                    'other_rev': m['other_revenue'],
                    'rev': m['net_revenue'],
                    'cogs': m['cogs'],
                    'gp': m['gross_profit'],
                    'exp': m['total_expenses'],
                    'net': m['net_profit'],
                    'margin': f"{m['margin_pct']}%",
                }
                for m in pnl['months']
            ]
            summary_row = {
                'month': f"إجمالي {year}",
                'sales_rev': pnl['ytd']['sales_revenue'],
                'sales_ret': pnl['ytd']['sales_returns'],
                'other_rev': pnl['ytd']['other_revenue'],
                'rev': pnl['ytd']['net_revenue'],
                'cogs': pnl['ytd']['cogs'],
                'gp': pnl['ytd']['gross_profit'],
                'exp': pnl['ytd']['total_expenses'],
                'net': pnl['ytd']['net_profit'],
                'margin': f"{pnl['ytd']['margin_pct']}%",
            }
            sections = [
                {
                    'kind': 'kpi_grid',
                    'title': f"ملخص الأداء المالي لعام {year}",
                    'cols': 4,
                    'cards': [
                        {'label': 'إجمالي إيرادات المبيعات', 'value': pnl['ytd']['sales_revenue'], 'format': 'money', 'tone': 'slate'},
                        {'label': 'صافي الإيرادات', 'value': pnl['ytd']['net_revenue'], 'format': 'money', 'tone': 'indigo'},
                        {'label': 'مجمل الربح', 'value': pnl['ytd']['gross_profit'], 'format': 'money', 'tone': 'teal'},
                        {'label': 'صافي الربح', 'value': pnl['ytd']['net_profit'], 'format': 'money', 'tone': 'emerald' if pnl['ytd']['net_profit'] >= Decimal('0.00') else 'rose'},
                    ],
                },
            ]
            if tab == 'pnl':
                cat_cols = [
                    {'header': 'بند المصروف (إعدادات المحاسبة)', 'key': 'label', 'pdf_weight': 2.5, 'align': 'right'},
                    {'header': f'الإجمالي السنوي {year} (ج.م)', 'key': 'amount', 'pdf_weight': 1.4, 'align': 'center', 'format': 'money'},
                    {'header': 'النسبة من المصروفات %', 'key': 'pct', 'pdf_weight': 1.1, 'align': 'center'},
                ]
                cat_rows = [
                    {'label': cell['label'], 'amount': cell['amount'], 'pct': f"{cell['pct']}%"}
                    for cell in pnl['ytd']['category_cells']
                ]
                is_filtered_cats = bool(selected_category_ids)
                cat_total_val = pnl['ytd']['selected_categories_total'] if is_filtered_cats else pnl['ytd']['total_expenses']
                cat_pct_val = (
                    f"{(cat_total_val / pnl['ytd']['total_expenses'] * Decimal('100')):.1f}%"
                    if (is_filtered_cats and pnl['ytd']['total_expenses'] > Decimal('0.00'))
                    else ('100.0%' if cat_total_val > Decimal('0.00') else '0.0%')
                )
                cat_summary = {
                    'label': 'إجمالي الفئات المحددة' if is_filtered_cats else 'إجمالي المصروفات',
                    'amount': cat_total_val,
                    'pct': cat_pct_val,
                }
                sections.append({
                    'kind': 'table',
                    'title': 'توزيع المصروفات حسب البنود المفعّلة في الإعدادات',
                    'columns': cat_cols,
                    'rows': cat_rows,
                    'summary_row': cat_summary,
                })
            sections.append({
                'kind': 'table',
                'title': 'التفصيل الشهري للإيرادات والتكلفة والمصروفات',
                'columns': cols,
                'rows': pdf_rows,
                'summary_row': summary_row,
            })
            payload = {
                'title': f"قائمة الدخل والأرباح والخسائر ({year})",
                'subtitle': subtitle_txt,
                'period_label': f"السنة المالية {year}",
                'filter_summary': auto_notice,
                'sections': sections,
            }
            pdf_bytes, _ = render_report_payload_to_pdf(payload, user=request.user)
            return pdf_http_response(request, pdf_bytes, filename=f"WEA_IncomeStatement_{year}.pdf")
        if tab == 'annual_summary':
            headers = [
                'الشهر', 'إيرادات المبيعات (ج.م)', 'مرتجعات المبيعات (ج.م)', 'إيرادات أخرى (ج.م)',
                'صافي الإيرادات (ج.م)', 'تكلفة البضاعة (ج.م)', 'مجمل الربح (ج.م)',
                'المصروفات التشغيلية (ج.م)', 'صافي الربح (ج.م)', 'هامش الربح %',
            ]
            rows = [
                [
                    m['month_name'], float(m['sales_revenue']), float(m['sales_returns']),
                    float(m['other_revenue']), float(m['net_revenue']), float(m['cogs']),
                    float(m['gross_profit']), float(m['total_expenses']), float(m['net_profit']),
                    float(m['margin_pct']),
                ]
                for m in pnl['months']
            ] + [[
                f"إجمالي {year}",
                float(pnl['ytd']['sales_revenue']),
                float(pnl['ytd']['sales_returns']),
                float(pnl['ytd']['other_revenue']),
                float(pnl['ytd']['net_revenue']),
                float(pnl['ytd']['cogs']),
                float(pnl['ytd']['gross_profit']),
                float(pnl['ytd']['total_expenses']),
                float(pnl['ytd']['net_profit']),
                float(pnl['ytd']['margin_pct']),
            ]]
            excel_title = f"ملخص الإيرادات والمصروفات السنوي {year}"
            if auto_notice:
                notice_row = [''] * len(headers)
                notice_row[0] = auto_notice
                rows.append(notice_row)
            return _export_excel_rows(
                filename=f"WEA_Annual_Summary_{year}",
                headers=headers, rows=rows, title=excel_title, user=request.user,
            )
        headers = [
            'الشهر', 'من', 'إلى',
            'إيرادات المبيعات', 'مرتجعات المبيعات', 'إيرادات أخرى',
            'صافي الإيرادات', 'تكلفة البضاعة', 'مجمل الربح',
        ]
        for _, ar_lbl, _ in pnl['workbook_categories']:
            headers.extend([ar_lbl, f'% {ar_lbl}'])
        headers.extend(['إجمالي المصروفات', '% المصروفات/الإيراد', 'صافي الربح', 'هامش الربح %'])
        rows = []
        for m in pnl['months']:
            r = [
                m['month_name'], str(m['start_date']), str(m['end_date']),
                float(m['sales_revenue']), float(m['sales_returns']), float(m['other_revenue']),
                float(m['net_revenue']), float(m['cogs']), float(m['gross_profit']),
            ]
            for c in m['category_cells']:
                r.extend([float(c['amount']), float(c['pct'])])
            r.extend([
                float(m['total_expenses']), float(m['expense_to_revenue_pct']),
                float(m['net_profit']), float(m['margin_pct']),
            ])
            rows.append(r)
        ytd_r = [
            f"إجمالي {year}", f"{year}-01-01", f"{year}-12-31",
            float(pnl['ytd']['sales_revenue']), float(pnl['ytd']['sales_returns']), float(pnl['ytd']['other_revenue']),
            float(pnl['ytd']['net_revenue']), float(pnl['ytd']['cogs']), float(pnl['ytd']['gross_profit']),
        ]
        for c in pnl['ytd']['category_cells']:
            ytd_r.extend([float(c['amount']), float(c['pct'])])
        ytd_r.extend([
            float(pnl['ytd']['total_expenses']), float(pnl['ytd']['expense_to_revenue_pct']),
            float(pnl['ytd']['net_profit']), float(pnl['ytd']['margin_pct']),
        ])
        rows.append(ytd_r)
        if auto_notice:
            notice_row = [''] * len(headers)
            notice_row[0] = auto_notice
            rows.append(notice_row)
        return _export_excel_rows(
            filename=f"WEA_Detailed_Monthly_PnL_{year}",
            headers=headers, rows=rows, title=f"تفصيلي الإيرادات والمصروفات {year}", user=request.user,
        )

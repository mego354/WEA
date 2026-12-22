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
    exp_aggs = qs.aggregate(
        total_posted=Sum('amount', filter=Q(status='posted')),
        total_posted_supplier=Sum('amount', filter=Q(status='posted', supplier__isnull=False)),
        total_posted_customer=Sum('amount', filter=Q(status='posted', customer__isnull=False)),
        total_posted_general=Sum('amount', filter=Q(status='posted', supplier__isnull=True, customer__isnull=True)),
        total_pending=Sum('amount', filter=Q(status='pending_approval')),
    )
    total_posted = exp_aggs['total_posted'] or Decimal('0.00')
    total_posted_supplier = exp_aggs['total_posted_supplier'] or Decimal('0.00')
    total_posted_customer = exp_aggs['total_posted_customer'] or Decimal('0.00')
    total_posted_general = exp_aggs['total_posted_general'] or Decimal('0.00')
    total_pending = exp_aggs['total_pending'] or Decimal('0.00')
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    page_ids = [v.pk for v in page_obj.object_list]
    manageable_ids = set(
        get_scoped_queryset(ExpenseVoucher.objects.filter(pk__in=page_ids), request.user, 'expensevoucher', 'manage')
        .values_list('pk', flat=True)
    ) if page_ids else set()
    ctx = {
        'expense_types': ExpenseType.objects.filter(is_active=True).order_by('display_order', 'id'),
        'page_obj': page_obj,
        'manageable_ids': manageable_ids,
        'total_posted': total_posted,
        'total_posted_supplier': total_posted_supplier,
        'total_posted_customer': total_posted_customer,
        'total_posted_general': total_posted_general,
        'total_pending': total_pending,
        'status_choices': ExpenseVoucher.STATUS_CHOICES,
        'payment_modes': ExpenseVoucher.PAYMENT_MODES,
        'can_create': has_perm_or_admin(request.user, 'accounting:expenses/create'),
        'can_edit': has_perm_or_admin(request.user, ['accounting:expenses/edit', 'accounting:expenses/create']),
        'can_approve': has_perm_or_admin(request.user, 'accounting:expenses/approve'),
        'can_reverse': has_perm_or_admin(request.user, 'accounting:expenses/reverse'),
        'can_delete': has_perm_or_admin(request.user, ['accounting:expenses/delete', 'accounting:expenses/reverse']),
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


@require_permission(['accounting:expenses/edit', 'accounting:expenses/create'])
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
@require_permission(['accounting:expenses/delete', 'accounting:expenses/reverse'])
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
    start_dt, end_dt, date_preset, start_str, end_str = resolve_date_range(request, default_preset='all_time')
    reason = request.GET.get('reason', '').strip()
    search = request.GET.get('search', '').strip()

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

    extra_chips = []
    if reason:
        extra_chips.append({'label': 'نوع المستند', 'value': dict(VendorTransaction.REASONS).get(reason, reason), 'param': 'reason', 'remove_value': ''})
    active_filters = build_active_filters(
        search=search,
        date_preset=date_preset or '',
        default_date_preset='all_time',
        start_str=start_str or '',
        end_str=end_str or '',
        start_param='start_date',
        end_param='end_date',
        extra_chips=extra_chips,
    )

    return render(request, 'accounting/supplier_statement.html', {
        'stmt': stmt,
        'suppliers': suppliers,
        'reason_choices': VendorTransaction.REASONS,
        'selected_reason': reason,
        'date_preset': date_preset or 'all_time',
        'start_date': start_str or '',
        'end_date': end_str or '',
        'search': search,
        'active_filters': active_filters,
        'can_export': (
            has_perm_or_admin(request.user, 'accounting:reports/export')
            or has_perm_or_admin(request.user, 'treasury:vendors/accounting_export')
        ),
    })


def _build_statements_redirect_qs(request, include_format=False):
    """Build an explicit allowlisted query string when redirecting legacy /finance/statements/ to /finance/dashboard/."""
    from urllib.parse import urlencode

    pairs = []
    preset = (request.GET.get('preset') or '').strip()
    if preset:
        pairs.append(('preset', 'quarter' if preset == 'this_quarter' else preset))
    for k in ('start_date', 'end_date', 'date_from', 'date_to', 'search'):
        v = (request.GET.get(k) or '').strip()
        if v:
            pairs.append((k, v))
    for k in ('vault', 'responsible_user', 'main_area', 'brick', 'expense_type'):
        for v in request.GET.getlist(k):
            v = (v or '').strip()
            if v:
                pairs.append((k, v))
    for cid in request.GET.getlist('categories'):
        cid = (cid or '').strip()
        if cid.isdigit():
            pairs.append(('expense_type', cid))
    if include_format:
        fmt = (request.GET.get('format') or '').strip().lower()
        if fmt in ('excel', 'pdf'):
            pairs.append(('format', fmt))
    return urlencode(pairs)


@require_permission(['accounting:reports/view', 'accounting:dashboard/view'])
def accounting_statements(request):
    """Legacy /finance/statements/ compatibility redirect to the Consolidated Finance Dashboard."""
    from django.urls import reverse
    qs = _build_statements_redirect_qs(request, include_format=False)
    target = reverse('accounting_dashboard')
    return redirect(f'{target}?{qs}' if qs else target)


@require_permission(['accounting:reports/export', 'accounting:dashboard/export'])
def accounting_statements_export(request):
    """Legacy /finance/statements/export/ compatibility redirect to Consolidated Finance Dashboard export."""
    from django.core.exceptions import PermissionDenied
    from django.urls import reverse
    if not (
        has_perm_or_admin(request.user, 'accounting:reports/view')
        or has_perm_or_admin(request.user, 'accounting:dashboard/view')
    ):
        raise PermissionDenied("تصدير التقارير المالية يتطلب صلاحية عرض لوحة المعلومات أو التقارير المالية.")
    qs = _build_statements_redirect_qs(request, include_format=True)
    target = reverse('accounting_dashboard_export')
    return redirect(f'{target}?{qs}' if qs else target)

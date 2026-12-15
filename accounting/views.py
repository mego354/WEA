from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q, Sum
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
from accounting.models import (
    ExpenseVoucher,
    JournalEntry,
    VendorBill,
)
from accounting.posting_service import (
    AccountingSeedService,
)
from accounting.services import (
    ExpenseService,
    VendorBillService,
)
from accounting.reporting_service import FinancialReportingService
from master_data.excel_utils import export_to_excel_response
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
    brick_id = request.GET.get('brick', '').strip()
    resp_id = request.GET.get('responsible_user', '').strip()
    start_str = request.GET.get('start_date', '').strip()
    end_str = request.GET.get('end_date', '').strip()
    search = request.GET.get('search', '').strip()
    if expense_type_id:
        qs = qs.filter(expense_type_id=expense_type_id)
    if status:
        qs = qs.filter(status=status)
    if payment_mode:
        qs = qs.filter(payment_mode=payment_mode)
    if vault_id:
        qs = qs.filter(vault_id=vault_id)
    if brick_id.isdigit():
        qs = qs.filter(brick_id=int(brick_id))
    if resp_id.isdigit():
        qs = qs.filter(responsible_user_id=int(resp_id))
    if start_str:
        try:
            qs = qs.filter(expense_date__gte=date.fromisoformat(start_str))
        except ValueError:
            pass
    if end_str:
        try:
            qs = qs.filter(expense_date__lte=date.fromisoformat(end_str))
        except ValueError:
            pass
    if search:
        qs = qs.filter(Q(voucher_number__icontains=search) | Q(description__icontains=search) | Q(reference_number__icontains=search))
    return qs, {
        'selected_expense_type': expense_type_id,
        'selected_status': status,
        'selected_payment_mode': payment_mode,
        'selected_vault': vault_id,
        'selected_brick': brick_id,
        'selected_responsible_user': resp_id,
        'start_date': start_str,
        'end_date': end_str,
        'search': search,
    }


@require_permission(['accounting:expenses/list', 'accounting:vendor_bills/list'])
def expenses_list(request):
    AccountingSeedService.ensure_chart_of_accounts()
    can_view_expenses = has_perm_or_admin(request.user, 'accounting:expenses/list')
    can_view_bills = has_perm_or_admin(request.user, 'accounting:vendor_bills/list')

    req_tab = request.GET.get('tab', '').strip()
    if req_tab == 'vendor_bills':
        if not can_view_bills:
            raise PermissionDenied("ليس لديك صلاحية عرض فواتير خدمات الموردين.")
        active_tab = 'vendor_bills'
    elif req_tab == 'expenses':
        if not can_view_expenses:
            raise PermissionDenied("ليس لديك صلاحية عرض المصروفات التشغيلية.")
        active_tab = 'expenses'
    else:
        active_tab = 'expenses' if can_view_expenses else 'vendor_bills'

    ctx = {
        'active_tab': active_tab,
        'can_view_expenses': can_view_expenses,
        'can_view_bills': can_view_bills,
        'expense_types': ExpenseType.objects.filter(is_active=True).order_by('display_order', 'id'),
    }

    if active_tab == 'vendor_bills':
        vb_qs = get_scoped_queryset(
            VendorBill.objects.select_related('supplier', 'expense_type', 'gl_account', 'journal_entry', 'created_by'),
            request.user, 'vendorbill', 'view'
        )
        supplier_id = request.GET.get('supplier', '').strip()
        status = request.GET.get('status', '').strip()
        et_id = request.GET.get('expense_type', '').strip()
        start_str = request.GET.get('start_date', '').strip()
        end_str = request.GET.get('end_date', '').strip()
        search = request.GET.get('search', '').strip()
        if supplier_id:
            vb_qs = vb_qs.filter(supplier_id=supplier_id)
        if status:
            vb_qs = vb_qs.filter(status=status)
        if et_id:
            vb_qs = vb_qs.filter(expense_type_id=et_id)
        if start_str:
            try:
                vb_qs = vb_qs.filter(bill_date__gte=date.fromisoformat(start_str))
            except ValueError:
                pass
        if end_str:
            try:
                vb_qs = vb_qs.filter(bill_date__lte=date.fromisoformat(end_str))
            except ValueError:
                pass
        if search:
            vb_qs = vb_qs.filter(
                Q(bill_number__icontains=search)
                | Q(supplier__name__icontains=search)
                | Q(supplier_invoice_ref__icontains=search)
                | Q(description__icontains=search)
            )
        paginator, page_obj = paginate_queryset(request, vb_qs, default_per_page=25)
        total_posted = vb_qs.filter(status='posted').aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
        suppliers = ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases', 'view')
        ctx.update({
            'page_obj': page_obj,
            'total_posted': total_posted,
            'suppliers': suppliers,
            'status_choices': VendorBill.STATUS_CHOICES,
            'selected_supplier': supplier_id,
            'selected_status': status,
            'selected_expense_type': et_id,
            'start_date': start_str,
            'end_date': end_str,
            'search': search,
            'can_create_bill': has_perm_or_admin(request.user, 'accounting:vendor_bills/create'),
            'can_reverse_bill': has_perm_or_admin(request.user, 'accounting:vendor_bills/reverse'),
            'can_export': has_perm_or_admin(request.user, 'accounting:expenses/export') or has_perm_or_admin(request.user, 'accounting:reports/export'),
        })
    else:
        qs = get_scoped_queryset(
            ExpenseVoucher.objects.select_related('expense_type', 'gl_account', 'vault', 'supplier', 'area', 'brick', 'responsible_user', 'journal_entry', 'created_by'),
            request.user, 'expensevoucher', 'view'
        )
        qs, filter_ctx = _filter_expenses_queryset(request, qs)
        total_posted = qs.filter(status='posted').aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
        total_pending = qs.filter(status='pending_approval').aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
        paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
        vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'view')
        bricks = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts', 'view')
        responsible_users = ScopeResolutionService.get_scoped_choices(request.user, 'users', 'accounting', 'view')
        ctx.update({
            'page_obj': page_obj,
            'total_posted': total_posted,
            'total_pending': total_pending,
            'vaults': vaults,
            'bricks': bricks,
            'responsible_users': responsible_users,
            'status_choices': ExpenseVoucher.STATUS_CHOICES,
            'payment_modes': ExpenseVoucher.PAYMENT_MODES,
            'can_create': has_perm_or_admin(request.user, 'accounting:expenses/create'),
            'can_approve': has_perm_or_admin(request.user, 'accounting:expenses/approve'),
            'can_reverse': has_perm_or_admin(request.user, 'accounting:expenses/reverse'),
            'can_export': has_perm_or_admin(request.user, 'accounting:expenses/export'),
        })
        ctx.update(filter_ctx)
    return render(request, 'accounting/expenses_list.html', ctx)


@require_permission(['accounting:expenses/export', 'accounting:reports/export'])
def expenses_export(request):
    tab = request.GET.get('tab', 'expenses').strip()
    if tab == 'vendor_bills':
        if not has_perm_or_admin(request.user, 'accounting:vendor_bills/list'):
            raise PermissionDenied("ليس لديك صلاحية تصدير فواتير خدمات الموردين.")
        vb_qs = get_scoped_queryset(
            VendorBill.objects.select_related('supplier', 'expense_type', 'gl_account'),
            request.user, 'vendorbill', 'view'
        )
        if request.GET.get('supplier'):
            vb_qs = vb_qs.filter(supplier_id=request.GET.get('supplier'))
        if request.GET.get('status'):
            vb_qs = vb_qs.filter(status=request.GET.get('status'))
        if request.GET.get('expense_type'):
            vb_qs = vb_qs.filter(expense_type_id=request.GET.get('expense_type'))
        headers = ['رقم الفاتورة', 'تاريخ الفاتورة', 'المورد', 'مرجع فاتورة المورد', 'البند', 'البيان', 'القيمة (ج.م)', 'الحالة']
        rows = [
            [
                b.bill_number, str(b.bill_date), b.supplier.name, b.supplier_invoice_ref or '-',
                b.expense_type.name, b.description, float(b.amount), b.get_status_display(),
            ]
            for b in vb_qs
        ]
        return _export_excel_rows(
            headers=headers, rows=rows,
            filename=f"WEA_VendorBills_{timezone.localdate()}",
            title="فواتير خدمات الموردين",
            user=request.user,
        )

    if not has_perm_or_admin(request.user, 'accounting:expenses/export'):
        raise PermissionDenied("ليس لديك صلاحية تصدير المصروفات.")
    qs = get_scoped_queryset(
        ExpenseVoucher.objects.select_related('expense_type', 'gl_account', 'vault', 'supplier', 'area'),
        request.user, 'expensevoucher', 'view'
    )
    qs, _ = _filter_expenses_queryset(request, qs)
    headers = ['رقم السند', 'التاريخ', 'البند', 'الحساب المحاسبي', 'البيان', 'القيمة (ج.م)', 'السداد', 'الخزنة / البنك', 'الحالة']
    rows = [
        [
            v.voucher_number,
            str(v.expense_date),
            v.expense_type.name,
            f"{v.gl_account.code} - {v.gl_account.name}",
            v.description,
            float(v.amount),
            v.get_payment_mode_display(),
            v.vault.name if v.vault else 'مستحق',
            v.get_status_display(),
        ]
        for v in qs
    ]
    return _export_excel_rows(
        filename=f"WEA_Expenses_{timezone.localdate()}",
        headers=headers,
        rows=rows,
        title="سجل المصروفات التشغيلية",
        user=request.user,
    )


@require_permission('accounting:expenses/create')
def expense_create(request):
    AccountingSeedService.ensure_chart_of_accounts()
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', 'view')
    bricks = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts', 'view')
    responsible_users = ScopeResolutionService.get_scoped_choices(request.user, 'users', 'accounting', 'view')
    suppliers = ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases', 'view')
    expense_types = ExpenseType.objects.filter(is_active=True).select_related('gl_account').order_by('display_order', 'id')

    if request.method == 'POST':
        try:
            exp_date = date.fromisoformat(request.POST.get('expense_date') or str(timezone.localdate()))
            et = get_object_or_404(ExpenseType, pk=request.POST.get('expense_type'))
            amount = parse_decimal_input(request.POST.get('amount'), required=True)
            payment_mode = request.POST.get('payment_mode', 'paid_vault')
            payment_method = request.POST.get('payment_method', 'cash')
            vault = get_object_or_404(vaults, pk=request.POST.get('vault')) if payment_mode == 'paid_vault' and request.POST.get('vault') else None
            supplier = suppliers.filter(pk=request.POST.get('supplier')).first() if request.POST.get('supplier') else None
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
                area=area,
                brick=brick,
                responsible_user=resp_user,
                reference_number=request.POST.get('reference_number', ''),
                request=request,
            )
            for uploaded in request.FILES.getlist('attachments'):
                try:
                    store_attachment(voucher, uploaded, request.user)
                except ValidationError as att_exc:
                    messages.warning(request, f"تم حفظ السند ولكن تعذر رفع المرفق: {' '.join(att_exc.messages)}")
            messages.success(request, f"تم تسجيل سند المصروف {voucher.voucher_number} بنجاح.")
            return redirect('accounting_expenses_list')
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    return render(request, 'accounting/expense_create.html', {
        'voucher': None,
        'is_edit': False,
        'expense_types': expense_types,
        'vaults': vaults,
        'areas': areas,
        'bricks': bricks,
        'responsible_users': responsible_users,
        'suppliers': suppliers,
        'payment_modes': ExpenseVoucher.PAYMENT_MODES,
        'payment_methods': ExpenseVoucher.PAYMENT_METHODS,
        'today': timezone.localdate(),
    })


@require_permission('accounting:expenses/create')
def expense_edit(request, pk):
    scoped = get_scoped_queryset(ExpenseVoucher.objects.all(), request.user, 'expensevoucher', 'manage')
    voucher = get_object_or_404(scoped, pk=pk)
    if voucher.status not in ('draft', 'pending_approval'):
        messages.error(request, "لا يمكن تعديل سند مصروف مرحّل أو معكوس. استخدم العكس المحاسبي.")
        return redirect('accounting_expenses_list')

    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', 'view')
    bricks = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts', 'view')
    responsible_users = ScopeResolutionService.get_scoped_choices(request.user, 'users', 'accounting', 'view')
    suppliers = ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases', 'view')
    expense_types = ExpenseType.objects.filter(is_active=True).select_related('gl_account').order_by('display_order', 'id')

    if request.method == 'POST':
        try:
            exp_date = date.fromisoformat(request.POST.get('expense_date') or str(voucher.expense_date))
            et = get_object_or_404(ExpenseType, pk=request.POST.get('expense_type'))
            amount = parse_decimal_input(request.POST.get('amount'), required=True)
            payment_mode = request.POST.get('payment_mode', voucher.payment_mode)
            payment_method = request.POST.get('payment_method', voucher.payment_method)
            vault = get_object_or_404(vaults, pk=request.POST.get('vault')) if payment_mode == 'paid_vault' and request.POST.get('vault') else None
            supplier = suppliers.filter(pk=request.POST.get('supplier')).first() if request.POST.get('supplier') else None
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
                area=area,
                brick=brick,
                responsible_user=resp_user,
                reference_number=request.POST.get('reference_number', ''),
                request=request,
            )
            for uploaded in request.FILES.getlist('attachments'):
                try:
                    store_attachment(voucher, uploaded, request.user)
                except ValidationError as att_exc:
                    messages.warning(request, f"تم تحديث السند ولكن تعذر رفع المرفق: {' '.join(att_exc.messages)}")
            messages.success(request, f"تم تحديث طلب المصروف {voucher.voucher_number} بنجاح.")
            return redirect('accounting_expenses_list')
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    return render(request, 'accounting/expense_create.html', {
        'voucher': voucher,
        'is_edit': True,
        'expense_types': expense_types,
        'vaults': vaults,
        'areas': areas,
        'bricks': bricks,
        'responsible_users': responsible_users,
        'suppliers': suppliers,
        'payment_modes': ExpenseVoucher.PAYMENT_MODES,
        'payment_methods': ExpenseVoucher.PAYMENT_METHODS,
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
    scoped = get_scoped_queryset(ExpenseVoucher.objects.all(), request.user, 'expensevoucher', 'manage')
    voucher = get_object_or_404(scoped, pk=pk)
    try:
        ExpenseService.approve_expense(voucher, request.user, request=request)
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


@require_permission('accounting:vendor_bills/list')
def vendor_bills_legacy_redirect(request):
    """Compatibility redirect from legacy /finance/vendor-bills/ to merged Expenses tab."""
    return redirect(f"{reverse('accounting_expenses_list')}?tab=vendor_bills")


@require_permission(['accounting:vendor_bills/list', 'accounting:reports/view', 'treasury:vendors/view'])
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
            or has_perm_or_admin(request.user, 'treasury:vendors/export')
        ):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied("ليس لديك صلاحية التصدير.")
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
            or has_perm_or_admin(request.user, 'treasury:vendors/export')
        ),
    })


@require_permission('accounting:vendor_bills/create')
def vendor_bill_create(request):
    AccountingSeedService.ensure_chart_of_accounts()
    suppliers = ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases', 'view')
    expense_types = ExpenseType.objects.filter(is_active=True).select_related('gl_account').order_by('display_order', 'id')
    if request.method == 'POST':
        try:
            supplier = get_object_or_404(suppliers, pk=request.POST.get('supplier'))
            et = get_object_or_404(ExpenseType, pk=request.POST.get('expense_type'))
            amount = parse_decimal_input(request.POST.get('amount'), required=True)
            bill_date = date.fromisoformat(request.POST.get('bill_date') or str(timezone.localdate()))
            due_str = (request.POST.get('due_date') or '').strip()
            due_date = date.fromisoformat(due_str) if due_str else bill_date
            bill = VendorBillService.create_bill(
                supplier=supplier,
                expense_type=et,
                amount=amount,
                bill_date=bill_date,
                due_date=due_date,
                description=request.POST.get('description', ''),
                supplier_invoice_ref=request.POST.get('supplier_invoice_ref', ''),
                user=request.user,
                request=request,
            )
            messages.success(request, f"تم ترحيل فاتورة خدمات المورد {bill.bill_number} بنجاح وإضافتها لحساب المورد.")
            return redirect(f"{reverse('accounting_expenses_list')}?tab=vendor_bills")
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    return render(request, 'accounting/vendor_bill_create.html', {
        'suppliers': suppliers,
        'expense_types': expense_types,
        'today': timezone.localdate(),
    })


@require_POST
@require_permission('accounting:vendor_bills/reverse')
def vendor_bill_reverse(request, pk):
    scoped = get_scoped_queryset(VendorBill.objects.all(), request.user, 'vendorbill', 'manage')
    bill = get_object_or_404(scoped, pk=pk)
    reason = (request.POST.get('reason') or '').strip()
    try:
        VendorBillService.reverse_bill(bill, request.user, reason=reason, request=request)
        messages.success(request, f"تم عكس فاتورة خدمات المورد {bill.bill_number}.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect(f"{reverse('accounting_expenses_list')}?tab=vendor_bills")


@require_permission('accounting:reports/view')
def accounting_statements(request):
    today = timezone.localdate()
    tab = request.GET.get('tab', 'pnl').strip()
    if tab not in ('pnl', 'annual_summary', 'trial_balance', 'balance_sheet', 'cash_flow', 'reconciliation'):
        tab = 'pnl'

    try:
        year = int(request.GET.get('year') or today.year)
    except (TypeError, ValueError):
        year = today.year

    try:
        start_date = date.fromisoformat(request.GET.get('start_date') or f'{year}-01-01')
    except ValueError:
        start_date = date(year, 1, 1)
    try:
        end_date = date.fromisoformat(request.GET.get('end_date') or str(today))
    except ValueError:
        end_date = today

    context = {
        'tab': tab,
        'year': year,
        'start_date': start_date,
        'end_date': end_date,
        'can_export': has_perm_or_admin(request.user, 'accounting:reports/export'),
    }
    if tab in ('pnl', 'annual_summary'):
        context['pnl'] = FinancialReportingService.get_monthly_pnl(year)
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
    today = timezone.localdate()
    tab = request.GET.get('tab', 'pnl').strip()
    try:
        year = int(request.GET.get('year') or today.year)
    except (TypeError, ValueError):
        year = today.year
    try:
        start_date = date.fromisoformat(request.GET.get('start_date') or f'{year}-01-01')
    except ValueError:
        start_date = date(year, 1, 1)
    try:
        end_date = date.fromisoformat(request.GET.get('end_date') or str(today))
    except ValueError:
        end_date = today

    if tab == 'trial_balance':
        tb = FinancialReportingService.get_trial_balance(start_date, end_date)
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
        headers = ['حساب المراقبة', 'رصيد الأستاذ العام', 'رصيد الأستاذ المساعد', 'الفرق', 'الحالة']
        rows = [
            [r['label'], float(r['gl_balance']), float(r['subledger_balance']), float(r['variance']), 'متطابق' if r['is_matched'] else 'يوجد فرق']
            for r in rec
        ]
        return _export_excel_rows(
            filename=f"WEA_Subledger_Reconciliation_{today}",
            headers=headers, rows=rows, title="مطابقة الأستاذ العام بالمساعد", user=request.user,
        )
    elif tab == 'annual_summary':
        pnl = FinancialReportingService.get_monthly_pnl(year)
        headers = ['الشهر', 'إجمالي المصروفات (ج.م)', 'صافي الإيرادات (ج.م)', 'صافي الربح (ج.م)', 'هامش الربح %']
        rows = [
            [m['month_name'], float(m['total_expenses']), float(m['net_revenue']), float(m['net_profit']), float(m['margin_pct'])]
            for m in pnl['months']
        ] + [[
            f"إجمالي {year}",
            float(pnl['ytd']['total_expenses']),
            float(pnl['ytd']['net_revenue']),
            float(pnl['ytd']['net_profit']),
            float(pnl['ytd']['margin_pct']),
        ]]
        return _export_excel_rows(
            filename=f"WEA_Annual_Summary_{year}",
            headers=headers, rows=rows, title=f"ملخص الإيرادات والمصروفات السنوي {year}", user=request.user,
        )
    else:
        pnl = FinancialReportingService.get_monthly_pnl(year)
        headers = ['الشهر', 'من', 'إلى']
        for _, ar_lbl, _ in pnl['workbook_categories']:
            headers.extend([ar_lbl, f'% {ar_lbl}'])
        headers.extend(['إجمالي المصروفات', '% المصروفات/الإيراد', 'صافي الإيرادات', 'تكلفة البضاعة', 'صافي الربح', 'هامش الربح %'])
        rows = []
        for m in pnl['months']:
            r = [m['month_name'], str(m['start_date']), str(m['end_date'])]
            for c in m['category_cells']:
                r.extend([float(c['amount']), float(c['pct'])])
            r.extend([
                float(m['total_expenses']), float(m['expense_to_revenue_pct']),
                float(m['net_revenue']), float(m['cogs']),
                float(m['net_profit']), float(m['margin_pct']),
            ])
            rows.append(r)
        ytd_r = [f"إجمالي {year}", f"{year}-01-01", f"{year}-12-31"]
        for c in pnl['ytd']['category_cells']:
            ytd_r.extend([float(c['amount']), float(c['pct'])])
        ytd_r.extend([
            float(pnl['ytd']['total_expenses']), float(pnl['ytd']['expense_to_revenue_pct']),
            float(pnl['ytd']['net_revenue']), float(pnl['ytd']['cogs']),
            float(pnl['ytd']['net_profit']), float(pnl['ytd']['margin_pct']),
        ])
        rows.append(ytd_r)
        return _export_excel_rows(
            filename=f"WEA_Detailed_Monthly_PnL_{year}",
            headers=headers, rows=rows, title=f"تفصيلي الإيرادات والمصروفات {year}", user=request.user,
        )

"""
Views for Penalties, Rewards & Allowances (`/hr/adjustments/*`).
"""

from datetime import date

from django.contrib import messages
from django.core.exceptions import ValidationError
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
from hr.adjustment_service import AdjustmentService
from hr.models import Employee, EmployeeAdjustment
from master_data.pagination_utils import paginate_queryset
from master_data.validation_utils import parse_decimal_input


@require_permission('hr:adjustments/list')
def adjustments_list(request):
    qs = get_scoped_queryset(
        EmployeeAdjustment.objects.select_related(
            'employee', 'created_by', 'approved_by', 'payroll_entry__payroll_run',
            'source_penalty_rule', 'source_attendance', 'source_meeting_attendance__meeting',
        ),
        request.user, 'employeeadjustment', 'view'
    )
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import build_active_filters, parse_multi_int, parse_multi_str
    type_dict = dict(EmployeeAdjustment.TYPE_CHOICES)
    status_dict = dict(EmployeeAdjustment.STATUS_CHOICES)
    selected_types = [t for t in parse_multi_str(request.GET, 'type') if t in ('penalty', 'reward', 'allowance')]
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_dict]
    raw_emp_ids = parse_multi_int(request.GET, 'employee')
    adj_type = selected_types[0] if len(selected_types) == 1 else ''
    status = selected_statuses[0] if len(selected_statuses) == 1 else ''
    emp_id = str(raw_emp_ids[0]) if len(raw_emp_ids) == 1 else ''
    search = request.GET.get('search', '').strip()
    month_str = request.GET.get('month', '').strip()  # Legacy YYYY-MM fallback
    start_dt, end_dt, date_preset, start_str, end_str = resolve_date_range(request, default_preset='all_time')

    if selected_types:
        qs = qs.filter(adjustment_type__in=selected_types)
    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
    if raw_emp_ids:
        qs = qs.filter(employee_id__in=raw_emp_ids)
    if start_dt or end_dt:
        if start_dt:
            qs = qs.filter(effective_date__gte=start_dt)
        if end_dt:
            qs = qs.filter(effective_date__lte=end_dt)
    elif month_str and '-' in month_str:
        try:
            from hr.period_service import WorkingPeriodService
            y, m = month_str.split('-', 1)
            p_start, p_end = WorkingPeriodService.get_period_bounds(int(y), int(m))
            qs = qs.filter(effective_date__gte=p_start, effective_date__lte=p_end)
        except ValueError:
            pass
    if search:
        qs = qs.filter(
            Q(adjustment_number__icontains=search)
            | Q(employee__full_name__icontains=search)
            | Q(employee__employee_code__icontains=search)
            | Q(reason__icontains=search)
        )

    totals = qs.aggregate(
        rewards=Sum('amount', filter=Q(adjustment_type='reward', status__in=('approved', 'applied'))),
        allowances=Sum('amount', filter=Q(adjustment_type='allowance', status__in=('approved', 'applied'))),
        penalties=Sum('amount', filter=Q(adjustment_type='penalty', status__in=('approved', 'applied'))),
        pending=Sum('amount', filter=Q(status='pending')),
    )
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    can_create = has_perm_or_admin(request.user, 'hr:adjustments/create')
    can_approve = has_perm_or_admin(request.user, 'hr:adjustments/approve')
    page_adj_ids = [a.pk for a in page_obj]
    manage_adj_ids = set(
        get_scoped_queryset(
            EmployeeAdjustment.objects.filter(pk__in=page_adj_ids),
            request.user, 'employeeadjustment', 'manage',
        ).values_list('pk', flat=True)
    ) if page_adj_ids and (can_create or can_approve) else set()
    for adj in page_obj:
        in_manage = adj.pk in manage_adj_ids
        is_unfinalized = not adj.payroll_entry_id or adj.payroll_entry.payroll_run.status == 'draft'
        adj.can_edit_row = bool(
            in_manage
            and is_unfinalized
            and (
                (adj.status == 'pending' and (can_create or can_approve))
                or (adj.status == 'approved' and can_approve)
            )
        )
        adj.can_approve_row = bool(adj.status == 'pending' and can_approve and in_manage)
        adj.can_cancel_row = bool(
            is_unfinalized
            and (
                (adj.status in ('pending', 'approved') and can_approve and in_manage)
                or (adj.status == 'pending' and adj.created_by_id == request.user.pk)
            )
        )
        adj.can_delete_row = bool(
            adj.status in ('pending', 'rejected', 'cancelled')
            and adj.payroll_entry_id is None
            and can_approve
            and in_manage
        )
    employees_list = list(get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'on_leave')).order_by('full_name'),
        request.user, 'employee', 'view'
    ))
    emp_map = {e.id: e for e in employees_list}
    adj_extra_chips = []
    for t in selected_types:
        adj_extra_chips.append({'label': 'النوع', 'value': type_dict.get(t, t), 'param': 'type', 'remove_value': t})
    for st in selected_statuses:
        adj_extra_chips.append({'label': 'الحالة', 'value': status_dict.get(st, st), 'param': 'status', 'remove_value': st})
    for eid in raw_emp_ids:
        if eid in emp_map:
            adj_extra_chips.append({'label': 'الموظف', 'value': emp_map[eid].full_name, 'param': 'employee', 'remove_value': str(eid)})
    if month_str and not (start_dt or end_dt):
        adj_extra_chips.append({'label': 'الشهر', 'value': month_str, 'param': 'month', 'remove_value': ''})
    active_filters = build_active_filters(
        search=search,
        date_preset=date_preset or '',
        default_date_preset='all_time',
        start_str=start_str or '',
        end_str=end_str or '',
        start_param='date_from',
        end_param='date_to',
        extra_chips=adj_extra_chips,
    )
    return render(request, 'hr/adjustments_list.html', {
        'page_obj': page_obj,
        'active_filters': active_filters,
        'paginator': paginator,
        'employees': employees_list,
        'emp_options': [{'value': str(e.id), 'label': f"{e.full_name} ({e.employee_code})"} for e in employees_list],
        'totals': totals,
        'selected_type': adj_type,
        'selected_types': selected_types,
        'selected_status': status,
        'selected_statuses': selected_statuses,
        'selected_employee': emp_id,
        'selected_emp_ids': [str(x) for x in raw_emp_ids if x in emp_map],
        'selected_month': month_str,
        'date_preset': date_preset or 'all_time',
        'date_from': start_str or '',
        'date_to': end_str or '',
        'search': search,
        'type_choices': EmployeeAdjustment.TYPE_CHOICES,
        'status_choices': EmployeeAdjustment.STATUS_CHOICES,
        'can_create': can_create,
        'can_approve': can_approve,
        'today': timezone.localdate(),
    })


@require_permission('hr:adjustments/create')
def adjustment_create(request):
    employees = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'on_leave')).order_by('full_name'),
        request.user, 'employee', 'manage'
    )
    if request.method == 'GET':
        from hr.views import _sanitize_next_url
        return render(request, 'hr/adjustment_form.html', {
            'is_edit': False,
            'adj': None,
            'employees': employees,
            'preselected_employee': request.GET.get('employee', '').strip(),
            'next_url': _sanitize_next_url(request, request.GET.get('next', '')),
            'today': timezone.localdate(),
        })
    from hr.views import _safe_redirect
    raw_next = request.POST.get('next', '')
    try:
        emp_qs = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
        emp = get_object_or_404(emp_qs, pk=request.POST.get('employee'))
        adj_type = request.POST.get('adjustment_type', 'reward')
        amt = parse_decimal_input(request.POST.get('amount'), required=True)
        eff_date_str = request.POST.get('effective_date')
        eff_date = date.fromisoformat(eff_date_str) if eff_date_str else timezone.localdate()
        t_year_raw = (request.POST.get('target_payroll_year') or '').strip()
        t_month_raw = (request.POST.get('target_payroll_month') or '').strip()
        t_year = int(t_year_raw) if t_year_raw.isdigit() else None
        t_month = int(t_month_raw) if t_month_raw.isdigit() else None
        reason = request.POST.get('reason', '')

        adj = AdjustmentService.create_adjustment(
            employee=emp,
            adjustment_type=adj_type,
            amount=amt,
            effective_date=eff_date,
            target_payroll_year=t_year,
            target_payroll_month=t_month,
            reason=reason,
            actor=request.user,
            request=request,
        )
        if adj.status == 'approved':
            messages.success(request, f"تم تسجيل واعتماد {adj.get_adjustment_type_display()} ({adj.adjustment_number}) بنجاح.")
        else:
            messages.success(request, f"تم تسجيل {adj.get_adjustment_type_display()} ({adj.adjustment_number}) وإرساله للاعتماد.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, raw_next, 'hr_adjustments_list')


@require_permission(['hr:adjustments/create', 'hr:adjustments/approve'])
def adjustment_edit(request, pk):
    from django.core.exceptions import PermissionDenied
    from hr.views import _safe_redirect, _sanitize_next_url
    scoped = get_scoped_queryset(
        EmployeeAdjustment.objects.select_related('employee', 'payroll_entry__payroll_run'),
        request.user, 'employeeadjustment', 'view',
    )
    adj = get_object_or_404(scoped, pk=pk)
    in_manage = can_user_access_object(request.user, adj, 'manage')
    can_approve = has_perm_or_admin(request.user, 'hr:adjustments/approve')
    can_create = has_perm_or_admin(request.user, 'hr:adjustments/create')
    if adj.status == 'pending':
        if not in_manage or not (can_create or can_approve):
            raise PermissionDenied("غير مصرح لك بتعديل هذه الحركة.")
    elif adj.status == 'approved':
        if not (in_manage and can_approve):
            raise PermissionDenied("تعديل الحركة المعتمدة يتطلب صلاحية اعتماد الجزاءات والمكافآت ضمن نطاق إدارتك.")
    else:
        messages.error(request, "لا يمكن تعديل هذه الحركة في حالتها الحالية.")
        return _safe_redirect(request, request.GET.get('next', '') or request.POST.get('next', ''), 'hr_adjustments_list')

    if not AdjustmentService.can_edit_adjustment(adj, request.user):
        messages.error(request, "لا يمكن تعديل حركة مدرجة بالفعل في كشف مرتبات معتمد.")
        return _safe_redirect(request, request.GET.get('next', '') or request.POST.get('next', ''), 'hr_adjustments_list')

    if request.method == 'GET':
        return render(request, 'hr/adjustment_form.html', {
            'is_edit': True,
            'adj': adj,
            'employees': [adj.employee],
            'preselected_employee': str(adj.employee_id),
            'next_url': _sanitize_next_url(request, request.GET.get('next', '')),
            'today': timezone.localdate(),
        })
    raw_next = (request.POST.get('next') or '').strip()
    try:
        adj_type = request.POST.get('adjustment_type', adj.adjustment_type)
        amt = parse_decimal_input(request.POST.get('amount') or str(adj.amount), required=True)
        eff_date_str = request.POST.get('effective_date')
        eff_date = date.fromisoformat(eff_date_str) if eff_date_str else adj.effective_date
        reason = request.POST.get('reason', adj.reason)
        AdjustmentService.update_adjustment(
            adj,
            adjustment_type=adj_type,
            amount=amt,
            effective_date=eff_date,
            reason=reason,
            actor=request.user,
            request=request,
        )
        messages.success(request, f"تم تعديل الحركة ({adj.adjustment_number}) بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, raw_next, 'hr_adjustments_list')


@require_POST
@require_permission(['hr:adjustments/approve', 'hr:adjustments/create'])
def adjustment_delete(request, pk):
    from hr.views import _safe_redirect
    scoped = get_scoped_queryset(EmployeeAdjustment.objects.all(), request.user, 'employeeadjustment', 'view')
    adj = get_object_or_404(scoped, pk=pk)
    raw_next = (request.POST.get('next') or '').strip()
    try:
        num = AdjustmentService.delete_unapplied_adjustment(adj, actor=request.user, request=request)
        messages.success(request, f"تم حذف الحركة غير المطبقة ({num}) نهائياً.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, raw_next, 'hr_adjustments_list')


@require_POST
@require_permission(['hr:adjustments/approve', 'hr:adjustments/create'])
def adjustment_action(request, pk, action):
    from django.utils.http import url_has_allowed_host_and_scheme
    raw_next = (request.POST.get('next') or '').strip()
    next_url = (
        raw_next
        if raw_next and url_has_allowed_host_and_scheme(raw_next, allowed_hosts={request.get_host()}, require_https=request.is_secure())
        else reverse('hr_adjustments_list')
    )
    scoped = get_scoped_queryset(EmployeeAdjustment.objects.all(), request.user, 'employeeadjustment', 'view')
    adj = get_object_or_404(scoped, pk=pk)
    try:
        notes = request.POST.get('notes', '')
        if action in ('approve', 'reject') and not has_perm_or_admin(request.user, 'hr:adjustments/approve'):
            raise ValidationError("ليس لديك صلاحية اعتماد أو رفض حركات الجزاءات والمكافآت والبدلات.")
        if action == 'approve':
            AdjustmentService.approve_adjustment(adj, actor=request.user, decision_notes=notes, request=request)
            messages.success(request, f"تم اعتماد الحركة ({adj.adjustment_number}).")
        elif action == 'reject':
            AdjustmentService.reject_adjustment(adj, actor=request.user, decision_notes=notes, request=request)
            messages.success(request, f"تم رفض الحركة ({adj.adjustment_number}).")
        elif action == 'cancel':
            AdjustmentService.cancel_adjustment(adj, actor=request.user, reason=notes, request=request)
            messages.success(request, f"تم إلغاء الحركة ({adj.adjustment_number}).")
        else:
            messages.error(request, "إجراء غير معروف.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect(next_url)


@require_POST
@require_permission('hr:adjustments/approve')
def adjustments_bulk_approve(request):
    raw_ids = request.POST.getlist('adjustment_ids')
    adj_ids = [int(x) for x in raw_ids if str(x).isdigit()]
    if not adj_ids:
        messages.warning(request, "يرجى تحديد حركة واحدة على الأقل.")
        return redirect('hr_adjustments_list')
    try:
        approved, skipped = AdjustmentService.bulk_approve(adj_ids, actor=request.user, request=request)
        msg = f"تم اعتماد {approved} حركة بنجاح."
        if skipped:
            msg += f" (تم تخطي {skipped} حركة غير مؤهلة أو خارج النطاق)."
        messages.success(request, msg)
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_adjustments_list')

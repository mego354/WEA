import json
from datetime import date, datetime
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST


def _sanitize_next_url(request, raw_next: str, fallback_url: str = '') -> str:
    """Return raw_next only when it is a safe same-origin relative path (blocks javascript:, //evil, off-host)."""
    target = (raw_next or '').strip()
    if (
        target
        and target.startswith('/')
        and not target.startswith('//')
        and url_has_allowed_host_and_scheme(
            target,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        return target
    return fallback_url


def _safe_redirect(request, raw_next: str, fallback_name: str, **fallback_kwargs):
    target = _sanitize_next_url(request, raw_next)
    if target:
        return redirect(target)
    return redirect(fallback_name, **fallback_kwargs)

from accounts.models import Role, User
from accounts.permissions import (
    can_user_access_object,
    get_scoped_queryset,
    has_perm_or_admin,
    require_permission,
)
from accounts.scope_service import ScopeResolutionService
from accounts.services import AuditLogService
from hr.attendance_service import AttendanceGPSValidationError, AttendanceService
from hr.leave_service import LeaveService
from hr.meeting_service import MeetingService
from hr.models import (
    Administration,
    AttendanceExceptionRequest,
    AttendanceRecord,
    CompanyBranch,
    Department,
    Employee,
    EmployeeAdjustment,
    EmployeeAdvance,
    EmployeeBranchAssignment,
    EmployeeBranchHistory,
    EmployeeDocument,
    EmployeeIncentiveAward,
    EmployeeStatusHistory,
    HRSettings,
    JobTitle,
    LeaveBalance,
    LeaveRequest,
    LeaveType,
    MeetingAttendance,
    PayrollDisbursement,
    PayrollEntry,
    PayrollRun,
    RoleSalaryDefault,
    WorkSchedule,
)
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from hr.services import EmployeeService, HRSeedService
from master_data.excel_utils import export_to_excel_response
from master_data.pagination_utils import paginate_queryset
from master_data.validation_utils import parse_decimal_input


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


def _resolve_employee_status_filter(request):
    """
    Resolve the `status` query parameter(s) for `/hr/employees/` and export.
    - Omitted or empty -> defaults to `['active']` (`is_all=False`).
    - `'all'` (without explicit statuses) -> `([], True)`.
    - One or more valid choices -> filters by `employment_status__in=selected_statuses`.
    """
    from master_data.filter_utils import parse_multi_str
    valid_statuses = {k for k, _ in Employee.STATUS_CHOICES}
    raw_vals = parse_multi_str(request.GET, 'status')
    if not raw_vals:
        return ['active'], False
    if 'all' in raw_vals and not [v for v in raw_vals if v in valid_statuses]:
        return [], True
    selected = [v for v in raw_vals if v in valid_statuses]
    if not selected:
        return ['active'], False
    return selected, False


@require_permission('hr:employees/list')
def employees_list(request):
    from master_data.filter_utils import build_active_filters, parse_multi_int
    HRSeedService.ensure_defaults()
    qs = get_scoped_queryset(
        Employee.objects.select_related('administration', 'department', 'job_title', 'region', 'brick', 'direct_manager', 'user', 'assigned_branch', 'role'),
        request.user, 'employee', 'view'
    )
    selected_statuses, status_is_all = _resolve_employee_status_filter(request)
    status = 'all' if status_is_all else (selected_statuses[0] if len(selected_statuses) == 1 else '')
    raw_dept_ids = parse_multi_int(request.GET, 'department')
    dept_id = str(raw_dept_ids[0]) if len(raw_dept_ids) == 1 else ''
    search = request.GET.get('search', '').strip()
    if not status_is_all and selected_statuses:
        qs = qs.filter(employment_status__in=selected_statuses)
    departments_list = list(Department.objects.filter(is_active=True).order_by('name'))
    dept_map = {d.id: d for d in departments_list}
    selected_dept_ids = []
    if raw_dept_ids:
        all_dept_map = {d.id: d for d in Department.objects.filter(pk__in=raw_dept_ids)}
        selected_dept_ids = [did for did in raw_dept_ids if did in all_dept_map]
        if selected_dept_ids:
            qs = qs.filter(department_id__in=selected_dept_ids)
        else:
            qs = qs.none()
        dept_map.update(all_dept_map)
    if search:
        qs = qs.filter(
            Q(employee_code__icontains=search)
            | Q(full_name__icontains=search)
            | Q(full_name_en__icontains=search)
            | Q(mobile__icontains=search)
        )

    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    today = timezone.localdate()
    page_emp_ids = [e.pk for e in page_obj]
    can_edit_perm = has_perm_or_admin(request.user, 'hr:employees/edit')
    manage_emp_ids = set(
        get_scoped_queryset(Employee.objects.filter(pk__in=page_emp_ids), request.user, 'employee', 'manage')
        .values_list('pk', flat=True)
    ) if (page_emp_ids and can_edit_perm) else set()
    for e in page_obj:
        e.can_edit_row = bool(can_edit_perm and e.pk in manage_emp_ids)
    active_leave_emp_ids = set(
        LeaveRequest.objects.filter(
            employee_id__in=page_emp_ids,
            status='approved',
            start_date__lte=today,
            end_date__gte=today,
        ).values_list('employee_id', flat=True)
    )
    emp_extra_chips = []
    status_dict = dict(Employee.STATUS_CHOICES)
    if status_is_all:
        emp_extra_chips.append({'label': 'الحالة', 'value': 'الكل', 'param': 'status', 'remove_value': ''})
    elif selected_statuses != ['active']:
        for st in selected_statuses:
            emp_extra_chips.append({'label': 'الحالة', 'value': status_dict.get(st, st), 'param': 'status', 'remove_value': st})
    for did in selected_dept_ids:
        if did in dept_map:
            emp_extra_chips.append({'label': 'القسم', 'value': dept_map[did].name, 'param': 'department', 'remove_value': str(did)})
    active_filters = build_active_filters(search=search, extra_chips=emp_extra_chips)
    dept_options = [{'value': str(d.id), 'label': d.name} for d in departments_list]
    selected_dept_strs = [str(x) for x in selected_dept_ids]
    selected_dept_items = [{'value': str(did), 'label': dept_map[did].name} for did in selected_dept_ids if did in dept_map]
    emp_status_options = [{'value': k, 'label': v} for k, v in Employee.STATUS_CHOICES]
    selected_status_items = [o for o in emp_status_options if o['value'] in selected_statuses]
    return render(request, 'hr/employees_list.html', {
        'page_obj': page_obj,
        'active_filters': active_filters,
        'active_leave_emp_ids': active_leave_emp_ids,
        'departments': departments_list,
        'dept_options': dept_options,
        'selected_dept_ids': selected_dept_strs,
        'selected_dept_items': selected_dept_items,
        'all_branches': CompanyBranch.objects.filter(is_active=True).order_by('name'),
        'all_schedules': WorkSchedule.objects.filter(is_active=True).order_by('name'),
        'roles': Role.objects.filter(is_active=True).order_by('name'),
        'status_choices': Employee.STATUS_CHOICES,
        'emp_status_options': emp_status_options,
        'selected_statuses': selected_statuses,
        'selected_status_items': selected_status_items,
        'status_is_all': status_is_all,
        'selected_status': status,
        'selected_dept': dept_id,
        'search': search,
        'can_create': has_perm_or_admin(request.user, 'hr:employees/create'),
        'can_edit': has_perm_or_admin(request.user, 'hr:employees/edit'),
        'can_change_branch': has_perm_or_admin(request.user, 'hr:employees/change_branch'),
        'can_view_salary': has_perm_or_admin(request.user, 'hr:employees/view_salary'),
        'can_view_sensitive': has_perm_or_admin(request.user, 'hr:employees/view_sensitive'),
        'can_export': has_perm_or_admin(request.user, 'hr:employees/export'),
    })


@require_permission('hr:employees/export')
def employees_export(request):
    from master_data.filter_utils import parse_multi_int
    qs = get_scoped_queryset(
        Employee.objects.select_related('administration', 'department', 'job_title', 'region', 'user'),
        request.user, 'employee', 'view'
    )
    selected_statuses, status_is_all = _resolve_employee_status_filter(request)
    raw_dept_ids = parse_multi_int(request.GET, 'department')
    search = request.GET.get('search', '').strip()
    if not status_is_all and selected_statuses:
        qs = qs.filter(employment_status__in=selected_statuses)
    if raw_dept_ids:
        qs = qs.filter(department_id__in=raw_dept_ids)
    if search:
        qs = qs.filter(
            Q(employee_code__icontains=search)
            | Q(full_name__icontains=search)
            | Q(full_name_en__icontains=search)
            | Q(mobile__icontains=search)
        )
    can_view_salary = has_perm_or_admin(request.user, 'hr:employees/view_salary')
    can_view_sensitive = has_perm_or_admin(request.user, 'hr:employees/view_sensitive')
    headers = ['الكود', 'الاسم الكامل', 'المسمى الوظيفي', 'القسم', 'المنطقة', 'الموبايل', 'الرقم القومي', 'الحالة']
    if can_view_salary:
        headers.extend(['الراتب الأساسي', 'البدلات'])
    rows = []
    for emp in qs:
        row = [
            emp.employee_code,
            emp.full_name,
            emp.job_title.title if emp.job_title else '',
            emp.department.name if emp.department else '',
            emp.region.name if emp.region else '',
            emp.mobile,
            emp.national_id if can_view_sensitive else emp.masked_national_id,
            emp.get_employment_status_display(),
        ]
        if can_view_salary:
            row.extend([float(emp.basic_salary), float(emp.default_allowances)])
        rows.append(row)
    from accounts.services import AuditLogService
    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='hr',
        actor=request.user,
        record_name='WEA_Employees',
        new_values={'row_count': len(rows)},
        description=f"تصدير دليل الموظفين ({len(rows)} سجل)",
        request=request,
    )
    return _export_excel_rows(
        headers=headers,
        rows=rows,
        filename=f"WEA_Employees_{timezone.localdate()}",
        title="دليل الموظفين",
        user=request.user,
    )


@require_permission('hr:self_service/view')
def my_profile(request):
    emp = getattr(request.user, 'employee_profile', None)
    if not emp:
        messages.info(request, "لا يوجد ملف موظف مرتبط بحسابك حالياً. يرجى التواصل مع إدارة الموارد البشرية.")
        return redirect('home')
    return redirect('hr_employee_detail', pk=emp.pk)


@require_permission(['hr:employees/view', 'hr:self_service/view'])
def employee_detail(request, pk):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'view')
    emp = get_object_or_404(
        scoped.select_related(
            'administration', 'department', 'job_title', 'region', 'brick',
            'direct_manager', 'user', 'user__role', 'role', 'assigned_branch', 'work_schedule',
        ),
        pk=pk,
    )
    is_self = bool(emp.user_id and emp.user_id == request.user.pk)
    if not is_self and not has_perm_or_admin(request.user, 'hr:employees/view'):
        raise PermissionDenied("غير مصرح لك بعرض ملف هذا الموظف.")

    can_view_sensitive = is_self or has_perm_or_admin(request.user, 'hr:employees/view_sensitive')
    can_view_salary = is_self or has_perm_or_admin(request.user, 'hr:employees/view_salary')
    can_edit_salary = has_perm_or_admin(request.user, 'hr:employees/edit_salary') and can_user_access_object(request.user, emp, 'edit')
    can_view_docs = is_self or has_perm_or_admin(request.user, 'hr:documents/view')
    can_manage_docs = has_perm_or_admin(request.user, 'hr:documents/manage') and can_user_access_object(request.user, emp, 'edit')
    can_change_status = has_perm_or_admin(request.user, 'hr:employees/change_status') and can_user_access_object(request.user, emp, 'edit')
    can_change_branch = has_perm_or_admin(request.user, 'hr:employees/change_branch') and can_user_access_object(request.user, emp, 'edit')
    can_manage_balances = has_perm_or_admin(request.user, 'hr:leaves/manage_balances') and can_user_access_object(request.user, emp, 'manage')
    can_create_advance = has_perm_or_admin(request.user, 'hr:advances/create') and (is_self or can_user_access_object(request.user, emp, 'manage'))
    can_approve_advance = has_perm_or_admin(request.user, 'hr:advances/approve') and can_user_access_object(request.user, emp, 'manage')
    can_create_adjustment = has_perm_or_admin(request.user, 'hr:adjustments/create') and can_user_access_object(request.user, emp, 'manage')
    can_approve_adjustment = has_perm_or_admin(request.user, 'hr:adjustments/approve') and can_user_access_object(request.user, emp, 'manage')
    can_view_targets = is_self or has_perm_or_admin(request.user, 'hr:targets/view')

    today = timezone.localdate()
    cur_year = today.year
    tab = request.GET.get('tab', 'profile')

    can_edit_emp = has_perm_or_admin(request.user, 'hr:employees/edit') and can_user_access_object(request.user, emp, 'edit')
    can_delete_emp = has_perm_or_admin(request.user, 'hr:employees/delete') and can_user_access_object(request.user, emp, 'manage')
    can_safely_delete_emp = bool(can_delete_emp and EmployeeService.can_safely_delete_employee(emp))
    can_create_leave = has_perm_or_admin(request.user, 'hr:leaves/create') and (
        is_self or can_user_access_object(request.user, emp, 'view')
    )
    can_edit_leave = has_perm_or_admin(request.user, 'hr:leaves/edit') and (
        is_self or can_user_access_object(request.user, emp, 'manage')
    )
    can_approve_leave = has_perm_or_admin(request.user, 'hr:leaves/approve') and can_user_access_object(request.user, emp, 'manage')
    can_approve_exception = has_perm_or_admin(request.user, 'hr:attendance/approve_exception') and can_user_access_object(request.user, emp, 'manage')
    can_request_exception = has_perm_or_admin(request.user, 'hr:attendance/request_exception')
    can_disburse_advance = has_perm_or_admin(request.user, 'hr:advances/disburse') and can_user_access_object(request.user, emp, 'manage')
    can_reverse_advance = bool(can_disburse_advance and has_perm_or_admin(request.user, 'hr:payroll/reverse'))
    can_view_payroll = has_perm_or_admin(request.user, 'hr:payroll/view')
    can_view_advances = bool(is_self or has_perm_or_admin(request.user, 'hr:advances/list') or can_create_advance or can_approve_advance or can_disburse_advance)
    can_view_adjustments = bool(is_self or has_perm_or_admin(request.user, 'hr:adjustments/list') or can_create_adjustment or can_approve_adjustment)
    can_view_payroll_entries = bool(is_self or can_view_salary or can_view_payroll)
    can_view_financials_tab = bool(can_view_salary or is_self or can_view_advances or can_view_adjustments or can_view_payroll_entries)

    hr_cfg_emp = HRSettings.get_settings()
    leave_requests_list = list(emp.leave_requests.select_related('leave_type', 'approved_by')[:30]) if tab == 'leaves' else []
    can_cancel_self_leave = has_perm_or_admin(request.user, 'hr:leaves/create') or has_perm_or_admin(request.user, 'hr:self_service/view')
    locked_emp_periods = set()
    if leave_requests_list and (
        hr_cfg_emp.lock_paid_leaves_in_finalized_payroll
        or any(LeaveService.get_effective_paid_percentage(lr) < Decimal('100.00') for lr in leave_requests_list)
    ):
        locked_emp_periods = set(
            PayrollEntry.objects.filter(
                employee=emp,
                payroll_run__status__in=('approved', 'partially_paid', 'paid'),
            ).values_list('payroll_run__period_start', 'payroll_run__period_end')
        )

    def _emp_lr_locked(lr):
        if not hr_cfg_emp.lock_paid_leaves_in_finalized_payroll and LeaveService.get_effective_paid_percentage(lr) >= Decimal('100.00'):
            return False
        return any(ps <= lr.end_date and pe >= lr.start_date for ps, pe in locked_emp_periods)

    for lr in leave_requests_list:
        lr_owner = bool(is_self or lr.created_by_id == request.user.pk)
        lr_locked = _emp_lr_locked(lr)
        lr.is_payroll_locked = lr_locked
        lr.can_edit_row = bool(
            (lr.status == 'pending' and not lr_locked and has_perm_or_admin(request.user, 'hr:leaves/edit') and (lr_owner or can_user_access_object(request.user, lr, 'manage')))
            or (lr.status == 'approved' and can_approve_leave and not lr_locked)
        )
        lr.can_approve_row = bool(lr.status == 'pending' and not lr_locked and can_approve_leave)
        lr.can_cancel_row = bool(
            (lr.status == 'pending' and can_approve_leave)
            or (lr.status == 'approved' and can_approve_leave and not lr_locked)
            or (lr.status == 'pending' and lr_owner and (can_cancel_self_leave or can_approve_leave))
        )

    advances_list_ctx = list(emp.advances.select_related('vault').all()[:15]) if (can_view_advances and tab in ('financials', 'finance')) else []
    advance_vaults = []
    if advances_list_ctx and can_disburse_advance:
        advance_vaults = list(ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage'))
    adv_ids_ctx = []
    if advances_list_ctx:
        from hr.models import EmployeeAdvanceInstallment
        adv_ids_ctx = [a.pk for a in advances_list_ctx]
        locked_adv_ids_ctx = set(
            EmployeeAdvanceInstallment.objects.filter(advance_id__in=adv_ids_ctx).filter(
                Q(status__in=('deducted', 'paid_cash'))
                | Q(paid_amount__gt=Decimal('0.00'))
                | (Q(payroll_entry__isnull=False) & ~Q(payroll_entry__payroll_run__status='draft'))
            ).values_list('advance_id', flat=True)
        )
    else:
        locked_adv_ids_ctx = set()
    can_manage_emp_adv = can_user_access_object(request.user, emp, 'manage')
    can_edit_advance_perm = bool(has_perm_or_admin(request.user, 'hr:advances/edit') and can_manage_emp_adv)
    can_delete_advance_perm = bool(has_perm_or_admin(request.user, 'hr:advances/delete') and can_manage_emp_adv)
    from treasury.models import VaultTransaction as _VT
    emp_latest_repay_by_adv = {}
    if adv_ids_ctx:
        for _vtx in _VT.objects.filter(
            reference_type='employee_advance_repayment',
            reference_id__in=adv_ids_ctx,
            is_reversed=False,
        ).order_by('-id'):
            emp_latest_repay_by_adv.setdefault(_vtx.reference_id, _vtx)
    for adv in advances_list_ctx:
        adv_owner = bool(is_self or adv.created_by_id == request.user.pk)
        can_edit_pending_adv = bool(adv.status == 'pending' and (can_edit_advance_perm or can_approve_advance or (can_create_advance and adv_owner)))
        can_edit_approved_adv = bool(
            adv.status == 'approved'
            and (
                can_edit_advance_perm
                or (
                    can_approve_advance
                    and (adv.repaid_amount or Decimal('0.00')) == Decimal('0.00')
                    and (
                        (adv.payout_mode == 'vault_disbursement' and not adv.vault_transaction_id and not adv.journal_entry_id and not adv.disbursed_at)
                        or (adv.payout_mode == 'payroll_only' and adv.pk not in locked_adv_ids_ctx)
                    )
                )
            )
        )
        can_edit_posted_adv = bool(adv.status in ('disbursed', 'partially_repaid', 'repaid') and can_edit_advance_perm)
        adv.can_edit_row = can_edit_pending_adv or can_edit_approved_adv or can_edit_posted_adv
        adv.can_approve_row = bool(adv.status == 'pending' and can_approve_advance)
        adv.can_cancel_row = bool(
            (adv.status == 'pending' and (can_approve_advance or (can_create_advance and adv_owner)))
            or (adv.status == 'approved' and adv.repaid_amount == Decimal('0.00') and can_approve_advance)
        )
        adv.can_disburse_row = bool(adv.status in ('pending', 'approved') and adv.payout_mode == 'vault_disbursement' and can_disburse_advance)
        adv.can_repay_row = bool(
            adv.status in ('disbursed', 'partially_repaid')
            and adv.payout_mode == 'vault_disbursement'
            and adv.remaining_amount > Decimal('0.00')
            and can_disburse_advance
        )
        adv.can_reverse_row = bool(
            adv.status == 'disbursed'
            and adv.payout_mode == 'vault_disbursement'
            and adv.repaid_amount == Decimal('0.00')
            and can_reverse_advance
        )
        ltx = emp_latest_repay_by_adv.get(adv.pk)
        adv.latest_repay_tx = ltx
        adv.can_reverse_repayment_row = bool(
            ltx is not None
            and adv.payout_mode == 'vault_disbursement'
            and adv.status in ('partially_repaid', 'repaid')
            and can_reverse_advance
        )
        adv.can_delete_row = bool(can_delete_advance_perm and EmployeeAdvanceService.can_delete_advance(adv, request.user))

    adjustments_list_ctx = (
        list(emp.adjustments.select_related('created_by', 'approved_by', 'payroll_entry__payroll_run')[:20])
        if (can_view_adjustments and tab in ('financials', 'finance'))
        else []
    )
    for adj in adjustments_list_ctx:
        is_unfinalized_adj = not adj.payroll_entry_id or adj.payroll_entry.payroll_run.status == 'draft'
        adj.can_edit_row = bool(
            is_unfinalized_adj
            and (
                (adj.status == 'pending' and (can_create_adjustment or can_approve_adjustment))
                or (adj.status == 'approved' and can_approve_adjustment)
            )
        )
        adj.can_approve_row = bool(adj.status == 'pending' and can_approve_adjustment)
        adj.can_cancel_row = bool(
            is_unfinalized_adj
            and (
                (adj.status in ('pending', 'approved') and can_approve_adjustment)
                or (adj.status == 'pending' and adj.created_by_id == request.user.pk)
            )
        )

    attendance_exceptions_list = list(emp.attendance_exceptions.select_related('nearest_branch', 'reviewed_by')[:15]) if tab in ('attendance', 'meetings') else []
    for ex in attendance_exceptions_list:
        ex.can_approve_row = bool(ex.status == 'pending' and can_approve_exception)
        ex.can_delete_row = bool(ex.status == 'pending' and (can_approve_exception or (is_self and can_request_exception)))

    target_row = None
    if can_view_targets and tab == 'targets':
        from hr.target_service import TargetIncentiveService
        month_start = date(today.year, today.month, 1)
        t_calc = TargetIncentiveService.calculate_achievements(
            request.user, period_start=month_start, period_end=today, employee_id=emp.pk
        )
        target_row = t_calc['rows'][0] if t_calc['rows'] else None

    branch_history_list = list(emp.branch_history.select_related('previous_branch', 'new_branch', 'changed_by')[:20])
    active_branches_list = list(CompanyBranch.objects.filter(is_active=True).order_by('name')) if (can_edit_emp or can_change_branch) else []
    history_branches_list = list(active_branches_list)
    if can_change_branch:
        active_br_ids = {b.pk for b in history_branches_list}
        for bh in branch_history_list:
            if bh.new_branch_id and bh.new_branch_id not in active_br_ids:
                history_branches_list.append(bh.new_branch)
                active_br_ids.add(bh.new_branch_id)

    payroll_entries_list = (
        list(emp.payroll_entries.select_related('payroll_run')[:12])
        if (can_view_payroll_entries and tab in ('financials', 'finance'))
        else []
    )
    can_pay_payroll_perm = has_perm_or_admin(request.user, 'hr:payroll/pay')
    if can_pay_payroll_perm and payroll_entries_list:
        _pe_ids = [pe.pk for pe in payroll_entries_list]
        _pr_ids = list({pe.payroll_run_id for pe in payroll_entries_list})
        _manageable_pr_ids = set(
            get_scoped_queryset(PayrollRun.objects.filter(pk__in=_pr_ids), request.user, 'payrollrun', 'manage')
            .values_list('pk', flat=True)
        )
        _manageable_pe_ids = set(
            get_scoped_queryset(PayrollEntry.objects.filter(pk__in=_pe_ids), request.user, 'payrollentry', 'manage')
            .values_list('pk', flat=True)
        )
        for pe in payroll_entries_list:
            pe.can_pay_row = bool(
                pe.payroll_run.status in ('approved', 'partially_paid')
                and pe.remaining_to_pay > Decimal('0.00')
                and pe.payroll_run_id in _manageable_pr_ids
                and pe.pk in _manageable_pe_ids
            )
    else:
        for pe in payroll_entries_list:
            pe.can_pay_row = False
    has_payable_payroll_entry = any(pe.can_pay_row for pe in payroll_entries_list)
    payroll_pay_vaults = (
        advance_vaults if advance_vaults
        else (ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage') if has_payable_payroll_entry else [])
    )

    context = {
        'emp': emp,
        'tab': tab,
        'is_self': is_self,
        'can_view_sensitive': can_view_sensitive,
        'can_view_salary': can_view_salary,
        'can_edit_salary': can_edit_salary,
        'can_view_docs': can_view_docs,
        'can_manage_docs': can_manage_docs,
        'can_change_status': can_change_status,
        'can_change_branch': can_change_branch,
        'can_manage_balances': can_manage_balances,
        'can_create_advance': can_create_advance,
        'can_approve_advance': can_approve_advance,
        'can_create_adjustment': can_create_adjustment,
        'can_approve_adjustment': can_approve_adjustment,
        'can_view_targets': can_view_targets,
        'can_edit': can_edit_emp,
        'can_edit_emp': can_edit_emp,
        'can_delete_emp': can_delete_emp,
        'can_safely_delete_emp': can_safely_delete_emp,
        'can_create_leave': can_create_leave,
        'can_edit_leave': can_edit_leave,
        'can_approve_leave': can_approve_leave,
        'can_approve_exception': can_approve_exception,
        'can_disburse_advance': can_disburse_advance,
        'can_reverse_advance': can_reverse_advance,
        'can_view_payroll': can_view_payroll,
        'can_view_advances': can_view_advances,
        'can_view_adjustments': can_view_adjustments,
        'can_view_payroll_entries': can_view_payroll_entries,
        'can_view_financials_tab': can_view_financials_tab,
        'advance_vaults': advance_vaults,
        'can_correct_attendance': has_perm_or_admin(request.user, 'hr:attendance/correct') and can_user_access_object(request.user, emp, 'manage'),
        'can_delete_attendance': has_perm_or_admin(request.user, 'hr:attendance/delete') and can_user_access_object(request.user, emp, 'manage'),
        'can_view_gps_details': has_perm_or_admin(request.user, 'hr:attendance/view_gps_details'),
        'can_apply_targets': has_perm_or_admin(request.user, 'hr:targets/apply_payroll') and can_user_access_object(request.user, emp, 'manage'),
        'assigned_branch_ids': set(emp.branch_assignments.values_list('branch_id', flat=True)),
        'attendance_status_choices': AttendanceRecord.STATUS_CHOICES,
        'service_years': LeaveService.get_service_years(emp, today),
        'leave_types': LeaveType.objects.filter(is_active=True).select_related('deducts_from_parent_type'),
        'documents': emp.documents.filter(is_archived=False).select_related('uploaded_by') if can_view_docs else [],
        'leave_balances': emp.leave_balances.filter(year=cur_year).select_related('leave_type', 'applied_rule') if tab == 'leaves' else [],
        'leave_requests': leave_requests_list,
        'attendance_records': emp.attendance_records.select_related('check_in_branch', 'check_out_branch', 'assigned_branch_snapshot')[:31] if tab in ('attendance', 'meetings') else [],
        'attendance_exceptions': attendance_exceptions_list,
        'assigned_branches': emp.branch_assignments.select_related('branch').all(),
        'branch_history': branch_history_list,
        'all_branches': active_branches_list,
        'history_branches': history_branches_list,
        'meeting_attendances': MeetingAttendance.objects.filter(employee=emp).select_related('meeting', 'meeting__branch').order_by('-meeting__meeting_date', '-meeting__start_time')[:20] if tab in ('attendance', 'meetings') else [],
        'salary_history': emp.salary_history.select_related('changed_by')[:20] if (can_view_salary and tab in ('financials', 'finance')) else [],
        'payroll_entries': payroll_entries_list,
        'has_payable_payroll_entry': has_payable_payroll_entry,
        'payroll_pay_vaults': payroll_pay_vaults,
        'payout_method_choices': Employee.PAYOUT_METHODS,
        'advances': advances_list_ctx,
        'adjustments': adjustments_list_ctx,
        'incentive_awards': emp.incentive_awards.select_related('target_rule', 'payroll_entry__payroll_run')[:15] if (can_view_targets and tab == 'targets') else [],
        'target_row': target_row,
        'status_history': emp.status_history.select_related('changed_by')[:20],
        'schedule_history': emp.schedule_history.select_related('schedule', 'assigned_by')[:20],
        'work_schedules': WorkSchedule.objects.filter(is_active=True).order_by('-is_default', 'name') if can_edit_emp else [],
        'clearance': EmployeeService.get_offboarding_clearance_checklist(emp) if (can_change_status or can_view_salary) else None,
        'document_types': EmployeeDocument.DOCUMENT_TYPES,
        'status_choices': Employee.STATUS_CHOICES,
        'gps_modes': Employee.ATTENDANCE_GPS_MODES,
        'advance_payout_modes': EmployeeAdvance.PAYOUT_MODE_CHOICES,
        'active_leave_today': emp.active_leave_today,
        'cur_year': cur_year,
        'today': today,
    }
    return render(request, 'hr/employee_detail.html', context)


@require_POST
@require_permission('hr:employees/edit')
def employee_assign_schedule(request, pk):
    from hr.schedule_service import WorkScheduleService
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    next_url = request.POST.get('next') or f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=profile"
    try:
        ws = get_object_or_404(WorkSchedule, pk=request.POST.get('work_schedule'), is_active=True)
        eff_raw = request.POST.get('effective_from')
        eff_date = date.fromisoformat(eff_raw) if eff_raw else timezone.localdate()
        WorkScheduleService.assign_schedule(
            employee=emp,
            schedule=ws,
            effective_from=eff_date,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            request=request,
        )
        messages.success(request, f"تم تعيين جدول العمل ({ws.name}) للموظف {emp.full_name} اعتباراً من {eff_date}.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_employee_detail', pk=emp.pk)


@require_POST
@require_permission('hr:employees/edit')
def employee_schedule_history_edit(request, pk, hist_id):
    from hr.schedule_service import WorkScheduleService
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    next_url = request.POST.get('next') or f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=profile"
    try:
        ws = get_object_or_404(WorkSchedule, pk=request.POST.get('work_schedule'), is_active=True)
        eff_date = date.fromisoformat(request.POST['effective_from'])
        WorkScheduleService.update_future_assignment(
            employee=emp,
            history_id=hist_id,
            schedule=ws,
            effective_from=eff_date,
            reason=(request.POST.get('reason') or '').strip(),
            actor=request.user,
            request=request,
        )
        messages.success(request, "تم تحديث تعيين جدول العمل المستقبلي بنجاح.")
    except (ValidationError, ValueError, KeyError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_employee_detail', pk=emp.pk)


@require_POST
@require_permission('hr:employees/delete')
def employee_delete(request, pk):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    try:
        snap = EmployeeService.delete_employee_if_unused(
            emp, actor=request.user, reason=(request.POST.get('reason') or '').strip(), request=request
        )
        messages.success(request, f"تم حذف ملف الموظف ({snap['full_name']}) بنجاح.")
        return redirect('hr_employees_list')
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
        return redirect('hr_employee_detail', pk=emp.pk)


@require_POST
@require_permission('hr:employees/change_branch')
def employee_branch_history_delete(request, pk, hist_id):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    next_url = request.POST.get('next') or f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=profile"
    try:
        EmployeeService.delete_latest_branch_history(
            emp, hist_id, actor=request.user, reason=(request.POST.get('reason') or '').strip(), request=request
        )
        messages.success(request, "تم حذف أحدث سجل تنقل فرع وإعادة احتساب الفرع الحالي بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_employee_detail', pk=emp.pk)


@require_POST
@require_permission('hr:employees/change_status')
def employee_status_history_delete(request, pk, hist_id):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    next_url = request.POST.get('next') or f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=profile"
    try:
        EmployeeService.delete_latest_status_history(
            emp, hist_id, actor=request.user, reason=(request.POST.get('reason') or '').strip(), request=request
        )
        messages.success(request, "تم حذف أحدث سجل حالة وظيفية وإعادة احتساب الحالة الحالية بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_employee_detail', pk=emp.pk)


@require_POST
@require_permission('hr:employees/edit')
def employee_schedule_history_delete(request, pk, hist_id):
    from hr.schedule_service import WorkScheduleService
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    next_url = request.POST.get('next') or f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=profile"
    try:
        WorkScheduleService.delete_future_assignment(
            employee=emp,
            history_id=hist_id,
            actor=request.user,
            request=request,
        )
        messages.success(request, "تم إلغاء تعيين جدول العمل المستقبلي بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_employee_detail', pk=emp.pk)


@require_permission('hr:employees/edit')
def employees_bulk_schedule(request):
    from hr.schedule_service import WorkScheduleService
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    HRSeedService.ensure_defaults()
    today = timezone.localdate()

    def _filtered_emps(params, prefix=''):
        qs = get_scoped_queryset(
            Employee.objects.select_related('department', 'assigned_branch', 'region', 'role', 'work_schedule'),
            request.user, 'employee', 'manage',
        ).exclude(employment_status__in=('dismissed', 'resigned'))
        dept_ids = parse_multi_int(params, f'{prefix}department')
        br_ids = parse_multi_int(params, f'{prefix}branch')
        reg_ids = parse_multi_int(params, f'{prefix}region')
        role_ids = parse_multi_int(params, f'{prefix}role')
        sched_vals = parse_multi_str(params, f'{prefix}schedule')
        if dept_ids:
            qs = qs.filter(department_id__in=dept_ids)
        if br_ids:
            qs = qs.filter(assigned_branch_id__in=br_ids)
        if reg_ids:
            qs = qs.filter(region_id__in=reg_ids)
        if role_ids:
            qs = qs.filter(role_id__in=role_ids)
        if sched_vals:
            sched_q = Q()
            if 'none' in sched_vals:
                sched_q |= Q(work_schedule__isnull=True)
            s_ints = [int(x) for x in sched_vals if x.isdigit()]
            if s_ints:
                sched_q |= Q(work_schedule_id__in=s_ints)
            if sched_q:
                qs = qs.filter(sched_q)
        return qs.order_by('employee_code')

    bulk_result = None
    if request.method == 'POST':
        try:
            ws = get_object_or_404(WorkSchedule, pk=request.POST.get('target_schedule'), is_active=True)
            eff_date = date.fromisoformat(request.POST.get('effective_from') or str(today))
            reason = (request.POST.get('reason') or '').strip()
            if request.POST.get('select_all_filtered') == '1':
                target_ids = list(_filtered_emps(request.POST, prefix='filter_').values_list('id', flat=True))
            else:
                target_ids = [int(x) for x in request.POST.getlist('employee_ids') if str(x).isdigit()]
            bulk_result = WorkScheduleService.bulk_assign_schedule(
                employee_ids=target_ids,
                schedule=ws,
                effective_from=eff_date,
                actor=request.user,
                reason=reason,
                request=request,
            )
            if bulk_result['assigned_count']:
                messages.success(
                    request,
                    f"تم تعيين جدول العمل ({ws.name}) لعدد {bulk_result['assigned_count']} موظف بنجاح"
                    + (f" (وتم تخطي {bulk_result['skipped_count']})." if bulk_result['skipped_count'] else "."),
                )
            else:
                messages.warning(request, "لم يتم تعيين أي موظف — راجع أسباب التخطي أدناه.")
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    qs = _filtered_emps(request.GET)
    total_filtered_count = qs.count()
    missing_schedule_count = get_scoped_queryset(
        Employee.objects.filter(work_schedule__isnull=True).exclude(employment_status__in=('dismissed', 'resigned')),
        request.user, 'employee', 'manage',
    ).count()
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=30)

    depts = list(Department.objects.filter(is_active=True).order_by('name'))
    branches = list(CompanyBranch.objects.filter(is_active=True).order_by('name'))
    areas = list(ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'hr', 'view'))
    roles = list(Role.objects.filter(is_active=True).order_by('display_name'))
    all_scheds = list(WorkSchedule.objects.order_by('-is_default', 'name'))

    sel_depts = [str(x) for x in parse_multi_int(request.GET, 'department')]
    sel_branches = [str(x) for x in parse_multi_int(request.GET, 'branch')]
    sel_regions = [str(x) for x in parse_multi_int(request.GET, 'region')]
    sel_roles = [str(x) for x in parse_multi_int(request.GET, 'role')]
    sel_scheds = parse_multi_str(request.GET, 'schedule')

    return render(request, 'hr/employees_bulk_schedule.html', {
        'page_obj': page_obj,
        'total_filtered_count': total_filtered_count,
        'missing_schedule_count': missing_schedule_count,
        'bulk_result': bulk_result,
        'departments': depts,
        'branches': branches,
        'areas': areas,
        'roles': roles,
        'all_schedules': all_scheds,
        'active_schedules': WorkSchedule.objects.filter(is_active=True).order_by('-is_default', 'name'),
        'dept_options': [{'value': str(d.id), 'label': d.name} for d in depts],
        'branch_options': [{'value': str(b.id), 'label': b.name} for b in branches],
        'area_options': [{'value': str(a.id), 'label': a.name} for a in areas],
        'role_options': [{'value': str(r.id), 'label': r.display_name or r.name} for r in roles],
        'schedule_options': [{'value': 'none', 'label': 'بدون جدول عمل'}] + [{'value': str(s.id), 'label': s.name} for s in all_scheds],
        'selected_departments': sel_depts,
        'selected_branches': sel_branches,
        'selected_regions': sel_regions,
        'selected_roles': sel_roles,
        'selected_schedules': sel_scheds,
        'selected_department': sel_depts[0] if len(sel_depts) == 1 else '',
        'selected_branch': sel_branches[0] if len(sel_branches) == 1 else '',
        'selected_region': sel_regions[0] if len(sel_regions) == 1 else '',
        'selected_role': sel_roles[0] if len(sel_roles) == 1 else '',
        'selected_schedule': sel_scheds[0] if len(sel_scheds) == 1 else '',
        'selected_status': request.GET.get('status', '').strip(),
        'today': today,
    })


@require_POST
@require_permission('hr:employees/change_branch')
def employee_change_branch(request, pk):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    next_url = request.POST.get('next') or f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=profile"
    try:
        br = get_object_or_404(CompanyBranch, pk=request.POST.get('assigned_branch'), is_active=True)
        eff_raw = request.POST.get('effective_date')
        eff_date = date.fromisoformat(eff_raw) if eff_raw else timezone.localdate()
        EmployeeService.change_branch(
            emp,
            new_branch=br,
            effective_date=eff_date,
            reason=request.POST.get('reason', ''),
            actor=request.user,
            request=request,
        )
        messages.success(request, f"تم تغيير فرع الموظف ({emp.full_name}) إلى ({br.name}) مع حفظ السجل التاريخي.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_employee_detail', pk=emp.pk)


@require_POST
@require_permission('hr:employees/change_branch')
def employee_branch_history_edit(request, pk, hist_id):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    get_object_or_404(EmployeeBranchHistory, pk=hist_id, employee=emp)
    next_url = request.POST.get('next') or f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=profile"
    try:
        br_id = (request.POST.get('new_branch') or '').strip()
        if not br_id.isdigit():
            raise ValidationError("يرجى اختيار فرع صالح.")
        br = get_object_or_404(CompanyBranch, pk=int(br_id))
        eff_raw = (request.POST.get('effective_date') or '').strip()
        if not eff_raw:
            raise ValidationError("تاريخ السريان مطلوب.")
        eff_date = date.fromisoformat(eff_raw)
        EmployeeService.update_branch_history(
            emp,
            hist_id,
            actor=request.user,
            new_branch=br,
            effective_date=eff_date,
            reason=request.POST.get('reason', ''),
            request=request,
        )
        messages.success(request, "تم تحديث سجل تنقل الفرع بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_employee_detail', pk=emp.pk)


@require_POST
@require_permission('hr:employees/edit_salary')
def employee_edit_salary(request, pk):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    try:
        updates = {
            'basic_salary': parse_decimal_input(request.POST.get('basic_salary') or str(emp.basic_salary), required=True),
            'default_allowances': parse_decimal_input(request.POST.get('default_allowances') or str(emp.default_allowances), required=False, default=emp.default_allowances),
            'default_mobile_deduction': parse_decimal_input(request.POST.get('default_mobile_deduction') or str(emp.default_mobile_deduction), required=False, default=emp.default_mobile_deduction),
            'default_insurance_deduction': parse_decimal_input(request.POST.get('default_insurance_deduction') or str(emp.default_insurance_deduction), required=False, default=emp.default_insurance_deduction),
        }
        EmployeeService.update_employee(
            emp,
            actor=request.user,
            can_edit_salary=True,
            salary_reason=(request.POST.get('salary_reason') or 'تعديل الراتب من ملف الموظف').strip(),
            request=request,
            **updates,
        )
        messages.success(request, f"تم تحديث راتب الموظف ({emp.full_name}) وحفظ سجل التعديل بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect(f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=finance")


@require_POST
@require_permission(['hr:employees/change_branch', 'hr:employees/edit'])
def employees_bulk_action(request):
    emp_ids = [int(x) for x in request.POST.getlist('employee_ids') if str(x).isdigit()]
    action = request.POST.get('bulk_action', '').strip()
    if not emp_ids:
        messages.warning(request, "يرجى تحديد موظف واحد على الأقل.")
        return redirect('hr_employees_list')
    scoped_emps = get_scoped_queryset(Employee.objects.filter(pk__in=emp_ids), request.user, 'employee', 'manage')
    updated_count = 0
    try:
        if action == 'change_branch':
            if not has_perm_or_admin(request.user, 'hr:employees/change_branch'):
                raise PermissionDenied("ليس لديك صلاحية تغيير فروع الموظفين.")
            br = get_object_or_404(CompanyBranch, pk=request.POST.get('bulk_branch_id'), is_active=True)
            reason = (request.POST.get('bulk_reason') or 'تحديث فرع جماعي').strip()
            for emp in scoped_emps:
                EmployeeService.change_branch(emp, new_branch=br, reason=reason, actor=request.user, request=request)
                updated_count += 1
            messages.success(request, f"تم تعيين فرع ({br.name}) لـ {updated_count} موظف بنجاح.")
        elif action == 'change_schedule':
            if not has_perm_or_admin(request.user, 'hr:employees/edit'):
                raise PermissionDenied("ليس لديك صلاحية تعديل بيانات الموظفين.")
            ws = get_object_or_404(WorkSchedule, pk=request.POST.get('bulk_schedule_id'), is_active=True)
            from hr.schedule_service import WorkScheduleService
            res = WorkScheduleService.bulk_assign_schedule(
                employee_ids=list(scoped_emps.values_list('id', flat=True)),
                schedule=ws,
                effective_from=timezone.localdate(),
                actor=request.user,
                reason=(request.POST.get('bulk_reason') or 'تحديث جدول عمل جماعي').strip(),
                request=request,
            )
            updated_count = res['assigned_count']
            messages.success(request, f"تم تحديث جدول العمل ({ws.name}) لـ {updated_count} موظف بنجاح.")
        else:
            messages.error(request, "إجراء جماعي غير معروف.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_employees_list')


@require_POST
@require_permission('hr:employees/edit')
def employee_assign_branches(request, pk):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    branch_ids = [int(b) for b in request.POST.getlist('branches') if str(b).isdigit()]
    primary_id = request.POST.get('primary_branch')
    gps_mode = request.POST.get('attendance_gps_mode')
    is_disabled = request.POST.get('is_person_with_disability') == 'on'

    prev_state = {
        'attendance_gps_mode': emp.attendance_gps_mode,
        'is_person_with_disability': emp.is_person_with_disability,
        'branch_ids': list(emp.branch_assignments.values_list('branch_id', flat=True)),
    }
    if gps_mode in {k for k, _ in Employee.ATTENDANCE_GPS_MODES}:
        emp.attendance_gps_mode = gps_mode
    emp.is_person_with_disability = is_disabled
    emp.save(update_fields=['attendance_gps_mode', 'is_person_with_disability', 'updated_at'])

    if emp.assigned_branch_id and emp.assigned_branch_id not in branch_ids:
        branch_ids.append(emp.assigned_branch_id)
    effective_primary_id = str(primary_id) if primary_id else (str(emp.assigned_branch_id) if emp.assigned_branch_id else '')

    EmployeeBranchAssignment.objects.filter(employee=emp).exclude(branch_id__in=branch_ids).delete()
    for bid in branch_ids:
        br = CompanyBranch.objects.filter(pk=bid, is_active=True).first()
        if br:
            EmployeeBranchAssignment.objects.update_or_create(
                employee=emp,
                branch=br,
                defaults={
                    'is_primary': str(bid) == effective_primary_id,
                    'assigned_by': request.user,
                },
            )
    AuditLogService.log(
        action_type='EMPLOYEE_UPDATED',
        module='hr',
        actor=request.user,
        record_id=emp.pk,
        record_name=str(emp),
        previous_values=prev_state,
        new_values={
            'attendance_gps_mode': emp.attendance_gps_mode,
            'is_person_with_disability': emp.is_person_with_disability,
            'branch_ids': branch_ids,
        },
        description=f"تحديث الفروع المصرح بها وإعدادات الحضور للموظف {emp.full_name}",
        request=request,
    )
    messages.success(request, f"تم تحديث فروع وإعدادات حضور الموظف {emp.full_name} بنجاح.")
    return redirect(f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=profile")


@require_permission('hr:employees/create')
def employee_create(request):
    HRSeedService.ensure_defaults()
    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', 'view')
    can_edit_salary = has_perm_or_admin(request.user, 'hr:employees/edit_salary')
    can_view_sensitive = has_perm_or_admin(request.user, 'hr:employees/view_sensitive')
    is_super_actor = bool(getattr(request.user, 'is_super_admin', False) or request.user.is_superuser)
    unlinked_users_qs = get_scoped_queryset(
        User.objects.filter(is_active=True, employee_profile__isnull=True),
        request.user, 'user', 'view',
    ).order_by('name', 'username')
    if not is_super_actor:
        unlinked_users_qs = unlinked_users_qs.filter(is_superuser=False).exclude(role__is_super=True)
    scoped_managers = get_scoped_queryset(
        Employee.objects.filter(employment_status='active'), request.user, 'employee', 'view'
    ).order_by('full_name')
    form_data = {}

    if request.method == 'POST':
        form_data = request.POST
        try:
            reg_raw = (request.POST.get('region') or '').strip()
            if reg_raw:
                if not reg_raw.isdigit() or not areas.filter(pk=int(reg_raw)).exists():
                    raise ValidationError("المحافظة / المنطقة المختارة خارج نطاق صلاحيتك أو غير صالحة.")
            mgr_raw = (request.POST.get('direct_manager') or '').strip()
            if mgr_raw:
                if not mgr_raw.isdigit() or not scoped_managers.filter(pk=int(mgr_raw)).exists():
                    raise ValidationError("المدير المباشر المحدد خارج نطاق صلاحيتك أو غير صالح.")
            user_raw = (request.POST.get('user') or '').strip()
            if user_raw:
                if not user_raw.isdigit():
                    raise ValidationError("حساب المستخدم المحدد غير صالح.")
                if Employee.objects.filter(user_id=int(user_raw)).exists():
                    raise ValidationError("حساب المستخدم المحدد مرتبط بالفعل بملف موظف آخر.")
                if not unlinked_users_qs.filter(pk=int(user_raw)).exists():
                    raise ValidationError("حساب المستخدم المحدد غير متاح أو خارج نطاق صلاحيتك.")

            create_kwargs = dict(
                actor=request.user,
                request=request,
                full_name=(request.POST.get('full_name') or '').strip(),
                full_name_en=(request.POST.get('full_name_en') or '').strip(),
                national_id=(request.POST.get('national_id') or '').strip() if can_view_sensitive else '',
                mobile=(request.POST.get('mobile') or '').strip(),
                address=(request.POST.get('address') or '').strip() if can_view_sensitive else '',
                date_of_birth=date.fromisoformat(request.POST['date_of_birth']) if (can_view_sensitive and request.POST.get('date_of_birth')) else None,
                marital_status=request.POST.get('marital_status', 'single'),
                educational_qualification=(request.POST.get('educational_qualification') or '').strip(),
                administration_id=request.POST.get('administration') or None,
                department_id=request.POST.get('department') or None,
                job_title_id=request.POST.get('job_title') or None,
                region_id=int(reg_raw) if reg_raw else None,
                direct_manager_id=int(mgr_raw) if mgr_raw else None,
                user_id=int(user_raw) if user_raw else None,
                role_id=request.POST.get('role') or None,
                assigned_branch_id=request.POST.get('assigned_branch') or None,
                prior_experience_years=parse_decimal_input(request.POST.get('prior_experience_years') or '0', required=False, default=Decimal('0.00')),
                hiring_date=date.fromisoformat(request.POST['hiring_date']) if request.POST.get('hiring_date') else timezone.localdate(),
                payout_method=request.POST.get('payout_method', 'instapay'),
                payout_bank_name=(request.POST.get('payout_bank_name') or '').strip() if can_view_sensitive else '',
                payout_account_ref=(request.POST.get('payout_account_ref') or '').strip() if can_view_sensitive else '',
            )
            if can_edit_salary:
                create_kwargs.update(
                    basic_salary=parse_decimal_input(request.POST.get('basic_salary') or '0', required=False, default=Decimal('0.00')),
                    default_allowances=parse_decimal_input(request.POST.get('default_allowances') or '0', required=False, default=Decimal('0.00')),
                    default_mobile_deduction=parse_decimal_input(request.POST.get('default_mobile_deduction') or '0', required=False, default=Decimal('0.00')),
                    default_insurance_deduction=parse_decimal_input(request.POST.get('default_insurance_deduction') or '0', required=False, default=Decimal('0.00')),
                )
            emp = EmployeeService.create_employee(**create_kwargs)
            ws_id = (request.POST.get('work_schedule') or '').strip()
            if ws_id.isdigit():
                ws_obj = WorkSchedule.objects.filter(pk=int(ws_id), is_active=True).first()
                if ws_obj:
                    from hr.schedule_service import WorkScheduleService
                    WorkScheduleService.assign_schedule(
                        employee=emp,
                        schedule=ws_obj,
                        effective_from=emp.hiring_date or timezone.localdate(),
                        actor=request.user,
                        reason='تعيين جدول العمل عند إنشاء الملف',
                        request=request,
                    )
            messages.success(request, f"تم إنشاء ملف الموظف {emp.employee_code} - {emp.full_name} بنجاح.")
            return redirect('hr_employee_detail', pk=emp.pk)
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    else:
        pre_user_id = (request.GET.get('user') or '').strip()
        if pre_user_id.isdigit():
            pre_u = unlinked_users_qs.select_related('role').filter(pk=int(pre_user_id)).first()
            if pre_u:
                form_data = {
                    'user': str(pre_u.pk),
                    'full_name': pre_u.name or pre_u.username,
                    'mobile': pre_u.mobile or '',
                    'role': str(pre_u.role_id) if pre_u.role_id else '',
                }

    role_defaults_map = {
        str(rsd.role_id): {
            'basic': str(rsd.default_basic_salary),
            'basic_salary': str(rsd.default_basic_salary),
            'allowances': str(rsd.default_allowances),
            'mobile': str(rsd.default_mobile_deduction),
            'insurance': str(rsd.default_insurance_deduction),
        }
        for rsd in RoleSalaryDefault.objects.all()
    } if can_edit_salary else {}
    from master_data.services import SettingsService
    company_profile = SettingsService.get_company_profile()
    default_branch_id = (
        company_profile.default_branch_id
        if company_profile and company_profile.default_branch_id and company_profile.default_branch and company_profile.default_branch.is_active
        else None
    )
    return render(request, 'hr/employee_form.html', {
        'emp': None,
        'is_edit': False,
        'form_data': form_data,
        'can_edit_salary': can_edit_salary,
        'can_view_sensitive': can_view_sensitive,
        'administrations': Administration.objects.filter(is_active=True),
        'departments': Department.objects.filter(is_active=True),
        'job_titles': JobTitle.objects.filter(is_active=True),
        'areas': areas,
        'branches': CompanyBranch.objects.filter(is_active=True).order_by('name'),
        'default_branch_id': default_branch_id,
        'work_schedules': WorkSchedule.objects.filter(is_active=True).order_by('-is_default', 'name'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'role_defaults_data': role_defaults_map,
        'role_defaults_json': json.dumps(role_defaults_map),
        'managers': scoped_managers,
        'unlinked_users': unlinked_users_qs,
        'marital_choices': Employee.MARITAL_CHOICES,
        'payout_methods': Employee.PAYOUT_METHODS,
        'today': timezone.localdate(),
    })


@require_permission('hr:employees/edit')
def employee_edit(request, pk):
    HRSeedService.ensure_defaults()
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', 'view')
    can_edit_salary = has_perm_or_admin(request.user, 'hr:employees/edit_salary')
    can_view_sensitive = (
        bool(emp.user_id and emp.user_id == request.user.pk)
        or has_perm_or_admin(request.user, 'hr:employees/view_sensitive')
    )
    scoped_managers = get_scoped_queryset(
        Employee.objects.filter(employment_status='active').exclude(pk=emp.pk), request.user, 'employee', 'view'
    ).order_by('full_name')
    form_data = None

    if request.method == 'POST':
        form_data = request.POST
        try:
            reg_raw = (request.POST.get('region') or '').strip()
            if reg_raw:
                if not reg_raw.isdigit() or (int(reg_raw) != emp.region_id and not areas.filter(pk=int(reg_raw)).exists()):
                    raise ValidationError("المحافظة / المنطقة المختارة خارج نطاق صلاحيتك أو غير صالحة.")
            mgr_raw = (request.POST.get('direct_manager') or '').strip()
            if mgr_raw:
                if not mgr_raw.isdigit() or (int(mgr_raw) != emp.direct_manager_id and not scoped_managers.filter(pk=int(mgr_raw)).exists()):
                    raise ValidationError("المدير المباشر المحدد خارج نطاق صلاحيتك أو غير صالح.")

            updates = {
                'full_name': (request.POST.get('full_name') or '').strip(),
                'full_name_en': (request.POST.get('full_name_en') or '').strip(),
                'mobile': (request.POST.get('mobile') or '').strip(),
                'marital_status': request.POST.get('marital_status', emp.marital_status),
                'educational_qualification': (request.POST.get('educational_qualification') or '').strip(),
                'administration_id': request.POST.get('administration') or None,
                'department_id': request.POST.get('department') or None,
                'job_title_id': request.POST.get('job_title') or None,
                'role_id': request.POST.get('role') or None,
                'region_id': int(reg_raw) if reg_raw else None,
                'direct_manager_id': int(mgr_raw) if mgr_raw else None,
                'hiring_date': date.fromisoformat(request.POST['hiring_date']) if request.POST.get('hiring_date') else emp.hiring_date,
                'prior_experience_years': parse_decimal_input(request.POST.get('prior_experience_years') or str(emp.prior_experience_years), required=False, default=emp.prior_experience_years),
            }
            if can_view_sensitive:
                updates['national_id'] = (request.POST.get('national_id') or '').strip()
                updates['address'] = (request.POST.get('address') or '').strip()
                updates['date_of_birth'] = date.fromisoformat(request.POST['date_of_birth']) if request.POST.get('date_of_birth') else None
            if can_edit_salary:
                updates['payout_method'] = request.POST.get('payout_method', emp.payout_method)
                if can_view_sensitive:
                    updates['payout_bank_name'] = (request.POST.get('payout_bank_name') or '').strip()
                    updates['payout_account_ref'] = (request.POST.get('payout_account_ref') or '').strip()
                updates['basic_salary'] = parse_decimal_input(request.POST.get('basic_salary') or str(emp.basic_salary), required=False, default=emp.basic_salary)
                updates['default_allowances'] = parse_decimal_input(request.POST.get('default_allowances') or str(emp.default_allowances), required=False, default=emp.default_allowances)
                updates['default_mobile_deduction'] = parse_decimal_input(request.POST.get('default_mobile_deduction') or str(emp.default_mobile_deduction), required=False, default=emp.default_mobile_deduction)
                updates['default_insurance_deduction'] = parse_decimal_input(request.POST.get('default_insurance_deduction') or str(emp.default_insurance_deduction), required=False, default=emp.default_insurance_deduction)

            EmployeeService.update_employee(
                emp,
                actor=request.user,
                can_edit_salary=can_edit_salary,
                salary_reason=(request.POST.get('salary_reason') or '').strip(),
                request=request,
                **updates,
            )
            ws_id = (request.POST.get('work_schedule') or '').strip()
            if ws_id.isdigit() and int(ws_id) != emp.work_schedule_id:
                ws_obj = WorkSchedule.objects.filter(pk=int(ws_id), is_active=True).first()
                if ws_obj:
                    from hr.schedule_service import WorkScheduleService
                    WorkScheduleService.assign_schedule(
                        employee=emp,
                        schedule=ws_obj,
                        effective_from=timezone.localdate(),
                        actor=request.user,
                        reason='تحديث جدول العمل من تعديل ملف الموظف',
                        request=request,
                    )
            messages.success(request, f"تم تحديث بيانات الموظف {emp.employee_code} بنجاح.")
            return redirect('hr_employee_detail', pk=emp.pk)
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    unlinked_users = get_scoped_queryset(
        User.objects.filter(Q(is_active=True, employee_profile__isnull=True) | Q(pk=emp.user_id)),
        request.user, 'user', 'view',
    ).order_by('name', 'username')
    role_defaults_map = {
        str(d.role_id): {
            'basic_salary': str(d.default_basic_salary),
            'allowances': str(d.default_allowances),
            'mobile': str(d.default_mobile_deduction),
            'insurance': str(d.default_insurance_deduction),
        }
        for d in RoleSalaryDefault.objects.all()
    } if can_edit_salary else {}
    return render(request, 'hr/employee_form.html', {
        'emp': emp,
        'is_edit': True,
        'form_data': form_data,
        'can_edit_salary': can_edit_salary,
        'can_view_sensitive': can_view_sensitive,
        'administrations': Administration.objects.filter(is_active=True),
        'departments': Department.objects.filter(is_active=True),
        'job_titles': JobTitle.objects.filter(is_active=True),
        'roles': Role.objects.filter(is_active=True).order_by('name'),
        'branches': CompanyBranch.objects.filter(is_active=True).order_by('name'),
        'work_schedules': WorkSchedule.objects.filter(is_active=True).order_by('-is_default', 'name'),
        'role_defaults_data': role_defaults_map,
        'role_defaults_json': json.dumps(role_defaults_map),
        'areas': areas,
        'managers': scoped_managers,
        'unlinked_users': unlinked_users,
        'marital_choices': Employee.MARITAL_CHOICES,
        'payout_methods': Employee.PAYOUT_METHODS,
        'today': timezone.localdate(),
    })


@require_POST
@require_permission('hr:employees/change_status')
def employee_change_status(request, pk):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    try:
        eff_date = date.fromisoformat(request.POST['effective_date']) if request.POST.get('effective_date') else timezone.localdate()
        EmployeeService.change_status(
            emp,
            new_status=request.POST.get('new_status', ''),
            actor=request.user,
            reason=request.POST.get('reason', ''),
            effective_date=eff_date,
            deactivate_linked_user=request.POST.get('deactivate_linked_user') == 'on',
            request=request,
        )
        messages.success(request, f"تم تحديث حالة الموظف {emp.employee_code} بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_employee_detail', pk=emp.pk)


@require_POST
@require_permission('hr:employees/change_status')
def employee_status_history_edit(request, pk, hist_id):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    get_object_or_404(EmployeeStatusHistory, pk=hist_id, employee=emp)
    next_url = request.POST.get('next') or f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=profile"
    try:
        eff_raw = (request.POST.get('effective_date') or '').strip()
        if not eff_raw:
            raise ValidationError("تاريخ السريان مطلوب.")
        eff_date = date.fromisoformat(eff_raw)
        EmployeeService.update_status_history(
            emp,
            hist_id,
            actor=request.user,
            new_status=(request.POST.get('new_status') or '').strip(),
            effective_date=eff_date,
            reason=request.POST.get('reason', ''),
            request=request,
        )
        messages.success(request, "تم تحديث سجل الحالة الوظيفية بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_employee_detail', pk=emp.pk)


@require_POST
@require_permission('hr:documents/manage')
def employee_document_upload(request, pk):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    uploaded_file = request.FILES.get('file')
    if not uploaded_file:
        messages.error(request, "يرجى اختيار ملف للرفع.")
        return redirect('hr_employee_detail', pk=emp.pk)
    try:
        from master_data.storage import R2StorageError
        doc_type = request.POST.get('document_type', 'other')
        if doc_type not in dict(EmployeeDocument.DOCUMENT_TYPES):
            raise ValidationError("نوع المستند المحدد غير صالح.")
        replace_id = request.POST.get('replace_document_id')
        replace_doc = EmployeeDocument.objects.filter(pk=replace_id, employee=emp).first() if (replace_id and str(replace_id).isdigit()) else None
        EmployeeService.upload_document(
            emp,
            uploaded_file=uploaded_file,
            document_type=doc_type,
            title=(request.POST.get('title') or '').strip(),
            actor=request.user,
            issue_date=date.fromisoformat(request.POST['issue_date']) if request.POST.get('issue_date') else None,
            expiry_date=date.fromisoformat(request.POST['expiry_date']) if request.POST.get('expiry_date') else None,
            notes=(request.POST.get('notes') or '').strip(),
            replace_document=replace_doc,
            request=request,
        )
        messages.success(request, "تم رفع المستند بنجاح.")
    except R2StorageError:
        messages.error(request, "تعذر رفع المستند إلى التخزين السحابي حالياً. يرجى المحاولة لاحقاً.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect(f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=documents")


@require_POST
@require_permission('hr:documents/manage')
def employee_document_edit(request, pk, doc_id):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    doc = get_object_or_404(EmployeeDocument, pk=doc_id, employee=emp)
    try:
        from master_data.storage import R2StorageError
        issue_raw = (request.POST.get('issue_date') or '').strip()
        expiry_raw = (request.POST.get('expiry_date') or '').strip()
        EmployeeService.update_document(
            doc,
            actor=request.user,
            document_type=(request.POST.get('document_type') or doc.document_type).strip(),
            title=(request.POST.get('title') or '').strip(),
            issue_date=date.fromisoformat(issue_raw) if issue_raw else None,
            expiry_date=date.fromisoformat(expiry_raw) if expiry_raw else None,
            notes=(request.POST.get('notes') or '').strip(),
            uploaded_file=request.FILES.get('file'),
            request=request,
        )
        messages.success(request, "تم تحديث بيانات المستند بنجاح.")
    except R2StorageError:
        messages.error(request, "تعذر رفع النسخة الجديدة إلى التخزين السحابي حالياً. يرجى المحاولة لاحقاً.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect(f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=documents")


@require_POST
@require_permission('hr:documents/manage')
def employee_document_archive(request, pk, doc_id):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    doc = get_object_or_404(EmployeeDocument, pk=doc_id, employee=emp)
    try:
        EmployeeService.archive_document(
            doc,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            request=request,
        )
        messages.success(request, "تم أرشفة المستند بنجاح مع الاحتفاظ بسجل التدقيق.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect(f"{reverse('hr_employee_detail', args=[emp.pk])}?tab=documents")


@require_permission(['hr:documents/view', 'hr:self_service/view'])
def employee_document_download(request, doc_id):
    doc = get_object_or_404(EmployeeDocument.objects.select_related('employee'), pk=doc_id)
    is_self = bool(doc.employee.user_id and doc.employee.user_id == request.user.pk)
    if not is_self:
        if not has_perm_or_admin(request.user, 'hr:documents/view') or not can_user_access_object(request.user, doc.employee, 'view'):
            raise PermissionDenied("غير مصرح لك بالوصول إلى هذا المستند.")
    if not doc.file:
        raise Http404("الملف غير موجود.")
    from django.conf import settings as dj_settings
    from django.http import HttpResponse
    from master_data.storage import R2StorageError
    if getattr(dj_settings, 'R2_ENABLED', False):
        try:
            storage = doc.file.storage
            if hasattr(storage, 'generate_presigned_url'):
                url = storage.generate_presigned_url(
                    doc.file.name,
                    download_filename=doc.original_filename or 'document',
                )
            else:
                url = doc.file.url
            return HttpResponseRedirect(url)
        except R2StorageError:
            return HttpResponse("تعذر الوصول إلى خدمة التخزين السحابي حالياً، يرجى المحاولة لاحقاً.", status=503)
    return FileResponse(doc.file.open('rb'), as_attachment=True, filename=doc.original_filename or 'document')


@require_permission(['hr:leaves/list', 'hr:self_service/view'])
def leave_attachment_download(request, pk):
    lr = get_object_or_404(LeaveRequest.objects.select_related('employee'), pk=pk)
    is_self = bool(lr.employee.user_id and lr.employee.user_id == request.user.pk)
    if not is_self:
        if not has_perm_or_admin(request.user, 'hr:leaves/list') or not can_user_access_object(request.user, lr, 'view'):
            raise PermissionDenied("غير مصرح لك بالوصول إلى مرفق طلب الإجازة هذا.")
    if not lr.attachment:
        raise Http404("المرفق غير موجود.")
    import os
    from django.conf import settings as dj_settings
    from django.http import HttpResponse
    from master_data.storage import R2StorageError
    filename = os.path.basename(lr.attachment.name) or f"leave_{lr.request_number}"
    if getattr(dj_settings, 'R2_ENABLED', False):
        try:
            storage = lr.attachment.storage
            if hasattr(storage, 'generate_presigned_url'):
                url = storage.generate_presigned_url(lr.attachment.name, download_filename=filename)
            else:
                url = lr.attachment.url
            return HttpResponseRedirect(url)
        except R2StorageError:
            return HttpResponse("تعذر الوصول إلى خدمة التخزين السحابي حالياً، يرجى المحاولة لاحقاً.", status=503)
    return FileResponse(lr.attachment.open('rb'), as_attachment=True, filename=filename)


def _apply_leaves_filters(request, qs):
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    status_dict = dict(LeaveRequest.STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_dict]
    raw_emp_ids = parse_multi_int(request.GET, 'employee')
    raw_lt_ids = parse_multi_int(request.GET, 'leave_type')
    search = request.GET.get('search', '').strip()
    start_dt, end_dt, date_preset, start_str, end_str = resolve_date_range(request, default_preset='all_time')
    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
    if raw_emp_ids:
        qs = qs.filter(employee_id__in=raw_emp_ids)
    if raw_lt_ids:
        qs = qs.filter(leave_type_id__in=raw_lt_ids)
    if start_dt:
        qs = qs.filter(end_date__gte=start_dt)
    if end_dt:
        qs = qs.filter(start_date__lte=end_dt)
    if search:
        qs = qs.filter(Q(request_number__icontains=search) | Q(employee__full_name__icontains=search) | Q(reason__icontains=search))
    return qs, {
        'status': selected_statuses[0] if len(selected_statuses) == 1 else '',
        'selected_statuses': selected_statuses,
        'emp_id': str(raw_emp_ids[0]) if len(raw_emp_ids) == 1 else '',
        'selected_emp_ids': [str(x) for x in raw_emp_ids],
        'lt_id': str(raw_lt_ids[0]) if len(raw_lt_ids) == 1 else '',
        'selected_lt_ids': [str(x) for x in raw_lt_ids],
        'search': search,
        'date_preset': date_preset,
        'start_str': start_str,
        'end_str': end_str,
    }


@require_permission(['hr:leaves/list', 'hr:self_service/view'])
def leaves_list(request):
    hr_cfg = HRSeedService.ensure_defaults()
    qs = get_scoped_queryset(
        LeaveRequest.objects.select_related('employee', 'leave_type', 'approved_by').prefetch_related('approval_logs__actor'),
        request.user, 'leaverequest', 'view'
    )
    qs, flv = _apply_leaves_filters(request, qs)
    status = flv['status']
    emp_id = flv['emp_id']
    lt_id = flv['lt_id']
    search = flv['search']
    date_preset = flv['date_preset']
    start_str = flv['start_str']
    end_str = flv['end_str']
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    can_edit_perm = has_perm_or_admin(request.user, 'hr:leaves/edit')
    can_approve_perm = has_perm_or_admin(request.user, 'hr:leaves/approve')
    can_cancel_self_perm = has_perm_or_admin(request.user, 'hr:leaves/create') or has_perm_or_admin(request.user, 'hr:self_service/view')
    page_lr_ids = [lr.pk for lr in page_obj]
    manage_lr_ids = set(
        get_scoped_queryset(
            LeaveRequest.objects.filter(pk__in=page_lr_ids),
            request.user, 'leaverequest', 'manage',
        ).values_list('pk', flat=True)
    ) if page_lr_ids and (can_edit_perm or can_approve_perm) else set()
    # Batch-check finalized payroll locks for leaves on this page (eliminates N+1)
    lock_candidates = [
        lr for lr in page_obj
        if lr.status in ('pending', 'approved')
        and (
            hr_cfg.lock_paid_leaves_in_finalized_payroll
            or LeaveService.get_effective_paid_percentage(lr) < Decimal('100.00')
        )
    ]
    locked_emp_periods = set()
    if lock_candidates:
        emp_ids_u = {lr.employee_id for lr in lock_candidates}
        locked_entries = PayrollEntry.objects.filter(
            employee_id__in=emp_ids_u,
            payroll_run__status__in=('approved', 'partially_paid', 'paid'),
        ).values_list('employee_id', 'payroll_run__period_start', 'payroll_run__period_end')
        for eid, ps, pe in locked_entries:
            locked_emp_periods.add((eid, ps, pe))

    def _is_locked_batch(lr):
        if not hr_cfg.lock_paid_leaves_in_finalized_payroll and LeaveService.get_effective_paid_percentage(lr) >= Decimal('100.00'):
            return False
        for eid, ps, pe in locked_emp_periods:
            if eid == lr.employee_id and ps <= lr.end_date and pe >= lr.start_date:
                return True
        return False

    for lr in page_obj:
        is_owner = bool((lr.employee.user_id and lr.employee.user_id == request.user.pk) or lr.created_by_id == request.user.pk)
        in_manage = lr.pk in manage_lr_ids
        lr_locked = _is_locked_batch(lr)
        lr.is_payroll_locked = lr_locked
        lr.can_edit_row = bool(
            (lr.status == 'pending' and not lr_locked and can_edit_perm and (is_owner or in_manage))
            or (lr.status == 'approved' and can_approve_perm and in_manage and not lr_locked)
        )
        lr.can_approve_row = bool(lr.status == 'pending' and not lr_locked and can_approve_perm and in_manage)
        lr.can_cancel_row = bool(
            (lr.status == 'pending' and can_approve_perm and in_manage)
            or (lr.status == 'approved' and can_approve_perm and in_manage and not lr_locked)
            or (lr.status == 'pending' and is_owner and (can_cancel_self_perm or can_approve_perm))
        )
    scoped_emps = get_scoped_queryset(Employee.objects.all().order_by('full_name'), request.user, 'employee', 'view')
    today = timezone.localdate()
    team_calendar = get_scoped_queryset(
        LeaveRequest.objects.filter(status='approved', end_date__gte=today).select_related('employee', 'leave_type').order_by('start_date'),
        request.user, 'leaverequest', 'view'
    )[:20] if has_perm_or_admin(request.user, 'hr:leaves/calendar') else []
    from master_data.filter_utils import build_active_filters
    scoped_emps_list = list(scoped_emps)
    scoped_emp_map = {str(e.id): e for e in scoped_emps_list}
    leave_types_list = list(LeaveType.objects.filter(is_active=True))
    lt_map = {str(lt.id): lt for lt in leave_types_list}
    lv_extra_chips = []
    status_dict = dict(LeaveRequest.STATUS_CHOICES)
    for st in flv['selected_statuses']:
        lv_extra_chips.append({'label': 'الحالة', 'value': status_dict.get(st, st), 'param': 'status', 'remove_value': st})
    for eid in flv['selected_emp_ids']:
        if eid in scoped_emp_map:
            lv_extra_chips.append({'label': 'الموظف', 'value': scoped_emp_map[eid].full_name, 'param': 'employee', 'remove_value': eid})
    for lid in flv['selected_lt_ids']:
        if lid in lt_map:
            lv_extra_chips.append({'label': 'نوع الإجازة', 'value': lt_map[lid].name, 'param': 'leave_type', 'remove_value': lid})
    active_filters = build_active_filters(
        search=search,
        date_preset=date_preset or '',
        default_date_preset='all_time',
        start_str=start_str or '',
        end_str=end_str or '',
        start_param='date_from',
        end_param='date_to',
        extra_chips=lv_extra_chips,
    )
    return render(request, 'hr/leaves_list.html', {
        'page_obj': page_obj,
        'active_filters': active_filters,
        'employees': scoped_emps_list,
        'emp_options': [{'value': str(e.id), 'label': e.full_name} for e in scoped_emps_list],
        'leave_types': leave_types_list,
        'lt_options': [{'value': str(lt.id), 'label': lt.name} for lt in leave_types_list],
        'carryover_types': LeaveType.objects.filter(is_active=True, allow_carry_over=True),
        'status_choices': LeaveRequest.STATUS_CHOICES,
        'selected_status': status,
        'selected_statuses': flv['selected_statuses'],
        'selected_emp': emp_id,
        'selected_emp_ids': flv['selected_emp_ids'],
        'selected_lt': lt_id,
        'selected_lt_ids': flv['selected_lt_ids'],
        'date_preset': date_preset or 'all_time',
        'date_from': start_str or '',
        'date_to': end_str or '',
        'search': search,
        'team_calendar': team_calendar,
        'quotas_confirmed': hr_cfg.quotas_confirmed,
        'weekend_days_label': LeaveService.format_weekend_days_ar(hr_cfg),
        'require_rejection_reason': hr_cfg.require_rejection_reason,
        'require_cancellation_reason': hr_cfg.require_cancellation_reason,
        'can_override_leave_rules': has_perm_or_admin(request.user, 'hr:leaves/override_rules'),
        'can_create': has_perm_or_admin(request.user, 'hr:leaves/create'),
        'can_edit': has_perm_or_admin(request.user, 'hr:leaves/edit'),
        'can_approve': has_perm_or_admin(request.user, 'hr:leaves/approve'),
        'can_manage_balances': has_perm_or_admin(request.user, 'hr:leaves/manage_balances'),
        'can_export': has_perm_or_admin(request.user, 'hr:leaves/export'),
        'today': today,
        'cur_year': today.year,
    })


@require_permission('hr:leaves/export')
def leaves_export(request):
    qs = get_scoped_queryset(
        LeaveRequest.objects.select_related('employee', 'leave_type', 'approved_by'),
        request.user, 'leaverequest', 'view',
    )
    qs, _ = _apply_leaves_filters(request, qs)
    headers = [
        'رقم الطلب', 'كود الموظف', 'الموظف', 'نوع الإجازة', 'من تاريخ', 'إلى تاريخ',
        'نصف يوم', 'عدد الأيام', 'الحالة', 'السبب', 'المعتمد', 'ملاحظات القرار',
    ]
    rows = [
        [
            lr.request_number,
            lr.employee.employee_code,
            lr.employee.full_name,
            lr.leave_type.name,
            str(lr.start_date),
            str(lr.end_date),
            lr.get_half_day_period_display() if lr.is_half_day else 'يوم كامل',
            float(lr.days_count),
            lr.get_status_display(),
            lr.reason or '',
            lr.approved_by.name if lr.approved_by else '-',
            lr.decision_notes or '',
        ]
        for lr in qs
    ]
    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='hr',
        actor=request.user,
        record_name='WEA_Leaves',
        new_values={'row_count': len(rows)},
        description=f"تصدير سجل الإجازات ({len(rows)} سجل)",
        request=request,
    )
    return _export_excel_rows(
        headers=headers,
        rows=rows,
        filename=f"WEA_Leaves_{timezone.localdate()}",
        title="سجل طلبات الإجازات",
        user=request.user,
    )


@require_permission(['hr:leaves/create', 'hr:leaves/edit', 'hr:leaves/list', 'hr:self_service/view'])
def leave_preview_api(request):
    scoped_emps = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'view')
    emp_id = request.GET.get('employee')
    lt_id = request.GET.get('leave_type')
    s_str = request.GET.get('start_date')
    e_str = request.GET.get('end_date')
    excl_id = request.GET.get('exclude_id')
    is_half_day = request.GET.get('is_half_day') in ('1', 'true', 'on')
    half_day_period = (request.GET.get('half_day_period') or '').strip()
    if not (emp_id and lt_id and s_str and e_str):
        return JsonResponse({'valid': False, 'errors': ['يرجى استكمال الموظف ونوع الإجازة وتواريخها.']}, status=400)
    emp = get_object_or_404(scoped_emps, pk=emp_id)
    excl_pk = int(excl_id) if (excl_id and excl_id.isdigit()) else None
    lt_qs = LeaveType.objects.filter(is_active=True)
    if excl_pk:
        orig_lr = LeaveRequest.objects.filter(pk=excl_pk).only('leave_type_id').first()
        if orig_lr:
            lt_qs = LeaveType.objects.filter(Q(is_active=True) | Q(pk=orig_lr.leave_type_id))
    lt = get_object_or_404(lt_qs, pk=lt_id)
    try:
        s_date = date.fromisoformat(s_str)
        e_date = date.fromisoformat(e_str)
    except ValueError:
        return JsonResponse({'valid': False, 'errors': ['تنسيق التاريخ غير صالح.']}, status=400)
    preview = LeaveService.preview_request(
        employee=emp,
        leave_type=lt,
        start_date=s_date,
        end_date=e_date,
        is_half_day=is_half_day,
        half_day_period=half_day_period,
        reason=(request.GET.get('reason') or '').strip(),
        exclude_request_id=excl_pk,
    )
    return JsonResponse(preview)


@require_POST
@require_permission('hr:leaves/manage_balances')
def leave_carryover_approve(request):
    scoped_emps = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    try:
        emp = get_object_or_404(scoped_emps, pk=request.POST.get('employee'))
        lt = get_object_or_404(LeaveType, pk=request.POST.get('leave_type'))
        from_year = int(request.POST.get('from_year'))
        to_year = int(request.POST.get('to_year'))
        days = parse_decimal_input(request.POST.get('days'), required=True)
        LeaveService.approve_carryover(
            employee=emp, leave_type=lt, from_year=from_year, to_year=to_year,
            days=days, actor=request.user, notes=request.POST.get('notes', ''), request=request,
        )
        messages.success(request, f"تم اعتماد ترحيل {days} يوم إجازة للموظف {emp.full_name} من {from_year} إلى {to_year}.")
    except (ValidationError, ValueError, TypeError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_leaves_list')


@require_POST
@require_permission('hr:leaves/manage_balances')
def leave_balance_adjust(request):
    scoped_emps = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    next_url = (request.POST.get('next') or '').strip()
    try:
        emp = get_object_or_404(scoped_emps, pk=request.POST.get('employee'))
        lt = get_object_or_404(LeaveType, pk=request.POST.get('leave_type'))
        year = int(request.POST.get('year') or timezone.localdate().year)
        mode = request.POST.get('adjust_mode', 'delta')
        delta_val = None
        target_val = None
        if mode == 'target':
            target_val = parse_decimal_input(request.POST.get('target_remaining'), required=True)
        else:
            delta_val = parse_decimal_input(request.POST.get('delta_days'), required=True)
        bal = LeaveService.adjust_balance(
            employee=emp,
            leave_type=lt,
            year=year,
            delta_days=delta_val,
            target_remaining=target_val,
            reason=request.POST.get('reason', ''),
            actor=request.user,
            request=request,
        )
        messages.success(request, f"تم تعديل رصيد ({lt.name}) للموظف {emp.full_name} ليصبح المتبقي {bal.remaining_days} يوم.")
    except (ValidationError, ValueError, TypeError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_leaves_list')


@require_POST
@require_permission('hr:leaves/approve')
def leaves_bulk_action(request):
    lr_ids = [int(x) for x in request.POST.getlist('leave_ids') if str(x).isdigit()]
    action = request.POST.get('bulk_action', '').strip()
    notes = request.POST.get('notes', '')
    if not lr_ids or action not in ('approve', 'reject'):
        messages.warning(request, "يرجى تحديد طلب واحد على الأقل وإجراء صالح.")
        return redirect('hr_leaves_list')
    done = 0
    scoped_lrs = get_scoped_queryset(
        LeaveRequest.objects.filter(pk__in=lr_ids, status='pending').select_related('employee', 'leave_type'),
        request.user, 'leaverequest', 'manage',
    )
    for lr in scoped_lrs:
        try:
            if action == 'approve':
                LeaveService.approve_request(lr, request.user, notes=notes or 'اعتماد جماعي', request=request)
            else:
                LeaveService.reject_request(lr, request.user, notes=notes or 'رفض جماعي', request=request)
            done += 1
        except ValidationError:
            continue
    messages.success(request, f"تم تنفيذ الإجراء على {done} طلب إجازة بنجاح.")
    return redirect('hr_leaves_list')


@require_permission('hr:leaves/manage_balances')
def leaves_balances_manage(request):
    from hr.models import LeaveBalance, LeaveBalanceLedger
    from master_data.filter_utils import build_active_filters, parse_multi_int
    HRSeedService.ensure_defaults()
    today = timezone.localdate()
    try:
        year = int(request.GET.get('year') or today.year)
    except (TypeError, ValueError):
        year = today.year
    if year < today.year - 5 or year > today.year + 2:
        year = today.year
    raw_emp_ids = parse_multi_int(request.GET, 'employee')
    raw_lt_ids = parse_multi_int(request.GET, 'leave_type')
    emp_id = str(raw_emp_ids[0]) if len(raw_emp_ids) == 1 else ''
    lt_id = str(raw_lt_ids[0]) if len(raw_lt_ids) == 1 else ''

    scoped_emps = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'on_leave')).select_related('department', 'assigned_branch'),
        request.user, 'employee', 'manage',
    ).order_by('full_name')
    scoped_emps_list = list(scoped_emps)
    scoped_emp_map = {e.id: e for e in scoped_emps_list}

    # Strictly read-only on GET (no DB writes on GET); balances are created via employee creation, leave actions, or explicit recalculate POST.
    selected_emp_ids = []
    if raw_emp_ids:
        auth_eids = [eid for eid in raw_emp_ids if eid in scoped_emp_map]
        selected_emp_ids = auth_eids
        target_emps = scoped_emps.filter(pk__in=auth_eids) if auth_eids else scoped_emps.none()
    else:
        target_emps = scoped_emps

    bal_qs = LeaveBalance.objects.filter(
        employee__in=target_emps, year=year
    ).select_related('employee', 'leave_type').order_by('employee__full_name', 'leave_type__id')
    all_leave_types = list(LeaveType.objects.filter(is_active=True).order_by('id'))
    lt_map = {lt.id: lt for lt in all_leave_types}
    selected_lt_ids = []
    if raw_lt_ids:
        valid_lt_ids = [lid for lid in raw_lt_ids if lid in lt_map]
        selected_lt_ids = valid_lt_ids
        bal_qs = bal_qs.filter(leave_type_id__in=valid_lt_ids) if valid_lt_ids else bal_qs.none()

    paginator, page_obj = paginate_queryset(request, bal_qs, default_per_page=30)

    ledger_qs = LeaveBalanceLedger.objects.filter(
        balance__employee__in=target_emps
    ).select_related('balance__employee', 'balance__leave_type', 'actor').order_by('-created_at')[:30]

    carryover_types = LeaveType.objects.filter(is_active=True, allow_carry_over=True).order_by('id')
    bal_chips = []
    if year != today.year:
        bal_chips.append({'label': 'السنة', 'value': str(year), 'param': 'year', 'remove_value': ''})
    for eid in selected_emp_ids:
        bal_chips.append({'label': 'الموظف', 'value': scoped_emp_map[eid].full_name, 'param': 'employee', 'remove_value': str(eid)})
    for lid in selected_lt_ids:
        bal_chips.append({'label': 'نوع الإجازة', 'value': lt_map[lid].name, 'param': 'leave_type', 'remove_value': str(lid)})
    active_filters = build_active_filters(extra_chips=bal_chips)

    return render(request, 'hr/leaves_balances.html', {
        'page_obj': page_obj,
        'active_filters': active_filters,
        'ledger_rows': ledger_qs,
        'employees': scoped_emps_list,
        'emp_options': [{'value': str(e.id), 'label': e.full_name} for e in scoped_emps_list],
        'leave_types': all_leave_types,
        'lt_options': [{'value': str(lt.id), 'label': lt.name} for lt in all_leave_types],
        'carryover_types': carryover_types,
        'year': year,
        'cur_year': today.year,
        'selected_emp': emp_id,
        'selected_emp_ids': [str(x) for x in selected_emp_ids],
        'selected_leave_type': lt_id,
        'selected_lt_ids': [str(x) for x in selected_lt_ids],
        'today': today,
    })


@require_POST
@require_permission('hr:leaves/manage_balances')
def leave_balance_recalculate(request):
    scoped_emps = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'on_leave')),
        request.user, 'employee', 'manage',
    )
    year_raw = (request.POST.get('year') or '').strip()
    year = int(year_raw) if year_raw.isdigit() else timezone.localdate().year
    emp_raw = (request.POST.get('employee') or '').strip()
    lt_raw = (request.POST.get('leave_type') or '').strip()
    next_url = (request.POST.get('next') or '').strip()
    active_lts = (
        list(LeaveType.objects.filter(pk=int(lt_raw), is_active=True))
        if lt_raw.isdigit()
        else list(LeaveType.objects.filter(is_active=True))
    )
    try:
        if emp_raw.isdigit():
            emp = get_object_or_404(scoped_emps, pk=int(emp_raw))
            LeaveService.ensure_employee_balances(emp, year, actor=request.user)
            for lt in active_lts:
                LeaveService.recalculate_balance(emp, lt, year, actor=request.user, request=request)
            messages.success(request, f"تم تحديث وإعادة احتساب أرصدة الإجازات للموظف {emp.full_name} لعام {year}.")
            default_url = f"{reverse('hr_leaves_balances')}?year={year}&employee={emp.pk}"
        else:
            recalculated = 0
            skipped = 0
            for emp in scoped_emps:
                LeaveService.ensure_employee_balances(emp, year, actor=request.user)
                for lt in active_lts:
                    try:
                        LeaveService.recalculate_balance(emp, lt, year, actor=request.user, request=request)
                    except ValidationError:
                        skipped += 1
                recalculated += 1
            msg = f"تمت إعادة احتساب أرصدة الإجازات لعدد {recalculated} موظف لعام {year}."
            if skipped:
                msg += f" (تم تخطي {skipped} رصيد لا يمكن خفضه دون المستهلك)."
            messages.success(request, msg)
            default_url = f"{reverse('hr_leaves_balances')}?year={year}"
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
        default_url = f"{reverse('hr_leaves_balances')}?year={year}"
    if next_url:
        return _safe_redirect(request, next_url, 'hr_leaves_balances')
    return redirect(default_url)


@require_permission('hr:leaves/create')
def leave_request_create(request):
    hr_cfg = HRSeedService.ensure_defaults()
    self_emp = getattr(request.user, 'employee_profile', None)
    scoped_manage = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'on_leave')).order_by('full_name'),
        request.user, 'employee', 'manage',
    )
    if self_emp and not scoped_manage.filter(pk=self_emp.pk).exists():
        scoped_emps = list(scoped_manage) + [self_emp]
    else:
        scoped_emps = list(scoped_manage)
    active_leave_types = LeaveType.objects.filter(is_active=True).select_related('deducts_from_parent_type')
    can_override_leave_rules = has_perm_or_admin(request.user, 'hr:leaves/override_rules')
    weekend_days_label = LeaveService.format_weekend_days_ar(hr_cfg)

    if request.method == 'GET':
        pre_emp = request.GET.get('employee', '').strip()
        if not pre_emp and self_emp:
            pre_emp = str(self_emp.pk)
        next_url = _sanitize_next_url(request, request.GET.get('next', ''))
        return render(request, 'hr/leave_form.html', {
            'is_edit': False,
            'lr': None,
            'form_data': None,
            'employees': scoped_emps,
            'leave_types': active_leave_types,
            'preselected_employee': pre_emp,
            'next_url': next_url,
            'today': timezone.localdate(),
            'half_day_choices': LeaveRequest.HALF_DAY_PERIOD_CHOICES,
            'weekend_days_label': weekend_days_label,
            'can_override_leave_rules': can_override_leave_rules,
        })
    emp_id = request.POST.get('employee')
    next_url = _sanitize_next_url(request, (request.POST.get('next') or '').strip())
    if emp_id:
        if self_emp and str(self_emp.pk) == str(emp_id):
            emp = self_emp
        else:
            emp = get_object_or_404(scoped_manage, pk=emp_id)
    else:
        emp = self_emp
        if not emp:
            messages.error(request, "يرجى اختيار الموظف.")
            return _safe_redirect(request, next_url, 'hr_leaves_list')
    try:
        lt = LeaveType.objects.filter(pk=request.POST.get('leave_type'), is_active=True).first()
        if not lt:
            raise ValidationError("نوع الإجازة المختار غير صالح أو غير نشط.")
        s_date = date.fromisoformat(request.POST['start_date'])
        e_date = date.fromisoformat(request.POST['end_date'])
        is_half_day = request.POST.get('is_half_day') in ('1', 'true', 'on')
        half_day_period = (request.POST.get('half_day_period') or '').strip() if is_half_day else ''
        override_rules = request.POST.get('override_rules') in ('1', 'true', 'on')
        override_reason = (request.POST.get('override_reason') or '').strip()
        lr = LeaveService.submit_request(
            employee=emp,
            leave_type=lt,
            start_date=s_date,
            end_date=e_date,
            actor=request.user,
            reason=request.POST.get('reason', ''),
            attachment=request.FILES.get('attachment'),
            is_half_day=is_half_day,
            half_day_period=half_day_period,
            override_rules=override_rules,
            override_reason=override_reason,
            request=request,
        )
        messages.success(request, f"تم تقديم طلب الإجازة {lr.request_number} ({lr.days_count} يوم عمل).")
        return _safe_redirect(request, next_url, 'hr_leaves_list')
    except (ValidationError, ValueError, KeyError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
        return render(request, 'hr/leave_form.html', {
            'is_edit': False,
            'lr': None,
            'form_data': request.POST,
            'employees': scoped_emps,
            'leave_types': active_leave_types,
            'preselected_employee': str(emp.pk) if emp else '',
            'next_url': next_url,
            'today': timezone.localdate(),
            'half_day_choices': LeaveRequest.HALF_DAY_PERIOD_CHOICES,
            'weekend_days_label': weekend_days_label,
            'can_override_leave_rules': can_override_leave_rules,
        }, status=400)


@require_permission(['hr:leaves/edit', 'hr:leaves/approve'])
def leave_request_edit(request, pk):
    hr_cfg = HRSeedService.ensure_defaults()
    scoped = get_scoped_queryset(LeaveRequest.objects.select_related('employee', 'leave_type'), request.user, 'leaverequest', 'view')
    lr = get_object_or_404(scoped, pk=pk)
    is_owner = bool((lr.employee.user_id and lr.employee.user_id == request.user.pk) or lr.created_by_id == request.user.pk)
    can_manage = bool(has_perm_or_admin(request.user, 'hr:leaves/edit') and can_user_access_object(request.user, lr, 'manage'))
    can_approve = bool(has_perm_or_admin(request.user, 'hr:leaves/approve') and can_user_access_object(request.user, lr, 'approve'))
    if lr.status == 'pending':
        if not can_manage and not (is_owner and has_perm_or_admin(request.user, 'hr:leaves/edit')):
            raise PermissionDenied("غير مصرح لك بتعديل طلب الإجازة هذا.")
    elif lr.status == 'approved':
        if not can_approve:
            raise PermissionDenied("تعديل الإجازة المعتمدة يتطلب صلاحية اعتماد الإجازات ضمن نطاق صلاحياتك.")
    else:
        messages.error(request, "يمكن تعديل طلبات الإجازات قيد المراجعة أو المعتمدة فقط.")
        return _safe_redirect(request, request.GET.get('next', '') or request.POST.get('next', ''), 'hr_leaves_list')

    leave_types_qs = LeaveType.objects.filter(Q(is_active=True) | Q(pk=lr.leave_type_id)).select_related('deducts_from_parent_type')
    can_override_leave_rules = has_perm_or_admin(request.user, 'hr:leaves/override_rules')
    weekend_days_label = LeaveService.format_weekend_days_ar(hr_cfg)

    if request.method == 'GET':
        if LeaveService.is_leave_locked_by_payroll(lr):
            messages.error(request, "لا يمكن تعديل إجازة مرتبطة بفترة كشف مرتبات معتمد.")
            return _safe_redirect(request, request.GET.get('next', ''), 'hr_leaves_list')
        return render(request, 'hr/leave_form.html', {
            'is_edit': True,
            'lr': lr,
            'form_data': None,
            'employees': [lr.employee],
            'leave_types': leave_types_qs,
            'preselected_employee': str(lr.employee_id),
            'next_url': _sanitize_next_url(request, request.GET.get('next', '')),
            'today': timezone.localdate(),
            'half_day_choices': LeaveRequest.HALF_DAY_PERIOD_CHOICES,
            'weekend_days_label': weekend_days_label,
            'can_override_leave_rules': can_override_leave_rules,
        })
    next_url = _sanitize_next_url(request, (request.POST.get('next') or '').strip())
    try:
        lt = LeaveType.objects.filter(Q(is_active=True) | Q(pk=lr.leave_type_id), pk=request.POST.get('leave_type')).first()
        if not lt:
            raise ValidationError("نوع الإجازة المختار غير صالح أو غير نشط.")
        s_date = date.fromisoformat(request.POST['start_date'])
        e_date = date.fromisoformat(request.POST['end_date'])
        is_half_day = request.POST.get('is_half_day') in ('1', 'true', 'on')
        half_day_period = (request.POST.get('half_day_period') or '').strip() if is_half_day else ''
        override_rules = request.POST.get('override_rules') in ('1', 'true', 'on')
        override_reason = (request.POST.get('override_reason') or '').strip()
        LeaveService.update_request(
            lr=lr,
            leave_type=lt,
            start_date=s_date,
            end_date=e_date,
            actor=request.user,
            reason=request.POST.get('reason', ''),
            attachment=request.FILES.get('attachment'),
            is_half_day=is_half_day,
            half_day_period=half_day_period,
            override_rules=override_rules,
            override_reason=override_reason,
            request=request,
        )
        messages.success(request, f"تم تحديث طلب الإجازة {lr.request_number} بنجاح.")
        return _safe_redirect(request, next_url, 'hr_leaves_list')
    except (ValidationError, ValueError, KeyError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
        return render(request, 'hr/leave_form.html', {
            'is_edit': True,
            'lr': lr,
            'form_data': request.POST,
            'employees': [lr.employee],
            'leave_types': leave_types_qs,
            'preselected_employee': str(lr.employee_id),
            'next_url': next_url,
            'today': timezone.localdate(),
            'half_day_choices': LeaveRequest.HALF_DAY_PERIOD_CHOICES,
            'weekend_days_label': weekend_days_label,
            'can_override_leave_rules': can_override_leave_rules,
        }, status=400)


@require_POST
@require_permission(['hr:leaves/approve', 'hr:leaves/create', 'hr:self_service/view'])
def leave_request_action(request, pk, action):
    next_url = (request.POST.get('next') or '').strip()
    if action in ('approve', 'reject'):
        if not has_perm_or_admin(request.user, 'hr:leaves/approve'):
            raise PermissionDenied("ليس لديك صلاحية اعتماد أو رفض طلبات الإجازات.")
        scoped = get_scoped_queryset(LeaveRequest.objects.all(), request.user, 'leaverequest', 'manage')
    elif action == 'cancel':
        scope_type = 'manage' if has_perm_or_admin(request.user, 'hr:leaves/approve') else 'view'
        scoped = get_scoped_queryset(LeaveRequest.objects.all(), request.user, 'leaverequest', scope_type)
    else:
        messages.error(request, "الإجراء المطلوب غير صالح.")
        return _safe_redirect(request, next_url, 'hr_leaves_list')

    lr = get_object_or_404(scoped, pk=pk)
    notes = (request.POST.get('notes') or request.POST.get('reason') or '').strip()
    try:
        if action == 'approve':
            override_rules = request.POST.get('override_rules') in ('1', 'true', 'on')
            override_reason = (request.POST.get('override_reason') or '').strip()
            LeaveService.approve_request(
                lr, request.user, notes=notes,
                override_rules=override_rules, override_reason=override_reason,
                request=request,
            )
            messages.success(request, f"تم اعتماد طلب الإجازة {lr.request_number}.")
        elif action == 'reject':
            LeaveService.reject_request(lr, request.user, notes=notes, request=request)
            messages.success(request, f"تم رفض طلب الإجازة {lr.request_number}.")
        elif action == 'cancel':
            LeaveService.cancel_request(lr, request.user, reason=notes, request=request)
            messages.success(request, f"تم إلغاء طلب الإجازة {lr.request_number}.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_leaves_list')


def _apply_attendance_filters(request, qs, scoped_emp_map=None):
    """Shared filter pipeline for attendance_list and attendance_export (DRY)."""
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import build_active_filters, parse_multi_int, parse_multi_str

    if scoped_emp_map is None:
        scoped_emps = get_scoped_queryset(
            Employee.objects.all().order_by('full_name'),
            request.user, 'employee', 'view',
        )
        scoped_emp_map = {e.id: e for e in scoped_emps}

    raw_emp_ids = parse_multi_int(request.GET, 'employee')
    raw_branch_ids = parse_multi_int(request.GET, 'branch')
    raw_dept_ids = parse_multi_int(request.GET, 'department')
    status_dict = dict(AttendanceRecord.STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_dict or s == 'late_effective']
    gps_labels = {'verified': 'موقع موثق', 'bypassed': 'تجاوز / استثناء', 'suspicious': 'مشبوه', 'alerts': 'تجاوز أو مشبوه'}
    selected_gps_statuses = [g for g in parse_multi_str(request.GET, 'gps_status') if g in gps_labels]
    missing_checkout = request.GET.get('missing_checkout', '').strip()
    search = request.GET.get('search', '').strip()
    start_dt, end_dt, preset, start_str, end_str = resolve_date_range(request, default_preset='')

    extra_chips = []
    selected_emp_ids = []
    if raw_emp_ids:
        auth_eids = [eid for eid in raw_emp_ids if eid in scoped_emp_map]
        if auth_eids:
            selected_emp_ids = auth_eids
            qs = qs.filter(employee_id__in=auth_eids)
            for eid in auth_eids:
                extra_chips.append({'label': 'الموظف', 'value': scoped_emp_map[eid].full_name, 'param': 'employee', 'remove_value': str(eid)})
        else:
            qs = qs.none()

    selected_branch_ids = []
    if raw_branch_ids:
        br_map = {b.id: b for b in CompanyBranch.objects.filter(pk__in=raw_branch_ids)}
        valid_bids = [bid for bid in raw_branch_ids if bid in br_map]
        if valid_bids:
            selected_branch_ids = valid_bids
            qs = qs.filter(Q(check_in_branch_id__in=valid_bids) | Q(assigned_branch_snapshot_id__in=valid_bids) | Q(employee__assigned_branch_id__in=valid_bids))
            for bid in valid_bids:
                extra_chips.append({'label': 'الفرع', 'value': br_map[bid].name, 'param': 'branch', 'remove_value': str(bid)})
        else:
            qs = qs.none()

    selected_dept_ids = []
    if raw_dept_ids:
        d_map = {d.id: d for d in Department.objects.filter(pk__in=raw_dept_ids)}
        valid_dids = [did for did in raw_dept_ids if did in d_map]
        if valid_dids:
            selected_dept_ids = valid_dids
            qs = qs.filter(employee__department_id__in=valid_dids)
            for did in valid_dids:
                extra_chips.append({'label': 'القسم', 'value': d_map[did].name, 'param': 'department', 'remove_value': str(did)})
        else:
            qs = qs.none()

    if selected_statuses:
        st_q = Q()
        reg_sts = [s for s in selected_statuses if s != 'late_effective']
        if reg_sts:
            st_q |= Q(status__in=reg_sts)
        if 'late_effective' in selected_statuses:
            st_q |= Q(status='late') | Q(late_minutes__gt=0)
        qs = qs.filter(st_q)
        for s in selected_statuses:
            lbl = 'متأخر' if s == 'late_effective' else status_dict.get(s, s)
            extra_chips.append({'label': 'الحالة', 'value': lbl, 'param': 'status', 'remove_value': s})

    if missing_checkout == '1':
        qs = qs.filter(check_in_at__isnull=False, check_out_at__isnull=True)
        extra_chips.append({'label': 'الانصراف', 'value': 'بدون تسجيل انصراف', 'param': 'missing_checkout', 'remove_value': ''})

    if selected_gps_statuses:
        gps_q = Q()
        if 'verified' in selected_gps_statuses:
            gps_q |= Q(gps_verification_status='verified')
        if 'bypassed' in selected_gps_statuses:
            gps_q |= Q(gps_verification_status__in=('bypassed', 'exception_approved'))
        if 'suspicious' in selected_gps_statuses:
            gps_q |= Q(gps_integrity_status__in=('suspicious', 'confirmed_manipulation'))
        if 'alerts' in selected_gps_statuses:
            gps_q |= (
                Q(gps_verification_status__in=('bypassed', 'exception_approved'))
                | Q(gps_integrity_status__in=('suspicious', 'confirmed_manipulation'))
            )
        qs = qs.filter(gps_q)
        for gf in selected_gps_statuses:
            extra_chips.append({'label': 'تحقق GPS', 'value': gps_labels[gf], 'param': 'gps_status', 'remove_value': gf})

    if start_dt:
        qs = qs.filter(work_date__gte=start_dt)
    if end_dt:
        qs = qs.filter(work_date__lte=end_dt)
    if search:
        qs = qs.filter(Q(employee__full_name__icontains=search) | Q(employee__employee_code__icontains=search))

    active_filters = build_active_filters(
        search=search,
        date_preset=preset or '',
        default_date_preset='',
        start_str=start_str or '',
        end_str=end_str or '',
        start_param='start_date',
        end_param='end_date',
        extra_chips=extra_chips,
    )
    return qs, {
        'emp_id': str(selected_emp_ids[0]) if len(selected_emp_ids) == 1 else '',
        'selected_emp_ids': [str(x) for x in selected_emp_ids],
        'branch_id': str(selected_branch_ids[0]) if len(selected_branch_ids) == 1 else '',
        'selected_branch_ids': [str(x) for x in selected_branch_ids],
        'dept_id': str(selected_dept_ids[0]) if len(selected_dept_ids) == 1 else '',
        'selected_dept_ids': [str(x) for x in selected_dept_ids],
        'status': selected_statuses[0] if len(selected_statuses) == 1 else '',
        'selected_statuses': selected_statuses,
        'gps_status': selected_gps_statuses[0] if len(selected_gps_statuses) == 1 else '',
        'selected_gps_statuses': selected_gps_statuses,
        'missing_checkout': missing_checkout,
        'search': search,
        'start_dt': start_dt,
        'end_dt': end_dt,
        'preset': preset or '',
        'start_str': start_str or '',
        'end_str': end_str or '',
        'active_filters': active_filters,
    }


@require_permission(['hr:attendance/list', 'hr:attendance/checkin', 'hr:self_service/view'])
def attendance_list(request):
    from django.db.models import Count, Sum
    hr_cfg = HRSeedService.ensure_defaults()

    qs = get_scoped_queryset(
        AttendanceRecord.objects.select_related(
            'employee', 'employee__department', 'employee__assigned_branch',
            'check_in_branch', 'check_out_branch', 'assigned_branch_snapshot', 'schedule',
        ),
        request.user, 'attendancerecord', 'view'
    )
    scoped_emps = get_scoped_queryset(
        Employee.objects.all().order_by('full_name'),
        request.user, 'employee', 'view',
    )
    scoped_emp_map = {e.id: e for e in scoped_emps}

    qs, f_att = _apply_attendance_filters(request, qs, scoped_emp_map=scoped_emp_map)
    emp_id = f_att['emp_id']
    branch_id = f_att['branch_id']
    dept_id = f_att['dept_id']
    status = f_att['status']
    gps_status = f_att['gps_status']
    missing_checkout = f_att['missing_checkout']
    search = f_att['search']
    preset = f_att['preset']
    start_str = f_att['start_str']
    end_str = f_att['end_str']
    active_filters = f_att['active_filters']

    # 1-query SQL KPI statistics over the full filtered queryset
    att_stats = qs.aggregate(
        total_records=Count('id'),
        attended_count=Count('id', filter=Q(status__in=('present', 'late', 'partial'))),
        present_count=Count('id', filter=Q(status='present')),
        late_count=Count('id', filter=Q(status='late') | Q(late_minutes__gt=0)),
        partial_count=Count('id', filter=Q(status='partial')),
        absent_count=Count('id', filter=Q(status='absent')),
        on_leave_count=Count('id', filter=Q(status='on_leave')),
        missing_checkout_count=Count('id', filter=Q(check_in_at__isnull=False, check_out_at__isnull=True)),
        total_worked_minutes=Sum('worked_minutes', filter=Q(check_in_at__isnull=False, check_out_at__isnull=False)),
        total_late_minutes=Sum('late_minutes'),
        total_early_minutes=Sum('early_departure_minutes'),
        total_overtime_minutes=Sum('overtime_minutes'),
        verified_gps_count=Count('id', filter=Q(gps_verification_status='verified')),
        bypass_gps_count=Count('id', filter=Q(gps_verification_status__in=('bypassed', 'exception_approved'))),
        suspicious_gps_count=Count('id', filter=Q(gps_integrity_status__in=('suspicious', 'confirmed_manipulation'))),
        gps_alerts_count=Count(
            'id',
            filter=Q(gps_verification_status__in=('bypassed', 'exception_approved'))
            | Q(gps_integrity_status__in=('suspicious', 'confirmed_manipulation')),
        ),
    )
    attended_n = att_stats['attended_count'] or 0
    absent_n = att_stats['absent_count'] or 0
    rate_denom = attended_n + absent_n
    att_stats['attendance_rate'] = round((attended_n * 100.0) / rate_denom, 1) if rate_denom > 0 else None
    total_worked_min = att_stats['total_worked_minutes'] or 0
    att_stats['total_worked_hours_fmt'] = f"{total_worked_min // 60}:{total_worked_min % 60:02d}"

    # Collapsible per-employee summary (1 SQL query)
    employee_summary_rows = list(
        qs.values('employee_id', 'employee__employee_code', 'employee__full_name')
        .annotate(
            present_days=Count('id', filter=Q(status='present')),
            late_days=Count('id', filter=Q(status='late')),
            partial_days=Count('id', filter=Q(status='partial')),
            absent_days=Count('id', filter=Q(status='absent')),
            leave_days=Count('id', filter=Q(status='on_leave')),
            worked_min=Sum('worked_minutes'),
            late_min=Sum('late_minutes'),
            overtime_min=Sum('overtime_minutes'),
        )
        .order_by('employee__full_name')[:100]
    )
    for row in employee_summary_rows:
        wm = row['worked_min'] or 0
        row['worked_fmt'] = f"{wm // 60}:{wm % 60:02d}"

    from datetime import timedelta
    today = timezone.localdate()
    my_emp = getattr(request.user, 'employee_profile', None)
    shift_state = AttendanceService.get_shift_attendance_state(request.user)
    my_today = shift_state['active_record']
    my_pending_exceptions = (
        AttendanceExceptionRequest.objects.filter(employee=my_emp, work_date=today, status='pending')
        if my_emp else AttendanceExceptionRequest.objects.none()
    )
    my_rejected_exceptions = (
        AttendanceExceptionRequest.objects.select_related('reviewed_by', 'nearest_branch').filter(
            employee=my_emp,
            work_date__gte=today - timedelta(days=7),
            status='rejected',
        ).order_by('-reviewed_at', '-created_at')[:5]
        if my_emp else AttendanceExceptionRequest.objects.none()
    )

    # Today's meetings where the logged-in employee is invited (quick attendance strip)
    my_today_meetings = []
    if my_emp and has_perm_or_admin(request.user, 'hr:meetings/checkin'):
        from hr.meeting_service import MeetingService
        from hr.models import MeetingAttendance
        now_ts = timezone.now()
        today_att_rows = list(
            MeetingAttendance.objects.select_related('meeting', 'meeting__branch', 'override_by')
            .filter(
                employee=my_emp,
                meeting__meeting_date=today,
            )
            .exclude(meeting__status='cancelled')
            .order_by('meeting__start_time')
        )
        for ma in today_att_rows:
            my_today_meetings.append({
                'meeting': ma.meeting,
                'attendance': ma,
                'state': MeetingService.get_participant_checkin_state(
                    ma.meeting, request.user, my_att=ma, now_ts=now_ts
                ),
            })

    # GPS Exception Requests: 1-query counts + independent pagination (`exc_page`)
    exc_base_qs = get_scoped_queryset(
        AttendanceExceptionRequest.objects.select_related('employee', 'nearest_branch', 'reviewed_by').exclude(status='deleted'),
        request.user, 'attendanceexceptionrequest', 'view'
    ).order_by('-created_at')
    exc_counts = exc_base_qs.aggregate(
        total=Count('id'),
        pending=Count('id', filter=Q(status='pending')),
        rejected=Count('id', filter=Q(status='rejected')),
    )
    pending_exceptions_count = exc_counts['pending'] or 0
    rejected_exceptions_count = exc_counts['rejected'] or 0
    total_exceptions_count = exc_counts['total'] or 0
    exc_status = request.GET.get('exc_status', '').strip()
    exc_filtered_qs = exc_base_qs.filter(status=exc_status) if exc_status else exc_base_qs
    show_exceptions = request.GET.get('show_exceptions') == '1' or bool(request.GET.get('exc_page')) or bool(exc_status)

    from django.core.paginator import Paginator
    exc_paginator = Paginator(exc_filtered_qs, 10)
    exc_page_obj = exc_paginator.get_page(request.GET.get('exc_page') or 1)

    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    manage_emps = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'probation', 'on_leave')).order_by('full_name'),
        request.user, 'employee', 'manage',
    ) if has_perm_or_admin(request.user, 'hr:attendance/correct') else Employee.objects.none()
    branches_list = list(CompanyBranch.objects.filter(is_active=True).order_by('name'))
    departments_list = list(Department.objects.filter(is_active=True).order_by('name'))
    return render(request, 'hr/attendance_list.html', {
        'page_obj': page_obj,
        'att_stats': att_stats,
        'employee_summary_rows': employee_summary_rows,
        'employees': scoped_emps,
        'emp_options': [{'value': str(e.id), 'label': e.full_name} for e in scoped_emps],
        'branches': branches_list,
        'branch_options': [{'value': str(b.id), 'label': b.name} for b in branches_list],
        'departments': departments_list,
        'dept_options': [{'value': str(d.id), 'label': d.name} for d in departments_list],
        'manage_employees': manage_emps,
        'status_choices': AttendanceRecord.STATUS_CHOICES,
        'selected_emp': emp_id,
        'selected_emp_ids': f_att['selected_emp_ids'],
        'selected_branch': branch_id,
        'selected_branch_ids': f_att['selected_branch_ids'],
        'selected_department': dept_id,
        'selected_dept_ids': f_att['selected_dept_ids'],
        'selected_status': status,
        'selected_statuses': f_att['selected_statuses'],
        'selected_gps_status': gps_status,
        'selected_gps_statuses': f_att['selected_gps_statuses'],
        'selected_missing_checkout': missing_checkout,
        'date_preset': preset or '',
        'start_date': start_str or '',
        'end_date': end_str or '',
        'search': search,
        'active_filters': active_filters,
        'my_emp': my_emp,
        'my_today': my_today,
        'shift_state': shift_state,
        'my_pending_exceptions': my_pending_exceptions,
        'my_rejected_exceptions': my_rejected_exceptions,
        'my_today_meetings': my_today_meetings,
        'scoped_exceptions': exc_page_obj,
        'exc_page_obj': exc_page_obj,
        'pending_exceptions_count': pending_exceptions_count,
        'rejected_exceptions_count': rejected_exceptions_count,
        'total_exceptions_count': total_exceptions_count,
        'exc_status': exc_status,
        'show_exceptions': show_exceptions,
        'today': today,
        'policy_confirmed': hr_cfg.attendance_policy_confirmed,
        'auto_absence_enabled': hr_cfg.auto_absence_detection_enabled,
        'can_checkin': has_perm_or_admin(request.user, 'hr:attendance/checkin'),
        'can_bypass_gps': has_perm_or_admin(request.user, 'hr:attendance/bypass_gps'),
        'can_request_exception': has_perm_or_admin(request.user, 'hr:attendance/request_exception'),
        'can_approve_exception': has_perm_or_admin(request.user, 'hr:attendance/approve_exception'),
        'can_correct': has_perm_or_admin(request.user, 'hr:attendance/correct'),
        'can_delete_attendance': has_perm_or_admin(request.user, 'hr:attendance/delete'),
        'can_view_gps_details': has_perm_or_admin(request.user, 'hr:attendance/view_gps_details'),
        'can_run_absence_detection': has_perm_or_admin(request.user, 'hr:attendance/run_absence_detection'),
        'can_export': has_perm_or_admin(request.user, 'hr:attendance/export'),
    })


@require_permission('hr:attendance/export')
def attendance_export(request):
    qs = get_scoped_queryset(
        AttendanceRecord.objects.select_related(
            'employee', 'schedule', 'check_in_branch', 'check_out_branch', 'assigned_branch_snapshot'
        ),
        request.user, 'attendancerecord', 'view'
    )
    qs, _ = _apply_attendance_filters(request, qs)
    can_gps = has_perm_or_admin(request.user, 'hr:attendance/view_gps_details')
    headers = [
        'كود الموظف', 'الموظف', 'التاريخ', 'الحضور', 'الانصراف',
        'ساعات العمل', 'تأخير (د)', 'انصراف مبكر (د)', 'إضافي (د)', 'الحالة',
        'فرع الحضور', 'مسافة الحضور (م)', 'تحقق الحضور', 'فرع الانصراف', 'مسافة الانصراف (م)',
    ]
    if can_gps:
        headers.extend(['إحداثيات الحضور', 'إحداثيات الانصراف', 'نزاهة GPS'])
    rows = []
    for a in qs:
        wm = a.worked_minutes or 0
        ci_branch = a.check_in_branch_name_snapshot or (a.check_in_branch.name if a.check_in_branch else '-')
        co_branch = a.check_out_branch_name_snapshot or (a.check_out_branch.name if a.check_out_branch else '-')
        row = [
            a.employee.employee_code, a.employee.full_name, str(a.work_date),
            timezone.localtime(a.check_in_at).strftime('%H:%M') if a.check_in_at else '-',
            timezone.localtime(a.check_out_at).strftime('%H:%M') if a.check_out_at else '-',
            f"{wm // 60}:{wm % 60:02d}", a.late_minutes, a.early_departure_minutes, a.overtime_minutes,
            a.get_status_display(),
            ci_branch,
            a.check_in_distance_m if a.check_in_distance_m is not None else '-',
            a.get_gps_verification_status_display(),
            co_branch,
            a.check_out_distance_m if a.check_out_distance_m is not None else '-',
        ]
        if can_gps:
            ci_coords = f"{a.check_in_lat}, {a.check_in_lng}" if (a.check_in_lat is not None and a.check_in_lng is not None) else '-'
            co_coords = f"{a.check_out_lat}, {a.check_out_lng}" if (a.check_out_lat is not None and a.check_out_lng is not None) else '-'
            row.extend([ci_coords, co_coords, a.get_gps_integrity_status_display()])
        rows.append(row)
    from accounts.services import AuditLogService
    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='hr',
        actor=request.user,
        record_name='WEA_Attendance',
        new_values={'row_count': len(rows)},
        description=f"تصدير سجل الحضور والانصراف ({len(rows)} سجل)",
        request=request,
    )
    return _export_excel_rows(
        headers=headers, rows=rows,
        filename=f"WEA_Attendance_{timezone.localdate()}",
        title="سجل الحضور والانصراف",
        user=request.user,
    )


@require_POST
@require_permission('hr:attendance/run_absence_detection')
def attendance_detect_absences(request):
    target_raw = (request.POST.get('target_date') or '').strip()
    dry_run = request.POST.get('dry_run') in ('1', 'true', 'on')
    try:
        target_date = date.fromisoformat(target_raw) if target_raw else (timezone.localdate() - timedelta(days=1))
        scoped_emps = get_scoped_queryset(
            Employee.objects.filter(employment_status__in=('active', 'probation')),
            request.user, 'employee', 'manage',
        )
        res = AttendanceService.detect_absences_for_date(
            target_date=target_date,
            actor=request.user,
            dry_run=dry_run,
            employee_qs=scoped_emps,
            request=request,
        )
        if not res['enabled']:
            messages.warning(request, res['message'])
        elif dry_run:
            messages.info(request, f"معاينة رصد الغياب لتاريخ {target_date}: سيتم رصد {res['created_count']} حالة غياب (تخطي {res['skipped_count']}).")
        else:
            messages.success(request, f"{res['message']} (تم تخطي {res['skipped_count']} موظف).")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_attendance_list')


@require_POST
@require_permission('hr:attendance/correct')
def attendance_mark_absent(request):
    scoped_emps = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    try:
        emp = get_object_or_404(scoped_emps, pk=request.POST.get('employee'))
        w_date = date.fromisoformat(request.POST.get('work_date') or str(timezone.localdate()))
        AttendanceService.mark_absent(
            employee=emp,
            work_date=w_date,
            actor=request.user,
            notes=request.POST.get('notes', ''),
            request=request,
        )
        messages.success(request, f"تم تسجيل غياب {emp.full_name} بتاريخ {w_date}.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_attendance_list')


@require_POST
@require_permission('hr:attendance/checkin')
def attendance_gps_preview(request):
    """
    Server-side informational GPS preview for shift check-in / check-out.
    Strictly scoped to request.user's own Employee profile (ignores arbitrary employee IDs),
    rate-limited per user to mitigate coordinate-oracle probing, and never exposes raw branch coordinates.
    """
    from django.core.cache import cache

    my_emp = getattr(request.user, 'employee_profile', None)
    if not my_emp:
        return JsonResponse({'ok': False, 'message': 'حسابك غير مرتبط بملف موظف.'}, status=400)

    rl_key = f"hr_att_gps_preview:{request.user.pk}"
    hits = cache.get(rl_key, 0)
    if hits >= 30:
        return JsonResponse(
            {'ok': False, 'message': 'تم تجاوز الحد المسموح لطلبات معاينة الموقع مؤقتاً. يرجى الانتظار قليلاً ثم المحاولة.'},
            status=429,
        )
    cache.set(rl_key, hits + 1, 300)

    preview = AttendanceService.evaluate_gps_preview(
        employee=my_emp,
        actor=request.user,
        lat=request.POST.get('lat') or None,
        lng=request.POST.get('lng') or None,
        accuracy_m=request.POST.get('accuracy') or None,
    )
    return JsonResponse(preview)


@require_POST
@require_permission('hr:attendance/checkin')
def attendance_punch(request, action):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or 'application/json' in request.headers.get('Accept', '')
    emp = getattr(request.user, 'employee_profile', None)
    if not emp:
        msg = "حسابك غير مرتبط بملف موظف لتسجيل الحضور والانصراف."
        if is_ajax:
            return JsonResponse({'ok': False, 'message': msg}, status=400)
        messages.error(request, msg)
        return redirect('hr_attendance_list')

    lat = request.POST.get('lat') or None
    lng = request.POST.get('lng') or None
    accuracy_m = request.POST.get('accuracy') or None
    client_telemetry = {'coords_timestamp_ms': request.POST.get('coords_timestamp_ms')} if request.POST.get('coords_timestamp_ms') else None
    force_bypass = request.POST.get('force_bypass') in ('1', 'true', 'on')
    bypass_reason = request.POST.get('bypass_reason', '')

    try:
        if action == 'in':
            rec = AttendanceService.check_in(
                employee=emp, actor=request.user, lat=lat, lng=lng,
                accuracy_m=accuracy_m, client_telemetry=client_telemetry,
                force_bypass=force_bypass, bypass_reason=bypass_reason,
                notes=request.POST.get('notes', ''), request=request,
            )
            if rec.late_minutes > 0:
                msg = f"تم تسجيل الحضور بنجاح ({rec.get_status_display()} — تأخير {rec.late_minutes} دقيقة)."
            else:
                msg = f"تم تسجيل الحضور بنجاح ({rec.get_status_display()})."
        elif action == 'out':
            rec = AttendanceService.check_out(
                employee=emp, actor=request.user, lat=lat, lng=lng,
                accuracy_m=accuracy_m, client_telemetry=client_telemetry,
                force_bypass=force_bypass, bypass_reason=bypass_reason,
                notes=request.POST.get('notes', ''), request=request,
            )
            msg = "تم تسجيل الانصراف بنجاح."
        else:
            msg = "نوع حركة الحضور غير صالح."
            if is_ajax:
                return JsonResponse({'ok': False, 'message': msg}, status=400)
            messages.error(request, msg)
            return redirect('hr_attendance_list')

        if is_ajax:
            return JsonResponse({
                'ok': True,
                'message': msg,
                'status': rec.status,
                'late_minutes': rec.late_minutes,
                'verification_status': rec.gps_verification_status,
            })
        messages.success(request, msg)
    except AttendanceGPSValidationError as exc:
        msg = ' '.join(exc.messages)
        if is_ajax:
            nb = exc.details.get('nearest_branch')
            return JsonResponse({
                'ok': False,
                'gps_failed': True,
                'failure_code': exc.failure_code,
                'message': msg,
                'nearest_branch': nb.name if nb else '',
                'distance_m': exc.details.get('distance_m'),
                'accuracy_m': exc.details.get('accuracy_m'),
                'can_request_exception': has_perm_or_admin(request.user, 'hr:attendance/request_exception'),
                'can_bypass_gps': has_perm_or_admin(request.user, 'hr:attendance/bypass_gps'),
            }, status=400)
        messages.error(request, msg)
    except ValidationError as exc:
        msg = ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
        if is_ajax:
            return JsonResponse({'ok': False, 'message': msg}, status=400)
        messages.error(request, msg)
    return redirect('hr_attendance_list')


@require_POST
@require_permission('hr:attendance/request_exception')
def attendance_exception_submit(request):
    emp = getattr(request.user, 'employee_profile', None)
    if not emp:
        messages.error(request, "حسابك غير مرتبط بملف موظف.")
        return redirect('hr_attendance_list')
    try:
        exc_req = AttendanceService.submit_exception_request(
            employee=emp,
            actor=request.user,
            action_type=request.POST.get('action_type', 'check_in'),
            employee_reason=request.POST.get('employee_reason', ''),
            lat=request.POST.get('lat') or None,
            lng=request.POST.get('lng') or None,
            accuracy_m=request.POST.get('accuracy') or None,
            failure_code=request.POST.get('failure_code', 'other'),
            failure_message=request.POST.get('failure_message', ''),
            client_telemetry={'coords_timestamp_ms': request.POST.get('coords_timestamp_ms')} if request.POST.get('coords_timestamp_ms') else None,
            request=request,
        )
        messages.success(request, f"تم إرسال طلب استثناء الحضور {exc_req.request_number} بانتظار اعتماد المدير.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_attendance_list')


@require_POST
@require_permission(['hr:attendance/request_exception', 'hr:attendance/approve_exception'])
def attendance_exception_delete(request, pk):
    scoped = get_scoped_queryset(AttendanceExceptionRequest.objects.all(), request.user, 'attendanceexceptionrequest', 'view')
    exc_req = get_object_or_404(scoped, pk=pk)
    try:
        AttendanceService.delete_pending_exception(exc_req, actor=request.user, request=request)
        messages.success(request, f"تم حذف طلب الاستثناء المعلق {exc_req.request_number}. يمكنك إعادة المحاولة الآن.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_attendance_list')


@require_POST
@require_permission('hr:attendance/approve_exception')
def attendance_exception_action(request, pk, action):
    scoped = get_scoped_queryset(AttendanceExceptionRequest.objects.all(), request.user, 'attendanceexceptionrequest', 'manage')
    exc_req = get_object_or_404(scoped, pk=pk)
    reason = request.POST.get('manager_reason', '')
    try:
        if action == 'approve':
            AttendanceService.approve_exception_request(exc_req, actor=request.user, manager_reason=reason, request=request)
            messages.success(request, f"تم اعتماد طلب الاستثناء {exc_req.request_number} وتسجيل الحركة.")
        elif action == 'reject':
            AttendanceService.reject_exception_request(exc_req, actor=request.user, manager_reason=reason, request=request)
            messages.success(request, f"تم رفض طلب الاستثناء {exc_req.request_number}.")
        else:
            messages.error(request, "الإجراء غير صالح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_attendance_list')


@require_POST
@require_permission('hr:attendance/correct')
def attendance_correct(request, pk):
    scoped = get_scoped_queryset(AttendanceRecord.objects.all(), request.user, 'attendancerecord', 'manage')
    rec = get_object_or_404(scoped, pk=pk)
    reason = (request.POST.get('reason') or '').strip()
    status = (request.POST.get('status') or '').strip() or None
    tz = timezone.get_current_timezone()
    try:
        ci_str = (request.POST.get('check_in_time') or '').strip()
        co_str = (request.POST.get('check_out_time') or '').strip()
        is_next_day_checkout = request.POST.get('is_next_day_checkout') in ('1', 'true', 'on')
        ci_at = timezone.make_aware(datetime.combine(rec.work_date, datetime.strptime(ci_str, '%H:%M').time()), tz) if ci_str else None
        co_date = (rec.work_date + timedelta(days=1)) if is_next_day_checkout else rec.work_date
        co_at = timezone.make_aware(datetime.combine(co_date, datetime.strptime(co_str, '%H:%M').time()), tz) if co_str else None
        AttendanceService.correct_attendance(
            rec,
            actor=request.user,
            reason=reason,
            check_in_at=ci_at,
            check_out_at=co_at,
            status=status,
            notes=request.POST.get('notes'),
            request=request,
        )
        messages.success(request, f"تم تصحيح سجل حضور {rec.employee.full_name} بتاريخ {rec.work_date}.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_attendance_list')


@require_POST
@require_permission('hr:attendance/delete')
def attendance_delete(request, pk):
    scoped = get_scoped_queryset(AttendanceRecord.objects.select_related('employee'), request.user, 'attendancerecord', 'manage')
    rec = get_object_or_404(scoped, pk=pk)
    try:
        AttendanceService.delete_manual_record(
            rec,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            request=request,
        )
        messages.success(request, f"تم حذف سجل الحضور اليدوي بتاريخ {rec.work_date} بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_attendance_list')


@require_permission('hr:advances/list')
def advances_list(request):
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import build_active_filters, parse_multi_int, parse_multi_str
    qs = get_scoped_queryset(
        EmployeeAdvance.objects.select_related('employee', 'vault', 'approved_by').prefetch_related('installments'),
        request.user, 'employeeadvance', 'view'
    )
    raw_emp_ids = parse_multi_int(request.GET, 'employee')
    status_dict = dict(EmployeeAdvance.STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_dict]
    emp_id = str(raw_emp_ids[0]) if len(raw_emp_ids) == 1 else ''
    status = selected_statuses[0] if len(selected_statuses) == 1 else ''
    payout_mode = request.GET.get('payout_mode', '').strip()
    search = request.GET.get('search', '').strip()
    start_dt, end_dt, date_preset, start_str, end_str = resolve_date_range(request, default_preset='all_time')
    if raw_emp_ids:
        qs = qs.filter(employee_id__in=raw_emp_ids)
    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
    if payout_mode in ('vault_disbursement', 'payroll_only'):
        qs = qs.filter(payout_mode=payout_mode)
    if start_dt:
        qs = qs.filter(advance_date__gte=start_dt)
    if end_dt:
        qs = qs.filter(advance_date__lte=end_dt)
    if search:
        qs = qs.filter(Q(advance_number__icontains=search) | Q(employee__full_name__icontains=search) | Q(reason__icontains=search))
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    can_create = has_perm_or_admin(request.user, 'hr:advances/create')
    can_approve = has_perm_or_admin(request.user, 'hr:advances/approve')
    can_disburse = has_perm_or_admin(request.user, 'hr:advances/disburse')
    can_reverse = can_disburse and has_perm_or_admin(request.user, 'hr:payroll/reverse')
    page_adv_ids = [a.pk for a in page_obj]
    manage_adv_ids = set(
        get_scoped_queryset(
            EmployeeAdvance.objects.filter(pk__in=page_adv_ids),
            request.user, 'employeeadvance', 'manage',
        ).values_list('pk', flat=True)
    ) if page_adv_ids and (can_approve or can_disburse or can_reverse) else set()
    from hr.models import EmployeeAdvanceInstallment
    locked_adv_ids = set(
        EmployeeAdvanceInstallment.objects.filter(
            advance_id__in=page_adv_ids,
        ).filter(
            Q(status__in=('deducted', 'paid_cash'))
            | Q(paid_amount__gt=Decimal('0.00'))
            | (Q(payroll_entry__isnull=False) & ~Q(payroll_entry__payroll_run__status='draft'))
        ).values_list('advance_id', flat=True)
    ) if page_adv_ids else set()
    can_edit_perm = has_perm_or_admin(request.user, 'hr:advances/edit')
    can_delete_perm = has_perm_or_admin(request.user, 'hr:advances/delete')
    for adv in page_obj:
        in_manage = adv.pk in manage_adv_ids
        is_owner = bool(adv.created_by_id == request.user.pk or adv.employee.user_id == request.user.pk)
        can_edit_pending = bool(adv.status == 'pending' and (((can_edit_perm or can_approve) and in_manage) or (can_create and is_owner)))
        can_edit_approved = bool(
            adv.status == 'approved'
            and in_manage
            and (
                can_edit_perm
                or (
                    can_approve
                    and (adv.repaid_amount or Decimal('0.00')) == Decimal('0.00')
                    and (
                        (adv.payout_mode == 'vault_disbursement' and not adv.vault_transaction_id and not adv.journal_entry_id and not adv.disbursed_at)
                        or (adv.payout_mode == 'payroll_only' and adv.pk not in locked_adv_ids)
                    )
                )
            )
        )
        can_edit_posted = bool(adv.status in ('disbursed', 'partially_repaid', 'repaid') and can_edit_perm and in_manage)
        adv.can_edit_row = can_edit_pending or can_edit_approved or can_edit_posted
        adv.can_approve_row = bool(adv.status == 'pending' and can_approve and in_manage)
        adv.can_disburse_row = bool(
            adv.status in ('pending', 'approved')
            and adv.payout_mode == 'vault_disbursement'
            and can_disburse
            and in_manage
        )
        adv.can_repay_row = bool(
            adv.status in ('disbursed', 'partially_repaid')
            and adv.payout_mode == 'vault_disbursement'
            and (adv.remaining_amount or Decimal('0.00')) > Decimal('0.00')
            and can_disburse
            and in_manage
        )
        adv.can_reverse_row = bool(
            adv.status == 'disbursed'
            and adv.payout_mode == 'vault_disbursement'
            and (adv.repaid_amount or Decimal('0.00')) == Decimal('0.00')
            and can_reverse
            and in_manage
        )
        adv.can_cancel_row = bool(
            (adv.status in ('pending', 'approved') and (adv.repaid_amount or Decimal('0.00')) == Decimal('0.00') and can_approve and in_manage)
            or (adv.status == 'pending' and is_owner and can_create)
        )
        adv.can_delete_row = bool(can_delete_perm and in_manage and EmployeeAdvanceService.can_delete_advance(adv, request.user))
    # Batch-fetch latest active cash repayment VaultTransaction per advance (zero N+1)
    from treasury.models import VaultTransaction
    adv_ids_on_page = [a.pk for a in page_obj.object_list]
    latest_repay_by_adv = {}
    if adv_ids_on_page:
        for vtx in VaultTransaction.objects.filter(
            reference_type='employee_advance_repayment',
            reference_id__in=adv_ids_on_page,
            is_reversed=False,
        ).order_by('-id'):
            latest_repay_by_adv.setdefault(vtx.reference_id, vtx)
    for adv in page_obj.object_list:
        ltx = latest_repay_by_adv.get(adv.pk)
        adv.latest_repay_tx = ltx
        adv.can_reverse_repayment_row = bool(
            ltx is not None
            and adv.payout_mode == 'vault_disbursement'
            and adv.status in ('partially_repaid', 'repaid')
            and can_reverse
            and (adv.pk in manage_adv_ids)
        )
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    employees_list = list(get_scoped_queryset(Employee.objects.filter(employment_status__in=('active', 'on_leave')).order_by('full_name'), request.user, 'employee', 'view'))
    emp_map = {e.id: e for e in employees_list}
    adv_extra_chips = []
    for st in selected_statuses:
        adv_extra_chips.append({'label': 'الحالة', 'value': status_dict.get(st, st), 'param': 'status', 'remove_value': st})
    for eid in raw_emp_ids:
        if eid in emp_map:
            adv_extra_chips.append({'label': 'الموظف', 'value': emp_map[eid].full_name, 'param': 'employee', 'remove_value': str(eid)})
    if payout_mode in ('vault_disbursement', 'payroll_only'):
        adv_extra_chips.append({'label': 'طريقة الصرف', 'value': dict(EmployeeAdvance.PAYOUT_MODE_CHOICES).get(payout_mode, payout_mode), 'param': 'payout_mode', 'remove_value': ''})
    active_filters = build_active_filters(
        search=search,
        date_preset=date_preset or '',
        default_date_preset='all_time',
        start_str=start_str or '',
        end_str=end_str or '',
        start_param='date_from',
        end_param='date_to',
        extra_chips=adv_extra_chips,
    )
    return render(request, 'hr/advances_list.html', {
        'page_obj': page_obj,
        'active_filters': active_filters,
        'vaults': vaults,
        'employees': employees_list,
        'emp_options': [{'value': str(e.id), 'label': e.full_name} for e in employees_list],
        'status_choices': EmployeeAdvance.STATUS_CHOICES,
        'selected_emp': emp_id,
        'selected_emp_ids': [str(x) for x in raw_emp_ids if x in emp_map],
        'selected_status': status,
        'selected_statuses': selected_statuses,
        'selected_payout_mode': payout_mode,
        'date_preset': date_preset or 'all_time',
        'date_from': start_str or '',
        'date_to': end_str or '',
        'search': search,
        'can_create': can_create,
        'can_edit': can_edit_perm,
        'can_approve': can_approve,
        'can_disburse': can_disburse,
        'can_reverse': can_reverse,
        'can_delete': can_delete_perm,
        'payout_modes': EmployeeAdvance.PAYOUT_MODE_CHOICES,
        'today': timezone.localdate(),
    })


@require_permission('hr:advances/create')
def advance_create(request):
    scoped_emps = get_scoped_queryset(Employee.objects.filter(employment_status__in=('active', 'on_leave')).order_by('full_name'), request.user, 'employee', 'view')
    if request.method == 'GET':
        return render(request, 'hr/advance_form.html', {
            'employees': scoped_emps,
            'payout_modes': EmployeeAdvance.PAYOUT_MODE_CHOICES,
            'preselected_employee': request.GET.get('employee', '').strip(),
            'next_url': _sanitize_next_url(request, request.GET.get('next', '')),
            'can_override_limit': has_perm_or_admin(request.user, 'hr:advances/approve'),
            'today': timezone.localdate(),
        })
    scoped_manage = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    next_url = (request.POST.get('next') or '').strip()
    self_emp = getattr(request.user, 'employee_profile', None)
    try:
        emp_id = request.POST.get('employee')
        if emp_id:
            if self_emp and str(self_emp.pk) == str(emp_id):
                emp = self_emp
            else:
                emp = get_object_or_404(scoped_manage, pk=emp_id)
        else:
            emp = self_emp
            if not emp:
                raise ValidationError("يرجى اختيار الموظف.")
        amount = parse_decimal_input(request.POST.get('amount'), required=True)
        installments = int(request.POST.get('installments_count') or 1)
        start_year_raw = (request.POST.get('start_year') or '').strip()
        start_month_raw = (request.POST.get('start_month') or '').strip()
        start_year = int(start_year_raw) if start_year_raw.isdigit() else None
        start_month = int(start_month_raw) if start_month_raw.isdigit() else None
        payout_mode = request.POST.get('payout_mode', 'vault_disbursement')
        allow_override = request.POST.get('allow_limit_override') == 'on'
        adv_date_raw = (request.POST.get('advance_date') or '').strip()
        adv_date = date.fromisoformat(adv_date_raw) if adv_date_raw else None
        adv = EmployeeAdvanceService.create_advance(
            employee=emp,
            amount=amount,
            installments_count=installments,
            advance_date=adv_date,
            start_year=start_year,
            start_month=start_month,
            payout_mode=payout_mode,
            allow_limit_override=allow_override,
            reason=request.POST.get('reason', ''),
            actor=request.user,
            request=request,
        )
        if adv.status == 'approved':
            messages.success(request, f"تم تسجيل واعتماد السلفة {adv.advance_number} بنجاح.")
        else:
            messages.success(request, f"تم تسجيل طلب السلفة {adv.advance_number} وإرساله للاعتماد.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_advances_list')


@require_permission(['hr:advances/create', 'hr:advances/approve', 'hr:advances/edit'])
def advance_edit(request, pk):
    scoped = get_scoped_queryset(EmployeeAdvance.objects.select_related('employee', 'vault'), request.user, 'employeeadvance', 'view')
    adv = get_object_or_404(scoped, pk=pk)
    in_manage = can_user_access_object(request.user, adv, 'manage')
    is_owner = bool(adv.created_by_id == request.user.pk or adv.employee.user_id == request.user.pk)
    can_edit_perm = bool(has_perm_or_admin(request.user, 'hr:advances/edit') and in_manage)
    can_approve_perm = bool(has_perm_or_admin(request.user, 'hr:advances/approve') and in_manage)
    can_mgr = can_edit_perm or can_approve_perm
    if adv.status == 'pending':
        if not can_mgr and not (is_owner and has_perm_or_admin(request.user, 'hr:advances/create')):
            raise PermissionDenied("غير مصرح لك بتعديل طلب السلفة هذا.")
    elif adv.status == 'approved':
        if not can_mgr:
            raise PermissionDenied("تعديل السلفة المعتمدة يتطلب صلاحية تعديل أو اعتماد السلف ضمن نطاق إدارتك.")
    elif adv.status in ('disbursed', 'partially_repaid', 'repaid'):
        if not can_edit_perm:
            raise PermissionDenied("تعديل السلفة المصروفة أو المسددة يتطلب صلاحية تعديل السلف (hr:advances/edit) ضمن نطاق إدارتك.")
    else:
        messages.error(request, "لا يمكن تعديل السلفة المرفوضة أو الملغاة.")
        return _safe_redirect(request, request.GET.get('next', '') or request.POST.get('next', ''), 'hr_advances_list')
    if not EmployeeAdvanceService.can_edit_advance(adv, request.user):
        messages.error(request, "لا يمكن تعديل هذه السلفة في حالتها الحالية.")
        return _safe_redirect(request, request.GET.get('next', '') or request.POST.get('next', ''), 'hr_advances_list')
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    is_posted_edit = adv.status in ('disbursed', 'partially_repaid', 'repaid')
    is_repaid_locked = (adv.repaid_amount or Decimal('0.00')) > Decimal('0.00')
    if request.method == 'GET':
        return render(request, 'hr/advance_form.html', {
            'is_edit': True,
            'is_posted_edit': is_posted_edit,
            'is_repaid_locked': is_repaid_locked,
            'adv': adv,
            'vaults': vaults,
            'employees': [adv.employee],
            'payout_modes': EmployeeAdvance.PAYOUT_MODE_CHOICES,
            'preselected_employee': str(adv.employee_id),
            'next_url': _sanitize_next_url(request, request.GET.get('next', '')),
            'can_override_limit': can_mgr,
            'today': timezone.localdate(),
        })
    next_url = (request.POST.get('next') or '').strip()
    try:
        amount = parse_decimal_input(request.POST.get('amount'), required=True)
        installments = int(request.POST.get('installments_count') or adv.installments_count)
        payout_mode = request.POST.get('payout_mode', adv.payout_mode)
        start_year = int(request.POST.get('start_year') or adv.start_year)
        start_month = int(request.POST.get('start_month') or adv.start_month)
        adv_date_raw = (request.POST.get('advance_date') or '').strip()
        adv_date = date.fromisoformat(adv_date_raw) if adv_date_raw else adv.advance_date
        vault_obj = None
        vault_id_raw = (request.POST.get('vault') or '').strip()
        if vault_id_raw.isdigit() and not is_repaid_locked:
            vault_obj = get_object_or_404(vaults, pk=int(vault_id_raw))
        allow_override = request.POST.get('allow_limit_override') == 'on'
        from accounts.permissions import has_explicit_role_permission
        can_exceed_vault = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
        EmployeeAdvanceService.update_advance(
            adv,
            amount=amount,
            installments_count=installments,
            start_year=start_year,
            start_month=start_month,
            advance_date=adv_date,
            payout_mode=payout_mode,
            vault=vault_obj,
            reason=request.POST.get('reason', ''),
            allow_limit_override=allow_override,
            allow_negative_vault_balance=can_exceed_vault,
            actor=request.user,
            request=request,
        )
        messages.success(request, f"تم تحديث السلفة {adv.advance_number} بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_advances_list')


@require_POST
@require_permission('hr:advances/delete')
def advance_delete(request, pk):
    scoped = get_scoped_queryset(EmployeeAdvance.objects.select_related('employee', 'vault'), request.user, 'employeeadvance', 'manage')
    adv = get_object_or_404(scoped, pk=pk)
    try:
        from accounts.permissions import has_explicit_role_permission
        can_exceed_vault = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
        snap = EmployeeAdvanceService.delete_advance(
            adv,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            allow_negative_vault_balance=can_exceed_vault,
            request=request,
        )
        messages.success(request, f"تم حذف السلفة ({snap['advance_number']}) وعكس كافة آثارها المالية بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_advances_list')


@require_POST
@require_permission('hr:advances/disburse')
def advance_reverse(request, pk):
    if not has_perm_or_admin(request.user, 'hr:payroll/reverse'):
        raise PermissionDenied("عكس السلفة المصروفة يتطلب صلاحية عكس المرتبات بالإضافة إلى صرف السلف.")
    scoped = get_scoped_queryset(EmployeeAdvance.objects.select_related('employee', 'vault'), request.user, 'employeeadvance', 'manage')
    adv = get_object_or_404(scoped, pk=pk)
    try:
        EmployeeAdvanceService.reverse_advance_disbursement(
            adv,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            request=request,
        )
        messages.success(request, f"تم عكس صرف السلفة {adv.advance_number} وإعادة المبلغ للخزنة وعكس القيد المحاسبي بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_advances_list')


@require_POST
@require_permission(['hr:advances/approve', 'hr:advances/create'])
def advance_action(request, pk, action):
    scoped = get_scoped_queryset(EmployeeAdvance.objects.all(), request.user, 'employeeadvance', 'view')
    adv = get_object_or_404(scoped, pk=pk)
    next_url = (request.POST.get('next') or '').strip()
    try:
        notes = request.POST.get('notes', '')
        if action == 'approve':
            EmployeeAdvanceService.approve_advance(adv, actor=request.user, decision_notes=notes, request=request)
            messages.success(request, f"تم اعتماد طلب السلفة {adv.advance_number}.")
        elif action == 'reject':
            EmployeeAdvanceService.reject_advance(adv, actor=request.user, decision_notes=notes, request=request)
            messages.success(request, f"تم رفض طلب السلفة {adv.advance_number}.")
        elif action == 'cancel':
            EmployeeAdvanceService.cancel_advance(adv, actor=request.user, reason=notes, request=request)
            messages.success(request, f"تم إلغاء السلفة {adv.advance_number}.")
        else:
            messages.error(request, "إجراء غير معروف.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_advances_list')


@require_POST
@require_permission('hr:advances/disburse')
def advance_disburse(request, pk):
    scoped = get_scoped_queryset(EmployeeAdvance.objects.all(), request.user, 'employeeadvance', 'manage')
    adv = get_object_or_404(scoped, pk=pk)
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    try:
        vault = get_object_or_404(vaults, pk=request.POST.get('vault'))
        d_raw = (request.POST.get('disburse_date') or '').strip()
        d_date = date.fromisoformat(d_raw) if d_raw else None
        from accounts.permissions import has_explicit_role_permission
        can_exceed_vault = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
        EmployeeAdvanceService.approve_and_disburse(
            adv,
            vault=vault,
            actor=request.user,
            disburse_date=d_date,
            allow_negative_vault_balance=can_exceed_vault,
            request=request,
        )
        messages.success(request, f"تم اعتماد وصرف السلفة {adv.advance_number} من {vault.name}.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_advances_list')


@require_POST
@require_permission('hr:advances/disburse')
def advance_repay(request, pk):
    scoped = get_scoped_queryset(EmployeeAdvance.objects.all(), request.user, 'employeeadvance', 'manage')
    adv = get_object_or_404(scoped, pk=pk)
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    try:
        vault = get_object_or_404(vaults, pk=request.POST.get('vault'))
        amount = parse_decimal_input(request.POST.get('amount'), required=True)
        p_raw = (request.POST.get('payment_date') or '').strip()
        p_date = date.fromisoformat(p_raw) if p_raw else None
        EmployeeAdvanceService.record_cash_repayment(
            adv, vault=vault, amount=amount, actor=request.user,
            payment_date=p_date, notes=request.POST.get('notes', ''), request=request,
        )
        messages.success(request, f"تم تسجيل سداد نقدي للسلفة {adv.advance_number} بمبلغ {amount:,.2f} ج.م.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_advances_list')


@require_POST
@require_permission('hr:advances/disburse')
def advance_repayment_reverse(request, pk, tx_id):
    if not has_perm_or_admin(request.user, 'hr:payroll/reverse'):
        raise PermissionDenied("عكس سداد السلفة يتطلب صلاحية عكس المرتبات بالإضافة إلى صرف السلف.")
    scoped = get_scoped_queryset(EmployeeAdvance.objects.all(), request.user, 'employeeadvance', 'manage')
    adv = get_object_or_404(scoped, pk=pk)
    try:
        r_raw = (request.POST.get('reversal_date') or '').strip()
        r_date = date.fromisoformat(r_raw) if r_raw else None
        from accounts.permissions import has_explicit_role_permission
        can_exceed_vault = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
        EmployeeAdvanceService.reverse_cash_repayment(
            adv,
            vault_tx_id=tx_id,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            reversal_date=r_date,
            allow_negative_vault_balance=can_exceed_vault,
            request=request,
        )
        messages.success(request, f"تم عكس السداد النقدي للسلفة {adv.advance_number} بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_advances_list')


@require_permission('hr:payroll/view')
def payroll_list(request):
    from master_data.filter_utils import build_active_filters, parse_multi_int, parse_multi_str

    qs = get_scoped_queryset(
        PayrollRun.objects.select_related('fiscal_period', 'approved_by', 'accrual_journal_entry'),
        request.user, 'payrollrun', 'view'
    )
    selected_years = parse_multi_int(request.GET, 'year')
    selected_months = parse_multi_int(request.GET, 'month')
    selected_statuses = parse_multi_str(request.GET, 'status')
    search = request.GET.get('search', '').strip()

    extra_chips = []
    if selected_years:
        qs = qs.filter(year__in=selected_years)
        for y in selected_years:
            extra_chips.append({'label': 'السنة', 'value': str(y), 'param': 'year', 'remove_value': str(y)})
    if selected_months:
        qs = qs.filter(month__in=selected_months)
        for m in selected_months:
            extra_chips.append({'label': 'الشهر', 'value': str(m), 'param': 'month', 'remove_value': str(m)})
    status_map = dict(PayrollRun.STATUS_CHOICES)
    valid_statuses = [s for s in selected_statuses if s in status_map]
    if valid_statuses:
        qs = qs.filter(status__in=valid_statuses)
        for s in valid_statuses:
            extra_chips.append({'label': 'الحالة', 'value': status_map[s], 'param': 'status', 'remove_value': s})
    if search:
        qs = qs.filter(Q(run_code__icontains=search) | Q(notes__icontains=search))

    active_filters = build_active_filters(search=search, extra_chips=extra_chips)
    stats = PayrollService.compute_runs_financial_summary(qs, request.user)
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=20)
    # Hydrate scoped totals & authoritative per-entry remaining_amount for visible page runs
    is_full_hr_view = bool(
        getattr(request.user, 'is_superuser', False)
        or getattr(request.user, 'is_super_admin', False)
        or ScopeResolutionService.get_user_scope(request.user, 'hr', 'view') == 'all'
    )
    PayrollService.hydrate_runs_remaining(list(page_obj.object_list), request.user, is_full_hr_view=is_full_hr_view)
    today = timezone.localdate()
    years_choices = list(range(today.year - 2, today.year + 2))
    months_choices = list(range(1, 13))
    selected_year_strs = [str(y) for y in selected_years]
    selected_month_strs = [str(m) for m in selected_months]
    year_options = [{'id': str(y), 'name': str(y)} for y in years_choices]
    month_options = [{'id': str(m), 'name': str(m)} for m in months_choices]
    status_options = [{'id': k, 'name': v} for k, v in PayrollRun.STATUS_CHOICES]
    can_prepare_perm = has_perm_or_admin(request.user, 'hr:payroll/prepare')
    can_delete_payroll_perm = has_perm_or_admin(request.user, 'hr:payroll/delete')
    manage_run_ids = set(
        get_scoped_queryset(PayrollRun.objects.filter(pk__in=[r.pk for r in page_obj.object_list]), request.user, 'payrollrun', 'manage')
        .values_list('pk', flat=True)
    ) if page_obj.object_list else set()
    for r in page_obj.object_list:
        in_manage_r = r.pk in manage_run_ids
        r.can_delete_row = bool(in_manage_r and (can_delete_payroll_perm or (r.status == 'draft' and can_prepare_perm)))
    return render(request, 'hr/payroll_list.html', {
        'page_obj': page_obj,
        'cur_year': today.year,
        'cur_month': today.month,
        'years_choices': years_choices,
        'months_choices': months_choices,
        'status_choices': PayrollRun.STATUS_CHOICES,
        'year_options': year_options,
        'selected_year_items': [o for o in year_options if o['id'] in selected_year_strs],
        'selected_years': selected_year_strs,
        'month_options': month_options,
        'selected_month_items': [o for o in month_options if o['id'] in selected_month_strs],
        'selected_months': selected_month_strs,
        'status_options': status_options,
        'selected_status_items': [o for o in status_options if o['id'] in valid_statuses],
        'selected_statuses': valid_statuses,
        'selected_year': selected_year_strs[0] if len(selected_year_strs) == 1 else '',
        'selected_month': selected_month_strs[0] if len(selected_month_strs) == 1 else '',
        'selected_status': valid_statuses[0] if len(valid_statuses) == 1 else '',
        'search': search,
        'active_filters': active_filters,
        'stats': stats,
        'can_prepare': can_prepare_perm,
        'can_delete_payroll': can_delete_payroll_perm,
        'can_export': has_perm_or_admin(request.user, 'hr:payroll/export'),
    })


@require_permission('hr:payroll/prepare')
def payroll_generate(request):
    """
    Dedicated Payroll Generation page (GET readiness summary + POST draft generation).
    Approved Decision 3 (A): Always creates a DRAFT PayrollRun, never auto-approves.
    """
    from hr.models import EmployeeAdjustment
    today = timezone.localdate()
    try:
        year = int(request.POST.get('year') or request.GET.get('year') or today.year)
    except (TypeError, ValueError):
        year = today.year
    if year < 2000 or year > 2100:
        year = today.year
    try:
        month = int(request.POST.get('month') or request.GET.get('month') or today.month)
    except (TypeError, ValueError):
        month = today.month
    if month < 1 or month > 12:
        month = today.month

    if not (getattr(request.user, 'is_superuser', False) or getattr(request.user, 'is_super_admin', False)):
        hr_m = ScopeResolutionService.get_user_scope(request.user, 'hr', 'manage')
        acc_m = ScopeResolutionService.get_user_scope(request.user, 'accounting', 'manage')
        if hr_m != 'all' and acc_m != 'all':
            raise PermissionDenied("يتطلب إعداد كشف المرتبات الشهري نطاق إدارة شامل (All) على الموارد البشرية أو المحاسبة.")

    if request.method == 'POST':
        try:
            run = PayrollService.generate_payroll_run(
                year=year,
                month=month,
                actor=request.user,
                notes=request.POST.get('notes', ''),
                request=request,
            )
            messages.success(
                request,
                f"تم إنشاء مسودة كشف المرتبات {run.run_code} بنجاح (الحالة: مسودة — يرجى المراجعة ثم الاعتماد اليدوي لترحيل القيد المحاسبي).",
            )
            return redirect('hr_payroll_detail', pk=run.pk)
        except (ValidationError, ValueError, TypeError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    # Pre-generation readiness summary using WorkingPeriodService
    from django.db.models import Sum
    from hr.period_service import WorkingPeriodService
    hr_cfg = HRSeedService.ensure_defaults()
    period_error = ''
    is_transition_period = False
    transition_warning = ''
    try:
        bounds_info = WorkingPeriodService.get_period_bounds_for_new_run(year, month)
        period_start = bounds_info['period_start']
        period_end = bounds_info['period_end']
        is_transition_period = bounds_info['is_transition']
        transition_warning = bounds_info['transition_note']
    except ValidationError as exc:
        period_start, period_end = WorkingPeriodService.get_period_bounds(year, month)
        period_error = ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)

    active_emps = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'on_leave')),
        request.user, 'employee', 'view',
    )
    active_emp_count = active_emps.count()
    est_totals = active_emps.aggregate(
        basic=Sum('basic_salary'),
        allowances=Sum('default_allowances'),
    )
    existing_run = get_scoped_queryset(
        PayrollRun.objects.filter(year=year, month=month).exclude(status='reversed'),
        request.user, 'payrollrun', 'view',
    ).first()
    pending_adjustments_count = get_scoped_queryset(
        EmployeeAdjustment.objects.filter(status='pending', effective_date__gte=period_start, effective_date__lte=period_end),
        request.user, 'employeeadjustment', 'view',
    ).count()
    pending_leaves_count = get_scoped_queryset(
        LeaveRequest.objects.filter(status='pending', start_date__lte=period_end, end_date__gte=period_start),
        request.user, 'leaverequest', 'view',
    ).count()
    pending_advances_count = get_scoped_queryset(
        EmployeeAdvance.objects.filter(status='pending'),
        request.user, 'employeeadvance', 'view',
    ).count()

    return render(request, 'hr/payroll_generate.html', {
        'year': year,
        'month': month,
        'period_start': period_start,
        'period_end': period_end,
        'is_transition_period': is_transition_period,
        'transition_warning': transition_warning,
        'period_error': period_error,
        'use_custom_working_period': hr_cfg.use_custom_working_period,
        'working_period_start_day': hr_cfg.working_period_start_day,
        'years_choices': list(range(today.year - 2, today.year + 2)),
        'months_choices': list(range(1, 13)),
        'active_emp_count': active_emp_count,
        'estimated_gross': (est_totals['basic'] or Decimal('0.00')) + (est_totals['allowances'] or Decimal('0.00')),
        'existing_run': existing_run,
        'pending_adjustments_count': pending_adjustments_count,
        'pending_leaves_count': pending_leaves_count,
        'pending_advances_count': pending_advances_count,
    })


@require_permission('hr:payroll/view')
def payroll_detail(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'view')
    run = get_object_or_404(scoped.select_related('accrual_journal_entry', 'approved_by'), pk=pk)
    entries = list(
        get_scoped_queryset(
            run.entries.select_related('employee', 'employee__job_title', 'custody_vault', 'branch_snapshot', 'role_snapshot'),
            request.user, 'payrollentry', 'view'
        )
    )
    is_full_hr_view = bool(
        getattr(request.user, 'is_superuser', False)
        or getattr(request.user, 'is_super_admin', False)
        or ScopeResolutionService.get_user_scope(request.user, 'hr', 'view') == 'all'
    )
    PayrollService.hydrate_runs_remaining([run], request.user, is_full_hr_view=is_full_hr_view)
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    can_manage_run = can_user_access_object(request.user, run, 'manage')
    can_prepare_run = run.status in ('draft', 'submitted') and can_manage_run and has_perm_or_admin(request.user, 'hr:payroll/prepare')
    can_edit_posted_perm = has_perm_or_admin(request.user, 'hr:payroll/edit_posted')
    can_edit_posted_run = run.status in ('approved', 'partially_paid', 'paid') and can_manage_run and can_edit_posted_perm
    manageable_entry_ids = set(
        get_scoped_queryset(
            PayrollEntry.objects.filter(pk__in=[e.pk for e in entries]),
            request.user, 'payrollentry', 'manage',
        ).values_list('pk', flat=True)
    ) if (can_prepare_run or can_edit_posted_run) and entries else set()
    for e in entries:
        e.can_edit_row = bool(e.pk in manageable_entry_ids and (can_prepare_run or can_edit_posted_run))
    unadded_employees = []
    if run.status == 'draft' and can_manage_run and has_perm_or_admin(request.user, 'hr:payroll/prepare'):
        existing_emp_ids = list(run.entries.values_list('employee_id', flat=True))
        unadded_employees = list(
            get_scoped_queryset(
                Employee.objects.filter(employment_status__in=('active', 'on_leave')).exclude(pk__in=existing_emp_ids),
                request.user, 'employee', 'manage'
            ).order_by('full_name')
        )
    return render(request, 'hr/payroll_detail.html', {
        'run': run,
        'entries': entries,
        'vaults': vaults,
        'unadded_employees': unadded_employees,
        'can_prepare': run.status == 'draft' and can_manage_run and has_perm_or_admin(request.user, 'hr:payroll/prepare'),
        'can_edit_draft_entry': can_prepare_run,
        'can_edit_posted_entry': can_edit_posted_run,
        'can_edit_any_entry': bool(can_prepare_run or can_edit_posted_run),
        'is_posted_run': run.status in ('approved', 'partially_paid', 'paid'),
        'can_delete_draft': run.status == 'draft' and can_manage_run and has_perm_or_admin(request.user, 'hr:payroll/prepare'),
        'can_delete_payroll': bool(can_manage_run and (has_perm_or_admin(request.user, 'hr:payroll/delete') or (run.status == 'draft' and has_perm_or_admin(request.user, 'hr:payroll/prepare')))),
        'can_approve': run.status in ('draft', 'submitted') and can_manage_run and has_perm_or_admin(request.user, 'hr:payroll/approve'),
        'can_pay': run.status in ('approved', 'partially_paid') and can_manage_run and has_perm_or_admin(request.user, 'hr:payroll/pay'),
        'can_reverse': run.status in ('approved', 'partially_paid', 'paid') and can_manage_run and has_perm_or_admin(request.user, 'hr:payroll/reverse'),
        'can_export': has_perm_or_admin(request.user, 'hr:payroll/export'),
    })


@require_POST
@require_permission('hr:payroll/prepare')
def payroll_sync_draft(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    run = get_object_or_404(scoped, pk=pk)
    try:
        PayrollService.sync_draft_run(run, actor=request.user, request=request)
        messages.success(request, f"تم تحديث مسودة كشف المرتبات {run.run_code} بأحدث البدلات والجزاءات والمكافآت وحوافز الأهداف والسلف.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run.pk)


@require_POST
@require_permission('hr:payroll/prepare')
def payroll_add_employee(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    run = get_object_or_404(scoped, pk=pk)
    scoped_emps = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped_emps, pk=request.POST.get('employee'))
    try:
        PayrollService.add_employee_to_draft_run(run, emp, actor=request.user, request=request)
        messages.success(request, f"تمت إضافة الموظف {emp.full_name} إلى مسودة كشف المرتبات {run.run_code}.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run.pk)


@require_POST
@require_permission('hr:payroll/prepare')
def payroll_update_notes(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    run = get_object_or_404(scoped, pk=pk)
    try:
        PayrollService.update_draft_run_notes(run, notes=request.POST.get('notes', ''), actor=request.user, request=request)
        messages.success(request, f"تم حفظ ملاحظات مسودة كشف المرتبات {run.run_code}.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run.pk)


@require_POST
@require_permission(['hr:payroll/prepare', 'hr:payroll/delete'])
def payroll_delete_draft(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    run = get_object_or_404(scoped, pk=pk)
    try:
        snap = PayrollService.delete_draft_run(
            run,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            request=request,
        )
        messages.success(request, f"تم حذف مسودة كشف المرتبات ({snap['run_code']}) وفك ربط الحركات المرتبطة بها بنجاح.")
        return redirect('hr_payroll_list')
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run.pk)


@require_POST
@require_permission(['hr:payroll/delete', 'hr:payroll/prepare'])
def payroll_delete(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    run = get_object_or_404(scoped, pk=pk)
    if run.status != 'draft' and not has_perm_or_admin(request.user, 'hr:payroll/delete'):
        raise PermissionDenied("حذف كشف المرتبات يتطلب صلاحية حذف كشوف المرتبات (hr:payroll/delete).")
    try:
        snap = PayrollService.delete_payroll_run(
            run,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            request=request,
        )
        messages.success(request, f"تم حذف كشف المرتبات ({snap['run_code']}) وعكس كافة الآثار المالية المرتبطة به بنجاح.")
        return redirect('hr_payroll_list')
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run.pk)


@require_POST
@require_permission('hr:payroll/prepare')
def payroll_entry_remove(request, entry_id):
    scoped_runs = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    scoped_entries = get_scoped_queryset(
        PayrollEntry.objects.select_related('payroll_run', 'employee').filter(payroll_run__in=scoped_runs),
        request.user, 'payrollentry', 'manage',
    )
    entry = get_object_or_404(scoped_entries, pk=entry_id)
    run_id = entry.payroll_run_id
    emp_name = entry.employee.full_name
    try:
        PayrollService.remove_draft_entry(entry, actor=request.user, request=request)
        messages.success(request, f"تم استبعاد ({emp_name}) من مسودة كشف المرتبات وتحديث الإجماليات.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run_id)


@require_POST
@require_permission('hr:payroll/pay')
def payroll_bulk_disburse(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    run = get_object_or_404(scoped, pk=pk)
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    entry_ids = [int(x) for x in request.POST.getlist('entry_ids') if str(x).isdigit()]
    if not entry_ids:
        messages.warning(request, "يرجى تحديد قسيمة راتب واحدة على الأقل للصرف.")
        return redirect('hr_payroll_detail', pk=run.pk)
    try:
        vault = get_object_or_404(vaults, pk=request.POST.get('vault'))
        scoped_entries = get_scoped_queryset(
            run.entries.filter(pk__in=entry_ids).exclude(payment_status='paid'),
            request.user,
            'payrollentry',
            'manage',
        )
        p_raw = (request.POST.get('payment_date') or '').strip()
        p_date = date.fromisoformat(p_raw) if p_raw else None
        paid_count = 0
        from accounts.permissions import has_explicit_role_permission
        can_exceed_vault = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
        with transaction.atomic():
            for entry in scoped_entries:
                if entry.remaining_to_pay > Decimal('0.00'):
                    PayrollService.disburse_entry(
                        entry, vault=vault, amount=entry.remaining_to_pay,
                        actor=request.user, payment_date=p_date,
                        reference_number=request.POST.get('reference_number', ''),
                        allow_negative_vault_balance=can_exceed_vault,
                        request=request,
                    )
                    paid_count += 1
        messages.success(request, f"تم صرف رواتب {paid_count} موظف من ({vault.name}) بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run.pk)


@require_POST
@require_permission('hr:payroll/approve')
def payroll_approve(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    run = get_object_or_404(scoped, pk=pk)
    try:
        from accounts.permissions import has_explicit_role_permission
        can_exceed_vault = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
        PayrollService.approve_payroll_run(
            run, actor=request.user, allow_negative_vault_balance=can_exceed_vault, request=request
        )
        messages.success(request, f"تم اعتماد وترحيل كشف المرتبات {run.run_code} إلى الحسابات العامة.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run.pk)


@require_POST
@require_permission(['hr:payroll/prepare', 'hr:payroll/edit_posted'])
def payroll_entry_update(request, entry_id):
    scoped_runs = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    scoped_entries = get_scoped_queryset(
        PayrollEntry.objects.select_related('payroll_run', 'employee').filter(payroll_run__in=scoped_runs),
        request.user, 'payrollentry', 'manage',
    )
    entry = get_object_or_404(scoped_entries, pk=entry_id)
    run_status = entry.payroll_run.status
    if run_status in ('draft', 'submitted'):
        if not has_perm_or_admin(request.user, 'hr:payroll/prepare'):
            raise PermissionDenied("تعديل مسودة قسيمة الراتب يتطلب صلاحية إعداد كشف المرتبات (hr:payroll/prepare).")
    elif run_status in ('approved', 'partially_paid', 'paid'):
        if not has_perm_or_admin(request.user, 'hr:payroll/edit_posted'):
            raise PermissionDenied("تعديل قسائم الرواتب المعتمدة والمصروفة يتطلب صلاحية (hr:payroll/edit_posted).")
    else:
        messages.error(request, "لا يمكن تعديل قسيمة راتب داخل كشف مرتبات معكوس.")
        return redirect('hr_payroll_detail', pk=entry.payroll_run_id)

    try:
        updates = {}
        for field in (
            'basic_salary', 'allowances', 'overtime', 'incentives_bonuses',
            'mobile_deduction', 'insurance_deduction', 'other_deductions',
            'collection_custody_deduction', 'advance_deduction',
        ):
            if field in request.POST and request.POST.get(field) != '':
                updates[field] = parse_decimal_input(request.POST.get(field), required=True)
        if 'notes' in request.POST:
            updates['notes'] = request.POST.get('notes', '')

        if run_status in ('draft', 'submitted'):
            PayrollService.update_payroll_entry(entry, actor=request.user, request=request, **updates)
            messages.success(request, f"تم تحديث مسودة قسيمة راتب {entry.employee.full_name} بنجاح.")
        else:
            from accounts.permissions import has_explicit_role_permission
            can_exceed_vault = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
            reason = (request.POST.get('reason') or '').strip()
            PayrollService.update_posted_payroll_entry(
                entry,
                actor=request.user,
                reason=reason,
                allow_negative_vault_balance=can_exceed_vault,
                request=request,
                **updates,
            )
            messages.success(
                request,
                f"تم تعديل قسيمة راتب {entry.employee.full_name} بنجاح وتسوية القيود والأرصدة المرتبطة تلقائياً.",
            )
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=entry.payroll_run_id)


@require_POST
@require_permission('hr:payroll/pay')
def payroll_disburse_entry(request, entry_id):
    scoped_runs = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    scoped_entries = get_scoped_queryset(
        PayrollEntry.objects.select_related('payroll_run', 'employee').filter(payroll_run__in=scoped_runs),
        request.user, 'payrollentry', 'manage',
    )
    entry = get_object_or_404(scoped_entries, pk=entry_id)
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    try:
        vault = get_object_or_404(vaults, pk=request.POST.get('vault'))
        amount = parse_decimal_input(request.POST.get('amount') or str(entry.remaining_to_pay), required=True)
        p_raw = (request.POST.get('payment_date') or '').strip()
        p_date = date.fromisoformat(p_raw) if p_raw else None
        raw_method = (request.POST.get('payment_method') or '').strip()
        valid_methods = {code for code, _ in Employee.PAYOUT_METHODS}
        pay_method = raw_method if raw_method in valid_methods else None
        from accounts.permissions import has_explicit_role_permission
        can_exceed_vault = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
        PayrollService.disburse_entry(
            entry,
            vault=vault,
            amount=amount,
            actor=request.user,
            payment_method=pay_method,
            payment_date=p_date,
            reference_number=request.POST.get('reference_number', ''),
            notes=(request.POST.get('notes') or '').strip(),
            allow_negative_vault_balance=can_exceed_vault,
            request=request,
        )
        messages.success(request, f"تم صرف راتب {entry.employee.full_name} بمبلغ {amount:,.2f} ج.م.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, request.POST.get('next', ''), 'hr_payroll_detail', pk=entry.payroll_run_id)


def _get_authorized_payslip_entry(request, entry_id):
    """
    Shared dual-authorization loader for individual payslip HTML view and PDF endpoint:
    - Employee self-service (`hr:self_service/view`): own approved/partially_paid/paid entries only.
    - HR/Finance (`hr:payroll/view`): object-level DataScope (`view`) on `PayrollEntry`.
    """
    entry = get_object_or_404(
        PayrollEntry.objects.select_related(
            'payroll_run', 'employee', 'employee__department', 'employee__job_title',
            'employee__assigned_branch', 'branch_snapshot', 'custody_vault',
        ).prefetch_related('disbursements__vault', 'adjustments'),
        pk=entry_id,
    )
    is_self = bool(entry.employee.user_id and entry.employee.user_id == request.user.pk)
    if is_self:
        if entry.payroll_run.status not in ('approved', 'partially_paid', 'paid'):
            if not (has_perm_or_admin(request.user, 'hr:payroll/view') and can_user_access_object(request.user, entry, 'view')):
                raise PermissionDenied("قسيمة الراتب غير متاحة للعرض قبل الاعتماد.")
    else:
        if not has_perm_or_admin(request.user, 'hr:payroll/view'):
            raise PermissionDenied("غير مصرح لك بعرض قسيمة راتب هذا الموظف.")
        if not can_user_access_object(request.user, entry, 'view'):
            raise PermissionDenied("قسيمة الراتب خارج نطاق صلاحياتك.")
    return entry


@require_permission(['hr:payroll/view', 'hr:self_service/view'])
def payroll_entry_payslip(request, entry_id):
    entry = _get_authorized_payslip_entry(request, entry_id)
    can_manage_entry = bool(
        can_user_access_object(request.user, entry.payroll_run, 'manage')
        and can_user_access_object(request.user, entry, 'manage')
    )
    can_pay_entry = bool(
        entry.payroll_run.status in ('approved', 'partially_paid')
        and entry.remaining_to_pay > Decimal('0.00')
        and has_perm_or_admin(request.user, 'hr:payroll/pay')
        and can_manage_entry
    )
    pay_vaults = (
        ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
        if can_pay_entry else []
    )
    return render(request, 'hr/payroll_payslip.html', {
        'entry': entry,
        'run': entry.payroll_run,
        'entry_adjustments': entry.adjustments.exclude(status__in=('rejected', 'cancelled')).order_by('effective_date', 'id'),
        'disbursements': entry.disbursements.select_related('vault', 'created_by').all(),
        'can_reverse_disb': has_perm_or_admin(request.user, 'hr:payroll/reverse') and can_manage_entry,
        'can_pay_entry': can_pay_entry,
        'pay_vaults': pay_vaults,
        'payout_method_choices': Employee.PAYOUT_METHODS,
        'today': timezone.localdate(),
    })


@require_permission(['hr:payroll/view', 'hr:self_service/view'])
def payroll_entry_payslip_pdf(request, entry_id):
    """
    Unified ReportLab PDF endpoint for an individual employee payslip.
    Supports inline browser preview (default) and attachment download (`?download=1`).
    """
    from master_data.pdf_core import pdf_http_response
    from master_data.pdf_service import generate_payslip_pdf
    from accounts.services import AuditLogService

    entry = _get_authorized_payslip_entry(request, entry_id)

    def _b(name, default=True):
        val = request.GET.get(name)
        if val is None:
            return default
        return str(val).strip().lower() in ('1', 'true', 'yes', 'on')

    opts = {
        'include_company_info': _b('include_company_info', True),
        'include_adjustments': _b('include_adjustments', True),
        'include_disbursements': _b('include_disbursements', True),
        'include_signatures': _b('include_signatures', True),
    }
    pdf_bytes, filename = generate_payslip_pdf(entry, options=opts, user=request.user)
    AuditLogService.log(
        actor=request.user,
        action_type='PDF_GENERATED',
        module='hr',
        record_id=str(entry.pk),
        record_name=f"Payslip {entry.payroll_run.run_code} - {entry.employee.full_name}",
        new_values={'run_code': entry.payroll_run.run_code, 'download': _b('download', False)},
        description=f"تصدير قسيمة راتب PDF ({entry.employee.full_name} — {entry.payroll_run.run_code})",
        request=request,
    )
    return pdf_http_response(request, pdf_bytes, filename)


@require_permission('hr:payroll/export')
def payroll_run_pdf(request, pk):
    """
    Unified ReportLab PDF endpoint for a PayrollRun (`?format=detailed|simple`, `?download=1`).
    Strictly scopes entries via `payrollentry` DataScope so area-scoped managers only see
    their authorized employees and scoped KPI totals.
    """
    from master_data.pdf_core import pdf_http_response
    from master_data.pdf_service import generate_payroll_run_pdf
    from accounts.services import AuditLogService

    scoped_runs = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'view')
    run = get_object_or_404(scoped_runs.select_related('accrual_journal_entry', 'approved_by'), pk=pk)

    scoped_entries = list(
        get_scoped_queryset(
            run.entries.select_related(
                'payroll_run', 'employee', 'employee__job_title', 'employee__department', 'branch_snapshot'
            ).order_by('employee__full_name', 'id'),
            request.user, 'payrollentry', 'view',
        )
    )

    fmt = (request.GET.get('format') or 'detailed').strip().lower()
    if fmt not in ('simple', 'detailed'):
        fmt = 'detailed'

    def _b(name, default=True):
        val = request.GET.get(name)
        if val is None:
            return default
        return str(val).strip().lower() in ('1', 'true', 'yes', 'on')

    opts = {
        'include_company_info': _b('include_company_info', True),
        'include_signatures': _b('include_signatures', True),
        'include_notes': _b('include_notes', True),
    }
    pdf_bytes, filename = generate_payroll_run_pdf(run, scoped_entries, fmt=fmt, options=opts, user=request.user)
    AuditLogService.log(
        actor=request.user,
        action_type='PDF_GENERATED',
        module='hr',
        record_id=str(run.pk),
        record_name=run.run_code,
        new_values={'format': fmt, 'entries_count': len(scoped_entries), 'download': _b('download', False)},
        description=f"تصدير كشف المرتبات PDF ({run.run_code} — {'مختصر' if fmt == 'simple' else 'مفصل'}, {len(scoped_entries)} موظف)",
        request=request,
    )
    return pdf_http_response(request, pdf_bytes, filename)


@require_POST
@require_permission('hr:payroll/reverse')
def payroll_disbursement_reverse(request, disb_id):
    scoped_runs = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    scoped_disbs = get_scoped_queryset(
        PayrollDisbursement.objects.select_related('payroll_entry', 'payroll_entry__payroll_run').filter(
            payroll_entry__payroll_run__in=scoped_runs
        ),
        request.user, 'payrolldisbursement', 'manage',
    )
    disb = get_object_or_404(scoped_disbs, pk=disb_id)
    try:
        PayrollService.reverse_disbursement(disb, actor=request.user, reason=request.POST.get('reason', ''), request=request)
        messages.success(request, f"تم عكس سند الصرف بقيمة {disb.amount:,.2f} ج.م بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_entry_payslip', entry_id=disb.payroll_entry_id)


@require_POST
@require_permission('hr:payroll/reverse')
def payroll_reverse(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    run = get_object_or_404(scoped, pk=pk)
    try:
        PayrollService.reverse_payroll_run(run, actor=request.user, reason=request.POST.get('reason', ''), request=request)
        messages.success(request, f"تم عكس كشف المرتبات {run.run_code} بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run.pk)


@require_permission('hr:payroll/export')
def payroll_export_excel(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'view')
    run = get_object_or_404(scoped, pk=pk)
    headers = [
        'الكود', 'اسم الموظف', 'الوظيفة', 'الراتب الأساسي', 'بدلات', 'إضافي', 'حوافز/مكافآت',
        'إجمالي المستحقات', 'خط الموبايل', 'التأمين', 'الخصومات', 'عهدة تحصيلات', 'السلف',
        'إجمالي الخصومات', 'صافي الراتب', 'المصروف', 'المتبقي', 'طريقة الصرف', 'حساب الصرف'
    ]
    rows = [
        [
            e.employee.employee_code, e.employee.full_name,
            e.employee.job_title.title if e.employee.job_title else '',
            float(e.basic_salary), float(e.allowances), float(e.overtime), float(e.incentives_bonuses),
            float(e.gross_earnings), float(e.mobile_deduction), float(e.insurance_deduction),
            float(e.other_deductions), float(e.collection_custody_deduction), float(e.advance_deduction),
            float(e.total_deductions), float(e.net_salary), float(e.paid_amount), float(e.remaining_to_pay),
            e.get_payout_method_display(), e.payout_reference,
        ]
        for e in get_scoped_queryset(
            run.entries.select_related('payroll_run', 'employee', 'employee__job_title'),
            request.user, 'payrollentry', 'view',
        )
    ]
    from accounts.services import AuditLogService
    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='hr',
        actor=request.user,
        record_id=run.pk,
        record_name=run.run_code,
        new_values={'row_count': len(rows)},
        description=f"تصدير كشف المرتبات {run.run_code} ({len(rows)} موظف)",
        request=request,
    )
    return _export_excel_rows(
        headers=headers,
        rows=rows,
        filename=f"WEA_Payroll_{run.run_code}",
        title=f"كشف المرتبات الشهري - {run.run_code}",
        user=request.user,
    )

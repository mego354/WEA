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
    Resolve the `status` query parameter for `/hr/employees/` and export.
    - Omitted or empty -> defaults to `'active'`.
    - `'all'` -> no employment_status filter (returns all statuses).
    - Valid choice -> filters by that status.
    - Invalid value -> safely falls back to `'active'`.
    """
    valid_statuses = {k for k, _ in Employee.STATUS_CHOICES}
    raw = request.GET.get('status')
    if raw is None:
        return 'active'
    val = raw.strip()
    if not val:
        return 'active'
    if val == 'all':
        return 'all'
    if val in valid_statuses:
        return val
    return 'active'


@require_permission('hr:employees/list')
def employees_list(request):
    HRSeedService.ensure_defaults()
    qs = get_scoped_queryset(
        Employee.objects.select_related('administration', 'department', 'job_title', 'region', 'brick', 'direct_manager', 'user', 'assigned_branch', 'role'),
        request.user, 'employee', 'view'
    )
    status = _resolve_employee_status_filter(request)
    dept_id = request.GET.get('department', '').strip()
    search = request.GET.get('search', '').strip()
    if status != 'all':
        qs = qs.filter(employment_status=status)
    if dept_id.isdigit():
        qs = qs.filter(department_id=int(dept_id))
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
    from master_data.filter_utils import build_active_filters
    emp_extra_chips = []
    if status != 'active':
        status_label = 'الكل' if status == 'all' else dict(Employee.STATUS_CHOICES).get(status, status)
        emp_extra_chips.append({'label': 'الحالة', 'value': status_label, 'param': 'status', 'remove_value': ''})
    if dept_id and str(dept_id).isdigit():
        d_obj = Department.objects.filter(pk=int(dept_id)).first()
        if d_obj:
            emp_extra_chips.append({'label': 'القسم', 'value': d_obj.name, 'param': 'department', 'remove_value': ''})
    active_filters = build_active_filters(search=search, extra_chips=emp_extra_chips)
    return render(request, 'hr/employees_list.html', {
        'page_obj': page_obj,
        'active_filters': active_filters,
        'active_leave_emp_ids': active_leave_emp_ids,
        'departments': Department.objects.filter(is_active=True),
        'all_branches': CompanyBranch.objects.filter(is_active=True).order_by('name'),
        'all_schedules': WorkSchedule.objects.filter(is_active=True).order_by('name'),
        'roles': Role.objects.filter(is_active=True).order_by('name'),
        'status_choices': Employee.STATUS_CHOICES,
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
    qs = get_scoped_queryset(
        Employee.objects.select_related('administration', 'department', 'job_title', 'region', 'user'),
        request.user, 'employee', 'view'
    )
    status = _resolve_employee_status_filter(request)
    dept_id = request.GET.get('department', '').strip()
    search = request.GET.get('search', '').strip()
    if status != 'all':
        qs = qs.filter(employment_status=status)
    if dept_id.isdigit():
        qs = qs.filter(department_id=int(dept_id))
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

    leave_requests_list = list(emp.leave_requests.select_related('leave_type', 'approved_by')[:30]) if tab == 'leaves' else []
    can_cancel_self_leave = has_perm_or_admin(request.user, 'hr:leaves/create') or has_perm_or_admin(request.user, 'hr:self_service/view')
    locked_emp_periods = set()
    if leave_requests_list and any(not lr.leave_type.is_paid for lr in leave_requests_list):
        locked_emp_periods = set(
            PayrollEntry.objects.filter(
                employee=emp,
                payroll_run__status__in=('approved', 'partially_paid', 'paid'),
            ).values_list('payroll_run__period_start', 'payroll_run__period_end')
        )

    def _emp_lr_locked(lr):
        if lr.leave_type.is_paid:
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
    for adv in advances_list_ctx:
        adv_owner = bool(is_self or adv.created_by_id == request.user.pk)
        can_edit_pending_adv = bool(adv.status == 'pending' and (can_approve_advance or (can_create_advance and adv_owner)))
        can_edit_approved_adv = bool(
            adv.status == 'approved'
            and can_approve_advance
            and (adv.repaid_amount or Decimal('0.00')) == Decimal('0.00')
            and (
                (adv.payout_mode == 'vault_disbursement' and not adv.vault_transaction_id and not adv.journal_entry_id and not adv.disbursed_at)
                or (adv.payout_mode == 'payroll_only' and adv.pk not in locked_adv_ids_ctx)
            )
        )
        adv.can_edit_row = can_edit_pending_adv or can_edit_approved_adv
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
        'payroll_entries': emp.payroll_entries.select_related('payroll_run')[:12] if (can_view_payroll_entries and tab in ('financials', 'finance')) else [],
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
    HRSeedService.ensure_defaults()
    today = timezone.localdate()

    def _filtered_emps(params, prefix=''):
        qs = get_scoped_queryset(
            Employee.objects.select_related('department', 'assigned_branch', 'region', 'role', 'work_schedule'),
            request.user, 'employee', 'manage',
        ).exclude(employment_status__in=('dismissed', 'resigned'))
        dept = (params.get(f'{prefix}department') or '').strip()
        br = (params.get(f'{prefix}branch') or '').strip()
        reg = (params.get(f'{prefix}region') or '').strip()
        role_id = (params.get(f'{prefix}role') or '').strip()
        sched = (params.get(f'{prefix}schedule') or '').strip()
        if dept.isdigit():
            qs = qs.filter(department_id=int(dept))
        if br.isdigit():
            qs = qs.filter(assigned_branch_id=int(br))
        if reg.isdigit():
            qs = qs.filter(region_id=int(reg))
        if role_id.isdigit():
            qs = qs.filter(role_id=int(role_id))
        if sched == 'none':
            qs = qs.filter(work_schedule__isnull=True)
        elif sched.isdigit():
            qs = qs.filter(work_schedule_id=int(sched))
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

    return render(request, 'hr/employees_bulk_schedule.html', {
        'page_obj': page_obj,
        'total_filtered_count': total_filtered_count,
        'missing_schedule_count': missing_schedule_count,
        'bulk_result': bulk_result,
        'departments': Department.objects.filter(is_active=True).order_by('name'),
        'branches': CompanyBranch.objects.filter(is_active=True).order_by('name'),
        'areas': ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'hr', 'view'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'all_schedules': WorkSchedule.objects.order_by('-is_default', 'name'),
        'active_schedules': WorkSchedule.objects.filter(is_active=True).order_by('-is_default', 'name'),
        'selected_department': request.GET.get('department', '').strip(),
        'selected_branch': request.GET.get('branch', '').strip(),
        'selected_region': request.GET.get('region', '').strip(),
        'selected_role': request.GET.get('role', '').strip(),
        'selected_schedule': request.GET.get('schedule', '').strip(),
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
    status = request.GET.get('status', '').strip()
    emp_id = request.GET.get('employee', '').strip()
    lt_id = request.GET.get('leave_type', '').strip()
    search = request.GET.get('search', '').strip()
    start_dt, end_dt, date_preset, start_str, end_str = resolve_date_range(request, default_preset='all_time')
    if status:
        qs = qs.filter(status=status)
    if emp_id.isdigit():
        qs = qs.filter(employee_id=int(emp_id))
    if lt_id.isdigit():
        qs = qs.filter(leave_type_id=int(lt_id))
    if start_dt:
        qs = qs.filter(end_date__gte=start_dt)
    if end_dt:
        qs = qs.filter(start_date__lte=end_dt)
    if search:
        qs = qs.filter(Q(request_number__icontains=search) | Q(employee__full_name__icontains=search) | Q(reason__icontains=search))
    return qs, {
        'status': status,
        'emp_id': emp_id,
        'lt_id': lt_id,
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
    # Batch-check finalized payroll locks for unpaid leaves on this page (eliminates N+1)
    unpaid_lrs = [lr for lr in page_obj if lr.status in ('pending', 'approved') and not lr.leave_type.is_paid]
    locked_emp_periods = set()
    if unpaid_lrs:
        emp_ids_u = {lr.employee_id for lr in unpaid_lrs}
        locked_entries = PayrollEntry.objects.filter(
            employee_id__in=emp_ids_u,
            payroll_run__status__in=('approved', 'partially_paid', 'paid'),
        ).values_list('employee_id', 'payroll_run__period_start', 'payroll_run__period_end')
        for eid, ps, pe in locked_entries:
            locked_emp_periods.add((eid, ps, pe))

    def _is_locked_batch(lr):
        if lr.leave_type.is_paid:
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
    lv_extra_chips = []
    if status:
        lv_extra_chips.append({'label': 'الحالة', 'value': dict(LeaveRequest.STATUS_CHOICES).get(status, status), 'param': 'status', 'remove_value': ''})
    if emp_id and str(emp_id).isdigit():
        e_obj = scoped_emps.filter(pk=int(emp_id)).first()
        if e_obj:
            lv_extra_chips.append({'label': 'الموظف', 'value': e_obj.full_name, 'param': 'employee', 'remove_value': ''})
    if lt_id and str(lt_id).isdigit():
        lt_obj = LeaveType.objects.filter(pk=int(lt_id)).first()
        if lt_obj:
            lv_extra_chips.append({'label': 'نوع الإجازة', 'value': lt_obj.name, 'param': 'leave_type', 'remove_value': ''})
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
        'employees': scoped_emps,
        'leave_types': LeaveType.objects.filter(is_active=True),
        'carryover_types': LeaveType.objects.filter(is_active=True, allow_carry_over=True),
        'status_choices': LeaveRequest.STATUS_CHOICES,
        'selected_status': status,
        'selected_emp': emp_id,
        'selected_lt': lt_id,
        'date_preset': date_preset or 'all_time',
        'date_from': start_str or '',
        'date_to': end_str or '',
        'search': search,
        'team_calendar': team_calendar,
        'quotas_confirmed': hr_cfg.quotas_confirmed,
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
    HRSeedService.ensure_defaults()
    today = timezone.localdate()
    try:
        year = int(request.GET.get('year') or today.year)
    except (TypeError, ValueError):
        year = today.year
    if year < today.year - 5 or year > today.year + 2:
        year = today.year
    emp_id = request.GET.get('employee', '').strip()
    lt_id = request.GET.get('leave_type', '').strip()

    scoped_emps = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'on_leave')).select_related('department', 'assigned_branch'),
        request.user, 'employee', 'manage',
    ).order_by('full_name')

    # Strictly read-only on GET (no DB writes on GET); balances are created via employee creation, leave actions, or explicit recalculate POST.
    if emp_id.isdigit():
        target_emps = scoped_emps.filter(pk=int(emp_id))
    else:
        target_emps = scoped_emps

    bal_qs = LeaveBalance.objects.filter(
        employee__in=target_emps, year=year
    ).select_related('employee', 'leave_type').order_by('employee__full_name', 'leave_type__id')
    if lt_id.isdigit():
        bal_qs = bal_qs.filter(leave_type_id=int(lt_id))

    paginator, page_obj = paginate_queryset(request, bal_qs, default_per_page=30)

    ledger_qs = LeaveBalanceLedger.objects.filter(
        balance__employee__in=target_emps
    ).select_related('balance__employee', 'balance__leave_type', 'actor').order_by('-created_at')[:30]

    carryover_types = LeaveType.objects.filter(is_active=True, allow_carry_over=True).order_by('id')
    all_leave_types = LeaveType.objects.filter(is_active=True).order_by('id')
    from master_data.filter_utils import build_active_filters
    bal_chips = []
    if year != today.year:
        bal_chips.append({'label': 'السنة', 'value': str(year), 'param': 'year', 'remove_value': ''})
    if emp_id.isdigit():
        e_obj = scoped_emps.filter(pk=int(emp_id)).first()
        if e_obj:
            bal_chips.append({'label': 'الموظف', 'value': e_obj.full_name, 'param': 'employee', 'remove_value': ''})
    if lt_id.isdigit():
        lt_obj = all_leave_types.filter(pk=int(lt_id)).first()
        if lt_obj:
            bal_chips.append({'label': 'نوع الإجازة', 'value': lt_obj.name, 'param': 'leave_type', 'remove_value': ''})
    active_filters = build_active_filters(extra_chips=bal_chips)

    return render(request, 'hr/leaves_balances.html', {
        'page_obj': page_obj,
        'active_filters': active_filters,
        'ledger_rows': ledger_qs,
        'employees': scoped_emps,
        'leave_types': all_leave_types,
        'carryover_types': carryover_types,
        'year': year,
        'cur_year': today.year,
        'selected_emp': emp_id,
        'selected_leave_type': lt_id,
        'today': today,
    })


@require_POST
@require_permission('hr:leaves/manage_balances')
def leave_balance_recalculate(request):
    scoped_emps = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'probation', 'on_leave')),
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
    self_emp = getattr(request.user, 'employee_profile', None)
    scoped_manage = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'probation', 'on_leave')).order_by('full_name'),
        request.user, 'employee', 'manage',
    )
    if self_emp and not scoped_manage.filter(pk=self_emp.pk).exists():
        scoped_emps = list(scoped_manage) + [self_emp]
    else:
        scoped_emps = list(scoped_manage)
    if request.method == 'GET':
        pre_emp = request.GET.get('employee', '').strip()
        if not pre_emp and self_emp:
            pre_emp = str(self_emp.pk)
        next_url = _sanitize_next_url(request, request.GET.get('next', ''))
        return render(request, 'hr/leave_form.html', {
            'is_edit': False,
            'lr': None,
            'employees': scoped_emps,
            'leave_types': LeaveType.objects.filter(is_active=True).select_related('deducts_from_parent_type'),
            'preselected_employee': pre_emp,
            'next_url': next_url,
            'today': timezone.localdate(),
            'half_day_choices': LeaveRequest.HALF_DAY_PERIOD_CHOICES,
        })
    emp_id = request.POST.get('employee')
    next_url = (request.POST.get('next') or '').strip()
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
            request=request,
        )
        messages.success(request, f"تم تقديم طلب الإجازة {lr.request_number} ({lr.days_count} يوم عمل).")
    except (ValidationError, ValueError, KeyError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_leaves_list')


@require_permission(['hr:leaves/edit', 'hr:leaves/approve'])
def leave_request_edit(request, pk):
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

    if request.method == 'GET':
        if LeaveService.is_leave_locked_by_payroll(lr):
            messages.error(request, "لا يمكن تعديل إجازة بدون أجر مرتبطة بفترة كشف مرتبات معتمد.")
            return _safe_redirect(request, request.GET.get('next', ''), 'hr_leaves_list')
        leave_types_qs = LeaveType.objects.filter(Q(is_active=True) | Q(pk=lr.leave_type_id)).select_related('deducts_from_parent_type')
        return render(request, 'hr/leave_form.html', {
            'is_edit': True,
            'lr': lr,
            'employees': [lr.employee],
            'leave_types': leave_types_qs,
            'preselected_employee': str(lr.employee_id),
            'next_url': _sanitize_next_url(request, request.GET.get('next', '')),
            'today': timezone.localdate(),
            'half_day_choices': LeaveRequest.HALF_DAY_PERIOD_CHOICES,
        })
    next_url = (request.POST.get('next') or '').strip()
    try:
        lt = LeaveType.objects.filter(Q(is_active=True) | Q(pk=lr.leave_type_id), pk=request.POST.get('leave_type')).first()
        if not lt:
            raise ValidationError("نوع الإجازة المختار غير صالح أو غير نشط.")
        s_date = date.fromisoformat(request.POST['start_date'])
        e_date = date.fromisoformat(request.POST['end_date'])
        is_half_day = request.POST.get('is_half_day') in ('1', 'true', 'on')
        half_day_period = (request.POST.get('half_day_period') or '').strip() if is_half_day else ''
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
            request=request,
        )
        messages.success(request, f"تم تحديث طلب الإجازة {lr.request_number} بنجاح.")
    except (ValidationError, ValueError, KeyError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_leaves_list')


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
    notes = (request.POST.get('notes') or '').strip()
    try:
        if action == 'approve':
            LeaveService.approve_request(lr, request.user, notes=notes, request=request)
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
    from master_data.filter_utils import build_active_filters

    if scoped_emp_map is None:
        scoped_emps = get_scoped_queryset(
            Employee.objects.all().order_by('full_name'),
            request.user, 'employee', 'view',
        )
        scoped_emp_map = {e.id: e for e in scoped_emps}

    emp_id = request.GET.get('employee', '').strip()
    branch_id = request.GET.get('branch', '').strip()
    dept_id = request.GET.get('department', '').strip()
    status = request.GET.get('status', '').strip()
    gps_filter = request.GET.get('gps_status', '').strip()
    missing_checkout = request.GET.get('missing_checkout', '').strip()
    search = request.GET.get('search', '').strip()
    start_dt, end_dt, preset, start_str, end_str = resolve_date_range(request, default_preset='')

    extra_chips = []
    if emp_id.isdigit():
        eid = int(emp_id)
        if eid in scoped_emp_map:
            qs = qs.filter(employee_id=eid)
            extra_chips.append({'label': 'الموظف', 'value': scoped_emp_map[eid].full_name, 'param': 'employee', 'remove_value': ''})
        else:
            qs = qs.none()
    if branch_id.isdigit():
        bid = int(branch_id)
        br_obj = CompanyBranch.objects.filter(pk=bid).first()
        qs = qs.filter(Q(check_in_branch_id=bid) | Q(assigned_branch_snapshot_id=bid) | Q(employee__assigned_branch_id=bid))
        if br_obj:
            extra_chips.append({'label': 'الفرع', 'value': br_obj.name, 'param': 'branch', 'remove_value': ''})
    if dept_id.isdigit():
        did = int(dept_id)
        d_obj = Department.objects.filter(pk=did).first()
        qs = qs.filter(employee__department_id=did)
        if d_obj:
            extra_chips.append({'label': 'القسم', 'value': d_obj.name, 'param': 'department', 'remove_value': ''})
    if status:
        if status == 'late_effective':
            qs = qs.filter(Q(status='late') | Q(late_minutes__gt=0))
            extra_chips.append({'label': 'الحالة', 'value': 'متأخر', 'param': 'status', 'remove_value': ''})
        else:
            qs = qs.filter(status=status)
            st_lbl = dict(AttendanceRecord.STATUS_CHOICES).get(status, status)
            extra_chips.append({'label': 'الحالة', 'value': st_lbl, 'param': 'status', 'remove_value': ''})
    if missing_checkout == '1':
        qs = qs.filter(check_in_at__isnull=False, check_out_at__isnull=True)
        extra_chips.append({'label': 'الانصراف', 'value': 'بدون تسجيل انصراف', 'param': 'missing_checkout', 'remove_value': ''})
    if gps_filter:
        if gps_filter == 'verified':
            qs = qs.filter(gps_verification_status='verified')
            extra_chips.append({'label': 'تحقق GPS', 'value': 'موقع موثق', 'param': 'gps_status', 'remove_value': ''})
        elif gps_filter == 'bypassed':
            qs = qs.filter(gps_verification_status__in=('bypassed', 'exception_approved'))
            extra_chips.append({'label': 'تحقق GPS', 'value': 'تجاوز / استثناء', 'param': 'gps_status', 'remove_value': ''})
        elif gps_filter == 'suspicious':
            qs = qs.filter(gps_integrity_status__in=('suspicious', 'confirmed_manipulation'))
            extra_chips.append({'label': 'نزاهة GPS', 'value': 'مشبوه', 'param': 'gps_status', 'remove_value': ''})
        elif gps_filter == 'alerts':
            qs = qs.filter(
                Q(gps_verification_status__in=('bypassed', 'exception_approved'))
                | Q(gps_integrity_status__in=('suspicious', 'confirmed_manipulation'))
            )
            extra_chips.append({'label': 'تنبيهات GPS', 'value': 'تجاوز أو مشبوه', 'param': 'gps_status', 'remove_value': ''})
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
        'emp_id': emp_id,
        'branch_id': branch_id,
        'dept_id': dept_id,
        'status': status,
        'gps_status': gps_filter,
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

    today = timezone.localdate()
    my_emp = getattr(request.user, 'employee_profile', None)
    my_today = AttendanceRecord.objects.filter(employee=my_emp, work_date=today).first() if my_emp else None
    my_pending_exceptions = (
        AttendanceExceptionRequest.objects.filter(employee=my_emp, work_date=today, status='pending')
        if my_emp else AttendanceExceptionRequest.objects.none()
    )

    # GPS Exception Requests: 1-query counts + independent pagination (`exc_page`)
    exc_base_qs = get_scoped_queryset(
        AttendanceExceptionRequest.objects.select_related('employee', 'nearest_branch', 'reviewed_by').exclude(status='deleted'),
        request.user, 'attendanceexceptionrequest', 'view'
    ).order_by('-created_at')
    exc_counts = exc_base_qs.aggregate(
        total=Count('id'),
        pending=Count('id', filter=Q(status='pending')),
    )
    pending_exceptions_count = exc_counts['pending'] or 0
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
    return render(request, 'hr/attendance_list.html', {
        'page_obj': page_obj,
        'att_stats': att_stats,
        'employee_summary_rows': employee_summary_rows,
        'employees': scoped_emps,
        'branches': CompanyBranch.objects.filter(is_active=True).order_by('name'),
        'departments': Department.objects.filter(is_active=True).order_by('name'),
        'manage_employees': manage_emps,
        'status_choices': AttendanceRecord.STATUS_CHOICES,
        'selected_emp': emp_id,
        'selected_branch': branch_id,
        'selected_department': dept_id,
        'selected_status': status,
        'selected_gps_status': gps_status,
        'selected_missing_checkout': missing_checkout,
        'date_preset': preset or '',
        'start_date': start_str or '',
        'end_date': end_str or '',
        'search': search,
        'active_filters': active_filters,
        'my_emp': my_emp,
        'my_today': my_today,
        'my_pending_exceptions': my_pending_exceptions,
        'scoped_exceptions': exc_page_obj,
        'exc_page_obj': exc_page_obj,
        'pending_exceptions_count': pending_exceptions_count,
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
            msg = "تم تسجيل الحضور بنجاح."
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
    qs = get_scoped_queryset(
        EmployeeAdvance.objects.select_related('employee', 'vault', 'approved_by').prefetch_related('installments'),
        request.user, 'employeeadvance', 'view'
    )
    emp_id = request.GET.get('employee', '').strip()
    status = request.GET.get('status', '').strip()
    payout_mode = request.GET.get('payout_mode', '').strip()
    search = request.GET.get('search', '').strip()
    start_dt, end_dt, date_preset, start_str, end_str = resolve_date_range(request, default_preset='all_time')
    if emp_id.isdigit():
        qs = qs.filter(employee_id=int(emp_id))
    if status:
        qs = qs.filter(status=status)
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
    for adv in page_obj:
        in_manage = adv.pk in manage_adv_ids
        is_owner = bool(adv.created_by_id == request.user.pk or adv.employee.user_id == request.user.pk)
        can_edit_pending = bool(adv.status == 'pending' and ((can_approve and in_manage) or (can_create and is_owner)))
        can_edit_approved = bool(
            adv.status == 'approved'
            and can_approve
            and in_manage
            and (adv.repaid_amount or Decimal('0.00')) == Decimal('0.00')
            and (
                (adv.payout_mode == 'vault_disbursement' and not adv.vault_transaction_id and not adv.journal_entry_id and not adv.disbursed_at)
                or (adv.payout_mode == 'payroll_only' and adv.pk not in locked_adv_ids)
            )
        )
        adv.can_edit_row = can_edit_pending or can_edit_approved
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
    employees = get_scoped_queryset(Employee.objects.filter(employment_status__in=('active', 'on_leave')).order_by('full_name'), request.user, 'employee', 'view')
    from master_data.filter_utils import build_active_filters
    adv_extra_chips = []
    if status:
        adv_extra_chips.append({'label': 'الحالة', 'value': dict(EmployeeAdvance.STATUS_CHOICES).get(status, status), 'param': 'status', 'remove_value': ''})
    if emp_id and str(emp_id).isdigit():
        e_obj = employees.filter(pk=int(emp_id)).first()
        if e_obj:
            adv_extra_chips.append({'label': 'الموظف', 'value': e_obj.full_name, 'param': 'employee', 'remove_value': ''})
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
        'employees': employees,
        'status_choices': EmployeeAdvance.STATUS_CHOICES,
        'selected_emp': emp_id,
        'selected_status': status,
        'selected_payout_mode': payout_mode,
        'date_preset': date_preset or 'all_time',
        'date_from': start_str or '',
        'date_to': end_str or '',
        'search': search,
        'can_create': can_create,
        'can_approve': can_approve,
        'can_disburse': can_disburse,
        'can_reverse': can_reverse,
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


@require_permission(['hr:advances/create', 'hr:advances/approve'])
def advance_edit(request, pk):
    scoped = get_scoped_queryset(EmployeeAdvance.objects.select_related('employee'), request.user, 'employeeadvance', 'view')
    adv = get_object_or_404(scoped, pk=pk)
    is_owner = bool(adv.created_by_id == request.user.pk or adv.employee.user_id == request.user.pk)
    can_mgr = bool(has_perm_or_admin(request.user, 'hr:advances/approve') and can_user_access_object(request.user, adv, 'manage'))
    if adv.status == 'pending':
        if not can_mgr and not (is_owner and has_perm_or_admin(request.user, 'hr:advances/create')):
            raise PermissionDenied("غير مصرح لك بتعديل طلب السلفة هذا.")
    elif adv.status == 'approved':
        if not can_mgr:
            raise PermissionDenied("تعديل السلفة المعتمدة يتطلب صلاحية اعتماد السلف ضمن نطاق إدارتك.")
    else:
        messages.error(request, "لا يمكن تعديل السلفة بعد صرفها أو سدادها أو إغلاقها.")
        return _safe_redirect(request, request.GET.get('next', '') or request.POST.get('next', ''), 'hr_advances_list')
    if not EmployeeAdvanceService.can_edit_advance(adv, request.user):
        messages.error(request, "لا يمكن تعديل هذه السلفة في حالتها الحالية.")
        return _safe_redirect(request, request.GET.get('next', '') or request.POST.get('next', ''), 'hr_advances_list')
    if request.method == 'GET':
        return render(request, 'hr/advance_form.html', {
            'is_edit': True,
            'adv': adv,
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
        allow_override = request.POST.get('allow_limit_override') == 'on'
        EmployeeAdvanceService.update_advance(
            adv,
            amount=amount,
            installments_count=installments,
            start_year=start_year,
            start_month=start_month,
            payout_mode=payout_mode,
            reason=request.POST.get('reason', ''),
            allow_limit_override=allow_override,
            actor=request.user,
            request=request,
        )
        messages.success(request, f"تم تحديث السلفة {adv.advance_number} بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, next_url, 'hr_advances_list')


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
    from master_data.filter_utils import build_active_filters

    qs = get_scoped_queryset(
        PayrollRun.objects.select_related('fiscal_period', 'approved_by', 'accrual_journal_entry'),
        request.user, 'payrollrun', 'view'
    )
    year_str = request.GET.get('year', '').strip()
    month_str = request.GET.get('month', '').strip()
    status = request.GET.get('status', '').strip()
    search = request.GET.get('search', '').strip()

    extra_chips = []
    if year_str.isdigit():
        qs = qs.filter(year=int(year_str))
        extra_chips.append({'label': 'السنة', 'value': year_str, 'param': 'year', 'remove_value': ''})
    if month_str.isdigit():
        qs = qs.filter(month=int(month_str))
        extra_chips.append({'label': 'الشهر', 'value': month_str, 'param': 'month', 'remove_value': ''})
    if status:
        qs = qs.filter(status=status)
        st_lbl = dict(PayrollRun.STATUS_CHOICES).get(status, status)
        extra_chips.append({'label': 'الحالة', 'value': st_lbl, 'param': 'status', 'remove_value': ''})
    if search:
        qs = qs.filter(Q(run_code__icontains=search) | Q(notes__icontains=search))

    active_filters = build_active_filters(search=search, extra_chips=extra_chips)
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=20)
    # Scope displayed totals to user's visible PayrollEntry rows when not viewing company-wide
    is_full_hr_view = bool(
        getattr(request.user, 'is_superuser', False)
        or getattr(request.user, 'is_super_admin', False)
        or ScopeResolutionService.get_user_scope(request.user, 'hr', 'view') == 'all'
    )
    if not is_full_hr_view and page_obj.object_list:
        from django.db.models import Sum
        page_run_ids = [r.pk for r in page_obj.object_list]
        scoped_sums = (
            get_scoped_queryset(
                PayrollEntry.objects.filter(payroll_run_id__in=page_run_ids),
                request.user, 'payrollentry', 'view',
            )
            .values('payroll_run_id')
            .annotate(
                s_gross=Sum('gross_earnings'),
                s_ded=Sum('total_deductions'),
                s_net=Sum('net_salary'),
                s_paid=Sum('paid_amount'),
            )
        )
        sums_map = {row['payroll_run_id']: row for row in scoped_sums}
        for r in page_obj.object_list:
            sm = sums_map.get(r.pk) or {}
            r.total_gross = sm.get('s_gross') or Decimal('0.00')
            r.total_deductions = sm.get('s_ded') or Decimal('0.00')
            r.total_net = sm.get('s_net') or Decimal('0.00')
            r.total_paid = sm.get('s_paid') or Decimal('0.00')
    today = timezone.localdate()
    return render(request, 'hr/payroll_list.html', {
        'page_obj': page_obj,
        'cur_year': today.year,
        'cur_month': today.month,
        'years_choices': list(range(today.year - 2, today.year + 2)),
        'months_choices': list(range(1, 13)),
        'status_choices': PayrollRun.STATUS_CHOICES,
        'selected_year': year_str,
        'selected_month': month_str,
        'selected_status': status,
        'search': search,
        'active_filters': active_filters,
        'can_prepare': has_perm_or_admin(request.user, 'hr:payroll/prepare'),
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
    entries = get_scoped_queryset(
        run.entries.select_related('employee', 'employee__job_title', 'custody_vault', 'branch_snapshot', 'role_snapshot'),
        request.user, 'payrollentry', 'view'
    )
    is_full_hr_view = bool(
        getattr(request.user, 'is_superuser', False)
        or getattr(request.user, 'is_super_admin', False)
        or ScopeResolutionService.get_user_scope(request.user, 'hr', 'view') == 'all'
    )
    if not is_full_hr_view:
        from django.db.models import Sum
        agg = entries.aggregate(
            s_gross=Sum('gross_earnings'),
            s_ded=Sum('total_deductions'),
            s_net=Sum('net_salary'),
            s_paid=Sum('paid_amount'),
        )
        run.total_gross = agg['s_gross'] or Decimal('0.00')
        run.total_deductions = agg['s_ded'] or Decimal('0.00')
        run.total_net = agg['s_net'] or Decimal('0.00')
        run.total_paid = agg['s_paid'] or Decimal('0.00')
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    can_manage_run = can_user_access_object(request.user, run, 'manage')
    can_prepare_run = run.status == 'draft' and can_manage_run and has_perm_or_admin(request.user, 'hr:payroll/prepare')
    unadded_employees = []
    if can_prepare_run:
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
        'can_prepare': can_prepare_run,
        'can_delete_draft': can_prepare_run,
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
@require_permission('hr:payroll/prepare')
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
@require_permission('hr:payroll/prepare')
def payroll_entry_update(request, entry_id):
    scoped_runs = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    scoped_entries = get_scoped_queryset(
        PayrollEntry.objects.select_related('payroll_run', 'employee').filter(payroll_run__in=scoped_runs),
        request.user, 'payrollentry', 'manage',
    )
    entry = get_object_or_404(scoped_entries, pk=entry_id)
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
        PayrollService.update_payroll_entry(entry, actor=request.user, request=request, **updates)
        messages.success(request, f"تم تحديث قسيمة راتب {entry.employee.full_name} بنجاح.")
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
        from accounts.permissions import has_explicit_role_permission
        can_exceed_vault = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
        PayrollService.disburse_entry(
            entry,
            vault=vault,
            amount=amount,
            actor=request.user,
            payment_date=p_date,
            reference_number=request.POST.get('reference_number', ''),
            allow_negative_vault_balance=can_exceed_vault,
            request=request,
        )
        messages.success(request, f"تم صرف راتب {entry.employee.full_name} بمبلغ {amount:,.2f} ج.م.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=entry.payroll_run_id)


@require_permission(['hr:payroll/view', 'hr:self_service/view'])
def payroll_entry_payslip(request, entry_id):
    entry = get_object_or_404(
        PayrollEntry.objects.select_related(
            'payroll_run', 'employee', 'employee__department', 'employee__job_title', 'custody_vault'
        ).prefetch_related('disbursements__vault'),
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
    return render(request, 'hr/payroll_payslip.html', {
        'entry': entry,
        'run': entry.payroll_run,
        'entry_adjustments': entry.adjustments.exclude(status__in=('rejected', 'cancelled')).order_by('effective_date', 'id'),
        'disbursements': entry.disbursements.select_related('vault', 'created_by').all(),
        'can_reverse_disb': has_perm_or_admin(request.user, 'hr:payroll/reverse') and can_user_access_object(request.user, entry, 'manage'),
    })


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
        'إجمالي الخصومات', 'صافي الراتب', 'المصروف', 'طريقة الصرف', 'حساب الصرف'
    ]
    rows = [
        [
            e.employee.employee_code, e.employee.full_name,
            e.employee.job_title.title if e.employee.job_title else '',
            float(e.basic_salary), float(e.allowances), float(e.overtime), float(e.incentives_bonuses),
            float(e.gross_earnings), float(e.mobile_deduction), float(e.insurance_deduction),
            float(e.other_deductions), float(e.collection_custody_deduction), float(e.advance_deduction),
            float(e.total_deductions), float(e.net_salary), float(e.paid_amount),
            e.get_payout_method_display(), e.payout_reference,
        ]
        for e in get_scoped_queryset(run.entries.select_related('employee', 'employee__job_title'), request.user, 'payrollentry', 'view')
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

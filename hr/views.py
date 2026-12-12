from datetime import date, datetime
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from accounts.permissions import (
    can_user_access_object,
    get_scoped_queryset,
    has_perm_or_admin,
    require_permission,
)
from accounts.scope_service import ScopeResolutionService
from hr.attendance_service import AttendanceService
from hr.leave_service import LeaveService
from hr.models import (
    Administration,
    AttendanceRecord,
    Department,
    Employee,
    EmployeeAdvance,
    EmployeeDocument,
    JobTitle,
    LeaveBalance,
    LeaveRequest,
    LeaveType,
    PayrollDisbursement,
    PayrollEntry,
    PayrollRun,
    WorkSchedule,
)
from hr.payroll_service import EmployeeAdvanceService, EndOfServiceService, PayrollService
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


@require_permission('hr:employees/list')
def employees_list(request):
    HRSeedService.ensure_defaults()
    qs = get_scoped_queryset(
        Employee.objects.select_related('administration', 'department', 'job_title', 'region', 'brick', 'direct_manager', 'user'),
        request.user, 'employee', 'view'
    )
    status = request.GET.get('status', '').strip()
    dept_id = request.GET.get('department', '').strip()
    search = request.GET.get('search', '').strip()
    if status:
        qs = qs.filter(employment_status=status)
    if dept_id:
        qs = qs.filter(department_id=dept_id)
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
    active_leave_emp_ids = set(
        LeaveRequest.objects.filter(
            employee_id__in=page_emp_ids,
            status='approved',
            start_date__lte=today,
            end_date__gte=today,
        ).values_list('employee_id', flat=True)
    )
    return render(request, 'hr/employees_list.html', {
        'page_obj': page_obj,
        'active_leave_emp_ids': active_leave_emp_ids,
        'departments': Department.objects.filter(is_active=True),
        'status_choices': Employee.STATUS_CHOICES,
        'selected_status': status,
        'selected_dept': dept_id,
        'search': search,
        'can_create': has_perm_or_admin(request.user, 'hr:employees/create'),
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
    status = request.GET.get('status', '').strip()
    dept_id = request.GET.get('department', '').strip()
    search = request.GET.get('search', '').strip()
    if status:
        qs = qs.filter(employment_status=status)
    if dept_id:
        qs = qs.filter(department_id=dept_id)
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
        scoped.select_related('administration', 'department', 'job_title', 'region', 'brick', 'direct_manager', 'user', 'work_schedule'),
        pk=pk,
    )
    is_self = bool(emp.user_id and emp.user_id == request.user.pk)
    if not is_self and not has_perm_or_admin(request.user, 'hr:employees/view'):
        raise PermissionDenied("غير مصرح لك بعرض ملف هذا الموظف.")

    can_view_sensitive = is_self or has_perm_or_admin(request.user, 'hr:employees/view_sensitive')
    can_view_salary = is_self or has_perm_or_admin(request.user, 'hr:employees/view_salary')
    can_view_docs = is_self or has_perm_or_admin(request.user, 'hr:documents/view')
    can_manage_docs = has_perm_or_admin(request.user, 'hr:documents/manage') and can_user_access_object(request.user, emp, 'edit')
    can_change_status = has_perm_or_admin(request.user, 'hr:employees/change_status') and can_user_access_object(request.user, emp, 'edit')

    cur_year = timezone.localdate().year
    LeaveService.ensure_employee_balances(emp, cur_year)
    tab = request.GET.get('tab', 'profile')

    context = {
        'emp': emp,
        'tab': tab,
        'is_self': is_self,
        'can_view_sensitive': can_view_sensitive,
        'can_view_salary': can_view_salary,
        'can_view_docs': can_view_docs,
        'can_manage_docs': can_manage_docs,
        'can_change_status': can_change_status,
        'can_edit': has_perm_or_admin(request.user, 'hr:employees/edit') and can_user_access_object(request.user, emp, 'edit'),
        'documents': emp.documents.filter(is_archived=False) if can_view_docs else [],
        'leave_balances': emp.leave_balances.filter(year=cur_year).select_related('leave_type'),
        'leave_requests': emp.leave_requests.select_related('leave_type', 'approved_by')[:20],
        'attendance_records': emp.attendance_records.all()[:31],
        'salary_history': emp.salary_history.all()[:20] if can_view_salary else [],
        'payroll_entries': emp.payroll_entries.select_related('payroll_run')[:12] if can_view_salary else [],
        'advances': emp.advances.all()[:12] if can_view_salary else [],
        'status_history': emp.status_history.select_related('changed_by')[:20],
        'clearance': EmployeeService.get_offboarding_clearance_checklist(emp) if (can_change_status or can_view_salary) else None,
        'document_types': EmployeeDocument.DOCUMENT_TYPES,
        'status_choices': Employee.STATUS_CHOICES,
        'active_leave_today': emp.active_leave_today,
    }
    return render(request, 'hr/employee_detail.html', context)


@require_permission('hr:employees/create')
def employee_create(request):
    HRSeedService.ensure_defaults()
    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', 'view')
    if request.method == 'POST':
        try:
            emp = EmployeeService.create_employee(
                actor=request.user,
                request=request,
                full_name=(request.POST.get('full_name') or '').strip(),
                full_name_en=(request.POST.get('full_name_en') or '').strip(),
                national_id=(request.POST.get('national_id') or '').strip(),
                mobile=(request.POST.get('mobile') or '').strip(),
                address=(request.POST.get('address') or '').strip(),
                date_of_birth=date.fromisoformat(request.POST['date_of_birth']) if request.POST.get('date_of_birth') else None,
                marital_status=request.POST.get('marital_status', 'single'),
                educational_qualification=(request.POST.get('educational_qualification') or '').strip(),
                administration_id=request.POST.get('administration') or None,
                department_id=request.POST.get('department') or None,
                job_title_id=request.POST.get('job_title') or None,
                region_id=request.POST.get('region') or None,
                direct_manager_id=request.POST.get('direct_manager') or None,
                user_id=request.POST.get('user') or None,
                hiring_date=date.fromisoformat(request.POST['hiring_date']) if request.POST.get('hiring_date') else timezone.localdate(),
                basic_salary=parse_decimal_input(request.POST.get('basic_salary') or '0', required=False, default=Decimal('0.00')),
                default_allowances=parse_decimal_input(request.POST.get('default_allowances') or '0', required=False, default=Decimal('0.00')),
                default_mobile_deduction=parse_decimal_input(request.POST.get('default_mobile_deduction') or '0', required=False, default=Decimal('0.00')),
                default_insurance_deduction=parse_decimal_input(request.POST.get('default_insurance_deduction') or '0', required=False, default=Decimal('0.00')),
                payout_method=request.POST.get('payout_method', 'instapay'),
                payout_bank_name=(request.POST.get('payout_bank_name') or '').strip(),
                payout_account_ref=(request.POST.get('payout_account_ref') or '').strip(),
            )
            messages.success(request, f"تم إنشاء ملف الموظف {emp.employee_code} - {emp.full_name} بنجاح.")
            return redirect('hr_employee_detail', pk=emp.pk)
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    unlinked_users = User.objects.filter(is_active=True, employee_profile__isnull=True).order_by('name', 'username')
    scoped_managers = get_scoped_queryset(
        Employee.objects.filter(employment_status='active'), request.user, 'employee', 'view'
    ).order_by('full_name')
    return render(request, 'hr/employee_form.html', {
        'emp': None,
        'is_edit': False,
        'can_edit_salary': True,
        'administrations': Administration.objects.filter(is_active=True),
        'departments': Department.objects.filter(is_active=True),
        'job_titles': JobTitle.objects.filter(is_active=True),
        'areas': areas,
        'managers': scoped_managers,
        'unlinked_users': unlinked_users,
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

    if request.method == 'POST':
        try:
            updates = {
                'full_name': (request.POST.get('full_name') or '').strip(),
                'full_name_en': (request.POST.get('full_name_en') or '').strip(),
                'national_id': (request.POST.get('national_id') or '').strip(),
                'mobile': (request.POST.get('mobile') or '').strip(),
                'address': (request.POST.get('address') or '').strip(),
                'date_of_birth': date.fromisoformat(request.POST['date_of_birth']) if request.POST.get('date_of_birth') else None,
                'marital_status': request.POST.get('marital_status', emp.marital_status),
                'educational_qualification': (request.POST.get('educational_qualification') or '').strip(),
                'administration_id': request.POST.get('administration') or None,
                'department_id': request.POST.get('department') or None,
                'job_title_id': request.POST.get('job_title') or None,
                'region_id': request.POST.get('region') or None,
                'direct_manager_id': request.POST.get('direct_manager') or None,
                'hiring_date': date.fromisoformat(request.POST['hiring_date']) if request.POST.get('hiring_date') else emp.hiring_date,
                'payout_method': request.POST.get('payout_method', emp.payout_method),
                'payout_bank_name': (request.POST.get('payout_bank_name') or '').strip(),
                'payout_account_ref': (request.POST.get('payout_account_ref') or '').strip(),
            }
            if can_edit_salary:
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
            messages.success(request, f"تم تحديث بيانات الموظف {emp.employee_code} بنجاح.")
            return redirect('hr_employee_detail', pk=emp.pk)
        except (ValidationError, ValueError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    unlinked_users = User.objects.filter(
        Q(is_active=True, employee_profile__isnull=True) | Q(pk=emp.user_id)
    ).order_by('name', 'username')
    scoped_managers = get_scoped_queryset(
        Employee.objects.filter(employment_status='active').exclude(pk=emp.pk), request.user, 'employee', 'view'
    ).order_by('full_name')
    return render(request, 'hr/employee_form.html', {
        'emp': emp,
        'is_edit': True,
        'can_edit_salary': can_edit_salary,
        'administrations': Administration.objects.filter(is_active=True),
        'departments': Department.objects.filter(is_active=True),
        'job_titles': JobTitle.objects.filter(is_active=True),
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
@require_permission('hr:documents/manage')
def employee_document_upload(request, pk):
    scoped = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    emp = get_object_or_404(scoped, pk=pk)
    uploaded_file = request.FILES.get('file')
    if not uploaded_file:
        messages.error(request, "يرجى اختيار ملف للرفع.")
        return redirect('hr_employee_detail', pk=emp.pk)
    try:
        replace_id = request.POST.get('replace_document_id')
        replace_doc = EmployeeDocument.objects.filter(pk=replace_id, employee=emp).first() if replace_id else None
        EmployeeService.upload_document(
            emp,
            uploaded_file=uploaded_file,
            document_type=request.POST.get('document_type', 'other'),
            title=request.POST.get('title', uploaded_file.name),
            actor=request.user,
            issue_date=date.fromisoformat(request.POST['issue_date']) if request.POST.get('issue_date') else None,
            expiry_date=date.fromisoformat(request.POST['expiry_date']) if request.POST.get('expiry_date') else None,
            notes=request.POST.get('notes', ''),
            replace_document=replace_doc,
            request=request,
        )
        messages.success(request, "تم رفع المستند بنجاح.")
    except (ValidationError, ValueError) as exc:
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
    if getattr(dj_settings, 'R2_ENABLED', False):
        return HttpResponseRedirect(doc.file.url)
    return FileResponse(doc.file.open('rb'), as_attachment=True, filename=doc.original_filename or 'document')


@require_permission(['hr:leaves/list', 'hr:self_service/view'])
def leaves_list(request):
    hr_cfg = HRSeedService.ensure_defaults()
    qs = get_scoped_queryset(
        LeaveRequest.objects.select_related('employee', 'leave_type', 'approved_by'),
        request.user, 'leaverequest', 'view'
    )
    status = request.GET.get('status', '').strip()
    emp_id = request.GET.get('employee', '').strip()
    lt_id = request.GET.get('leave_type', '').strip()
    search = request.GET.get('search', '').strip()
    if status:
        qs = qs.filter(status=status)
    if emp_id:
        qs = qs.filter(employee_id=emp_id)
    if lt_id:
        qs = qs.filter(leave_type_id=lt_id)
    if search:
        qs = qs.filter(Q(request_number__icontains=search) | Q(employee__full_name__icontains=search) | Q(reason__icontains=search))
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    scoped_emps = get_scoped_queryset(Employee.objects.filter(employment_status='active'), request.user, 'employee', 'view')
    today = timezone.localdate()
    team_calendar = get_scoped_queryset(
        LeaveRequest.objects.filter(status='approved', end_date__gte=today).select_related('employee', 'leave_type').order_by('start_date')[:20],
        request.user, 'leaverequest', 'view'
    ) if has_perm_or_admin(request.user, 'hr:leaves/calendar') else []
    return render(request, 'hr/leaves_list.html', {
        'page_obj': page_obj,
        'employees': scoped_emps,
        'leave_types': LeaveType.objects.filter(is_active=True),
        'carryover_types': LeaveType.objects.filter(is_active=True, allow_carry_over=True),
        'status_choices': LeaveRequest.STATUS_CHOICES,
        'selected_status': status,
        'selected_emp': emp_id,
        'selected_lt': lt_id,
        'search': search,
        'team_calendar': team_calendar,
        'quotas_confirmed': hr_cfg.quotas_confirmed,
        'can_create': has_perm_or_admin(request.user, 'hr:leaves/create'),
        'can_approve': has_perm_or_admin(request.user, 'hr:leaves/approve'),
        'can_manage_balances': has_perm_or_admin(request.user, 'hr:leaves/manage_balances'),
        'today': today,
        'cur_year': today.year,
    })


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
    return redirect('hr_leaves_list')


@require_POST
@require_permission('hr:leaves/create')
def leave_request_create(request):
    scoped_emps = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'view')
    emp_id = request.POST.get('employee')
    if emp_id:
        emp = get_object_or_404(scoped_emps, pk=emp_id)
    else:
        emp = getattr(request.user, 'employee_profile', None)
        if not emp:
            messages.error(request, "يرجى اختيار الموظف.")
            return redirect('hr_leaves_list')
    try:
        lt = get_object_or_404(LeaveType, pk=request.POST.get('leave_type'))
        s_date = date.fromisoformat(request.POST['start_date'])
        e_date = date.fromisoformat(request.POST['end_date'])
        lr = LeaveService.submit_request(
            employee=emp,
            leave_type=lt,
            start_date=s_date,
            end_date=e_date,
            actor=request.user,
            reason=request.POST.get('reason', ''),
            attachment=request.FILES.get('attachment'),
            request=request,
        )
        messages.success(request, f"تم تقديم طلب الإجازة {lr.request_number} ({lr.days_count} يوم عمل).")
    except (ValidationError, ValueError, KeyError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_leaves_list')


@require_POST
@require_permission(['hr:leaves/approve', 'hr:leaves/create', 'hr:self_service/view'])
def leave_request_action(request, pk, action):
    if action in ('approve', 'reject'):
        if not has_perm_or_admin(request.user, 'hr:leaves/approve'):
            raise PermissionDenied("ليس لديك صلاحية اعتماد أو رفض طلبات الإجازات.")
        scoped = get_scoped_queryset(LeaveRequest.objects.all(), request.user, 'leaverequest', 'manage')
    elif action == 'cancel':
        scope_type = 'manage' if has_perm_or_admin(request.user, 'hr:leaves/approve') else 'view'
        scoped = get_scoped_queryset(LeaveRequest.objects.all(), request.user, 'leaverequest', scope_type)
    else:
        messages.error(request, "الإجراء المطلوب غير صالح.")
        return redirect('hr_leaves_list')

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
    return redirect('hr_leaves_list')


@require_permission(['hr:attendance/list', 'hr:attendance/checkin', 'hr:self_service/view'])
def attendance_list(request):
    hr_cfg = HRSeedService.ensure_defaults()
    qs = get_scoped_queryset(
        AttendanceRecord.objects.select_related('employee', 'schedule'),
        request.user, 'attendancerecord', 'view'
    )
    emp_id = request.GET.get('employee', '').strip()
    status = request.GET.get('status', '').strip()
    start_str = request.GET.get('start_date', '').strip()
    end_str = request.GET.get('end_date', '').strip()
    if emp_id:
        qs = qs.filter(employee_id=emp_id)
    if status:
        qs = qs.filter(status=status)
    if start_str:
        try:
            qs = qs.filter(work_date__gte=date.fromisoformat(start_str))
        except ValueError:
            pass
    if end_str:
        try:
            qs = qs.filter(work_date__lte=date.fromisoformat(end_str))
        except ValueError:
            pass
    today = timezone.localdate()
    my_emp = getattr(request.user, 'employee_profile', None)
    my_today = AttendanceRecord.objects.filter(employee=my_emp, work_date=today).first() if my_emp else None
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    scoped_emps = get_scoped_queryset(Employee.objects.filter(employment_status='active'), request.user, 'employee', 'view')
    return render(request, 'hr/attendance_list.html', {
        'page_obj': page_obj,
        'employees': scoped_emps,
        'status_choices': AttendanceRecord.STATUS_CHOICES,
        'selected_emp': emp_id,
        'selected_status': status,
        'start_date': start_str,
        'end_date': end_str,
        'my_emp': my_emp,
        'my_today': my_today,
        'today': today,
        'policy_confirmed': hr_cfg.attendance_policy_confirmed,
        'can_checkin': has_perm_or_admin(request.user, 'hr:attendance/checkin'),
        'can_correct': has_perm_or_admin(request.user, 'hr:attendance/correct'),
        'can_export': has_perm_or_admin(request.user, 'hr:attendance/export'),
    })


@require_permission('hr:attendance/export')
def attendance_export(request):
    qs = get_scoped_queryset(
        AttendanceRecord.objects.select_related('employee', 'schedule'),
        request.user, 'attendancerecord', 'view'
    )
    emp_id = request.GET.get('employee', '').strip()
    status = request.GET.get('status', '').strip()
    start_str = request.GET.get('start_date', '').strip()
    end_str = request.GET.get('end_date', '').strip()
    if emp_id:
        qs = qs.filter(employee_id=emp_id)
    if status:
        qs = qs.filter(status=status)
    if start_str:
        try:
            qs = qs.filter(work_date__gte=date.fromisoformat(start_str))
        except ValueError:
            pass
    if end_str:
        try:
            qs = qs.filter(work_date__lte=date.fromisoformat(end_str))
        except ValueError:
            pass
    headers = ['كود الموظف', 'الموظف', 'التاريخ', 'الحضور', 'الانصراف', 'ساعات العمل (د)', 'تأخير (د)', 'انصراف مبكر (د)', 'إضافي (د)', 'الحالة']
    rows = [
        [
            a.employee.employee_code, a.employee.full_name, str(a.work_date),
            timezone.localtime(a.check_in_at).strftime('%H:%M') if a.check_in_at else '-',
            timezone.localtime(a.check_out_at).strftime('%H:%M') if a.check_out_at else '-',
            a.worked_minutes, a.late_minutes, a.early_departure_minutes, a.overtime_minutes,
            a.get_status_display(),
        ]
        for a in qs
    ]
    return _export_excel_rows(
        headers=headers, rows=rows,
        filename=f"WEA_Attendance_{timezone.localdate()}",
        title="سجل الحضور والانصراف",
        user=request.user,
    )


@require_POST
@require_permission('hr:attendance/correct')
def attendance_mark_absent(request):
    scoped_emps = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'manage')
    try:
        emp = get_object_or_404(scoped_emps, pk=request.POST.get('employee'))
        w_date = date.fromisoformat(request.POST.get('work_date') or str(timezone.localdate()))
        AttendanceService.mark_absent(employee=emp, work_date=w_date, actor=request.user, notes=request.POST.get('notes', ''))
        messages.success(request, f"تم تسجيل غياب {emp.full_name} بتاريخ {w_date}.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_attendance_list')


@require_POST
@require_permission('hr:attendance/checkin')
def attendance_punch(request, action):
    emp = getattr(request.user, 'employee_profile', None)
    if not emp:
        messages.error(request, "حسابك غير مرتبط بملف موظف لتسجيل الحضور والانصراف.")
        return redirect('hr_attendance_list')
    lat = parse_decimal_input(request.POST.get('lat'), required=False) if request.POST.get('lat') else None
    lng = parse_decimal_input(request.POST.get('lng'), required=False) if request.POST.get('lng') else None
    try:
        if action == 'in':
            AttendanceService.check_in(employee=emp, actor=request.user, lat=lat, lng=lng, notes=request.POST.get('notes', ''))
            messages.success(request, "تم تسجيل الحضور بنجاح.")
        elif action == 'out':
            AttendanceService.check_out(employee=emp, actor=request.user, lat=lat, lng=lng, notes=request.POST.get('notes', ''))
            messages.success(request, "تم تسجيل الانصراف بنجاح.")
        else:
            messages.error(request, "نوع حركة الحضور غير صالح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_attendance_list')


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
        ci_at = timezone.make_aware(datetime.combine(rec.work_date, datetime.strptime(ci_str, '%H:%M').time()), tz) if ci_str else None
        co_at = timezone.make_aware(datetime.combine(rec.work_date, datetime.strptime(co_str, '%H:%M').time()), tz) if co_str else None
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
    return redirect('hr_attendance_list')


@require_permission('hr:advances/list')
def advances_list(request):
    qs = get_scoped_queryset(
        EmployeeAdvance.objects.select_related('employee', 'vault', 'approved_by'),
        request.user, 'employeeadvance', 'view'
    )
    emp_id = request.GET.get('employee', '').strip()
    status = request.GET.get('status', '').strip()
    search = request.GET.get('search', '').strip()
    if emp_id:
        qs = qs.filter(employee_id=emp_id)
    if status:
        qs = qs.filter(status=status)
    if search:
        qs = qs.filter(Q(advance_number__icontains=search) | Q(employee__full_name__icontains=search) | Q(reason__icontains=search))
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    employees = get_scoped_queryset(Employee.objects.filter(employment_status='active'), request.user, 'employee', 'view')
    return render(request, 'hr/advances_list.html', {
        'page_obj': page_obj,
        'vaults': vaults,
        'employees': employees,
        'status_choices': EmployeeAdvance.STATUS_CHOICES,
        'selected_emp': emp_id,
        'selected_status': status,
        'search': search,
        'can_create': has_perm_or_admin(request.user, 'hr:advances/create'),
        'can_approve': has_perm_or_admin(request.user, 'hr:advances/approve'),
        'today': timezone.localdate(),
    })


@require_POST
@require_permission('hr:advances/create')
def advance_create(request):
    scoped_emps = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'view')
    try:
        emp = get_object_or_404(scoped_emps, pk=request.POST.get('employee'))
        amount = parse_decimal_input(request.POST.get('amount'), required=True)
        installments = int(request.POST.get('installments_count') or 1)
        adv = EmployeeAdvanceService.create_advance(
            employee=emp,
            amount=amount,
            installments_count=installments,
            reason=request.POST.get('reason', ''),
            actor=request.user,
            request=request,
        )
        messages.success(request, f"تم تسجيل طلب السلفة {adv.advance_number}.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_advances_list')


@require_POST
@require_permission('hr:advances/approve')
def advance_disburse(request, pk):
    scoped = get_scoped_queryset(EmployeeAdvance.objects.all(), request.user, 'employeeadvance', 'manage')
    adv = get_object_or_404(scoped, pk=pk)
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    try:
        vault = get_object_or_404(vaults, pk=request.POST.get('vault'))
        EmployeeAdvanceService.approve_and_disburse(adv, vault=vault, actor=request.user, request=request)
        messages.success(request, f"تم اعتماد وصرف السلفة {adv.advance_number} من {vault.name}.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_advances_list')


@require_POST
@require_permission('hr:advances/approve')
def advance_repay(request, pk):
    scoped = get_scoped_queryset(EmployeeAdvance.objects.all(), request.user, 'employeeadvance', 'manage')
    adv = get_object_or_404(scoped, pk=pk)
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    try:
        vault = get_object_or_404(vaults, pk=request.POST.get('vault'))
        amount = parse_decimal_input(request.POST.get('amount'), required=True)
        EmployeeAdvanceService.record_cash_repayment(
            adv, vault=vault, amount=amount, actor=request.user,
            notes=request.POST.get('notes', ''), request=request,
        )
        messages.success(request, f"تم تسجيل سداد نقدي للسلفة {adv.advance_number} بمبلغ {amount:,.2f} ج.م.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_advances_list')


@require_permission('hr:payroll/view')
def payroll_list(request):
    qs = get_scoped_queryset(
        PayrollRun.objects.select_related('fiscal_period', 'approved_by', 'accrual_journal_entry'),
        request.user, 'payrollrun', 'view'
    )
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)
    today = timezone.localdate()
    return render(request, 'hr/payroll_list.html', {
        'page_obj': page_obj,
        'cur_year': today.year,
        'cur_month': today.month,
        'can_prepare': has_perm_or_admin(request.user, 'hr:payroll/prepare'),
    })


@require_POST
@require_permission('hr:payroll/prepare')
def payroll_generate(request):
    try:
        year = int(request.POST.get('year'))
        month = int(request.POST.get('month'))
        run = PayrollService.generate_payroll_run(year=year, month=month, actor=request.user, notes=request.POST.get('notes', ''), request=request)
        messages.success(request, f"تم إنشاء مسودة كشف المرتبات {run.run_code} بنجاح.")
        return redirect('hr_payroll_detail', pk=run.pk)
    except (ValidationError, ValueError, TypeError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_list')


@require_permission('hr:payroll/view')
def payroll_detail(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'view')
    run = get_object_or_404(scoped.select_related('accrual_journal_entry', 'approved_by'), pk=pk)
    entries = run.entries.select_related('employee', 'employee__job_title', 'custody_vault').all()
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    return render(request, 'hr/payroll_detail.html', {
        'run': run,
        'entries': entries,
        'vaults': vaults,
        'can_prepare': run.status == 'draft' and has_perm_or_admin(request.user, 'hr:payroll/prepare'),
        'can_approve': run.status in ('draft', 'submitted') and has_perm_or_admin(request.user, 'hr:payroll/approve'),
        'can_pay': run.status in ('approved', 'partially_paid') and has_perm_or_admin(request.user, 'hr:payroll/pay'),
        'can_reverse': run.status in ('approved', 'partially_paid', 'paid') and has_perm_or_admin(request.user, 'hr:payroll/reverse'),
        'can_export': has_perm_or_admin(request.user, 'hr:payroll/export'),
    })


@require_POST
@require_permission('hr:payroll/approve')
def payroll_approve(request, pk):
    scoped = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    run = get_object_or_404(scoped, pk=pk)
    try:
        PayrollService.approve_payroll_run(run, actor=request.user, request=request)
        messages.success(request, f"تم اعتماد وترحيل كشف المرتبات {run.run_code} إلى الحسابات العامة.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=run.pk)


@require_POST
@require_permission('hr:payroll/prepare')
def payroll_entry_update(request, entry_id):
    scoped_runs = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    entry = get_object_or_404(
        PayrollEntry.objects.select_related('payroll_run', 'employee'),
        pk=entry_id,
        payroll_run__in=scoped_runs,
    )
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
        PayrollService.update_payroll_entry(entry, actor=request.user, **updates)
        messages.success(request, f"تم تحديث قسيمة راتب {entry.employee.full_name} بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_payroll_detail', pk=entry.payroll_run_id)


@require_POST
@require_permission('hr:payroll/pay')
def payroll_disburse_entry(request, entry_id):
    scoped_runs = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    entry = get_object_or_404(
        PayrollEntry.objects.select_related('payroll_run', 'employee'),
        pk=entry_id,
        payroll_run__in=scoped_runs,
    )
    vaults = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury', 'manage')
    try:
        vault = get_object_or_404(vaults, pk=request.POST.get('vault'))
        amount = parse_decimal_input(request.POST.get('amount') or str(entry.remaining_to_pay), required=True)
        PayrollService.disburse_entry(
            entry,
            vault=vault,
            amount=amount,
            actor=request.user,
            reference_number=request.POST.get('reference_number', ''),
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
    if not is_self:
        if not has_perm_or_admin(request.user, 'hr:payroll/view'):
            raise PermissionDenied("غير مصرح لك بعرض قسيمة راتب هذا الموظف.")
        if not can_user_access_object(request.user, entry.payroll_run, 'view'):
            raise PermissionDenied("قسيمة الراتب خارج نطاق صلاحياتك.")
    return render(request, 'hr/payroll_payslip.html', {
        'entry': entry,
        'run': entry.payroll_run,
        'disbursements': entry.disbursements.select_related('vault', 'created_by').all(),
        'can_reverse_disb': has_perm_or_admin(request.user, 'hr:payroll/reverse') and can_user_access_object(request.user, entry.payroll_run, 'manage'),
    })


@require_POST
@require_permission('hr:payroll/reverse')
def payroll_disbursement_reverse(request, disb_id):
    scoped_runs = get_scoped_queryset(PayrollRun.objects.all(), request.user, 'payrollrun', 'manage')
    disb = get_object_or_404(
        PayrollDisbursement.objects.select_related('payroll_entry', 'payroll_entry__payroll_run'),
        pk=disb_id,
        payroll_entry__payroll_run__in=scoped_runs,
    )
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
        for e in run.entries.select_related('employee', 'employee__job_title').all()
    ]
    return _export_excel_rows(
        headers=headers,
        rows=rows,
        filename=f"WEA_Payroll_{run.run_code}",
        title=f"كشف المرتبات الشهري - {run.run_code}",
        user=request.user,
    )

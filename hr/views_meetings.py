"""HR Dashboard and Meeting Management / Attendance views."""

from datetime import date, time

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import (
    can_user_access_object,
    get_scoped_queryset,
    has_perm_or_admin,
    require_permission,
)
from hr.meeting_service import MeetingService
from hr.models import (
    AttendanceExceptionRequest,
    AttendanceRecord,
    CompanyBranch,
    Employee,
    HRSettings,
    LeaveRequest,
    Meeting,
    MeetingAttendance,
)
from hr.services import HRSeedService
from master_data.pagination_utils import paginate_queryset


@require_permission('hr:dashboard/view')
def hr_dashboard(request):
    HRSeedService.ensure_defaults()
    today = timezone.localdate()

    scoped_emps = get_scoped_queryset(Employee.objects.all(), request.user, 'employee', 'view')
    active_emps_count = scoped_emps.filter(employment_status='active').count()

    scoped_leaves = get_scoped_queryset(LeaveRequest.objects.all(), request.user, 'leaverequest', 'view')
    on_leave_today = scoped_leaves.filter(status='approved', start_date__lte=today, end_date__gte=today).select_related('employee', 'leave_type')
    pending_leaves = scoped_leaves.filter(status='pending').select_related('employee', 'leave_type').order_by('-created_at')

    scoped_att = get_scoped_queryset(AttendanceRecord.objects.filter(work_date=today), request.user, 'attendancerecord', 'view')
    att_stats = scoped_att.aggregate(
        present=Count('id', filter=Q(status='present')),
        late=Count('id', filter=Q(status='late')),
        partial=Count('id', filter=Q(status='partial')),
        absent=Count('id', filter=Q(status='absent')),
    )

    scoped_excs = get_scoped_queryset(
        AttendanceExceptionRequest.objects.filter(status='pending').select_related('employee', 'nearest_branch'),
        request.user, 'attendanceexceptionrequest', 'view'
    ).order_by('-created_at')

    scoped_meetings = get_scoped_queryset(
        Meeting.objects.filter(meeting_date__gte=today, status__in=('scheduled', 'in_progress')).select_related('branch', 'organizer'),
        request.user, 'meeting', 'view'
    ).order_by('meeting_date', 'start_time')

    pending_leaves_top = list(pending_leaves[:10])
    can_approve_leaves = has_perm_or_admin(request.user, 'hr:leaves/approve')
    if can_approve_leaves and pending_leaves_top:
        manage_lr_ids = set(
            get_scoped_queryset(
                LeaveRequest.objects.filter(pk__in=[lr.pk for lr in pending_leaves_top]),
                request.user, 'leaverequest', 'manage',
            ).values_list('pk', flat=True)
        )
    else:
        manage_lr_ids = set()
    for lr in pending_leaves_top:
        lr.can_approve_row = bool(can_approve_leaves and lr.pk in manage_lr_ids)

    return render(request, 'hr/dashboard.html', {
        'today': today,
        'active_emps_count': active_emps_count,
        'on_leave_today': on_leave_today[:10],
        'on_leave_today_count': on_leave_today.count(),
        'pending_leaves': pending_leaves_top,
        'pending_leaves_count': pending_leaves.count(),
        'att_stats': att_stats,
        'pending_exceptions': scoped_excs[:10],
        'pending_exceptions_count': scoped_excs.count(),
        'upcoming_meetings': scoped_meetings[:10],
        'upcoming_meetings_count': scoped_meetings.count(),
        'can_manage_meetings': has_perm_or_admin(request.user, 'hr:meetings/manage'),
        'can_approve_leaves': can_approve_leaves,
        'can_approve_exceptions': has_perm_or_admin(request.user, 'hr:attendance/approve_exception'),
    })


@require_permission(['hr:meetings/list', 'hr:meetings/manage', 'hr:meetings/checkin'])
def meetings_list(request):
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import build_active_filters, parse_multi_int, parse_multi_str

    HRSeedService.ensure_defaults()

    qs = get_scoped_queryset(
        Meeting.objects.select_related('branch', 'organizer', 'area').annotate(
            total_participants=Count('attendances', distinct=True),
            present_count=Count('attendances', filter=Q(attendances__status='present'), distinct=True),
            late_count=Count('attendances', filter=Q(attendances__status='late'), distinct=True),
            absent_count=Count('attendances', filter=Q(attendances__status='absent'), distinct=True),
        ),
        request.user, 'meeting', 'view'
    ).order_by('-meeting_date', '-start_time', '-id')
    status_dict = dict(Meeting.STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_dict]
    raw_branch_ids = parse_multi_int(request.GET, 'branch')
    status = selected_statuses[0] if len(selected_statuses) == 1 else ''
    branch_id = str(raw_branch_ids[0]) if len(raw_branch_ids) == 1 else ''
    search = request.GET.get('search', '').strip()
    start_dt, end_dt, preset, start_str, end_str = resolve_date_range(request, default_preset='')

    branches_list = list(CompanyBranch.objects.filter(is_active=True).order_by('name'))
    br_map = {b.id: b for b in branches_list}
    extra_chips = []
    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
        for st in selected_statuses:
            extra_chips.append({'label': 'الحالة', 'value': status_dict.get(st, st), 'param': 'status', 'remove_value': st})
    selected_branch_ids = []
    if raw_branch_ids:
        all_br_map = {b.id: b for b in CompanyBranch.objects.filter(pk__in=raw_branch_ids)}
        selected_branch_ids = [bid for bid in raw_branch_ids if bid in all_br_map]
        if selected_branch_ids:
            qs = qs.filter(branch_id__in=selected_branch_ids)
            for bid in selected_branch_ids:
                extra_chips.append({'label': 'الفرع', 'value': all_br_map[bid].name, 'param': 'branch', 'remove_value': str(bid)})
        else:
            qs = qs.none()
        br_map.update(all_br_map)
    if start_dt:
        qs = qs.filter(meeting_date__gte=start_dt)
    if end_dt:
        qs = qs.filter(meeting_date__lte=end_dt)
    if search:
        qs = qs.filter(Q(meeting_number__icontains=search) | Q(title__icontains=search) | Q(location_name__icontains=search))

    active_filters = build_active_filters(
        search=search,
        date_preset=preset or '',
        default_date_preset='',
        start_str=start_str or '',
        end_str=end_str or '',
        start_param='date_from',
        end_param='date_to',
        extra_chips=extra_chips,
    )

    paginator, page_obj = paginate_queryset(request, qs, default_per_page=20)
    my_emp = getattr(request.user, 'employee_profile', None)
    page_meetings = list(page_obj.object_list)
    if my_emp and page_meetings:
        my_att_map = {
            a.meeting_id: a
            for a in MeetingAttendance.objects.select_related('override_by').filter(
                employee=my_emp, meeting_id__in=[m.pk for m in page_meetings]
            )
        }
    else:
        my_att_map = {}
    now_ts = timezone.now()
    for m in page_meetings:
        m.my_att = my_att_map.get(m.pk)
        m.my_checkin_state = MeetingService.get_participant_checkin_state(
            m, request.user, my_att=m.my_att, now_ts=now_ts
        )
    return render(request, 'hr/meetings_list.html', {
        'page_obj': page_obj,
        'meetings_page': page_meetings,
        'status_choices': Meeting.STATUS_CHOICES,
        'branches': branches_list,
        'branch_options': [{'value': str(b.id), 'label': b.name} for b in branches_list],
        'selected_status': status,
        'selected_statuses': selected_statuses,
        'selected_branch': branch_id,
        'selected_branch_ids': [str(x) for x in selected_branch_ids],
        'date_preset': preset or '',
        'date_from': start_str or '',
        'date_to': end_str or '',
        'search': search,
        'active_filters': active_filters,
        'my_emp': my_emp,
        'can_manage': has_perm_or_admin(request.user, 'hr:meetings/manage'),
    })


@require_permission('hr:meetings/manage')
def meeting_create(request):
    hr_cfg = HRSeedService.ensure_defaults()
    scoped_emps = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'on_leave')).select_related('department', 'region'),
        request.user, 'employee', 'view'
    ).order_by('full_name')
    branches = CompanyBranch.objects.filter(is_active=True).order_by('name')

    if request.method == 'POST':
        try:
            m_date = date.fromisoformat(request.POST['meeting_date'])
            s_time = time.fromisoformat(request.POST['start_time'])
            e_time = time.fromisoformat(request.POST['end_time'])
            p_ids = request.POST.getlist('participants')
            branch_id = request.POST.get('branch') or None
            branch = CompanyBranch.objects.filter(pk=branch_id, is_active=True).first() if branch_id else None
            grace = int(request.POST.get('grace_minutes') or hr_cfg.default_meeting_grace_minutes)
            open_before = int(request.POST.get('checkin_open_before_minutes') or hr_cfg.default_meeting_checkin_open_before_minutes)
            close_after_raw = (request.POST.get('checkin_close_after_minutes') or '').strip()
            close_after = int(close_after_raw) if close_after_raw else None
            tol_raw = (request.POST.get('gps_tolerance_meters') or '').strip()
            tol = int(tol_raw) if tol_raw else None
            if grace < 0 or open_before < 0 or (close_after is not None and close_after < 0) or (tol is not None and tol < 0):
                raise ValidationError("قيم الدقائق ونطاق GPS يجب أن تكون أرقاماً غير سالبة.")

            mtg = MeetingService.create_meeting(
                title=request.POST.get('title', ''),
                description=request.POST.get('description', ''),
                meeting_date=m_date,
                start_time=s_time,
                end_time=e_time,
                participant_ids=p_ids,
                actor=request.user,
                grace_minutes=grace,
                checkin_open_before_minutes=open_before,
                checkin_close_after_minutes=close_after,
                location_mode=request.POST.get('location_mode') or hr_cfg.default_meeting_location_mode,
                branch=branch,
                location_name=request.POST.get('location_name', ''),
                latitude=request.POST.get('latitude') or None,
                longitude=request.POST.get('longitude') or None,
                gps_tolerance_meters=tol,
                request=request,
            )
            messages.success(request, f"تم جدولة الاجتماع {mtg.meeting_number} بنجاح وإشعار المشاركين.")
            return redirect('hr_meeting_detail', pk=mtg.pk)
        except (ValidationError, ValueError, KeyError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    from master_data.services import SettingsService
    company_prof = SettingsService.get_company_profile()
    default_branch_id = (
        company_prof.default_branch_id
        if company_prof and company_prof.default_branch_id and company_prof.default_branch and company_prof.default_branch.is_active
        else None
    )
    return render(request, 'hr/meeting_form.html', {
        'meeting': None,
        'is_edit': False,
        'hr_cfg': hr_cfg,
        'employees': scoped_emps,
        'branches': branches,
        'default_branch_id': default_branch_id,
        'location_modes': Meeting.LOCATION_MODES,
        'selected_participant_ids': set(),
        'today': timezone.localdate(),
    })


@require_permission(['hr:meetings/list', 'hr:meetings/manage', 'hr:meetings/checkin'])
def meeting_detail(request, pk):
    scoped = get_scoped_queryset(Meeting.objects.select_related('branch', 'organizer', 'area'), request.user, 'meeting', 'view')
    mtg = get_object_or_404(scoped, pk=pk)

    attendances = mtg.attendances.select_related('employee', 'employee__department', 'override_by').order_by('employee__full_name')
    my_emp = getattr(request.user, 'employee_profile', None)
    my_att = attendances.filter(employee=my_emp).first() if my_emp else None

    now_ts = timezone.now()
    checkin_state = MeetingService.get_participant_checkin_state(
        mtg, request.user, my_att=my_att, now_ts=now_ts
    )
    open_dt = checkin_state['open_dt']
    grace_dt = checkin_state['grace_dt']
    close_dt = checkin_state['close_dt']
    can_self_checkin = checkin_state['can_submit']
    can_bypass_gps = checkin_state['can_bypass_gps']
    can_manage = has_perm_or_admin(request.user, 'hr:meetings/manage') and can_user_access_object(request.user, mtg, 'manage')
    can_override = has_perm_or_admin(request.user, 'hr:meetings/override') and can_user_access_object(request.user, mtg, 'manage')

    from django.db.models import Count
    summary = attendances.aggregate(
        total=Count('id'),
        present=Count('id', filter=Q(status='present')),
        late=Count('id', filter=Q(status='late')),
        absent=Count('id', filter=Q(status='absent')),
        excused=Count('id', filter=Q(status='excused')),
        invited=Count('id', filter=Q(status='invited')),
    )

    return render(request, 'hr/meeting_detail.html', {
        'meeting': mtg,
        'attendances': attendances,
        'my_att': my_att,
        'checkin_state': checkin_state,
        'can_self_checkin': can_self_checkin,
        'can_bypass_gps': can_bypass_gps,
        'can_manage': can_manage,
        'can_override': can_override,
        'open_dt': open_dt,
        'grace_dt': grace_dt,
        'close_dt': close_dt,
        'now_ts': now_ts,
        'summary': summary,
        'status_choices': MeetingAttendance.STATUS_CHOICES,
    })


@require_permission('hr:meetings/manage')
def meeting_edit(request, pk):
    hr_cfg = HRSeedService.ensure_defaults()
    scoped = get_scoped_queryset(Meeting.objects.all(), request.user, 'meeting', 'manage')
    mtg = get_object_or_404(scoped, pk=pk)
    scoped_emps = get_scoped_queryset(
        Employee.objects.filter(employment_status__in=('active', 'on_leave')).select_related('department', 'region'),
        request.user, 'employee', 'view'
    ).order_by('full_name')
    branches = CompanyBranch.objects.filter(is_active=True).order_by('name')

    if request.method == 'POST':
        try:
            m_date = date.fromisoformat(request.POST['meeting_date'])
            s_time = time.fromisoformat(request.POST['start_time'])
            e_time = time.fromisoformat(request.POST['end_time'])
            p_ids = request.POST.getlist('participants')
            branch_id = request.POST.get('branch') or None
            branch = CompanyBranch.objects.filter(pk=branch_id, is_active=True).first() if branch_id else None
            grace = int(request.POST.get('grace_minutes') or mtg.grace_minutes)
            open_before = int(request.POST.get('checkin_open_before_minutes') or mtg.checkin_open_before_minutes)
            close_after_raw = (request.POST.get('checkin_close_after_minutes') or '').strip()
            close_after = int(close_after_raw) if close_after_raw else None
            tol_raw = (request.POST.get('gps_tolerance_meters') or '').strip()
            tol = int(tol_raw) if tol_raw else None

            MeetingService.update_meeting(
                mtg,
                actor=request.user,
                title=request.POST.get('title', ''),
                description=request.POST.get('description', ''),
                meeting_date=m_date,
                start_time=s_time,
                end_time=e_time,
                participant_ids=p_ids,
                grace_minutes=grace,
                checkin_open_before_minutes=open_before,
                checkin_close_after_minutes=close_after,
                location_mode=request.POST.get('location_mode') or mtg.location_mode,
                branch=branch,
                location_name=request.POST.get('location_name', ''),
                latitude=request.POST.get('latitude') or None,
                longitude=request.POST.get('longitude') or None,
                gps_tolerance_meters=tol,
                request=request,
            )
            messages.success(request, f"تم تحديث بيانات الاجتماع {mtg.meeting_number} بنجاح.")
            return redirect('hr_meeting_detail', pk=mtg.pk)
        except (ValidationError, ValueError, KeyError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    return render(request, 'hr/meeting_form.html', {
        'meeting': mtg,
        'is_edit': True,
        'hr_cfg': hr_cfg,
        'employees': scoped_emps,
        'branches': branches,
        'location_modes': Meeting.LOCATION_MODES,
        'selected_participant_ids': set(mtg.attendances.values_list('employee_id', flat=True)),
        'today': timezone.localdate(),
    })


@require_POST
@require_permission('hr:meetings/manage')
def meeting_cancel(request, pk):
    scoped = get_scoped_queryset(Meeting.objects.all(), request.user, 'meeting', 'manage')
    mtg = get_object_or_404(scoped, pk=pk)
    try:
        MeetingService.cancel_meeting(mtg, actor=request.user, reason=request.POST.get('reason', ''), request=request)
        messages.success(request, f"تم إلغاء الاجتماع {mtg.meeting_number}.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_meeting_detail', pk=mtg.pk)


@require_POST
@require_permission('hr:meetings/manage')
def meeting_delete(request, pk):
    scoped = get_scoped_queryset(Meeting.objects.all(), request.user, 'meeting', 'manage')
    mtg = get_object_or_404(scoped, pk=pk)
    try:
        snap = MeetingService.delete_unused_meeting(
            mtg,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            request=request,
        )
        messages.success(request, f"تم حذف الاجتماع ({snap['meeting_number']}) بنجاح.")
        return redirect('hr_meetings_list')
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_meeting_detail', pk=mtg.pk)


@require_POST
@require_permission('hr:meetings/checkin')
def meeting_gps_preview(request, pk):
    """
    Server-side informational GPS preview for meeting check-in.
    Strictly scoped to request.user's own Employee profile and invited active meeting,
    rate-limited per user to mitigate coordinate-oracle probing, and never exposes raw coordinates.
    """
    from django.core.cache import cache

    scoped = get_scoped_queryset(Meeting.objects.select_related('branch'), request.user, 'meeting', 'view')
    mtg = get_object_or_404(scoped, pk=pk)
    my_emp = getattr(request.user, 'employee_profile', None)
    if not my_emp:
        return JsonResponse({'ok': False, 'message': 'حسابك غير مرتبط بملف موظف.'}, status=400)
    if not MeetingAttendance.objects.filter(meeting=mtg, employee=my_emp).exists():
        return JsonResponse({'ok': False, 'message': 'أنت غير مسجل ضمن قائمة المدعوين لهذا الاجتماع.'}, status=403)
    if mtg.status in ('cancelled', 'completed'):
        return JsonResponse({'ok': False, 'message': 'لا تتوفر معاينة الموقع لاجتماع ملغى أو مكتمل.'}, status=400)

    rl_key = f"hr_mtg_gps_preview:{request.user.pk}:{mtg.pk}"
    hits = cache.get(rl_key, 0)
    if hits >= 30:
        return JsonResponse(
            {'ok': False, 'message': 'تم تجاوز الحد المسموح لطلبات معاينة الموقع مؤقتاً. يرجى الانتظار قليلاً ثم المحاولة.'},
            status=429,
        )
    cache.set(rl_key, hits + 1, 300)

    preview = MeetingService.evaluate_meeting_gps_preview(
        meeting=mtg,
        employee=my_emp,
        actor=request.user,
        lat=request.POST.get('lat') or None,
        lng=request.POST.get('lng') or None,
        accuracy_m=request.POST.get('accuracy') or None,
    )
    return JsonResponse(preview)


@require_POST
@require_permission('hr:meetings/checkin')
def meeting_checkin(request, pk):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or 'application/json' in request.headers.get('Accept', '')
    scoped = get_scoped_queryset(Meeting.objects.all(), request.user, 'meeting', 'view')
    mtg = get_object_or_404(scoped, pk=pk)
    my_emp = getattr(request.user, 'employee_profile', None)
    if not my_emp:
        msg = "حسابك غير مرتبط بملف موظف لتسجيل حضور الاجتماع."
        if is_ajax:
            return JsonResponse({'ok': False, 'message': msg}, status=400)
        messages.error(request, msg)
        return redirect('hr_meeting_detail', pk=mtg.pk)

    try:
        att = MeetingService.check_in_participant(
            meeting=mtg,
            employee=my_emp,
            actor=request.user,
            lat=request.POST.get('lat') or None,
            lng=request.POST.get('lng') or None,
            accuracy_m=request.POST.get('accuracy') or None,
            client_telemetry={'coords_timestamp_ms': request.POST.get('coords_timestamp_ms')} if request.POST.get('coords_timestamp_ms') else None,
            force_bypass=request.POST.get('force_bypass') == '1',
            bypass_reason=(request.POST.get('bypass_reason') or '').strip(),
            request=request,
        )
        if att.late_minutes > 0:
            msg = f"تم تسجيل حضورك للاجتماع بنجاح ({att.get_status_display()} — تأخير {att.late_minutes} دقيقة)."
        else:
            msg = f"تم تسجيل حضورك للاجتماع بنجاح ({att.get_status_display()})."
        if is_ajax:
            return JsonResponse({'ok': True, 'status': att.status, 'late_minutes': att.late_minutes, 'message': msg})
        messages.success(request, msg)
    except ValidationError as exc:
        msg = ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
        if is_ajax:
            can_bypass = has_perm_or_admin(request.user, 'hr:attendance/bypass_gps')
            is_gps_msg = any(k in msg for k in ('GPS', 'النطاق الجغرافي', 'إشارة', 'الموقع الجغرافي'))
            return JsonResponse({
                'ok': False,
                'message': msg,
                'gps_failure': is_gps_msg,
                'can_bypass_gps': bool(can_bypass and is_gps_msg),
            }, status=400)
        messages.error(request, msg)
    return redirect('hr_meeting_detail', pk=mtg.pk)


@require_POST
@require_permission('hr:meetings/override')
def meeting_attendance_override(request, att_id):
    scoped = get_scoped_queryset(MeetingAttendance.objects.select_related('meeting', 'employee'), request.user, 'meetingattendance', 'manage')
    att = get_object_or_404(scoped, pk=att_id)
    try:
        MeetingService.override_attendance(
            att,
            new_status=request.POST.get('status', ''),
            reason=request.POST.get('reason', ''),
            actor=request.user,
            request=request,
        )
        messages.success(request, f"تم تحديث حالة حضور {att.employee.full_name} بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_meeting_detail', pk=att.meeting_id)

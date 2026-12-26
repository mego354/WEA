import math
from master_data.formatting import get_currency_symbol as _curr
from datetime import date, datetime, timedelta
from typing import Dict, Optional, Tuple

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.utils import timezone

from accounts.permissions import can_user_access_object, has_perm_or_admin
from accounts.services import AuditLogService
from hr.models import (
    AttendanceCorrectionLog,
    AttendanceExceptionRequest,
    AttendanceRecord,
    CompanyBranch,
    Employee,
    HRSettings,
    LeaveRequest,
    WorkSchedule,
)
from hr.services import HRSeedService
from master_data.gps_utils import (
    calculate_haversine_distance,
    evaluate_gps_accuracy,
    evaluate_gps_integrity_signals,
    parse_optional_accuracy,
    validate_gps_coordinates,
)


class AttendanceGPSValidationError(ValidationError):
    """Raised when GPS validation fails on check-in/out; carries structured context for exception requests."""

    def __init__(self, message, failure_code='outside_radius', details=None):
        super().__init__(message)
        self.failure_code = failure_code
        self.details = details or {}


def _emit_attendance_notification(event_code: str, target_obj, actor, title: str, body: str, dedupe_key: str = ''):
    try:
        from notifications.services import NotificationService
        NotificationService.emit(
            event_code=event_code,
            target_obj=target_obj,
            actor=actor,
            title=title,
            body=body,
            dedupe_key=dedupe_key or f"{event_code}:{target_obj.__class__.__name__.lower()}:{target_obj.pk}",
        )
    except Exception:
        pass


class AttendanceService:
    """
    Approved Q6: Full daily check-in/check-out attendance for office and field employees,
    with Branch GPS geofencing (reusing master_data.gps_utils) and manager-approved GPS exceptions.
    Never infers attendance from activities.Visit unless explicitly configured.
    """

    @classmethod
    def get_schedule_for_employee(cls, employee: Employee, work_date: Optional[date] = None) -> Optional[WorkSchedule]:
        HRSeedService.ensure_defaults()
        from hr.schedule_service import WorkScheduleService
        return WorkScheduleService.get_effective_schedule(
            employee, target_date=work_date, allow_default_fallback=True
        )

    @classmethod
    def _snapshot_schedule(cls, record: AttendanceRecord, schedule: Optional[WorkSchedule]):
        """Capture immutable schedule configuration on AttendanceRecord so future edits never rewrite history."""
        if schedule is None:
            return
        record.schedule = schedule
        record.schedule_name_snapshot = schedule.name
        record.schedule_start_time_snapshot = schedule.start_time
        record.schedule_end_time_snapshot = schedule.end_time
        record.schedule_break_minutes_snapshot = int(schedule.break_minutes or 0)
        record.schedule_standard_hours_snapshot = schedule.standard_work_hours
        record.schedule_grace_minutes_snapshot = int(schedule.grace_minutes or 0)
        record.schedule_early_grace_minutes_snapshot = int(schedule.early_departure_grace_minutes or 0)
        record.schedule_min_half_day_hours_snapshot = schedule.min_half_day_hours
        record.schedule_is_overnight_snapshot = bool(schedule.is_overnight)
        record.schedule_working_days_snapshot = list(schedule.working_days or [])

    @classmethod
    def _snapshot_branch(
        cls,
        record: AttendanceRecord,
        branch: Optional[CompanyBranch],
        *,
        is_check_out: bool = False,
        hr_cfg: Optional[HRSettings] = None,
    ):
        """Capture immutable branch name, coordinates, and tolerance at punch time."""
        if branch is None:
            return
        if hr_cfg is None:
            hr_cfg = HRSettings.get_settings()
        tol = branch.get_effective_tolerance(hr_cfg)
        if is_check_out:
            record.check_out_branch_name_snapshot = branch.name or ''
            record.check_out_branch_lat_snapshot = branch.latitude
            record.check_out_branch_lng_snapshot = branch.longitude
            record.check_out_tolerance_m_snapshot = tol
        else:
            record.check_in_branch_name_snapshot = branch.name or ''
            record.check_in_branch_lat_snapshot = branch.latitude
            record.check_in_branch_lng_snapshot = branch.longitude
            record.check_in_tolerance_m_snapshot = tol

    @classmethod
    def get_authorized_branches(cls, employee: Employee, hr_cfg: Optional[HRSettings] = None):
        """
        Resolves candidate branches according to HRSettings.attendance_branch_validation_policy:
        - `any_company_branch`: all active CompanyBranch records.
        - `assigned_branch_only`: union of employee.assigned_branch and all active
          secondary EmployeeBranchAssignment branches (deduplicated by PK).
        """
        if hr_cfg is None:
            hr_cfg = HRSettings.get_settings()
        policy = getattr(hr_cfg, 'attendance_branch_validation_policy', 'assigned_branch_only') or 'assigned_branch_only'
        if policy == 'any_company_branch':
            return CompanyBranch.objects.filter(is_active=True).distinct()
        branch_ids = set(
            CompanyBranch.objects.filter(
                employee_assignments__employee=employee,
                is_active=True,
            ).values_list('pk', flat=True)
        )
        if employee.assigned_branch_id:
            branch_ids.add(employee.assigned_branch_id)
        if not branch_ids:
            return CompanyBranch.objects.none()
        return CompanyBranch.objects.filter(pk__in=branch_ids, is_active=True).distinct()

    @classmethod
    def _find_nearest_branch(cls, branches, lat, lng):
        nearest_branch = None
        nearest_dist = None
        for br in branches:
            d = calculate_haversine_distance(lat, lng, br.latitude, br.longitude)
            if d is not None and (nearest_dist is None or d < nearest_dist):
                nearest_dist = d
                nearest_branch = br
        return nearest_branch, nearest_dist

    @classmethod
    def _collect_prior_points(cls, employee: Employee, w_date: date):
        pts = []
        prior = AttendanceRecord.objects.filter(employee=employee, work_date=w_date).first()
        if prior:
            if prior.check_in_lat is not None and prior.check_in_lng is not None and prior.check_in_at:
                pts.append({
                    'lat': prior.check_in_lat,
                    'lng': prior.check_in_lng,
                    'timestamp': prior.check_in_at,
                    'ref_id': f'att_in_{prior.pk}',
                })
            if prior.check_out_lat is not None and prior.check_out_lng is not None and prior.check_out_at:
                pts.append({
                    'lat': prior.check_out_lat,
                    'lng': prior.check_out_lng,
                    'timestamp': prior.check_out_at,
                    'ref_id': f'att_out_{prior.pk}',
                })
        return pts

    @classmethod
    def get_active_attendance_record(cls, employee: Optional[Employee], now_ts: Optional[datetime] = None) -> Optional[AttendanceRecord]:
        """
        Return the employee's active shift attendance record for today, OR yesterday's
        open overnight shift record (check_in present, check_out missing, within 24h)
        mirroring `check_out()` so the UI shows 'تسجيل انصراف' accurately after midnight.
        """
        if not employee:
            return None
        now_ts = now_ts or timezone.now()
        today = timezone.localdate(now_ts)
        rec = AttendanceRecord.objects.filter(employee=employee, work_date=today).select_related('schedule').first()
        if rec and rec.check_in_at:
            return rec
        yesterday = today - timedelta(days=1)
        prev_rec = (
            AttendanceRecord.objects.filter(
                employee=employee,
                work_date=yesterday,
                check_in_at__isnull=False,
                check_out_at__isnull=True,
            )
            .select_related('schedule')
            .first()
        )
        if prev_rec:
            is_overnight = bool(
                prev_rec.schedule_is_overnight_snapshot
                or (prev_rec.schedule and prev_rec.schedule.is_overnight)
                or (
                    prev_rec.schedule_start_time_snapshot
                    and prev_rec.schedule_end_time_snapshot
                    and prev_rec.schedule_end_time_snapshot <= prev_rec.schedule_start_time_snapshot
                )
            )
            elapsed_hours = (now_ts - prev_rec.check_in_at).total_seconds() / 3600.0
            if is_overnight and 0 <= elapsed_hours <= 24:
                return prev_rec
        return rec

    @classmethod
    def get_shift_window_bounds(
        cls,
        employee: Employee,
        schedule: WorkSchedule,
        work_date: date,
        hr_cfg: Optional[HRSettings] = None,
    ) -> Tuple[datetime, datetime, datetime, datetime]:
        """
        Returns aware (open_dt, start_dt, grace_dt, end_dt) in current timezone for `work_date`,
        accounting for overnight shifts and approved half-day leaves.
        """
        if hr_cfg is None:
            hr_cfg = HRSettings.get_settings()
        tz = timezone.get_current_timezone()
        is_overnight = bool(schedule.is_overnight or schedule.end_time <= schedule.start_time)
        start_dt = timezone.make_aware(datetime.combine(work_date, schedule.start_time), tz)
        end_date = work_date + timedelta(days=1) if is_overnight else work_date
        end_dt = timezone.make_aware(datetime.combine(end_date, schedule.end_time), tz)

        half_leave = LeaveRequest.objects.filter(
            employee=employee,
            status='approved',
            is_half_day=True,
            start_date=work_date,
            end_date=work_date,
        ).only('half_day_period').first()
        if half_leave:
            half_span = (end_dt - start_dt) / 2
            if half_leave.half_day_period == 'first_half':
                start_dt = start_dt + half_span
            elif half_leave.half_day_period == 'second_half':
                end_dt = start_dt + half_span

        open_before = int(getattr(hr_cfg, 'shift_checkin_open_before_minutes', 0) or 0)
        open_dt = start_dt - timedelta(minutes=open_before)
        grace_dt = start_dt + timedelta(minutes=int(schedule.grace_minutes or 0))
        return open_dt, start_dt, grace_dt, end_dt

    @classmethod
    def compute_late_minutes(
        cls,
        *,
        actual_dt: datetime,
        start_dt: datetime,
        grace_dt: datetime,
        hr_cfg: Optional[HRSettings] = None,
    ) -> int:
        """
        Shared exact grace-boundary lateness computation:
          - actual_dt <= grace_dt -> 0 (present)
          - actual_dt > grace_dt  -> ceil minutes from start_dt (default) or after grace_dt per HRSettings
        """
        if actual_dt <= grace_dt:
            return 0
        if hr_cfg is None:
            hr_cfg = HRSettings.get_settings()
        mode = getattr(hr_cfg, 'late_minutes_calculation_mode', 'from_start') or 'from_start'
        ref_dt = grace_dt if mode == 'after_grace' else start_dt
        return max(1, int(math.ceil((actual_dt - ref_dt).total_seconds() / 60.0)))

    @classmethod
    def resolve_checkin_work_date(cls, employee: Employee, now_ts: Optional[datetime] = None) -> date:
        """
        Resolves the authoritative work_date for a new check-in:
        if the employee is currently inside yesterday's active overnight shift and has not yet
        checked in for yesterday (and isn't on full-day leave yesterday), attach the check-in
        to yesterday's shift so late post-midnight arrivals are evaluated accurately.
        """
        now_ts = now_ts or timezone.now()
        today = timezone.localdate(now_ts)
        yesterday = today - timedelta(days=1)
        prev_sched = cls.get_schedule_for_employee(employee, work_date=yesterday)
        if prev_sched and (prev_sched.is_overnight or prev_sched.end_time <= prev_sched.start_time):
            _, y_start, _, y_end = cls.get_shift_window_bounds(employee, prev_sched, yesterday)
            if y_start <= now_ts <= y_end:
                prev_rec = AttendanceRecord.objects.filter(employee=employee, work_date=yesterday).only('check_in_at').first()
                on_leave_yest = LeaveRequest.objects.filter(
                    employee=employee, status='approved', is_half_day=False,
                    start_date__lte=yesterday, end_date__gte=yesterday,
                ).exists()
                if (not prev_rec or prev_rec.check_in_at is None) and not on_leave_yest:
                    return yesterday
        return today

    @classmethod
    def get_shift_attendance_state(cls, user, now_ts: Optional[datetime] = None) -> Dict:
        """
        Deterministic backend state evaluator for an employee's shift attendance card.
        """
        now_ts = now_ts or timezone.now()
        today = timezone.localdate(now_ts)
        hr_cfg = HRSettings.get_settings()
        emp = getattr(user, 'employee_profile', None)
        can_perm = has_perm_or_admin(user, 'hr:attendance/checkin')
        can_bypass = has_perm_or_admin(user, 'hr:attendance/bypass_gps')
        can_exc = has_perm_or_admin(user, 'hr:attendance/request_exception')
        window_enforced = bool(getattr(hr_cfg, 'shift_enforce_checkin_window', False))
        auto_penalties_enabled = bool(getattr(hr_cfg, 'auto_penalties_enabled', False))

        if not emp:
            return {
                'state_code': 'no_employee_profile',
                'can_submit': False,
                'action_type': None,
                'button_visible': False,
                'status_label_ar': 'غير مرتبط بملف موظف',
                'reason_ar': 'حسابك غير مرتبط بملف موظف لتسجيل الحضور والانصراف.',
                'active_record': None,
                'schedule': None,
                'shift_open_dt': None,
                'shift_start_dt': None,
                'shift_grace_dt': None,
                'shift_end_dt': None,
                'grace_minutes': 0,
                'window_enforced': window_enforced,
                'expected_status': None,
                'expected_late_minutes': 0,
                'expected_penalty_preview': None,
                'auto_penalties_enabled': auto_penalties_enabled,
                'gps_required': False,
                'gps_mode': '',
                'target_location_name': '',
                'allowed_radius_m': int(hr_cfg.default_attendance_gps_tolerance_m or 150),
                'can_bypass_gps': can_bypass,
                'can_request_exception': can_exc,
                'is_overnight_open': False,
            }

        active_rec = cls.get_active_attendance_record(emp, now_ts=now_ts)
        if active_rec and active_rec.check_in_at:
            work_date = active_rec.work_date
        else:
            work_date = cls.resolve_checkin_work_date(emp, now_ts=now_ts)
            if work_date != today:
                active_rec = AttendanceRecord.objects.filter(employee=emp, work_date=work_date).select_related('schedule').first()
        schedule = (active_rec.schedule if active_rec else None) or cls.get_schedule_for_employee(emp, work_date=work_date)
        shift_open_dt = shift_start_dt = shift_grace_dt = shift_end_dt = None
        grace_minutes = int(schedule.grace_minutes or 0) if schedule else 0
        if schedule:
            shift_open_dt, shift_start_dt, shift_grace_dt, shift_end_dt = cls.get_shift_window_bounds(
                emp, schedule, work_date, hr_cfg=hr_cfg
            )

        mode = getattr(emp, 'attendance_gps_mode', 'branch_required') or 'branch_required'
        branches = list(cls.get_authorized_branches(emp, hr_cfg=hr_cfg))
        gps_required = bool(
            mode != 'exempt'
            and (
                getattr(hr_cfg, 'attendance_gps_verification_enabled', True)
                or (schedule is not None and schedule.require_gps)
                or (mode == 'branch_required' and len(branches) > 0)
            )
        )
        if branches:
            target_location_name = (
                branches[0].name if len(branches) == 1 else f"{branches[0].name} (+{len(branches) - 1} فروع أخرى)"
            )
            allowed_radius_m = int(branches[0].get_effective_tolerance(hr_cfg))
        else:
            target_location_name = (
                'أي فرع شركة نشط'
                if getattr(hr_cfg, 'attendance_branch_validation_policy', 'assigned_branch_only') == 'any_company_branch'
                else 'غير محدد'
            )
            allowed_radius_m = int(hr_cfg.default_attendance_gps_tolerance_m or 150)

        is_overnight_open = bool(active_rec and active_rec.work_date < today and active_rec.check_in_at and not active_rec.check_out_at)
        expected_status = None
        expected_late_minutes = 0
        expected_penalty_preview = None

        if not can_perm:
            state_code, can_submit, action_type = 'no_permission', False, None
            status_label_ar = 'بدون صلاحية تسجيل'
            reason_ar = 'حسابك لا يملك صلاحية تسجيل الحضور والانصراف الذاتي.'
        elif getattr(emp, 'employment_status', 'active') in ('dismissed', 'resigned'):
            state_code, can_submit, action_type = 'employment_ended', False, None
            status_label_ar = 'الخدمة منتهية'
            reason_ar = 'لا يمكن تسجيل حضور لموظف منتهي خدمته.'
        elif not active_rec or not active_rec.check_in_at:
            approved_full_leave = LeaveRequest.objects.filter(
                employee=emp,
                status='approved',
                is_half_day=False,
                start_date__lte=work_date,
                end_date__gte=work_date,
            ).only('request_number').first()
            if approved_full_leave:
                state_code, can_submit, action_type = 'on_approved_leave', False, None
                status_label_ar = 'في إجازة معتمدة'
                reason_ar = (
                    f"لا يمكن تسجيل الحضور اليوم لوجود إجازة معتمدة ({approved_full_leave.request_number})."
                )
            elif window_enforced and schedule and shift_open_dt and now_ts < shift_open_dt:
                state_code, can_submit, action_type = 'before_window', False, None
                open_str = timezone.localtime(shift_open_dt).strftime('%H:%M')
                end_str = timezone.localtime(shift_end_dt).strftime('%H:%M')
                status_label_ar = f'لم تفتح نافذة الوردية بعد (تفتح {open_str})'
                reason_ar = f"تسجيل حضور الوردية يفتح الساعة {open_str} ويستمر طوال الوردية حتى الساعة {end_str}."
            elif window_enforced and schedule and shift_end_dt and now_ts > shift_end_dt:
                state_code, can_submit, action_type = 'window_closed', False, None
                end_str = timezone.localtime(shift_end_dt).strftime('%H:%M')
                status_label_ar = 'انتهت مدة الوردية'
                reason_ar = f"انتهت مدة الوردية الساعة {end_str}. يرجى تقديم طلب استثناء أو التواصل مع الإدارة."
            else:
                state_code, can_submit, action_type = 'ready', True, 'in'
                if schedule and shift_start_dt and shift_grace_dt and shift_end_dt:
                    expected_late_minutes = cls.compute_late_minutes(
                        actual_dt=now_ts, start_dt=shift_start_dt, grace_dt=shift_grace_dt, hr_cfg=hr_cfg
                    )
                    grace_str = timezone.localtime(shift_grace_dt).strftime('%H:%M')
                    end_str = timezone.localtime(shift_end_dt).strftime('%H:%M')
                    if expected_late_minutes > 0:
                        expected_status = 'late'
                        from hr.penalty_service import PenaltyEvaluationService
                        expected_penalty_preview = PenaltyEvaluationService.preview_lateness_penalty(
                            employee=emp,
                            category='attendance_late',
                            eff_date=work_date,
                            late_minutes=expected_late_minutes,
                            schedule=schedule,
                            hr_cfg=hr_cfg,
                        )
                        status_label_ar = f'جاهز لتسجيل الحضور (متأخر {expected_late_minutes} د)'
                        pen_txt = ''
                        if expected_penalty_preview:
                            if expected_penalty_preview['is_warning']:
                                pen_txt = f" — قاعدة الجزاء: إنذار ({expected_penalty_preview['rule_name']})."
                            else:
                                pen_txt = f" — الجزاء التلقائي المتوقع: {expected_penalty_preview['amount']:,.2f} {_curr()} ({expected_penalty_preview['rule_name']})."
                        reason_ar = (
                            f"انتهت فترة السماح ({grace_str}) — لا يزال التسجيل متاحاً طوال الوردية حتى {end_str} "
                            f"وسيُسجَّل حضورك كـ (متأخر {expected_late_minutes} دقيقة){pen_txt}"
                        )
                    else:
                        expected_status = 'present'
                        status_label_ar = 'جاهز لتسجيل الحضور (داخل فترة السماح)'
                        reason_ar = f"التسجيل قبل الساعة {grace_str} يُسجَّل (حضور منتظم) بدون جزاء — والتسجيل متاح طوال الوردية حتى {end_str}."
                else:
                    status_label_ar = 'جاهز لتسجيل الحضور'
                    reason_ar = ''
        elif not active_rec.check_out_at:
            state_code, can_submit, action_type = 'checked_in_awaiting_checkout', True, 'out'
            status_label_ar = 'وردية ليلية مفتوحة — بانتظار الانصراف' if is_overnight_open else 'تم تسجيل الحضور — بانتظار الانصراف'
            reason_ar = ''
        else:
            state_code, can_submit, action_type = 'completed', False, None
            status_label_ar = 'تم استكمال حضور وانصراف اليوم'
            reason_ar = ''

        return {
            'state_code': state_code,
            'can_submit': can_submit,
            'action_type': action_type,
            'button_visible': bool(can_perm),
            'status_label_ar': status_label_ar,
            'reason_ar': reason_ar,
            'active_record': active_rec,
            'schedule': schedule,
            'shift_open_dt': shift_open_dt,
            'shift_start_dt': shift_start_dt,
            'shift_grace_dt': shift_grace_dt,
            'shift_end_dt': shift_end_dt,
            'grace_minutes': grace_minutes,
            'window_enforced': window_enforced,
            'expected_status': expected_status,
            'expected_late_minutes': expected_late_minutes,
            'expected_penalty_preview': expected_penalty_preview,
            'auto_penalties_enabled': auto_penalties_enabled,
            'gps_required': gps_required,
            'gps_mode': mode,
            'target_location_name': target_location_name,
            'allowed_radius_m': allowed_radius_m,
            'can_bypass_gps': can_bypass,
            'can_request_exception': can_exc,
            'is_overnight_open': is_overnight_open,
        }

    @classmethod
    def evaluate_gps_preview(
        cls,
        *,
        employee: Employee,
        actor,
        lat=None,
        lng=None,
        accuracy_m=None,
        w_date: Optional[date] = None,
    ) -> Dict:
        """
        Server-side informational GPS distance/radius/accuracy preview for shift attendance.
        Never exposes raw branch coordinates; authoritative validation still runs on punch POST.
        """
        hr_cfg = HRSettings.get_settings()
        if w_date is None:
            active_rec = cls.get_active_attendance_record(employee)
            work_date = active_rec.work_date if active_rec else timezone.localdate()
            schedule = (active_rec.schedule if active_rec else None) or cls.get_schedule_for_employee(employee, work_date=work_date)
        else:
            work_date = w_date
            schedule = cls.get_schedule_for_employee(employee, work_date=work_date)
        mode = getattr(employee, 'attendance_gps_mode', 'branch_required') or 'branch_required'
        branches = list(cls.get_authorized_branches(employee, hr_cfg=hr_cfg))
        acc_val = parse_optional_accuracy(accuracy_m)
        acc_level, acc_msg = evaluate_gps_accuracy(acc_val)
        can_bypass = bool(actor and has_perm_or_admin(actor, 'hr:attendance/bypass_gps'))
        can_exc = bool(actor and has_perm_or_admin(actor, 'hr:attendance/request_exception'))

        gps_required = bool(
            mode != 'exempt'
            and (
                getattr(hr_cfg, 'attendance_gps_verification_enabled', True)
                or (schedule is not None and schedule.require_gps)
                or (mode == 'branch_required' and len(branches) > 0)
            )
        )
        default_tol = int(hr_cfg.default_attendance_gps_tolerance_m or 150)

        if mode == 'exempt' or not gps_required:
            return {
                'ok': True,
                'gps_required': False,
                'target_location_name': 'غير مطلوب (معفى من التحقق الجغرافي)',
                'allowed_radius_m': None,
                'current_distance_m': None,
                'excess_distance_m': 0,
                'within_radius': True,
                'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
                'accuracy_status': acc_level,
                'accuracy_message': acc_msg,
                'eligible': True,
                'failure_code': '',
                'status_message_ar': 'التحقق الجغرافي غير مطلوب لحسابك — يمكنك التسجيل مباشرة.',
                'can_bypass_gps': can_bypass,
                'can_request_exception': can_exc,
            }

        if lat in (None, '') or lng in (None, ''):
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': branches[0].name if branches else 'غير محدد',
                'allowed_radius_m': int(branches[0].get_effective_tolerance(hr_cfg)) if branches else default_tol,
                'current_distance_m': None,
                'excess_distance_m': None,
                'within_radius': False,
                'accuracy_m': None,
                'accuracy_status': 'unknown',
                'accuracy_message': '',
                'eligible': False,
                'failure_code': 'gps_denied',
                'status_message_ar': 'لم يتم التقاط إحداثيات الموقع GPS. يرجى تفعيل الموقع وإعادة المحاولة.',
                'can_bypass_gps': can_bypass,
                'can_request_exception': can_exc,
            }

        try:
            lat_d, lng_d = validate_gps_coordinates(lat, lng)
        except ValidationError as exc:
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': branches[0].name if branches else 'غير محدد',
                'allowed_radius_m': int(branches[0].get_effective_tolerance(hr_cfg)) if branches else default_tol,
                'current_distance_m': None,
                'excess_distance_m': None,
                'within_radius': False,
                'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
                'accuracy_status': acc_level,
                'accuracy_message': acc_msg,
                'eligible': False,
                'failure_code': 'gps_error',
                'status_message_ar': exc.messages[0],
                'can_bypass_gps': can_bypass,
                'can_request_exception': can_exc,
            }

        if mode == 'gps_capture_only':
            nearest_br, nearest_d = cls._find_nearest_branch(branches, lat_d, lng_d) if branches else (None, None)
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': nearest_br.name if nearest_br else 'التقاط موقع فقط (ميداني)',
                'allowed_radius_m': None,
                'current_distance_m': round(nearest_d, 1) if nearest_d is not None else None,
                'excess_distance_m': 0,
                'within_radius': True,
                'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
                'accuracy_status': acc_level,
                'accuracy_message': acc_msg,
                'eligible': True,
                'failure_code': '',
                'status_message_ar': 'تم التقاط الموقع بنجاح — جاهز لتسجيل الحضور الميداني.',
                'can_bypass_gps': can_bypass,
                'can_request_exception': can_exc,
            }

        if not branches:
            policy = getattr(hr_cfg, 'attendance_branch_validation_policy', 'assigned_branch_only')
            msg = (
                'لا توجد فروع شركة نشطة مسجلة في الإعدادات للتحقق من الموقع الجغرافي.'
                if policy == 'any_company_branch'
                else 'لا يوجد فرع شركة مخصص لحسابك للتحقق من الموقع الجغرافي.'
            )
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': 'غير محدد',
                'allowed_radius_m': default_tol,
                'current_distance_m': None,
                'excess_distance_m': None,
                'within_radius': False,
                'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
                'accuracy_status': acc_level,
                'accuracy_message': acc_msg,
                'eligible': False,
                'failure_code': 'no_branch_assigned',
                'status_message_ar': msg,
                'can_bypass_gps': can_bypass,
                'can_request_exception': can_exc,
            }

        nearest_br, nearest_d = cls._find_nearest_branch(branches, lat_d, lng_d)
        tol = int(nearest_br.get_effective_tolerance(hr_cfg))
        if nearest_d is not None:
            dist_round = int(round(nearest_d)) if nearest_d <= 1000 else int(round(nearest_d / 10.0) * 10)
        else:
            dist_round = None
        within_radius = bool(nearest_d is not None and nearest_d <= tol)
        excess = max(0, int(round(nearest_d - tol))) if (nearest_d is not None and nearest_d > tol) else 0

        if acc_level == 'poor':
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': nearest_br.name,
                'allowed_radius_m': tol,
                'current_distance_m': dist_round,
                'excess_distance_m': excess,
                'within_radius': within_radius,
                'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
                'accuracy_status': 'poor',
                'accuracy_message': acc_msg,
                'eligible': False,
                'failure_code': 'poor_accuracy',
                'status_message_ar': acc_msg or 'دقة إشارة GPS ضعيفة جداً؛ يرجى الانتقال لمكان مفتوح وإعادة المحاولة.',
                'can_bypass_gps': can_bypass,
                'can_request_exception': can_exc,
            }

        if not within_radius:
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': nearest_br.name,
                'allowed_radius_m': tol,
                'current_distance_m': dist_round,
                'excess_distance_m': excess,
                'within_radius': False,
                'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
                'accuracy_status': acc_level,
                'accuracy_message': acc_msg,
                'eligible': False,
                'failure_code': 'outside_radius',
                'status_message_ar': f"خارج النطاق المسموح — تحتاج للاقتراب {excess} متر للدخول في نطاق ({nearest_br.name}).",
                'can_bypass_gps': can_bypass,
                'can_request_exception': can_exc,
            }

        return {
            'ok': True,
            'gps_required': True,
            'target_location_name': nearest_br.name,
            'allowed_radius_m': tol,
            'current_distance_m': dist_round,
            'excess_distance_m': 0,
            'within_radius': True,
            'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
            'accuracy_status': acc_level,
            'accuracy_message': acc_msg,
            'eligible': True,
            'failure_code': '',
            'status_message_ar': f"داخل النطاق المسموح ({nearest_br.name}) — جاهز للتسجيل.",
            'can_bypass_gps': can_bypass,
            'can_request_exception': can_exc,
        }

    @classmethod
    def validate_gps_for_punch(
        cls,
        *,
        employee: Employee,
        actor,
        w_date: date,
        schedule: WorkSchedule,
        lat=None,
        lng=None,
        accuracy_m=None,
        client_telemetry: Optional[Dict] = None,
        force_bypass: bool = False,
        bypass_reason: str = '',
        request=None,
    ) -> Dict:
        """
        Server-side GPS validation for check-in / check-out.
        Supports:
          - `exempt`: no GPS required
          - `gps_capture_only`: captures valid GPS + integrity without branch geofence blocking
          - `branch_required`: enforces nearest authorized CompanyBranch geofence when schedule.require_gps
            or employee has assigned active branches.
        """
        hr_cfg = HRSettings.get_settings()
        mode = getattr(employee, 'attendance_gps_mode', 'branch_required') or 'branch_required'
        acc_val = parse_optional_accuracy(accuracy_m)
        branches = list(cls.get_authorized_branches(employee, hr_cfg=hr_cfg))
        has_coords = lat not in (None, '') and lng not in (None, '')

        # Mode: exempt
        if mode == 'exempt':
            lat_d, lng_d = (None, None)
            if has_coords:
                try:
                    lat_d, lng_d = validate_gps_coordinates(lat, lng)
                except ValidationError:
                    lat_d, lng_d = (None, None)
            return {
                'lat': lat_d,
                'lng': lng_d,
                'accuracy_m': acc_val,
                'branch': None,
                'distance_m': None,
                'verification_status': 'exempt',
                'integrity_status': 'undetermined',
                'suspicion_signals': [],
                'bypass_reason': '',
            }

        # Strict server-side GPS enforcement: when GPS verification is enabled in HRSettings
        # and the employee is not exempt, omitting coordinates NEVER silently bypasses validation.
        gps_enforced = bool(
            getattr(hr_cfg, 'attendance_gps_verification_enabled', True)
            or (schedule is not None and schedule.require_gps)
            or (mode == 'branch_required' and len(branches) > 0)
        )
        if not gps_enforced and not has_coords:
            return {
                'lat': None,
                'lng': None,
                'accuracy_m': None,
                'branch': None,
                'distance_m': None,
                'verification_status': 'unverified',
                'integrity_status': 'undetermined',
                'suspicion_signals': [],
                'bypass_reason': '',
            }

        # Handle explicit bypass permission
        def _try_bypass(fail_code: str, fail_msg: str, nearest_br=None, nearest_d=None, lat_d=None, lng_d=None, integrity=None):
            if force_bypass and actor and has_perm_or_admin(actor, 'hr:attendance/bypass_gps'):
                reason_clean = (bypass_reason or '').strip()
                if hr_cfg.attendance_gps_bypass_reason_mandatory and not reason_clean:
                    raise ValidationError("يجب إدخال سبب تجاوز تحقق الموقع GPS.")
                AuditLogService.log(
                    action_type='ATTENDANCE_GPS_BYPASSED',
                    module='hr',
                    actor=actor,
                    record_id=employee.pk,
                    record_name=employee.employee_code,
                    new_values={
                        'failure_code': fail_code,
                        'distance_m': round(nearest_d, 1) if nearest_d is not None else None,
                        'branch': nearest_br.name if nearest_br else None,
                    },
                    reason=reason_clean,
                    description=f"تجاوز تحقق GPS للحضور للموظف {employee.full_name}: {fail_msg}",
                    request=request,
                )
                return {
                    'lat': lat_d,
                    'lng': lng_d,
                    'accuracy_m': acc_val,
                    'branch': nearest_br,
                    'distance_m': round(nearest_d, 1) if nearest_d is not None else None,
                    'verification_status': 'bypassed',
                    'integrity_status': (integrity or {}).get('status', 'undetermined'),
                    'suspicion_signals': (integrity or {}).get('signals', []),
                    'bypass_reason': reason_clean,
                }
            raise AttendanceGPSValidationError(
                fail_msg,
                failure_code=fail_code,
                details={
                    'nearest_branch': nearest_br,
                    'distance_m': round(nearest_d, 1) if nearest_d is not None else None,
                    'accuracy_m': acc_val,
                    'lat': lat_d,
                    'lng': lng_d,
                    'integrity': integrity or {},
                },
            )

        if not has_coords:
            return _try_bypass(
                'gps_denied',
                'لم يتم التقاط إحداثيات الموقع GPS. يرجى تفعيل الموقع أو تقديم طلب استثناء حضور.',
            )

        try:
            lat_d, lng_d = validate_gps_coordinates(lat, lng)
        except ValidationError as exc:
            return _try_bypass('gps_error', exc.messages[0])

        # Accuracy evaluation (non-blocking warn, blocking poor when enforced)
        acc_level, acc_msg = evaluate_gps_accuracy(acc_val)
        prior_pts = cls._collect_prior_points(employee, w_date)
        integrity = evaluate_gps_integrity_signals(
            lat_d, lng_d, accuracy_m=acc_val, prior_points=prior_pts, client_telemetry=client_telemetry
        )

        # Mode: gps_capture_only (ideal for field reps)
        if mode == 'gps_capture_only':
            nearest_br, nearest_d = cls._find_nearest_branch(branches, lat_d, lng_d) if branches else (None, None)
            return {
                'lat': lat_d,
                'lng': lng_d,
                'accuracy_m': acc_val,
                'branch': nearest_br,
                'distance_m': round(nearest_d, 1) if nearest_d is not None else None,
                'verification_status': 'capture_only',
                'integrity_status': integrity['status'],
                'suspicion_signals': integrity['signals'],
                'bypass_reason': '',
            }

        # Mode: branch_required
        if not branches:
            if (schedule is not None and schedule.require_gps) or getattr(hr_cfg, 'attendance_gps_verification_enabled', True):
                policy = getattr(hr_cfg, 'attendance_branch_validation_policy', 'assigned_branch_only')
                msg = (
                    'لا توجد فروع شركة نشطة مسجلة في الإعدادات للتحقق من الموقع الجغرافي.'
                    if policy == 'any_company_branch'
                    else 'لا يوجد فرع شركة مخصص لهذا الموظف للتحقق من الموقع الجغرافي. يرجى التواصل مع الإدارة أو تقديم طلب استثناء.'
                )
                return _try_bypass(
                    'no_branch_assigned',
                    msg,
                    lat_d=lat_d,
                    lng_d=lng_d,
                    integrity=integrity,
                )
            return {
                'lat': lat_d,
                'lng': lng_d,
                'accuracy_m': acc_val,
                'branch': None,
                'distance_m': None,
                'verification_status': 'capture_only',
                'integrity_status': integrity['status'],
                'suspicion_signals': integrity['signals'],
                'bypass_reason': '',
            }

        nearest_br, nearest_d = cls._find_nearest_branch(branches, lat_d, lng_d)
        tolerance_m = nearest_br.get_effective_tolerance(hr_cfg)

        if acc_level == 'poor':
            return _try_bypass(
                'poor_accuracy',
                f'{acc_msg} يرجى إعادة المحاولة في مكان أوضح أو تقديم طلب استثناء.',
                nearest_br=nearest_br,
                nearest_d=nearest_d,
                lat_d=lat_d,
                lng_d=lng_d,
                integrity=integrity,
            )

        if nearest_d is None or nearest_d > tolerance_m:
            dist_txt = f'{nearest_d:.0f}' if nearest_d is not None else 'غير معروفة'
            return _try_bypass(
                'outside_radius',
                f'أنت خارج النطاق الجغرافي المسموح لفرع ({nearest_br.name}). المسافة الحالية {dist_txt}م والحد المسموح {tolerance_m}م.',
                nearest_br=nearest_br,
                nearest_d=nearest_d,
                lat_d=lat_d,
                lng_d=lng_d,
                integrity=integrity,
            )

        return {
            'lat': lat_d,
            'lng': lng_d,
            'accuracy_m': acc_val,
            'branch': nearest_br,
            'distance_m': round(nearest_d, 1),
            'verification_status': 'verified',
            'integrity_status': integrity['status'],
            'suspicion_signals': integrity['signals'],
            'bypass_reason': '',
        }

    @classmethod
    def _compute_metrics(cls, record: AttendanceRecord):
        if not record.check_in_at:
            return

        # Prefer immutable snapshots captured on the record; fall back to linked schedule only for legacy records
        sched_start_t = record.schedule_start_time_snapshot
        sched_end_t = record.schedule_end_time_snapshot
        break_min = int(record.schedule_break_minutes_snapshot or 0)
        std_hours = record.schedule_standard_hours_snapshot
        grace_min = record.schedule_grace_minutes_snapshot
        early_grace_min = record.schedule_early_grace_minutes_snapshot
        min_half_hours = record.schedule_min_half_day_hours_snapshot
        is_overnight = bool(record.schedule_is_overnight_snapshot)

        if sched_start_t is None or sched_end_t is None:
            schedule = record.schedule or cls.get_schedule_for_employee(record.employee, work_date=record.work_date)
            if schedule is None:
                # Safe handling when no schedule exists — never crash with AttributeError
                record.late_minutes = 0
                record.early_departure_minutes = 0
                record.overtime_minutes = 0
                if record.check_out_at:
                    tz = timezone.get_current_timezone()
                    ci_local = timezone.localtime(record.check_in_at, tz)
                    co_local = timezone.localtime(record.check_out_at, tz)
                    if co_local < ci_local:
                        raise ValidationError("وقت الانصراف لا يمكن أن يكون قبل وقت الحضور.")
                    record.worked_minutes = max(0, int((co_local - ci_local).total_seconds() // 60))
                record.status = 'present'
                return
            sched_start_t = schedule.start_time
            sched_end_t = schedule.end_time
            break_min = int(schedule.break_minutes or 0)
            std_hours = schedule.standard_work_hours
            grace_min = int(schedule.grace_minutes or 0)
            early_grace_min = int(schedule.early_departure_grace_minutes or 0)
            min_half_hours = schedule.min_half_day_hours
            is_overnight = bool(schedule.is_overnight)

        tz = timezone.get_current_timezone()
        ci_local = timezone.localtime(record.check_in_at, tz)
        sched_start = timezone.make_aware(datetime.combine(record.work_date, sched_start_t), tz)
        end_date = record.work_date + timedelta(days=1) if (is_overnight or sched_end_t <= sched_start_t) else record.work_date
        sched_end = timezone.make_aware(datetime.combine(end_date, sched_end_t), tz)

        # Honor approved half-day leave so first_half shifts expected start to midpoint
        # and second_half shifts expected end to midpoint (preventing false lateness / partial penalties).
        half_leave = LeaveRequest.objects.filter(
            employee=record.employee,
            status='approved',
            is_half_day=True,
            start_date=record.work_date,
            end_date=record.work_date,
        ).only('half_day_period').first()
        eff_break_min = break_min
        eff_min_half_min = int(float(min_half_hours or 4) * 60)
        if half_leave:
            half_span = (sched_end - sched_start) / 2
            if half_leave.half_day_period == 'first_half':
                sched_start = sched_start + half_span
            elif half_leave.half_day_period == 'second_half':
                sched_end = sched_start + half_span
            eff_break_min = 0
            eff_min_half_min = max(60, eff_min_half_min // 2)

        grace_dt = sched_start + timedelta(minutes=int(grace_min or 0))
        record.late_minutes = cls.compute_late_minutes(
            actual_dt=ci_local,
            start_dt=sched_start,
            grace_dt=grace_dt,
        )

        if record.check_out_at:
            co_local = timezone.localtime(record.check_out_at, tz)
            if co_local < ci_local:
                raise ValidationError("وقت الانصراف لا يمكن أن يكون قبل وقت الحضور.")
            raw_worked_min = max(0, int((co_local - ci_local).total_seconds() // 60))
            # Monotonic break deduction: only deduct break minutes above the half-day threshold
            # so increasing raw duration never decreases worked_minutes.
            effective_break = min(eff_break_min, max(0, raw_worked_min - eff_min_half_min))
            worked_min = max(0, raw_worked_min - effective_break)
            record.worked_minutes = worked_min

            early_sec = (sched_end - co_local).total_seconds()
            early_min = max(0, int(early_sec // 60))
            record.early_departure_minutes = early_min if early_min > (early_grace_min or 0) else 0

            std_min = int(float(std_hours or 8) * 60)
            record.overtime_minutes = max(0, worked_min - std_min)

            if worked_min < eff_min_half_min:
                record.status = 'partial'
            elif record.late_minutes > 0:
                record.status = 'late'
            else:
                record.status = 'present'
        else:
            record.status = 'late' if record.late_minutes > 0 else 'present'

    @classmethod
    @transaction.atomic
    def check_in(
        cls,
        *,
        employee: Employee,
        actor,
        work_date: date = None,
        timestamp: datetime = None,
        lat=None,
        lng=None,
        accuracy_m=None,
        client_telemetry: Optional[Dict] = None,
        force_bypass: bool = False,
        bypass_reason: str = '',
        from_exception: Optional[AttendanceExceptionRequest] = None,
        notes: str = '',
        request=None,
    ) -> AttendanceRecord:
        if employee.employment_status in ('dismissed', 'resigned'):
            raise ValidationError("لا يمكن تسجيل حضور لموظف منتهي خدمته.")
        now_ts = timestamp or timezone.now()
        w_date = work_date or cls.resolve_checkin_work_date(employee, now_ts=now_ts)
        cls._assert_payroll_not_locked(employee, w_date)
        # Prevent full-day check-in when employee is on an approved full-day leave
        approved_full_leave = LeaveRequest.objects.filter(
            employee=employee,
            status='approved',
            is_half_day=False,
            start_date__lte=w_date,
            end_date__gte=w_date,
        ).first()
        if approved_full_leave:
            raise ValidationError(
                f"لا يمكن تسجيل الحضور بتاريخ {w_date} لوجود إجازة معتمدة ({approved_full_leave.request_number}). "
                "يرجى تعديل أو إلغاء الإجازة أولاً."
            )
        schedule = cls.get_schedule_for_employee(employee, work_date=w_date)

        # Optional HR Settings shift window enforcement (always remains open throughout the whole shift)
        hr_cfg = HRSettings.get_settings()
        if from_exception is None and getattr(hr_cfg, 'shift_enforce_checkin_window', False) and schedule is not None:
            open_dt, _, _, end_dt = cls.get_shift_window_bounds(employee, schedule, w_date, hr_cfg=hr_cfg)
            if now_ts < open_dt:
                raise ValidationError(
                    f"لم تفتح نافذة تسجيل حضور الوردية بعد (تفتح الساعة {timezone.localtime(open_dt).strftime('%H:%M')})."
                )
            if now_ts > end_dt:
                raise ValidationError(
                    f"انتهت مدة الوردية الساعة {timezone.localtime(end_dt).strftime('%H:%M')}. يرجى تقديم طلب استثناء أو التواصل مع الإدارة."
                )

        existing = AttendanceRecord.objects.select_for_update().filter(employee=employee, work_date=w_date).first()
        if existing and existing.check_in_at is not None:
            raise ValidationError(f"تم تسجيل الحضور بالفعل للموظف {employee.full_name} بتاريخ {w_date}.")

        if from_exception is not None:
            gps_info = {
                'lat': from_exception.latitude,
                'lng': from_exception.longitude,
                'accuracy_m': from_exception.accuracy_m,
                'branch': from_exception.nearest_branch,
                'distance_m': from_exception.distance_m,
                'verification_status': 'exception_approved',
                'integrity_status': from_exception.gps_integrity_status or 'undetermined',
                'suspicion_signals': from_exception.gps_suspicion_signals or [],
                'bypass_reason': from_exception.employee_reason,
            }
        else:
            gps_info = cls.validate_gps_for_punch(
                employee=employee,
                actor=actor,
                w_date=w_date,
                schedule=schedule,
                lat=lat,
                lng=lng,
                accuracy_m=accuracy_m,
                client_telemetry=client_telemetry,
                force_bypass=force_bypass,
                bypass_reason=bypass_reason,
                request=request,
            )

        if existing:
            rec = existing
            rec.check_in_at = now_ts
            rec.schedule = schedule
            rec.notes = notes or rec.notes
        else:
            rec = AttendanceRecord(
                employee=employee,
                work_date=w_date,
                schedule=schedule,
                check_in_at=now_ts,
                notes=notes,
            )

        cls._snapshot_schedule(rec, schedule)
        cls._snapshot_branch(rec, gps_info['branch'], is_check_out=False)

        rec.check_in_lat = gps_info['lat']
        rec.check_in_lng = gps_info['lng']
        rec.check_in_accuracy_m = gps_info['accuracy_m']
        rec.check_in_branch = gps_info['branch']
        rec.assigned_branch_snapshot = employee.assigned_branch
        rec.check_in_distance_m = gps_info['distance_m']
        rec.gps_verification_status = gps_info['verification_status']
        rec.gps_bypass_reason = gps_info['bypass_reason']
        rec.gps_integrity_status = gps_info['integrity_status']
        rec.gps_suspicion_signals = gps_info['suspicion_signals']

        cls._compute_metrics(rec)
        rec.save()

        # Void any previously auto-generated absence penalty if employee later punched in
        from hr.penalty_service import PenaltyEvaluationService
        PenaltyEvaluationService.void_auto_penalties_for_attendance(
            rec, actor=actor, reason="تسجيل حضور فعلي للموظف", request=request
        )

        if rec.late_minutes > 0:
            _emit_attendance_notification(
                'hr.attendance_late',
                rec,
                actor,
                title=f"تنبيه تأخر حضور ({employee.full_name})",
                body=f"سجّل {employee.full_name} حضوره متأخراً بـ {rec.late_minutes} دقيقة بتاريخ {w_date}.",
                dedupe_key=f"hr.attendance_late:{employee.pk}:{w_date.isoformat()}",
            )
            PenaltyEvaluationService.evaluate_attendance_lateness(rec, actor=actor, request=request)

        cls._sync_draft_payroll_for_date(employee, w_date, actor=actor, request=request)
        return rec

    @classmethod
    @transaction.atomic
    def check_out(
        cls,
        *,
        employee: Employee,
        actor,
        work_date: date = None,
        timestamp: datetime = None,
        lat=None,
        lng=None,
        accuracy_m=None,
        client_telemetry: Optional[Dict] = None,
        force_bypass: bool = False,
        bypass_reason: str = '',
        from_exception: Optional[AttendanceExceptionRequest] = None,
        notes: str = '',
        request=None,
    ) -> AttendanceRecord:
        now_ts = timestamp or timezone.now()
        if work_date is not None:
            w_date = work_date
            rec = AttendanceRecord.objects.select_for_update().filter(employee=employee, work_date=w_date).first()
        else:
            today = timezone.localdate(now_ts)
            w_date = today
            rec = AttendanceRecord.objects.select_for_update().filter(employee=employee, work_date=today).first()
            # Overnight shift resolution: if no open check-in today, check yesterday's open overnight shift
            if not rec or not rec.check_in_at or rec.check_out_at is not None:
                yesterday = today - timedelta(days=1)
                prev_rec = (
                    AttendanceRecord.objects.select_for_update()
                    .select_related('schedule')
                    .filter(
                        employee=employee,
                        work_date=yesterday,
                        check_in_at__isnull=False,
                        check_out_at__isnull=True,
                    )
                    .first()
                )
                if prev_rec:
                    is_overnight = bool(
                        prev_rec.schedule_is_overnight_snapshot
                        or (prev_rec.schedule and prev_rec.schedule.is_overnight)
                        or (
                            prev_rec.schedule_start_time_snapshot
                            and prev_rec.schedule_end_time_snapshot
                            and prev_rec.schedule_end_time_snapshot <= prev_rec.schedule_start_time_snapshot
                        )
                    )
                    elapsed_hours = (now_ts - prev_rec.check_in_at).total_seconds() / 3600.0
                    if is_overnight and 0 <= elapsed_hours <= 24:
                        rec = prev_rec
                        w_date = yesterday

        cls._assert_payroll_not_locked(employee, w_date)
        if not rec or not rec.check_in_at:
            raise ValidationError("لم يتم تسجيل الحضور لهذا اليوم بعد.")
        if rec.check_out_at is not None:
            raise ValidationError("تم تسجيل الانصراف بالفعل لهذا اليوم.")

        schedule = rec.schedule or cls.get_schedule_for_employee(employee, work_date=w_date)
        if from_exception is not None:
            gps_info = {
                'lat': from_exception.latitude,
                'lng': from_exception.longitude,
                'accuracy_m': from_exception.accuracy_m,
                'branch': from_exception.nearest_branch,
                'distance_m': from_exception.distance_m,
                'verification_status': 'exception_approved',
                'integrity_status': from_exception.gps_integrity_status or rec.gps_integrity_status,
                'suspicion_signals': from_exception.gps_suspicion_signals or rec.gps_suspicion_signals,
                'bypass_reason': from_exception.employee_reason,
            }
        else:
            gps_info = cls.validate_gps_for_punch(
                employee=employee,
                actor=actor,
                w_date=w_date,
                schedule=schedule,
                lat=lat,
                lng=lng,
                accuracy_m=accuracy_m,
                client_telemetry=client_telemetry,
                force_bypass=force_bypass,
                bypass_reason=bypass_reason,
                request=request,
            )

        rec.check_out_at = now_ts
        rec.check_out_lat = gps_info['lat']
        rec.check_out_lng = gps_info['lng']
        rec.check_out_accuracy_m = gps_info['accuracy_m']
        rec.check_out_branch = gps_info['branch']
        rec.check_out_distance_m = gps_info['distance_m']
        rec.check_out_gps_verification_status = gps_info['verification_status']
        rec.check_out_gps_bypass_reason = gps_info.get('bypass_reason', '')
        cls._snapshot_branch(rec, gps_info['branch'], is_check_out=True)
        if gps_info['integrity_status'] in ('suspicious', 'confirmed_manipulation'):
            rec.gps_integrity_status = gps_info['integrity_status']
            rec.gps_suspicion_signals = list(set((rec.gps_suspicion_signals or []) + (gps_info['suspicion_signals'] or [])))
        if notes:
            rec.notes = f"{rec.notes}\n{notes}".strip()
        cls._compute_metrics(rec)
        rec.save()
        cls._sync_draft_payroll_for_date(employee, w_date, actor=actor, request=request)
        return rec

    @classmethod
    def _next_exception_number(cls, year: int) -> str:
        prefix = f"ATTEX-{year}-"
        last_val = AttendanceExceptionRequest.objects.select_for_update().filter(
            request_number__startswith=prefix
        ).aggregate(m=Max('request_number'))['m']
        seq = 1
        if last_val:
            try:
                seq = int(last_val.split('-')[-1]) + 1
            except (ValueError, IndexError):
                seq = AttendanceExceptionRequest.objects.filter(request_number__startswith=prefix).count() + 1
        return f"{prefix}{seq:04d}"

    @classmethod
    @transaction.atomic
    def submit_exception_request(
        cls,
        *,
        employee: Employee,
        actor,
        action_type: str,
        employee_reason: str,
        work_date: date = None,
        attempted_at: datetime = None,
        lat=None,
        lng=None,
        accuracy_m=None,
        failure_code: str = 'other',
        failure_message: str = '',
        client_telemetry: Optional[Dict] = None,
        request=None,
    ) -> AttendanceExceptionRequest:
        if action_type not in ('check_in', 'check_out'):
            raise ValidationError("نوع حركة الاستثناء غير صالح.")
        reason_clean = (employee_reason or '').strip()
        if not reason_clean:
            raise ValidationError("يجب كتابة سبب تقديم طلب استثناء الحضور/الانصراف.")
        if employee.employment_status in ('dismissed', 'resigned'):
            raise ValidationError("لا يمكن تقديم طلب استثناء لموظف منتهي خدمته.")

        w_date = work_date or timezone.localdate()
        cls._assert_payroll_not_locked(employee, w_date)
        attempt_ts = attempted_at or timezone.now()

        # Check if action already completed
        existing_att = AttendanceRecord.objects.select_for_update().filter(employee=employee, work_date=w_date).first()
        if action_type == 'check_in' and existing_att and existing_att.check_in_at is not None:
            raise ValidationError("تم تسجيل الحضور بالفعل لهذا اليوم ولا يمكن تقديم طلب استثناء.")
        if action_type == 'check_out':
            if not existing_att or existing_att.check_in_at is None:
                raise ValidationError("يجب تسجيل الحضور أولاً قبل تقديم طلب استثناء للانصراف.")
            if existing_att.check_out_at is not None:
                raise ValidationError("تم تسجيل الانصراف بالفعل لهذا اليوم ولا يمكن تقديم طلب استثناء.")

        # Prevent duplicate pending exception for same action
        if AttendanceExceptionRequest.objects.select_for_update().filter(
            employee=employee, work_date=w_date, action_type=action_type, status='pending'
        ).exists():
            raise ValidationError("يوجد طلب استثناء معلق بالفعل لهذه الحركة اليوم. يمكنك حذفه وإعادة المحاولة.")

        lat_d, lng_d = (None, None)
        if lat not in (None, '') and lng not in (None, ''):
            try:
                lat_d, lng_d = validate_gps_coordinates(lat, lng)
            except ValidationError:
                lat_d, lng_d = (None, None)

        acc_val = parse_optional_accuracy(accuracy_m)
        branches = list(cls.get_authorized_branches(employee))
        nearest_br, nearest_d = (cls._find_nearest_branch(branches, lat_d, lng_d) if (branches and lat_d is not None) else (None, None))
        integrity = evaluate_gps_integrity_signals(
            lat_d, lng_d, accuracy_m=acc_val, prior_points=cls._collect_prior_points(employee, w_date), client_telemetry=client_telemetry
        )

        valid_codes = {k for k, _ in AttendanceExceptionRequest.FAILURE_CODES}
        f_code = failure_code if failure_code in valid_codes else 'other'

        can_auto_approve = bool(
            actor
            and has_perm_or_admin(actor, 'hr:attendance/approve_exception')
            and can_user_access_object(actor, employee, 'manage')
        )
        now_ts = timezone.now()

        exc_req = AttendanceExceptionRequest.objects.create(
            request_number=cls._next_exception_number(w_date.year),
            employee=employee,
            work_date=w_date,
            action_type=action_type,
            attempted_at=attempt_ts,
            latitude=lat_d,
            longitude=lng_d,
            accuracy_m=acc_val,
            distance_m=round(nearest_d, 1) if nearest_d is not None else None,
            nearest_branch=nearest_br,
            failure_code=f_code,
            failure_message=(failure_message or '').strip(),
            gps_integrity_status=integrity['status'],
            gps_suspicion_signals=integrity['signals'],
            employee_reason=reason_clean,
            status='approved' if can_auto_approve else 'pending',
            reviewed_by=actor if can_auto_approve else None,
            reviewed_at=now_ts if can_auto_approve else None,
            manager_reason='اعتماد تلقائي لصلاحية مقدم الطلب' if can_auto_approve else '',
            created_by=actor,
        )

        if can_auto_approve:
            if action_type == 'check_in':
                att_rec = cls.check_in(
                    employee=employee,
                    actor=actor,
                    work_date=w_date,
                    timestamp=attempt_ts,
                    from_exception=exc_req,
                    notes=f"اعتماد تلقائي لاستثناء {exc_req.request_number}: {reason_clean}",
                    request=request,
                )
            else:
                att_rec = cls.check_out(
                    employee=employee,
                    actor=actor,
                    work_date=w_date,
                    timestamp=attempt_ts,
                    from_exception=exc_req,
                    notes=f"اعتماد تلقائي لاستثناء {exc_req.request_number}: {reason_clean}",
                    request=request,
                )
            exc_req.attendance_record = att_rec
            exc_req.save(update_fields=['attendance_record', 'updated_at'])
            AuditLogService.log(
                action_type='ATTENDANCE_EXCEPTION_APPROVED',
                module='hr',
                actor=actor,
                record_id=exc_req.pk,
                record_name=exc_req.request_number,
                new_values={
                    'employee': employee.employee_code,
                    'action_type': action_type,
                    'failure_code': f_code,
                    'auto_approved': True,
                },
                reason=reason_clean,
                description=f"اعتماد تلقائي لطلب استثناء {exc_req.get_action_type_display()} للموظف {employee.full_name} بتاريخ {w_date}",
                request=request,
            )
            _emit_attendance_notification(
                'hr.attendance_exception_approved',
                exc_req,
                actor,
                title=f"اعتماد طلب استثناء حضور ({exc_req.request_number})",
                body=f"تم اعتماد طلب استثناء ({exc_req.get_action_type_display()}) للموظف {employee.full_name} بتاريخ {w_date} تلقائياً.",
            )
            return exc_req

        AuditLogService.log(
            action_type='ATTENDANCE_EXCEPTION_SUBMITTED',
            module='hr',
            actor=actor,
            record_id=exc_req.pk,
            record_name=exc_req.request_number,
            new_values={'employee': employee.employee_code, 'action_type': action_type, 'failure_code': f_code},
            reason=reason_clean,
            description=f"تقديم طلب استثناء {exc_req.get_action_type_display()} للموظف {employee.full_name} بتاريخ {w_date}",
            request=request,
        )
        _emit_attendance_notification(
            'hr.attendance_exception_submitted',
            exc_req,
            actor,
            title=f"طلب استثناء حضور ({exc_req.request_number})",
            body=f"قدم {employee.full_name} طلب استثناء ({exc_req.get_action_type_display()}) بتاريخ {w_date}: {reason_clean}",
        )
        return exc_req

    @classmethod
    @transaction.atomic
    def delete_pending_exception(cls, exc_req: AttendanceExceptionRequest, actor, request=None) -> AttendanceExceptionRequest:
        exc_req = AttendanceExceptionRequest.objects.select_for_update().select_related('employee').get(pk=exc_req.pk)
        if exc_req.status != 'pending':
            raise ValidationError("يمكن حذف طلبات الاستثناء قيد المراجعة فقط.")

        # Block deletion if attendance was already completed
        att = AttendanceRecord.objects.filter(employee=exc_req.employee, work_date=exc_req.work_date).first()
        if att and (
            (exc_req.action_type == 'check_in' and att.check_in_at is not None)
            or (exc_req.action_type == 'check_out' and att.check_out_at is not None)
        ):
            raise ValidationError("لا يمكن حذف طلب الاستثناء بعد تسجيل الحركة بنجاح.")

        is_owner = bool(actor and ((exc_req.employee.user_id and exc_req.employee.user_id == actor.pk) or exc_req.created_by_id == actor.pk))
        can_mgr = bool(actor and has_perm_or_admin(actor, 'hr:attendance/approve_exception') and can_user_access_object(actor, exc_req, 'approve'))
        if not is_owner and not can_mgr:
            raise ValidationError("غير مصرح لك بحذف طلب الاستثناء هذا.")

        exc_req.status = 'deleted'
        exc_req.save(update_fields=['status', 'updated_at'])
        AuditLogService.log(
            action_type='ATTENDANCE_EXCEPTION_DELETED',
            module='hr',
            actor=actor,
            record_id=exc_req.pk,
            record_name=exc_req.request_number,
            description=f"حذف طلب استثناء حضور معلق {exc_req.request_number}",
            request=request,
        )
        return exc_req

    @classmethod
    @transaction.atomic
    def approve_exception_request(
        cls,
        exc_req: AttendanceExceptionRequest,
        actor,
        manager_reason: str = '',
        request=None,
    ) -> AttendanceExceptionRequest:
        if not has_perm_or_admin(actor, 'hr:attendance/approve_exception'):
            raise ValidationError("ليس لديك صلاحية اعتماد طلبات استثناء الحضور والانصراف.")
        if not can_user_access_object(actor, exc_req, 'approve'):
            raise ValidationError("طلب الاستثناء خارج نطاق الصلاحيات الجغرافي/الإداري الخاص بك.")

        exc_req = AttendanceExceptionRequest.objects.select_for_update().select_related('employee', 'nearest_branch').get(pk=exc_req.pk)
        if exc_req.status != 'pending':
            raise ValidationError("يمكن اعتماد طلبات الاستثناء قيد المراجعة فقط.")
        cls._assert_payroll_not_locked(exc_req.employee, exc_req.work_date)

        if exc_req.action_type == 'check_in':
            rec = cls.check_in(
                employee=exc_req.employee,
                actor=actor,
                work_date=exc_req.work_date,
                timestamp=exc_req.attempted_at,
                from_exception=exc_req,
                notes=f"اعتماد استثناء {exc_req.request_number}: {exc_req.employee_reason}",
                request=request,
            )
        else:
            rec = cls.check_out(
                employee=exc_req.employee,
                actor=actor,
                work_date=exc_req.work_date,
                timestamp=exc_req.attempted_at,
                from_exception=exc_req,
                notes=f"اعتماد استثناء {exc_req.request_number}: {exc_req.employee_reason}",
                request=request,
            )

        exc_req.status = 'approved'
        exc_req.reviewed_by = actor
        exc_req.reviewed_at = timezone.now()
        exc_req.manager_reason = (manager_reason or '').strip()
        exc_req.attendance_record = rec
        exc_req.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'manager_reason', 'attendance_record', 'updated_at'])

        AuditLogService.log(
            action_type='ATTENDANCE_EXCEPTION_APPROVED',
            module='hr',
            actor=actor,
            record_id=exc_req.pk,
            record_name=exc_req.request_number,
            new_values={'status': 'approved', 'attendance_record_id': rec.pk},
            reason=exc_req.manager_reason,
            description=f"اعتماد طلب استثناء {exc_req.request_number} وتسجيل الحركة للموظف {exc_req.employee.full_name}",
            request=request,
        )
        _emit_attendance_notification(
            'hr.attendance_exception_approved',
            exc_req,
            actor,
            title=f"تم اعتماد طلب استثناء الحضور ({exc_req.request_number})",
            body=f"تم اعتماد طلب استثناء ({exc_req.get_action_type_display()}) بتاريخ {exc_req.work_date} وتسجيله في سجل حضورك.",
        )
        return exc_req

    @classmethod
    @transaction.atomic
    def reject_exception_request(
        cls,
        exc_req: AttendanceExceptionRequest,
        actor,
        manager_reason: str,
        request=None,
    ) -> AttendanceExceptionRequest:
        if not has_perm_or_admin(actor, 'hr:attendance/approve_exception'):
            raise ValidationError("ليس لديك صلاحية رفض طلبات استثناء الحضور والانصراف.")
        if not can_user_access_object(actor, exc_req, 'approve'):
            raise ValidationError("طلب الاستثناء خارج نطاق الصلاحيات الجغرافي/الإداري الخاص بك.")
        reason_clean = (manager_reason or '').strip()
        if not reason_clean:
            raise ValidationError("يجب كتابة سبب رفض طلب الاستثناء.")

        exc_req = AttendanceExceptionRequest.objects.select_for_update().select_related('employee').get(pk=exc_req.pk)
        if exc_req.status != 'pending':
            raise ValidationError("يمكن رفض طلبات الاستثناء قيد المراجعة فقط.")

        exc_req.status = 'rejected'
        exc_req.reviewed_by = actor
        exc_req.reviewed_at = timezone.now()
        exc_req.manager_reason = reason_clean
        exc_req.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'manager_reason', 'updated_at'])

        AuditLogService.log(
            action_type='ATTENDANCE_EXCEPTION_REJECTED',
            module='hr',
            actor=actor,
            record_id=exc_req.pk,
            record_name=exc_req.request_number,
            reason=reason_clean,
            new_values={'status': 'rejected'},
            description=f"رفض طلب استثناء {exc_req.request_number} للموظف {exc_req.employee.full_name}",
            request=request,
        )
        _emit_attendance_notification(
            'hr.attendance_exception_rejected',
            exc_req,
            actor,
            title=f"تم رفض طلب استثناء الحضور ({exc_req.request_number})",
            body=f"تم رفض طلب استثناء ({exc_req.get_action_type_display()}) بتاريخ {exc_req.work_date}. السبب: {reason_clean}",
        )
        return exc_req

    @classmethod
    def _assert_payroll_not_locked(cls, employee: Employee, work_date: date):
        from hr.models import PayrollEntry
        locked = (
            PayrollEntry.objects.select_related('payroll_run')
            .filter(
                employee=employee,
                payroll_run__status__in=('approved', 'partially_paid', 'paid'),
                payroll_run__period_start__lte=work_date,
                payroll_run__period_end__gte=work_date,
            )
            .first()
        )
        if locked:
            pr = locked.payroll_run
            raise ValidationError(
                f"لا يمكن تعديل أو حذف سجل الحضور بتاريخ {work_date} بعد اعتماد كشف المرتبات "
                f"({pr.run_code} — الفترة {pr.period_start} إلى {pr.period_end})."
            )

    @classmethod
    def _sync_draft_payroll_for_date(cls, employee: Employee, target_date: date, actor=None, request=None):
        """Auto-sync any matching draft PayrollRun covering `target_date` for `employee`."""
        from hr.models import PayrollRun
        from hr.payroll_service import PayrollService
        draft_runs = PayrollRun.objects.select_for_update().filter(
            status='draft',
            period_start__lte=target_date,
            period_end__gte=target_date,
            entries__employee=employee,
        ).distinct()
        for run in draft_runs:
            PayrollService.sync_draft_run(run, actor=actor, request=request)

    @classmethod
    @transaction.atomic
    def mark_absent(
        cls,
        *,
        employee: Employee,
        work_date: date,
        actor,
        notes: str = '',
        is_auto_detected: bool = False,
        request=None,
    ) -> AttendanceRecord:
        if not is_auto_detected:
            if not has_perm_or_admin(actor, 'hr:attendance/correct'):
                raise ValidationError("ليس لديك صلاحية تسجيل الغياب للموظفين.")
            if not can_user_access_object(actor, employee, 'manage'):
                raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")
        cls._assert_payroll_not_locked(employee, work_date)
        if LeaveRequest.objects.filter(
            employee=employee, status='approved', start_date__lte=work_date, end_date__gte=work_date
        ).exists():
            raise ValidationError("الموظف في إجازة معتمدة في هذا التاريخ ولا يمكن تسجيله غائباً.")
        schedule = cls.get_schedule_for_employee(employee, work_date=work_date)
        rec, created = AttendanceRecord.objects.select_for_update().get_or_create(
            employee=employee,
            work_date=work_date,
            defaults={
                'schedule': schedule,
                'assigned_branch_snapshot': employee.assigned_branch,
                'status': 'absent',
                'is_manual_correction': not is_auto_detected,
                'is_auto_detected': is_auto_detected,
                'approved_by': actor,
                'notes': (notes or '').strip(),
            },
        )
        if created:
            cls._snapshot_schedule(rec, schedule)
            rec.save()
        else:
            if rec.check_in_at:
                raise ValidationError("يوجد تسجيل حضور فعلي لهذا اليوم؛ استخدم تصحيح الحضور بدلاً من تسجيل الغياب.")
            rec.status = 'absent'
            rec.is_manual_correction = not is_auto_detected
            rec.is_auto_detected = is_auto_detected
            rec.approved_by = actor
            rec.notes = (notes or '').strip() or rec.notes
            rec.save(update_fields=['status', 'is_manual_correction', 'is_auto_detected', 'approved_by', 'notes', 'updated_at'])

        AuditLogService.log(
            action_type='ATTENDANCE_MARKED_ABSENT',
            module='hr',
            actor=actor,
            record_id=rec.pk,
            record_name=str(rec),
            new_values={
                'employee': employee.employee_code,
                'work_date': work_date.isoformat(),
                'status': 'absent',
                'is_auto_detected': is_auto_detected,
            },
            reason=(notes or '').strip(),
            description=f"تسجيل غياب {'تلقائي ' if is_auto_detected else ''}للموظف {employee.full_name} بتاريخ {work_date}",
            request=request,
        )
        _emit_attendance_notification(
            'hr.attendance_absent',
            rec,
            actor,
            title=f"تسجيل غياب ({employee.full_name})",
            body=f"تم تسجيل غياب الموظف {employee.full_name} بتاريخ {work_date}.",
            dedupe_key=f"hr.attendance_absent:{employee.pk}:{work_date.isoformat()}",
        )
        from hr.penalty_service import PenaltyEvaluationService
        PenaltyEvaluationService.evaluate_attendance_absence(rec, actor=actor, request=request)
        cls._sync_draft_payroll_for_date(employee, work_date, actor=actor, request=request)
        return rec

    @classmethod
    @transaction.atomic
    def delete_manual_record(cls, record: AttendanceRecord, *, actor, reason: str, request=None) -> dict:
        if not has_perm_or_admin(actor, 'hr:attendance/delete'):
            raise ValidationError("ليس لديك صلاحية حذف سجلات الحضور.")
        reason_clean = (reason or '').strip()
        if not reason_clean:
            raise ValidationError("يجب كتابة سبب حذف سجل الحضور.")
        record = AttendanceRecord.objects.select_for_update().select_related('employee').get(pk=record.pk)
        if not can_user_access_object(actor, record, 'manage'):
            raise ValidationError("سجل الحضور خارج نطاق الصلاحيات الخاص بك.")
        cls._assert_payroll_not_locked(record.employee, record.work_date)

        if (
            record.check_in_at is not None
            or record.check_out_at is not None
            or record.gps_verification_status in ('verified', 'capture_only', 'exception_approved')
        ):
            raise ValidationError("لا يمكن حذف سجل حضور يحتوي على بصمة حضور/انصراف فعلية أو موثقة بـ GPS؛ استخدم التصحيح اليدوي بدلاً من الحذف.")
        if record.status == 'on_leave':
            raise ValidationError("لا يمكن حذف سجل إجازة معتمدة من شاشة الحضور؛ قم بإلغاء طلب الإجازة من شاشة الإجازات.")

        # Void any unapplied automatic penalties linked to this record before deleting
        from hr.penalty_service import PenaltyEvaluationService
        PenaltyEvaluationService.void_auto_penalties_for_attendance(
            record, actor=actor, reason=f"حذف سجل الحضور: {reason_clean}", request=request
        )

        snapshot = {
            'id': record.pk,
            'employee': record.employee.employee_code,
            'work_date': record.work_date.isoformat(),
            'status': record.status,
            'is_manual_correction': record.is_manual_correction,
            'notes': record.notes,
        }
        rec_pk = record.pk
        rec_name = str(record)
        emp = record.employee
        emp_name = emp.full_name
        w_date = record.work_date
        record.delete()

        AuditLogService.log(
            action_type='ATTENDANCE_DELETED',
            module='hr',
            actor=actor,
            record_id=rec_pk,
            record_name=rec_name,
            previous_values=snapshot,
            reason=reason_clean,
            description=f"حذف سجل حضور يدوي للموظف {emp_name} بتاريخ {w_date}",
            request=request,
        )
        cls._sync_draft_payroll_for_date(emp, w_date, actor=actor, request=request)
        return snapshot

    @classmethod
    @transaction.atomic
    def correct_attendance(
        cls,
        record: AttendanceRecord,
        *,
        actor,
        reason: str,
        check_in_at: datetime = None,
        check_out_at: datetime = None,
        status: str = None,
        notes: str = None,
        request=None,
    ) -> AttendanceRecord:
        if actor is not None and not has_perm_or_admin(actor, 'hr:attendance/correct'):
            raise ValidationError("ليس لديك صلاحية تصحيح سجلات الحضور.")
        if not (reason or '').strip():
            raise ValidationError("يجب كتابة سبب تصحيح سجل الحضور.")
        record = AttendanceRecord.objects.select_for_update().select_related('employee').get(pk=record.pk)
        if actor and not can_user_access_object(actor, record, 'manage'):
            raise ValidationError("سجل الحضور خارج نطاق الصلاحيات الخاص بك.")
        cls._assert_payroll_not_locked(record.employee, record.work_date)
        prev = {
            'check_in_at': str(record.check_in_at) if record.check_in_at else None,
            'check_out_at': str(record.check_out_at) if record.check_out_at else None,
            'status': record.status,
            'worked_minutes': record.worked_minutes,
            'late_minutes': record.late_minutes,
            'overtime_minutes': record.overtime_minutes,
        }

        if check_in_at is not None:
            record.check_in_at = check_in_at
        if check_out_at is not None:
            record.check_out_at = check_out_at
        if notes is not None:
            record.notes = notes

        if record.check_in_at:
            cls._compute_metrics(record)
        if status in {k for k, _ in AttendanceRecord.STATUS_CHOICES}:
            record.status = status

        record.is_manual_correction = True
        record.approved_by = actor
        record.is_approved = True
        record.save()

        new_vals = {
            'check_in_at': str(record.check_in_at) if record.check_in_at else None,
            'check_out_at': str(record.check_out_at) if record.check_out_at else None,
            'status': record.status,
            'worked_minutes': record.worked_minutes,
            'late_minutes': record.late_minutes,
            'overtime_minutes': record.overtime_minutes,
        }
        corr_log = AttendanceCorrectionLog.objects.create(
            attendance=record,
            actor=actor,
            previous_values=prev,
            new_values=new_vals,
            reason=reason.strip(),
        )
        AuditLogService.log(
            action_type='ATTENDANCE_CORRECTED',
            module='hr',
            actor=actor,
            record_id=record.pk,
            record_name=str(record),
            previous_values=prev,
            new_values=new_vals,
            reason=reason.strip(),
            description=f"تصحيح سجل حضور الموظف {record.employee.employee_code} بتاريخ {record.work_date}",
            request=request,
        )
        _emit_attendance_notification(
            'hr.attendance_corrected',
            record,
            actor,
            title=f"تم تصحيح سجل حضورك بتاريخ {record.work_date}",
            body=f"تم تعديل حالة الحضور إلى ({record.get_status_display()}). السبب: {reason.strip()}",
            dedupe_key=f"hr.attendance_corrected:attendancerecord:{record.pk}:corr:{corr_log.pk}",
        )

        # Re-evaluate automatic penalties after correction
        from hr.penalty_service import PenaltyEvaluationService
        PenaltyEvaluationService.void_auto_penalties_for_attendance(
            record, actor=actor, reason=f"إعادة تقييم بعد تصحيح الحضور: {reason.strip()}", request=request
        )
        if record.status == 'absent':
            PenaltyEvaluationService.evaluate_attendance_absence(record, actor=actor, request=request)
        elif record.late_minutes > 0:
            PenaltyEvaluationService.evaluate_attendance_lateness(record, actor=actor, request=request)

        cls._sync_draft_payroll_for_date(record.employee, record.work_date, actor=actor, request=request)
        return record

    @classmethod
    def get_monthly_summary(
        cls,
        employee: Employee,
        year: int,
        month: int,
        *,
        period_start: Optional[date] = None,
        period_end: Optional[date] = None,
    ) -> dict:
        if period_start is None or period_end is None:
            from hr.period_service import WorkingPeriodService
            period_start, period_end = WorkingPeriodService.get_period_bounds(year, month)
        qs = AttendanceRecord.objects.filter(
            employee=employee,
            work_date__gte=period_start,
            work_date__lte=period_end,
        )
        agg = qs.aggregate(
            present_days=Count('id', filter=Q(status='present')),
            late_days=Count('id', filter=Q(status='late')),
            partial_days=Count('id', filter=Q(status='partial')),
            absent_days=Count('id', filter=Q(status='absent')),
            leave_days=Count('id', filter=Q(status='on_leave')),
            total_worked_minutes=Sum('worked_minutes'),
            total_late_minutes=Sum('late_minutes'),
            total_early_minutes=Sum('early_departure_minutes'),
            total_overtime_minutes=Sum('overtime_minutes'),
        )
        return {
            'present_days': agg['present_days'] or 0,
            'late_days': agg['late_days'] or 0,
            'partial_days': agg['partial_days'] or 0,
            'absent_days': agg['absent_days'] or 0,
            'leave_days': agg['leave_days'] or 0,
            'total_worked_minutes': agg['total_worked_minutes'] or 0,
            'total_late_minutes': agg['total_late_minutes'] or 0,
            'total_early_minutes': agg['total_early_minutes'] or 0,
            'total_overtime_minutes': agg['total_overtime_minutes'] or 0,
        }

    @classmethod
    def detect_absences_for_date(
        cls,
        *,
        target_date: date,
        actor=None,
        dry_run: bool = False,
        employee_qs=None,
        force: bool = False,
        request=None,
    ) -> dict:
        """
        Idempotently detects unexcused absences for `target_date` across active employees.
        Skips:
          - Non-working days / weekends / public holidays per each employee's effective schedule
          - Employees not yet hired or terminated on `target_date`
          - Employees who already have an AttendanceRecord for `target_date`
          - Employees on approved leave (and pending leave when `auto_absence_skip_pending_leave=True`)
          - Employees whose shift + grace hours has not yet elapsed (when `target_date == today`)
          - Dates locked by a finalized PayrollRun
        """
        from hr.models import PayrollEntry
        from hr.schedule_service import WorkScheduleService

        hr_cfg = HRSettings.get_settings()
        if not force and not hr_cfg.auto_absence_detection_enabled:
            return {
                'date': target_date.isoformat(),
                'enabled': False,
                'dry_run': dry_run,
                'created_count': 0,
                'skipped_count': 0,
                'created_employees': [],
                'skipped_reasons': {'disabled': 1},
                'message': 'ميزة رصد الغياب التلقائي معطّلة حالياً في إعدادات الموارد البشرية.',
            }

        today = timezone.localdate()
        if target_date > today:
            return {
                'date': target_date.isoformat(),
                'enabled': True,
                'dry_run': dry_run,
                'created_count': 0,
                'skipped_count': 0,
                'created_employees': [],
                'skipped_reasons': {'future_date': 1},
                'message': 'لا يمكن رصد الغياب لتاريخ مستقبلي.',
            }

        if employee_qs is None:
            employee_qs = Employee.objects.filter(employment_status='active')
        else:
            employee_qs = employee_qs.filter(employment_status='active')

        employees = list(employee_qs.select_related('assigned_branch', 'work_schedule', 'user'))
        emp_ids = [e.pk for e in employees]

        existing_att_ids = set(
            AttendanceRecord.objects.filter(employee_id__in=emp_ids, work_date=target_date).values_list('employee_id', flat=True)
        )
        leave_statuses = ['approved', 'pending'] if hr_cfg.auto_absence_skip_pending_leave else ['approved']
        leave_emp_ids = set(
            LeaveRequest.objects.filter(
                employee_id__in=emp_ids,
                status__in=leave_statuses,
                start_date__lte=target_date,
                end_date__gte=target_date,
            ).values_list('employee_id', flat=True)
        )
        locked_emp_ids = set(
            PayrollEntry.objects.filter(
                employee_id__in=emp_ids,
                payroll_run__status__in=('approved', 'partially_paid', 'paid'),
                payroll_run__period_start__lte=target_date,
                payroll_run__period_end__gte=target_date,
            ).values_list('employee_id', flat=True)
        )
        pending_exc_emp_ids = set(
            AttendanceExceptionRequest.objects.filter(
                employee_id__in=emp_ids,
                work_date=target_date,
                action_type='check_in',
                status='pending',
            ).values_list('employee_id', flat=True)
        )

        tz = timezone.get_current_timezone()
        now_local = timezone.localtime(timezone.now(), tz)
        grace_hours = int(getattr(hr_cfg, 'auto_absence_grace_hours_after_shift', 2) or 0)

        created_employees = []
        skipped_reasons = {}

        def _skip(key):
            skipped_reasons[key] = skipped_reasons.get(key, 0) + 1

        for emp in employees:
            if emp.hiring_date and emp.hiring_date > target_date:
                _skip('not_yet_hired')
                continue
            term_date = (
                getattr(emp, 'leaving_date', None)
                or getattr(emp, 'employment_end_date', None)
                or getattr(emp, 'termination_date', None)
            )
            if term_date and term_date < target_date:
                _skip('terminated')
                continue
            if emp.pk in existing_att_ids:
                _skip('has_attendance')
                continue
            if emp.pk in leave_emp_ids:
                _skip('on_leave')
                continue
            if emp.pk in locked_emp_ids:
                _skip('payroll_locked')
                continue
            if emp.pk in pending_exc_emp_ids:
                _skip('pending_exception')
                continue
            if not WorkScheduleService.is_working_day_for_employee(emp, target_date):
                _skip('non_working_day')
                continue

            # For today, ensure shift end + grace hours has elapsed
            if target_date == today:
                sched = cls.get_schedule_for_employee(emp, work_date=target_date)
                if sched:
                    end_d = target_date + timedelta(days=1) if (sched.is_overnight or sched.end_time <= sched.start_time) else target_date
                    cutoff = timezone.make_aware(datetime.combine(end_d, sched.end_time), tz) + timedelta(hours=grace_hours)
                    if now_local < cutoff:
                        _skip('shift_not_elapsed')
                        continue

            if dry_run:
                created_employees.append({'id': emp.pk, 'code': emp.employee_code, 'name': emp.full_name})
            else:
                try:
                    cls.mark_absent(
                        employee=emp,
                        work_date=target_date,
                        actor=actor,
                        notes='رصد غياب تلقائي',
                        is_auto_detected=True,
                        request=request,
                    )
                    created_employees.append({'id': emp.pk, 'code': emp.employee_code, 'name': emp.full_name})
                except ValidationError:
                    _skip('validation_skipped')

        return {
            'date': target_date.isoformat(),
            'enabled': True,
            'dry_run': dry_run,
            'created_count': len(created_employees),
            'skipped_count': sum(skipped_reasons.values()),
            'created_employees': created_employees,
            'skipped_reasons': skipped_reasons,
            'message': f"تم رصد {len(created_employees)} حالة غياب بتاريخ {target_date}.",
        }

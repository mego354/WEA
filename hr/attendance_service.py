from datetime import date, datetime, timedelta
from typing import Dict, Optional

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
    def get_authorized_branches(cls, employee: Employee, hr_cfg: Optional[HRSettings] = None):
        """
        Resolves candidate branches according to HRSettings.attendance_branch_validation_policy:
        - `any_company_branch`: all active CompanyBranch records.
        - `assigned_branch_only`: employee.assigned_branch (falling back to legacy EmployeeBranchAssignment).
        """
        if hr_cfg is None:
            hr_cfg = HRSettings.get_settings()
        policy = getattr(hr_cfg, 'attendance_branch_validation_policy', 'assigned_branch_only') or 'assigned_branch_only'
        if policy == 'any_company_branch':
            return CompanyBranch.objects.filter(is_active=True).distinct()
        if employee.assigned_branch_id:
            return CompanyBranch.objects.filter(pk=employee.assigned_branch_id, is_active=True)
        return CompanyBranch.objects.filter(
            employee_assignments__employee=employee,
            is_active=True,
        ).distinct()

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

        late_sec = (ci_local - sched_start).total_seconds()
        late_min = max(0, int(late_sec // 60))
        record.late_minutes = late_min if late_min > (grace_min or 0) else 0

        if record.check_out_at:
            co_local = timezone.localtime(record.check_out_at, tz)
            if co_local < ci_local:
                raise ValidationError("وقت الانصراف لا يمكن أن يكون قبل وقت الحضور.")
            raw_worked_min = max(0, int((co_local - ci_local).total_seconds() // 60))
            worked_min = max(0, raw_worked_min - break_min) if raw_worked_min > break_min else raw_worked_min
            record.worked_minutes = worked_min

            early_sec = (sched_end - co_local).total_seconds()
            early_min = max(0, int(early_sec // 60))
            record.early_departure_minutes = early_min if early_min > (early_grace_min or 0) else 0

            std_min = int(float(std_hours or 8) * 60)
            record.overtime_minutes = max(0, worked_min - std_min)

            min_half_min = int(float(min_half_hours or 4) * 60)
            if worked_min < min_half_min:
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
        w_date = work_date or timezone.localdate()
        now_ts = timestamp or timezone.now()
        schedule = cls.get_schedule_for_employee(employee, work_date=w_date)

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

        if rec.late_minutes > 0:
            _emit_attendance_notification(
                'hr.attendance_late',
                rec,
                actor,
                title=f"تنبيه تأخر حضور ({employee.full_name})",
                body=f"سجّل {employee.full_name} حضوره متأخراً بـ {rec.late_minutes} دقيقة بتاريخ {w_date}.",
                dedupe_key=f"hr.attendance_late:{employee.pk}:{w_date.isoformat()}",
            )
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
        w_date = work_date or timezone.localdate()
        now_ts = timestamp or timezone.now()
        rec = AttendanceRecord.objects.select_for_update().filter(employee=employee, work_date=w_date).first()
        if not rec or not rec.check_in_at:
            raise ValidationError("لم يتم تسجيل الحضور لهذا اليوم بعد.")
        if rec.check_out_at is not None:
            raise ValidationError("تم تسجيل الانصراف بالفعل لهذا اليوم.")

        schedule = rec.schedule or cls.get_schedule_for_employee(employee)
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
        if gps_info['integrity_status'] in ('suspicious', 'confirmed_manipulation'):
            rec.gps_integrity_status = gps_info['integrity_status']
            rec.gps_suspicion_signals = list(set((rec.gps_suspicion_signals or []) + (gps_info['suspicion_signals'] or [])))
        if notes:
            rec.notes = f"{rec.notes}\n{notes}".strip()
        cls._compute_metrics(rec)
        rec.save()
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
        if PayrollEntry.objects.filter(
            employee=employee,
            payroll_run__status__in=('approved', 'partially_paid', 'paid'),
            payroll_run__period_start__lte=work_date,
            payroll_run__period_end__gte=work_date,
        ).exists():
            raise ValidationError(
                f"لا يمكن تعديل أو حذف سجل الحضور بتاريخ {work_date} بعد اعتماد كشف المرتبات الخاص بهذه الفترة."
            )

    @classmethod
    @transaction.atomic
    def mark_absent(cls, *, employee: Employee, work_date: date, actor, notes: str = '', request=None) -> AttendanceRecord:
        if not has_perm_or_admin(actor, 'hr:attendance/correct'):
            raise ValidationError("ليس لديك صلاحية تسجيل الغياب للموظفين.")
        if not can_user_access_object(actor, employee, 'manage'):
            raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")
        cls._assert_payroll_not_locked(employee, work_date)
        if LeaveRequest.objects.filter(
            employee=employee, status='approved', start_date__lte=work_date, end_date__gte=work_date
        ).exists():
            raise ValidationError("الموظف في إجازة معتمدة في هذا التاريخ ولا يمكن تسجيله غائباً.")
        rec, created = AttendanceRecord.objects.select_for_update().get_or_create(
            employee=employee,
            work_date=work_date,
            defaults={
                'schedule': cls.get_schedule_for_employee(employee),
                'status': 'absent',
                'is_manual_correction': True,
                'approved_by': actor,
                'notes': (notes or '').strip(),
            },
        )
        if not created:
            if rec.check_in_at:
                raise ValidationError("يوجد تسجيل حضور فعلي لهذا اليوم؛ استخدم تصحيح الحضور بدلاً من تسجيل الغياب.")
            rec.status = 'absent'
            rec.is_manual_correction = True
            rec.approved_by = actor
            rec.notes = (notes or '').strip() or rec.notes
            rec.save(update_fields=['status', 'is_manual_correction', 'approved_by', 'notes', 'updated_at'])
        AuditLogService.log(
            action_type='ATTENDANCE_MARKED_ABSENT',
            module='hr',
            actor=actor,
            record_id=rec.pk,
            record_name=str(rec),
            new_values={'employee': employee.employee_code, 'work_date': work_date.isoformat(), 'status': 'absent'},
            reason=(notes or '').strip(),
            description=f"تسجيل غياب الموظف {employee.full_name} بتاريخ {work_date}",
            request=request,
        )
        return rec

    @classmethod
    @transaction.atomic
    def delete_manual_record(cls, record: AttendanceRecord, *, actor, reason: str, request=None) -> dict:
        if not has_perm_or_admin(actor, 'hr:attendance/correct'):
            raise ValidationError("ليس لديك صلاحية حذف سجلات الحضور اليدوية.")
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
        emp_name = record.employee.full_name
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
        return record

    @classmethod
    def get_monthly_summary(cls, employee: Employee, year: int, month: int) -> dict:
        qs = AttendanceRecord.objects.filter(employee=employee, work_date__year=year, work_date__month=month)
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

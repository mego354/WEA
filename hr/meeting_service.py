"""
Meeting Scheduling & Participant Attendance Service.
Implements exact boundary conditions:
  - T_open  = start_dt - checkin_open_before_minutes
  - T_grace = start_dt + grace_minutes
  - T_close = start_dt + checkin_close_after_minutes (or end_dt if None)
  - Check-in in [T_open, T_grace] -> 'present' (late_minutes = 0)
  - Check-in in (T_grace, T_close] -> 'late' (late_minutes = ceil((t - start_dt) / 60))
  - After T_close -> 'absent' via deterministic lazy evaluation + cron management command
"""

import math
from datetime import date, datetime, time, timedelta
from typing import Dict, Iterable, Optional, Tuple

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from accounts.permissions import can_user_access_object, get_scoped_queryset, has_perm_or_admin
from accounts.services import AuditLogService
from hr.models import (
    CompanyBranch,
    Employee,
    HRSettings,
    LeaveRequest,
    Meeting,
    MeetingAttendance,
    MeetingAttendanceLog,
)
from master_data.gps_utils import (
    calculate_haversine_distance,
    evaluate_gps_integrity_signals,
    parse_optional_accuracy,
    validate_gps_coordinates,
)


def _emit_meeting_notification(event_code: str, target_obj, actor, title: str, body: str, dedupe_key: str = ''):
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


class MeetingService:
    @classmethod
    def get_window_bounds(cls, meeting: Meeting) -> Tuple[datetime, datetime, datetime, datetime]:
        """Returns aware (open_dt, start_dt, grace_dt, close_dt) in current timezone."""
        tz = timezone.get_current_timezone()
        start_dt = timezone.make_aware(datetime.combine(meeting.meeting_date, meeting.start_time), tz)
        end_dt = timezone.make_aware(datetime.combine(meeting.meeting_date, meeting.end_time), tz)
        open_dt = start_dt - timedelta(minutes=int(meeting.checkin_open_before_minutes or 0))
        grace_dt = start_dt + timedelta(minutes=int(meeting.grace_minutes or 0))
        if meeting.checkin_close_after_minutes is not None:
            close_dt = start_dt + timedelta(minutes=int(meeting.checkin_close_after_minutes))
        else:
            close_dt = end_dt
        return open_dt, start_dt, grace_dt, close_dt

    @classmethod
    def _next_meeting_number(cls, year: int) -> str:
        prefix = f"MTG-{year}-"
        last_val = Meeting.objects.select_for_update().filter(
            meeting_number__startswith=prefix
        ).aggregate(m=Max('meeting_number'))['m']
        seq = 1
        if last_val:
            try:
                seq = int(last_val.split('-')[-1]) + 1
            except (ValueError, IndexError):
                seq = Meeting.objects.filter(meeting_number__startswith=prefix).count() + 1
        return f"{prefix}{seq:04d}"

    @classmethod
    def _validate_location_config(cls, location_mode: str, branch: Optional[CompanyBranch], latitude, longitude):
        if location_mode == 'branch':
            if not branch or not branch.is_active:
                raise ValidationError("يجب اختيار فرع شركة نشط عند تفعيل وضع تحقق GPS حسب الفرع.")
        elif location_mode == 'custom_gps':
            validate_gps_coordinates(latitude, longitude)
        elif location_mode != 'no_gps':
            raise ValidationError("وضع التحقق الجغرافي غير صالح.")

    @classmethod
    @transaction.atomic
    def create_meeting(
        cls,
        *,
        title: str,
        meeting_date: date,
        start_time: time,
        end_time: time,
        participant_ids: Iterable[int],
        actor,
        description: str = '',
        grace_minutes: Optional[int] = None,
        checkin_open_before_minutes: Optional[int] = None,
        checkin_close_after_minutes: Optional[int] = None,
        location_mode: Optional[str] = None,
        branch: Optional[CompanyBranch] = None,
        location_name: str = '',
        latitude=None,
        longitude=None,
        gps_tolerance_meters: Optional[int] = None,
        area=None,
        request=None,
    ) -> Meeting:
        if not has_perm_or_admin(actor, 'hr:meetings/manage'):
            raise ValidationError("ليس لديك صلاحية إنشاء أو جدولة الاجتماعات.")
        title_clean = (title or '').strip()
        if not title_clean:
            raise ValidationError("عنوان الاجتماع مطلوب.")
        if end_time <= start_time:
            raise ValidationError("وقت نهاية الاجتماع يجب أن يكون بعد وقت البداية.")

        hr_cfg = HRSettings.get_settings()
        loc_mode = location_mode or hr_cfg.default_meeting_location_mode or 'branch'
        cls._validate_location_config(loc_mode, branch, latitude, longitude)

        lat_d, lng_d = (None, None)
        if loc_mode == 'custom_gps':
            lat_d, lng_d = validate_gps_coordinates(latitude, longitude)
        elif loc_mode == 'branch' and branch:
            lat_d, lng_d = branch.latitude, branch.longitude
            if area is None and branch.area_id:
                area = branch.area

        p_ids = [int(pid) for pid in participant_ids if str(pid).strip().isdigit()]
        if not p_ids:
            raise ValidationError("يجب اختيار مشارك واحد على الأقل للاجتماع.")

        # Enforce DataScope on participant selection!
        scoped_emps = get_scoped_queryset(
            Employee.objects.filter(employment_status__in=('active', 'on_leave')),
            actor,
            'employee',
            'view',
        )
        valid_emps = list(scoped_emps.filter(pk__in=p_ids))
        if len(valid_emps) != len(set(p_ids)):
            raise ValidationError("بعض الموظفين المختارين غير نشطين أو خارج نطاق الصلاحيات المصرح به.")

        mtg = Meeting.objects.create(
            meeting_number=cls._next_meeting_number(meeting_date.year),
            title=title_clean,
            description=(description or '').strip(),
            meeting_date=meeting_date,
            start_time=start_time,
            end_time=end_time,
            grace_minutes=int(grace_minutes if grace_minutes is not None else hr_cfg.default_meeting_grace_minutes),
            checkin_open_before_minutes=int(
                checkin_open_before_minutes
                if checkin_open_before_minutes is not None
                else hr_cfg.default_meeting_checkin_open_before_minutes
            ),
            checkin_close_after_minutes=checkin_close_after_minutes,
            location_mode=loc_mode,
            branch=branch if loc_mode == 'branch' else None,
            location_name=(location_name or (branch.name if branch else '')).strip(),
            latitude=lat_d,
            longitude=lng_d,
            gps_tolerance_meters=gps_tolerance_meters,
            status='scheduled',
            organizer=actor,
            area=area,
            created_by=actor,
        )

        # Auto-excuse employees on approved leave that day
        on_leave_ids = set(
            LeaveRequest.objects.filter(
                employee__in=valid_emps,
                status='approved',
                start_date__lte=meeting_date,
                end_date__gte=meeting_date,
            ).values_list('employee_id', flat=True)
        )
        MeetingAttendance.objects.bulk_create([
            MeetingAttendance(
                meeting=mtg,
                employee=emp,
                status='excused' if emp.pk in on_leave_ids else 'invited',
                notes='في إجازة معتمدة بتاريخ الاجتماع' if emp.pk in on_leave_ids else '',
            )
            for emp in valid_emps
        ])

        AuditLogService.log(
            action_type='MEETING_CREATED',
            module='hr',
            actor=actor,
            record_id=mtg.pk,
            record_name=mtg.meeting_number,
            new_values={'title': mtg.title, 'date': meeting_date.isoformat(), 'participants': len(valid_emps)},
            description=f"جدولة اجتماع {mtg.meeting_number}: {mtg.title} بتاريخ {meeting_date}",
            request=request,
        )
        _emit_meeting_notification(
            'hr.meeting_scheduled',
            mtg,
            actor,
            title=f"دعوة لاجتماع جديد: {mtg.title}",
            body=f"تمت دعوتك لاجتماع ({mtg.title}) بتاريخ {meeting_date} الساعة {start_time.strftime('%H:%M')}.",
            dedupe_key=f"hr.meeting_scheduled:{mtg.pk}",
        )
        return mtg

    @classmethod
    @transaction.atomic
    def update_meeting(
        cls,
        meeting: Meeting,
        *,
        actor,
        title: str,
        meeting_date: date,
        start_time: time,
        end_time: time,
        participant_ids: Optional[Iterable[int]] = None,
        description: str = '',
        grace_minutes: Optional[int] = None,
        checkin_open_before_minutes: Optional[int] = None,
        checkin_close_after_minutes: Optional[int] = None,
        location_mode: Optional[str] = None,
        branch: Optional[CompanyBranch] = None,
        location_name: str = '',
        latitude=None,
        longitude=None,
        gps_tolerance_meters: Optional[int] = None,
        request=None,
    ) -> Meeting:
        if not has_perm_or_admin(actor, 'hr:meetings/manage'):
            raise ValidationError("ليس لديك صلاحية تعديل الاجتماعات.")
        if not can_user_access_object(actor, meeting, 'manage'):
            raise ValidationError("الاجتماع خارج نطاق الصلاحيات الخاص بك.")

        mtg = Meeting.objects.select_for_update().get(pk=meeting.pk)
        if mtg.status == 'cancelled':
            raise ValidationError("لا يمكن تعديل اجتماع ملغى.")
        if end_time <= start_time:
            raise ValidationError("وقت نهاية الاجتماع يجب أن يكون بعد وقت البداية.")

        loc_mode = location_mode or mtg.location_mode
        cls._validate_location_config(loc_mode, branch, latitude, longitude)
        lat_d, lng_d = (None, None)
        if loc_mode == 'custom_gps':
            lat_d, lng_d = validate_gps_coordinates(latitude, longitude)
        elif loc_mode == 'branch' and branch:
            lat_d, lng_d = branch.latitude, branch.longitude

        rescheduled = (mtg.meeting_date != meeting_date or mtg.start_time != start_time or mtg.end_time != end_time)
        mtg.title = (title or mtg.title).strip()
        mtg.description = (description or '').strip()
        mtg.meeting_date = meeting_date
        mtg.start_time = start_time
        mtg.end_time = end_time
        if grace_minutes is not None:
            mtg.grace_minutes = int(grace_minutes)
        if checkin_open_before_minutes is not None:
            mtg.checkin_open_before_minutes = int(checkin_open_before_minutes)
        mtg.checkin_close_after_minutes = checkin_close_after_minutes
        mtg.location_mode = loc_mode
        mtg.branch = branch if loc_mode == 'branch' else None
        mtg.location_name = (location_name or (branch.name if branch else '')).strip()
        mtg.latitude = lat_d
        mtg.longitude = lng_d
        mtg.gps_tolerance_meters = gps_tolerance_meters
        if rescheduled:
            mtg.reminder_sent_at = None
            mtg.absences_finalized_at = None
            if mtg.status == 'completed':
                mtg.status = 'scheduled'
        mtg.save()

        # Sync participants if provided
        if participant_ids is not None:
            new_ids = {int(pid) for pid in participant_ids if str(pid).strip().isdigit()}
            if not new_ids:
                raise ValidationError("يجب الإبقاء على مشارك واحد على الأقل.")
            scoped_emps = get_scoped_queryset(Employee.objects.all(), actor, 'employee', 'view')
            valid_emps = {e.pk: e for e in scoped_emps.filter(pk__in=new_ids)}
            if len(valid_emps) != len(new_ids):
                raise ValidationError("بعض الموظفين المختارين خارج نطاق الصلاحيات المصرح به.")

            existing_att = {a.employee_id: a for a in mtg.attendances.select_for_update().all()}
            # Remove participants who haven't checked in
            for emp_id, att in existing_att.items():
                if emp_id not in new_ids:
                    if att.checked_in_at is not None:
                        raise ValidationError(f"لا يمكن حذف مشارك قام بتسجيل حضوره بالفعل ({att.employee.full_name}).")
                    att.delete()
            # Add new participants
            for emp_id, emp in valid_emps.items():
                if emp_id not in existing_att:
                    MeetingAttendance.objects.create(meeting=mtg, employee=emp, status='invited')

        AuditLogService.log(
            action_type='MEETING_UPDATED',
            module='hr',
            actor=actor,
            record_id=mtg.pk,
            record_name=mtg.meeting_number,
            new_values={'date': meeting_date.isoformat(), 'start_time': start_time.strftime('%H:%M')},
            description=f"تعديل بيانات الاجتماع {mtg.meeting_number}",
            request=request,
        )
        _emit_meeting_notification(
            'hr.meeting_updated',
            mtg,
            actor,
            title=f"تحديث موعد/بيانات اجتماع: {mtg.title}",
            body=f"تم تحديث اجتماع ({mtg.title}) ليصبح بتاريخ {meeting_date} الساعة {start_time.strftime('%H:%M')}.",
            dedupe_key=f"hr.meeting_updated:{mtg.pk}:{int(timezone.now().timestamp() // 60)}",
        )
        return mtg

    @classmethod
    @transaction.atomic
    def cancel_meeting(cls, meeting: Meeting, *, actor, reason: str = '', request=None) -> Meeting:
        if not has_perm_or_admin(actor, 'hr:meetings/manage'):
            raise ValidationError("ليس لديك صلاحية إلغاء الاجتماعات.")
        if not can_user_access_object(actor, meeting, 'manage'):
            raise ValidationError("الاجتماع خارج نطاق الصلاحيات الخاص بك.")
        mtg = Meeting.objects.select_for_update().get(pk=meeting.pk)
        if mtg.status == 'cancelled':
            raise ValidationError("الاجتماع ملغى بالفعل.")
        mtg.status = 'cancelled'
        mtg.cancelled_reason = (reason or '').strip()
        mtg.save(update_fields=['status', 'cancelled_reason', 'updated_at'])

        # Auto-void any unapplied automatic meeting penalties when the meeting is cancelled
        from hr.penalty_service import PenaltyEvaluationService
        PenaltyEvaluationService.void_auto_penalties_for_meeting(
            mtg, actor=actor, reason=f"إلغاء الاجتماع {mtg.meeting_number}", request=request
        )

        AuditLogService.log(
            action_type='MEETING_CANCELLED',
            module='hr',
            actor=actor,
            record_id=mtg.pk,
            record_name=mtg.meeting_number,
            reason=mtg.cancelled_reason,
            description=f"إلغاء الاجتماع {mtg.meeting_number}: {mtg.title}",
            request=request,
        )
        _emit_meeting_notification(
            'hr.meeting_cancelled',
            mtg,
            actor,
            title=f"تم إلغاء اجتماع: {mtg.title}",
            body=f"تم إلغاء اجتماع ({mtg.title}) المقرر بتاريخ {mtg.meeting_date}. السبب: {mtg.cancelled_reason or '—'}",
            dedupe_key=f"hr.meeting_cancelled:{mtg.pk}",
        )
        return mtg

    @classmethod
    @transaction.atomic
    def delete_unused_meeting(cls, meeting: Meeting, *, actor, reason: str = '', request=None) -> dict:
        if not has_perm_or_admin(actor, 'hr:meetings/manage'):
            raise ValidationError("ليس لديك صلاحية حذف الاجتماعات.")
        if not can_user_access_object(actor, meeting, 'manage'):
            raise ValidationError("الاجتماع خارج نطاق الصلاحيات الخاص بك.")
        mtg = Meeting.objects.select_for_update().get(pk=meeting.pk)
        if mtg.status == 'completed':
            raise ValidationError("لا يمكن حذف اجتماع مكتمل؛ يمكن فقط الاحتفاظ به في السجل التاريخي.")
        has_recorded_attendance = mtg.attendances.filter(
            Q(checked_in_at__isnull=False)
            | Q(status__in=('present', 'late', 'absent'))
            | Q(is_manual_override=True)
        ).exists()
        if has_recorded_attendance:
            raise ValidationError("لا يمكن حذف اجتماع تم تسجيل حضور أو تقييم مشاركين به؛ استخدم خيار إلغاء الاجتماع بدلاً من الحذف.")

        snapshot = {
            'id': mtg.pk,
            'meeting_number': mtg.meeting_number,
            'title': mtg.title,
            'meeting_date': mtg.meeting_date.isoformat(),
            'status': mtg.status,
            'participants_count': mtg.attendances.count(),
        }
        mtg_pk = mtg.pk
        mtg_num = mtg.meeting_number
        mtg_title = mtg.title
        mtg.delete()

        AuditLogService.log(
            action_type='MEETING_DELETED',
            module='hr',
            actor=actor,
            record_id=mtg_pk,
            record_name=mtg_num,
            previous_values=snapshot,
            reason=(reason or '').strip(),
            description=f"حذف اجتماع غير مستخدم {mtg_num}: {mtg_title}",
            request=request,
        )
        return snapshot

    @classmethod
    @transaction.atomic
    def check_in_participant(
        cls,
        *,
        meeting: Meeting,
        employee: Employee,
        actor,
        timestamp: Optional[datetime] = None,
        lat=None,
        lng=None,
        accuracy_m=None,
        client_telemetry: Optional[Dict] = None,
        request=None,
    ) -> MeetingAttendance:
        mtg = Meeting.objects.select_for_update().select_related('branch').get(pk=meeting.pk)
        if mtg.status == 'cancelled':
            raise ValidationError("لا يمكن تسجيل الحضور في اجتماع ملغى.")

        att = MeetingAttendance.objects.select_for_update().filter(meeting=mtg, employee=employee).first()
        if not att:
            raise ValidationError("أنت غير مسجل ضمن قائمة المدعوين لهذا الاجتماع.")
        if att.checked_in_at is not None or att.status in ('present', 'late'):
            raise ValidationError("تم تسجيل حضورك لهذا الاجتماع بالفعل.")

        now_ts = timestamp or timezone.now()
        open_dt, start_dt, grace_dt, close_dt = cls.get_window_bounds(mtg)

        if now_ts < open_dt:
            raise ValidationError(
                f"نافذة تسجيل الحضور لم تفتح بعد (تبدأ الساعة {timezone.localtime(open_dt).strftime('%H:%M')})."
            )
        if now_ts > close_dt:
            raise ValidationError("انتهت نافذة تسجيل الحضور لهذا الاجتماع. يرجى التواصل مع منظم الاجتماع.")

        # GPS validation according to meeting.location_mode
        hr_cfg = HRSettings.get_settings()
        lat_d, lng_d, dist_m, acc_val = (None, None, None, parse_optional_accuracy(accuracy_m))
        ver_status = 'unverified'
        integrity = {'status': 'undetermined', 'signals': []}

        if mtg.location_mode in ('branch', 'custom_gps'):
            if lat in (None, '') or lng in (None, ''):
                raise ValidationError("يتطلب هذا الاجتماع تحديد الموقع الجغرافي GPS لتسجيل الحضور.")
            lat_d, lng_d = validate_gps_coordinates(lat, lng)
            target_lat = mtg.branch.latitude if (mtg.location_mode == 'branch' and mtg.branch) else mtg.latitude
            target_lng = mtg.branch.longitude if (mtg.location_mode == 'branch' and mtg.branch) else mtg.longitude
            tol = (
                mtg.gps_tolerance_meters
                or (mtg.branch.get_effective_tolerance(hr_cfg) if (mtg.location_mode == 'branch' and mtg.branch) else None)
                or int(hr_cfg.default_attendance_gps_tolerance_m or 150)
            )
            dist_m = calculate_haversine_distance(lat_d, lng_d, target_lat, target_lng)
            integrity = evaluate_gps_integrity_signals(lat_d, lng_d, accuracy_m=acc_val, client_telemetry=client_telemetry, now=now_ts)
            if dist_m is None or dist_m > tol:
                raise ValidationError(
                    f"أنت خارج النطاق الجغرافي للاجتماع (المسافة الحالية {dist_m:.0f}م والحد المسموح {tol}م)."
                    if dist_m is not None
                    else "تعذر حساب المسافة لموقع الاجتماع."
                )
            ver_status = 'verified'
        else:
            ver_status = 'exempt'

        # Exact boundary rule: <= grace_dt is 'present', > grace_dt is 'late'
        if now_ts <= grace_dt:
            att.status = 'present'
            att.late_minutes = 0
        else:
            att.status = 'late'
            att.late_minutes = max(1, int(math.ceil((now_ts - start_dt).total_seconds() / 60.0)))

        att.checked_in_at = now_ts
        att.latitude = lat_d
        att.longitude = lng_d
        att.accuracy_m = acc_val
        att.distance_m = round(dist_m, 1) if dist_m is not None else None
        att.gps_verification_status = ver_status
        att.gps_integrity_status = integrity['status']
        att.gps_suspicion_signals = integrity['signals']
        att.save()

        if mtg.status == 'scheduled':
            mtg.status = 'in_progress'
            mtg.save(update_fields=['status', 'updated_at'])

        AuditLogService.log(
            action_type='MEETING_CHECKIN',
            module='hr',
            actor=actor,
            record_id=att.pk,
            record_name=f"{mtg.meeting_number}:{employee.employee_code}",
            new_values={'status': att.status, 'late_minutes': att.late_minutes},
            description=f"تسجيل حضور اجتماع {mtg.meeting_number} للموظف {employee.full_name} ({att.get_status_display()})",
            request=request,
        )
        if att.status == 'late' and att.late_minutes > 0:
            from hr.penalty_service import PenaltyEvaluationService
            PenaltyEvaluationService.evaluate_meeting_lateness(att, actor=actor, request=request)
        return att

    @classmethod
    @transaction.atomic
    def override_attendance(
        cls,
        att: MeetingAttendance,
        *,
        new_status: str,
        reason: str,
        actor,
        request=None,
    ) -> MeetingAttendance:
        if not has_perm_or_admin(actor, 'hr:meetings/override'):
            raise ValidationError("ليس لديك صلاحية تعديل حالة حضور الاجتماعات.")
        if not can_user_access_object(actor, att.meeting, 'manage'):
            raise ValidationError("الاجتماع خارج نطاق الصلاحيات الخاص بك.")
        valid_statuses = {k for k, _ in MeetingAttendance.STATUS_CHOICES}
        if new_status not in valid_statuses:
            raise ValidationError("حالة الحضور المختارة غير صالحة.")
        reason_clean = (reason or '').strip()
        if not reason_clean:
            raise ValidationError("يجب إدخال سبب تعديل حالة حضور الاجتماع.")

        att = MeetingAttendance.objects.select_for_update().select_related('meeting', 'employee').get(pk=att.pk)
        prev_status = att.status
        att.status = new_status
        att.is_manual_override = True
        att.override_reason = reason_clean
        att.override_by = actor
        att.save(update_fields=['status', 'is_manual_override', 'override_reason', 'override_by', 'updated_at'])

        MeetingAttendanceLog.objects.create(
            meeting_attendance=att,
            actor=actor,
            previous_status=prev_status,
            new_status=new_status,
            reason=reason_clean,
        )
        AuditLogService.log(
            action_type='MEETING_ATTENDANCE_OVERRIDDEN',
            module='hr',
            actor=actor,
            record_id=att.pk,
            record_name=f"{att.meeting.meeting_number}:{att.employee.employee_code}",
            previous_values={'status': prev_status},
            new_values={'status': new_status},
            reason=reason_clean,
            description=f"تعديل حالة حضور {att.employee.full_name} في اجتماع {att.meeting.meeting_number} من {prev_status} إلى {new_status}",
            request=request,
        )
        from hr.penalty_service import PenaltyEvaluationService
        if new_status in ('present', 'excused', 'invited'):
            PenaltyEvaluationService.void_auto_penalties_for_meeting_attendance(
                att, actor=actor, reason=f"تعديل حضور الاجتماع إلى ({att.get_status_display()}): {reason_clean}", request=request
            )
        elif new_status == 'absent':
            PenaltyEvaluationService.void_auto_penalties_for_meeting_attendance(
                att, categories=('meeting_late',), actor=actor, reason=reason_clean, request=request
            )
            PenaltyEvaluationService.evaluate_meeting_absence(att, actor=actor, request=request)
        elif new_status == 'late':
            PenaltyEvaluationService.void_auto_penalties_for_meeting_attendance(
                att, categories=('meeting_absence',), actor=actor, reason=reason_clean, request=request
            )
            PenaltyEvaluationService.evaluate_meeting_lateness(att, actor=actor, request=request)
        return att

    @classmethod
    @transaction.atomic
    def finalize_elapsed_meetings(cls, now: Optional[datetime] = None) -> Dict[str, int]:
        """
        Idempotent finalizer: transitions any 'invited' participant to 'absent' once
        now > close_dt, marks the meeting 'completed', and emits deduplicated 'hr.meeting_absent' notifications.
        Safe to run lazily on page views AND via cron (`finalize_meeting_attendance`).
        """
        now_ts = now or timezone.now()
        today = timezone.localdate(now_ts)
        candidates = Meeting.objects.select_for_update().filter(
            status__in=('scheduled', 'in_progress'),
            absences_finalized_at__isnull=True,
            meeting_date__lte=today,
        )
        finalized_meetings = 0
        marked_absent = 0
        for mtg in candidates:
            _, _, _, close_dt = cls.get_window_bounds(mtg)
            if now_ts <= close_dt:
                continue
            invited_list = list(
                MeetingAttendance.objects.select_for_update()
                .select_related('employee', 'meeting')
                .filter(meeting=mtg, status='invited')
            )
            for att in invited_list:
                att.status = 'absent'
                att.save(update_fields=['status', 'updated_at'])
                marked_absent += 1
                _emit_meeting_notification(
                    'hr.meeting_absent',
                    att,
                    actor=None,
                    title=f"تسجيل غياب عن اجتماع: {mtg.title}",
                    body=f"تم تسجيل غياب {att.employee.full_name} عن اجتماع ({mtg.title}) بتاريخ {mtg.meeting_date}.",
                    dedupe_key=f"hr.meeting_absent:{mtg.pk}:{att.employee_id}",
                )
                from hr.penalty_service import PenaltyEvaluationService
                PenaltyEvaluationService.evaluate_meeting_absence(att, actor=None)
            mtg.status = 'completed'
            mtg.absences_finalized_at = now_ts
            mtg.save(update_fields=['status', 'absences_finalized_at', 'updated_at'])
            finalized_meetings += 1
        return {'finalized_meetings': finalized_meetings, 'marked_absent': marked_absent}

    @classmethod
    @transaction.atomic
    def send_due_reminders(cls, now: Optional[datetime] = None) -> int:
        """
        Idempotent reminder dispatcher: sends deduplicated 'hr.meeting_reminder' notifications
        when a scheduled meeting is within `HRSettings.default_meeting_reminder_minutes` of start_time.
        """
        now_ts = now or timezone.now()
        hr_cfg = HRSettings.get_settings()
        lead_min = int(hr_cfg.default_meeting_reminder_minutes or 15)
        today = timezone.localdate(now_ts)

        candidates = Meeting.objects.select_for_update().filter(
            status='scheduled',
            reminder_sent_at__isnull=True,
            meeting_date__gte=today,
            meeting_date__lte=today + timedelta(days=1),
        )
        sent_count = 0
        for mtg in candidates:
            _, start_dt, _, _ = cls.get_window_bounds(mtg)
            delta_min = (start_dt - now_ts).total_seconds() / 60.0
            if 0 < delta_min <= lead_min:
                _emit_meeting_notification(
                    'hr.meeting_reminder',
                    mtg,
                    actor=None,
                    title=f"تذكير بقرب موعد اجتماع: {mtg.title}",
                    body=f"يبدأ اجتماع ({mtg.title}) الساعة {mtg.start_time.strftime('%H:%M')} (بعد {int(round(delta_min))} دقيقة).",
                    dedupe_key=f"hr.meeting_reminder:{mtg.pk}",
                )
                mtg.reminder_sent_at = now_ts
                mtg.save(update_fields=['reminder_sent_at', 'updated_at'])
                sent_count += 1
        return sent_count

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
from master_data.formatting import get_currency_symbol as _curr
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
    evaluate_gps_accuracy,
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
    def get_window_bounds(cls, meeting: Meeting, hr_cfg: Optional[HRSettings] = None) -> Tuple[datetime, datetime, datetime, datetime]:
        """Returns aware (open_dt, start_dt, grace_dt, close_dt) in current timezone."""
        if hr_cfg is None:
            hr_cfg = HRSettings.get_settings()
        tz = timezone.get_current_timezone()
        start_dt = timezone.make_aware(datetime.combine(meeting.meeting_date, meeting.start_time), tz)
        end_dt = timezone.make_aware(datetime.combine(meeting.meeting_date, meeting.end_time), tz)
        open_dt = start_dt - timedelta(minutes=int(meeting.checkin_open_before_minutes or 0))
        grace_dt = start_dt + timedelta(minutes=int(meeting.grace_minutes or 0))
        if getattr(hr_cfg, 'meeting_allow_checkin_full_duration', True):
            close_dt = end_dt
        elif meeting.checkin_close_after_minutes is not None:
            close_dt = min(end_dt, start_dt + timedelta(minutes=int(meeting.checkin_close_after_minutes)))
        elif getattr(hr_cfg, 'default_meeting_checkin_close_after_minutes', None) is not None:
            close_dt = min(end_dt, start_dt + timedelta(minutes=int(hr_cfg.default_meeting_checkin_close_after_minutes)))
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

        # Auto-excuse employees on FULL-DAY approved leave that day (half-day leaves do NOT auto-excuse)
        on_leave_ids = set(
            LeaveRequest.objects.filter(
                employee__in=valid_emps,
                status='approved',
                is_half_day=False,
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
            # Add new participants (auto-excuse employees on FULL-DAY approved leave, matching create_meeting)
            new_emp_objs = [emp for emp_id, emp in valid_emps.items() if emp_id not in existing_att]
            if new_emp_objs:
                on_leave_ids = set(
                    LeaveRequest.objects.filter(
                        employee__in=new_emp_objs,
                        status='approved',
                        is_half_day=False,
                        start_date__lte=meeting_date,
                        end_date__gte=meeting_date,
                    ).values_list('employee_id', flat=True)
                )
                for emp in new_emp_objs:
                    is_exc = emp.pk in on_leave_ids
                    MeetingAttendance.objects.create(
                        meeting=mtg,
                        employee=emp,
                        status='excused' if is_exc else 'invited',
                        notes='في إجازة معتمدة بتاريخ الاجتماع' if is_exc else '',
                    )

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
        reason_clean = (reason or '').strip()
        if not reason_clean:
            raise ValidationError("يجب إدخال سبب إلغاء الاجتماع.")
        mtg.status = 'cancelled'
        mtg.cancelled_reason = reason_clean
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
    def get_effective_gps_config(cls, meeting: Meeting) -> Dict:
        hr_cfg = HRSettings.get_settings()
        gps_required = meeting.location_mode in ('branch', 'custom_gps')
        if meeting.location_mode == 'branch' and meeting.branch:
            target_name = meeting.branch.name
            target_lat, target_lng = meeting.branch.latitude, meeting.branch.longitude
            tol = int(meeting.gps_tolerance_meters or meeting.branch.get_effective_tolerance(hr_cfg))
        elif meeting.location_mode == 'custom_gps':
            target_name = meeting.location_name or 'موقع الاجتماع المخصص'
            target_lat, target_lng = meeting.latitude, meeting.longitude
            tol = int(meeting.gps_tolerance_meters or hr_cfg.default_attendance_gps_tolerance_m or 150)
        else:
            target_name = meeting.location_name or 'بدون تحقق GPS'
            target_lat, target_lng = (None, None)
            tol = None
        return {
            'gps_required': gps_required,
            'target_location_name': target_name,
            'target_lat': target_lat,
            'target_lng': target_lng,
            'allowed_radius_m': tol,
        }

    @classmethod
    def get_participant_checkin_state(
        cls,
        meeting: Meeting,
        user,
        *,
        my_att: Optional[MeetingAttendance] = None,
        now_ts: Optional[datetime] = None,
    ) -> Dict:
        """
        Deterministic backend state evaluator for meeting self check-in.
        Always produces a clear state + Arabic explanation so prescheduled/future/closed/excused
        meetings never silently hide the attendance card.
        """
        now_ts = now_ts or timezone.now()
        hr_cfg = HRSettings.get_settings()
        open_dt, start_dt, grace_dt, close_dt = cls.get_window_bounds(meeting, hr_cfg=hr_cfg)
        gps_cfg = cls.get_effective_gps_config(meeting)
        can_perm = has_perm_or_admin(user, 'hr:meetings/checkin')
        can_bypass = has_perm_or_admin(user, 'hr:attendance/bypass_gps')
        my_emp = getattr(user, 'employee_profile', None)

        if my_att is None and my_emp is not None:
            my_att = MeetingAttendance.objects.select_related('override_by').filter(
                meeting=meeting, employee=my_emp
            ).first()

        base = {
            'open_dt': open_dt,
            'start_dt': start_dt,
            'grace_dt': grace_dt,
            'close_dt': close_dt,
            'grace_minutes': int(meeting.grace_minutes or 0),
            'full_duration_enabled': bool(getattr(hr_cfg, 'meeting_allow_checkin_full_duration', True)),
            'auto_penalties_enabled': bool(getattr(hr_cfg, 'auto_penalties_enabled', False)),
            'expected_status': None,
            'expected_late_minutes': 0,
            'expected_penalty_preview': None,
            'gps_required': gps_cfg['gps_required'],
            'target_location_name': gps_cfg['target_location_name'],
            'allowed_radius_m': gps_cfg['allowed_radius_m'],
            'can_bypass_gps': can_bypass,
            'my_att': my_att,
            'retry_eligible': False,
        }

        if not my_emp:
            return {
                **base,
                'state_code': 'no_employee_profile',
                'can_submit': False,
                'button_visible': False,
                'status_label_ar': 'غير مرتبط بملف موظف',
                'reason_ar': 'حسابك غير مرتبط بملف موظف لتسجيل حضور الاجتماعات.',
            }

        if not my_att:
            return {
                **base,
                'state_code': 'not_invited',
                'can_submit': False,
                'button_visible': False,
                'status_label_ar': 'لست ضمن المدعوين',
                'reason_ar': 'أنت تشاهد هذا الاجتماع بصلاحية الإشراف/التنظيم ولست مسجلاً ضمن قائمة المشاركين المدعوين.',
            }

        if meeting.status == 'cancelled':
            return {
                **base,
                'state_code': 'cancelled',
                'can_submit': False,
                'button_visible': False,
                'status_label_ar': 'اجتماع ملغى',
                'reason_ar': f"تم إلغاء هذا الاجتماع{f' — السبب: {meeting.cancelled_reason}' if meeting.cancelled_reason else ''}.",
            }

        if my_att.checked_in_at is not None or my_att.status in ('present', 'late'):
            t_str = timezone.localtime(my_att.checked_in_at).strftime('%H:%M') if my_att.checked_in_at else '—'
            return {
                **base,
                'state_code': 'already_checked_in',
                'can_submit': False,
                'button_visible': False,
                'status_label_ar': f"تم تسجيل حضورك ({my_att.get_status_display()})",
                'reason_ar': f"تم تسجيل حضورك الساعة {t_str}" + (f" (تأخير {my_att.late_minutes} دقيقة)" if my_att.late_minutes else ''),
            }

        if my_att.status == 'excused':
            reason_txt = my_att.override_reason or my_att.notes or 'معفى من حضور هذا الاجتماع.'
            return {
                **base,
                'state_code': 'excused',
                'can_submit': False,
                'button_visible': False,
                'status_label_ar': 'غائب بعذر',
                'reason_ar': reason_txt,
            }

        if my_att.status == 'absent' and my_att.is_manual_override:
            reason_txt = my_att.override_reason or 'تم تسجيل الحالة كغائب بواسطة المسؤول.'
            return {
                **base,
                'state_code': 'overridden_absent',
                'can_submit': False,
                'button_visible': False,
                'status_label_ar': 'تم تعديل الحالة إلى غائب',
                'reason_ar': reason_txt,
            }

        if not can_perm:
            return {
                **base,
                'state_code': 'no_permission',
                'can_submit': False,
                'button_visible': False,
                'status_label_ar': 'بدون صلاحية تسجيل',
                'reason_ar': 'حسابك لا يملك صلاحية تسجيل حضور الاجتماعات (hr:meetings/checkin).',
            }

        if now_ts < open_dt:
            open_local = timezone.localtime(open_dt)
            open_fmt = open_local.strftime('%Y-%m-%d الساعة %H:%M') if open_local.date() != timezone.localdate(now_ts) else f"الساعة {open_local.strftime('%H:%M')}"
            return {
                **base,
                'state_code': 'before_window',
                'can_submit': False,
                'button_visible': True,
                'status_label_ar': 'لم تفتح نافذة التسجيل بعد',
                'reason_ar': f"تفتح نافذة تسجيل الحضور في {open_fmt} (قبل الموعد بـ {meeting.checkin_open_before_minutes} دقيقة).",
            }

        if now_ts > close_dt or meeting.status == 'completed':
            close_local = timezone.localtime(close_dt).strftime('%H:%M')
            return {
                **base,
                'state_code': 'window_closed',
                'can_submit': False,
                'button_visible': True,
                'status_label_ar': 'انتهت نافذة التسجيل',
                'reason_ar': f"انتهت نافذة تسجيل الحضور الساعة {close_local}. يرجى التواصل مع منظم الاجتماع.",
            }

        close_str = timezone.localtime(close_dt).strftime('%H:%M')
        grace_str = timezone.localtime(grace_dt).strftime('%H:%M')
        from hr.attendance_service import AttendanceService
        expected_late_min = AttendanceService.compute_late_minutes(
            actual_dt=now_ts, start_dt=start_dt, grace_dt=grace_dt, hr_cfg=hr_cfg
        )
        if expected_late_min > 0:
            from hr.penalty_service import PenaltyEvaluationService
            pen_preview = PenaltyEvaluationService.preview_lateness_penalty(
                employee=my_emp,
                category='meeting_late',
                eff_date=meeting.meeting_date,
                late_minutes=expected_late_min,
                hr_cfg=hr_cfg,
            )
            pen_txt = ''
            if pen_preview:
                if pen_preview['is_warning']:
                    pen_txt = f" — قاعدة الجزاء: إنذار ({pen_preview['rule_name']})."
                else:
                    pen_txt = f" — الجزاء التلقائي المتوقع: {pen_preview['amount']:,.2f} {_curr()} ({pen_preview['rule_name']})."
            return {
                **base,
                'state_code': 'ready',
                'can_submit': True,
                'button_visible': True,
                'expected_status': 'late',
                'expected_late_minutes': expected_late_min,
                'expected_penalty_preview': pen_preview,
                'status_label_ar': f'نافذة التسجيل مفتوحة (متأخر {expected_late_min} د)',
                'reason_ar': (
                    f"الاجتماع متاح للتسجيل حتى الساعة {close_str}. انتهت فترة السماح ({grace_str}) — "
                    f"سيُسجَّل حضورك كـ (متأخر {expected_late_min} دقيقة){pen_txt}"
                ),
                'retry_eligible': True,
            }

        return {
            **base,
            'state_code': 'ready',
            'can_submit': True,
            'button_visible': True,
            'expected_status': 'present',
            'expected_late_minutes': 0,
            'expected_penalty_preview': None,
            'status_label_ar': 'نافذة التسجيل مفتوحة الآن (داخل فترة السماح)',
            'reason_ar': f"التسجيل متاح طوال الاجتماع حتى {close_str} — الحضور قبل {grace_str} يُسجَّل (حاضر في الموعد) بدون جزاء.",
            'retry_eligible': True,
        }

    @classmethod
    def evaluate_meeting_gps_preview(
        cls,
        *,
        meeting: Meeting,
        employee: Employee,
        actor,
        lat=None,
        lng=None,
        accuracy_m=None,
    ) -> Dict:
        """
        Server-side informational GPS preview for meeting check-in.
        Never exposes raw meeting/branch coordinates; authoritative validation still runs on check-in POST.
        """
        gps_cfg = cls.get_effective_gps_config(meeting)
        acc_val = parse_optional_accuracy(accuracy_m)
        acc_level, acc_msg = evaluate_gps_accuracy(acc_val)
        can_bypass = bool(actor and has_perm_or_admin(actor, 'hr:attendance/bypass_gps'))

        if not gps_cfg['gps_required']:
            return {
                'ok': True,
                'gps_required': False,
                'target_location_name': gps_cfg['target_location_name'],
                'allowed_radius_m': None,
                'current_distance_m': None,
                'excess_distance_m': 0,
                'within_radius': True,
                'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
                'accuracy_status': acc_level,
                'accuracy_message': acc_msg,
                'eligible': True,
                'failure_code': '',
                'status_message_ar': 'هذا الاجتماع لا يتطلب التحقق الجغرافي GPS — يمكنك تسجيل الحضور مباشرة.',
                'can_bypass_gps': can_bypass,
                'can_request_exception': False,
            }

        tol = gps_cfg['allowed_radius_m']
        target_name = gps_cfg['target_location_name']

        if lat in (None, '') or lng in (None, ''):
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': target_name,
                'allowed_radius_m': tol,
                'current_distance_m': None,
                'excess_distance_m': None,
                'within_radius': False,
                'accuracy_m': None,
                'accuracy_status': 'unknown',
                'accuracy_message': '',
                'eligible': False,
                'failure_code': 'gps_denied',
                'status_message_ar': 'يتطلب هذا الاجتماع تحديد الموقع الجغرافي GPS. يرجى تفعيل الموقع وإعادة المحاولة.',
                'can_bypass_gps': can_bypass,
                'can_request_exception': False,
            }

        try:
            lat_d, lng_d = validate_gps_coordinates(lat, lng)
        except ValidationError as exc:
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': target_name,
                'allowed_radius_m': tol,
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
                'can_request_exception': False,
            }

        dist_m = calculate_haversine_distance(lat_d, lng_d, gps_cfg['target_lat'], gps_cfg['target_lng'])
        if dist_m is not None:
            dist_round = int(round(dist_m)) if dist_m <= 1000 else int(round(dist_m / 10.0) * 10)
        else:
            dist_round = None
        within_radius = bool(dist_m is not None and tol is not None and dist_m <= tol)
        excess = max(0, int(round(dist_m - tol))) if (dist_m is not None and tol is not None and dist_m > tol) else 0

        if acc_level == 'poor':
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': target_name,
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
                'can_request_exception': False,
            }

        if not within_radius:
            return {
                'ok': True,
                'gps_required': True,
                'target_location_name': target_name,
                'allowed_radius_m': tol,
                'current_distance_m': dist_round,
                'excess_distance_m': excess,
                'within_radius': False,
                'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
                'accuracy_status': acc_level,
                'accuracy_message': acc_msg,
                'eligible': False,
                'failure_code': 'outside_radius',
                'status_message_ar': f"خارج النطاق المسموح — تحتاج للاقتراب {excess} متر للدخول في نطاق ({target_name}).",
                'can_bypass_gps': can_bypass,
                'can_request_exception': False,
            }

        return {
            'ok': True,
            'gps_required': True,
            'target_location_name': target_name,
            'allowed_radius_m': tol,
            'current_distance_m': dist_round,
            'excess_distance_m': 0,
            'within_radius': True,
            'accuracy_m': round(acc_val, 1) if acc_val is not None else None,
            'accuracy_status': acc_level,
            'accuracy_message': acc_msg,
            'eligible': True,
            'failure_code': '',
            'status_message_ar': f"داخل النطاق المسموح ({target_name}) — جاهز لتسجيل الحضور.",
            'can_bypass_gps': can_bypass,
            'can_request_exception': False,
        }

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
        force_bypass: bool = False,
        bypass_reason: str = '',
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
        if att.status == 'excused':
            raise ValidationError(f"أنت مسجل كغائب بعذر لهذا الاجتماع ({att.override_reason or att.notes or 'معفى'}).")
        if att.status == 'absent' and att.is_manual_override:
            raise ValidationError(f"تم تعديل حالة حضورك يدوياً إلى غائب ({att.override_reason or 'بقرار إداري'}).")

        now_ts = timestamp or timezone.now()
        hr_cfg = HRSettings.get_settings()
        open_dt, start_dt, grace_dt, close_dt = cls.get_window_bounds(mtg, hr_cfg=hr_cfg)

        if now_ts < open_dt:
            raise ValidationError(
                f"نافذة تسجيل الحضور لم تفتح بعد (تبدأ الساعة {timezone.localtime(open_dt).strftime('%H:%M')})."
            )
        if now_ts > close_dt or mtg.status == 'completed':
            raise ValidationError("انتهت نافذة تسجيل الحضور لهذا الاجتماع. يرجى التواصل مع منظم الاجتماع.")

        # GPS validation according to meeting.location_mode (reusing accuracy + hr:attendance/bypass_gps)
        lat_d, lng_d, dist_m, acc_val = (None, None, None, parse_optional_accuracy(accuracy_m))
        ver_status = 'unverified'
        integrity = {'status': 'undetermined', 'signals': []}
        bypass_note = ''

        def _handle_meeting_gps_failure(fail_code: str, fail_msg: str):
            nonlocal ver_status, bypass_note
            if force_bypass and actor and has_perm_or_admin(actor, 'hr:attendance/bypass_gps'):
                reason_clean = (bypass_reason or '').strip()
                # Decision 5: Meeting GPS bypass ALWAYS requires a mandatory reason regardless of HRSettings.
                if not reason_clean:
                    raise ValidationError("يجب إدخال سبب تجاوز تحقق الموقع GPS لحضور الاجتماع.")
                ver_status = 'bypassed'
                bypass_note = f"تجاوز GPS ({fail_code}): {reason_clean}"
                AuditLogService.log(
                    action_type='MEETING_GPS_BYPASSED',
                    module='hr',
                    actor=actor,
                    record_id=mtg.pk,
                    record_name=mtg.meeting_number,
                    new_values={
                        'employee_id': employee.pk,
                        'failure_code': fail_code,
                        'distance_m': round(dist_m, 1) if dist_m is not None else None,
                    },
                    reason=reason_clean,
                    description=f"تجاوز تحقق GPS لحضور الاجتماع {mtg.meeting_number} للموظف {employee.full_name}: {fail_msg}",
                    request=request,
                )
                return
            raise ValidationError(fail_msg)

        if mtg.location_mode in ('branch', 'custom_gps'):
            has_coords = lat not in (None, '') and lng not in (None, '')
            if not has_coords:
                _handle_meeting_gps_failure(
                    'gps_denied',
                    "يتطلب هذا الاجتماع تحديد الموقع الجغرافي GPS لتسجيل الحضور.",
                )
            else:
                try:
                    lat_d, lng_d = validate_gps_coordinates(lat, lng)
                except ValidationError as exc:
                    _handle_meeting_gps_failure('gps_error', exc.messages[0])
                if ver_status != 'bypassed':
                    gps_cfg = cls.get_effective_gps_config(mtg)
                    tol = gps_cfg['allowed_radius_m']
                    dist_m = calculate_haversine_distance(lat_d, lng_d, gps_cfg['target_lat'], gps_cfg['target_lng'])
                    acc_level, acc_msg = evaluate_gps_accuracy(acc_val)
                    integrity = evaluate_gps_integrity_signals(
                        lat_d, lng_d, accuracy_m=acc_val, client_telemetry=client_telemetry, now=now_ts
                    )
                    if acc_level == 'poor':
                        _handle_meeting_gps_failure(
                            'poor_accuracy',
                            acc_msg or "دقة إشارة GPS ضعيفة جداً؛ يرجى الانتقال لمكان مفتوح وإعادة المحاولة.",
                        )
                    elif dist_m is None or dist_m > tol:
                        excess = max(0, int(round(dist_m - tol))) if dist_m is not None else 0
                        _handle_meeting_gps_failure(
                            'outside_radius',
                            (
                                f"أنت خارج النطاق الجغرافي للاجتماع (المسافة الحالية {dist_m:.0f}م والحد المسموح {tol}م — تحتاج للاقتراب {excess}م)."
                                if dist_m is not None
                                else "تعذر حساب المسافة لموقع الاجتماع."
                            ),
                        )
                    else:
                        ver_status = 'verified'
        else:
            ver_status = 'exempt'

        # Exact boundary rule: <= grace_dt is 'present', > grace_dt is 'late' (calc mode from HRSettings)
        from hr.attendance_service import AttendanceService
        late_min = AttendanceService.compute_late_minutes(
            actual_dt=now_ts, start_dt=start_dt, grace_dt=grace_dt, hr_cfg=hr_cfg
        )
        if late_min <= 0:
            att.status = 'present'
            att.late_minutes = 0
        else:
            att.status = 'late'
            att.late_minutes = late_min

        att.checked_in_at = now_ts
        att.latitude = lat_d
        att.longitude = lng_d
        att.accuracy_m = acc_val
        att.distance_m = round(dist_m, 1) if dist_m is not None else None
        att.gps_verification_status = ver_status
        att.gps_integrity_status = integrity['status']
        att.gps_suspicion_signals = integrity['signals']
        if bypass_note:
            att.notes = f"{att.notes}\n{bypass_note}".strip() if att.notes else bypass_note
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

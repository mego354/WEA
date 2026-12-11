from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from accounts.services import AuditLogService
from hr.models import (
    AttendanceCorrectionLog,
    AttendanceRecord,
    Employee,
    LeaveRequest,
    WorkSchedule,
)
from hr.services import HRSeedService


class AttendanceService:
    """
    Approved Q6: Full daily check-in/check-out attendance for office and field employees.
    Never infers attendance from activities.Visit unless explicitly configured.
    """

    @classmethod
    def get_schedule_for_employee(cls, employee: Employee) -> WorkSchedule:
        HRSeedService.ensure_defaults()
        if employee.work_schedule_id and employee.work_schedule.is_active:
            return employee.work_schedule
        return WorkSchedule.objects.filter(is_default=True, is_active=True).first() or WorkSchedule.objects.filter(is_active=True).first()

    @classmethod
    def _compute_metrics(cls, record: AttendanceRecord):
        schedule = record.schedule or cls.get_schedule_for_employee(record.employee)
        if not record.check_in_at:
            return

        tz = timezone.get_current_timezone()
        ci_local = timezone.localtime(record.check_in_at, tz)
        sched_start = timezone.make_aware(datetime.combine(record.work_date, schedule.start_time), tz)
        sched_end = timezone.make_aware(datetime.combine(record.work_date, schedule.end_time), tz)

        late_sec = (ci_local - sched_start).total_seconds()
        late_min = max(0, int(late_sec // 60))
        record.late_minutes = late_min if late_min > schedule.grace_minutes else 0

        if record.check_out_at:
            co_local = timezone.localtime(record.check_out_at, tz)
            if co_local < ci_local:
                raise ValidationError("وقت الانصراف لا يمكن أن يكون قبل وقت الحضور.")
            worked_min = int((co_local - ci_local).total_seconds() // 60)
            record.worked_minutes = max(0, worked_min)

            early_sec = (sched_end - co_local).total_seconds()
            early_min = max(0, int(early_sec // 60))
            record.early_departure_minutes = early_min if early_min > schedule.early_departure_grace_minutes else 0

            std_min = int(schedule.standard_work_hours * 60)
            record.overtime_minutes = max(0, worked_min - std_min)

            min_half_min = int(schedule.min_half_day_hours * 60)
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
        notes: str = '',
    ) -> AttendanceRecord:
        if employee.employment_status in ('dismissed', 'resigned'):
            raise ValidationError("لا يمكن تسجيل حضور لموظف منتهي خدمته.")
        w_date = work_date or timezone.localdate()
        now_ts = timestamp or timezone.now()
        schedule = cls.get_schedule_for_employee(employee)

        if schedule.require_gps and (lat is None or lng is None):
            raise ValidationError("جدول العمل يتطلب تحديد موقع GPS عند تسجيل الحضور.")

        existing = AttendanceRecord.objects.select_for_update().filter(employee=employee, work_date=w_date).first()
        if existing and existing.check_in_at is not None:
            raise ValidationError(f"تم تسجيل الحضور بالفعل للموظف {employee.full_name} بتاريخ {w_date}.")

        if existing:
            rec = existing
            rec.check_in_at = now_ts
            rec.check_in_lat = lat
            rec.check_in_lng = lng
            rec.schedule = schedule
            rec.notes = notes or rec.notes
        else:
            rec = AttendanceRecord(
                employee=employee,
                work_date=w_date,
                schedule=schedule,
                check_in_at=now_ts,
                check_in_lat=lat,
                check_in_lng=lng,
                notes=notes,
            )
        cls._compute_metrics(rec)
        rec.save()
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
        notes: str = '',
    ) -> AttendanceRecord:
        w_date = work_date or timezone.localdate()
        now_ts = timestamp or timezone.now()
        rec = AttendanceRecord.objects.select_for_update().filter(employee=employee, work_date=w_date).first()
        if not rec or not rec.check_in_at:
            raise ValidationError("لم يتم تسجيل الحضور لهذا اليوم بعد.")
        if rec.check_out_at is not None:
            raise ValidationError("تم تسجيل الانصراف بالفعل لهذا اليوم.")

        rec.check_out_at = now_ts
        rec.check_out_lat = lat
        rec.check_out_lng = lng
        if notes:
            rec.notes = f"{rec.notes}\n{notes}".strip()
        cls._compute_metrics(rec)
        rec.save()
        return rec

    @classmethod
    @transaction.atomic
    def mark_absent(cls, *, employee: Employee, work_date: date, actor, notes: str = '') -> AttendanceRecord:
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
                'notes': notes,
            },
        )
        if not created:
            if rec.check_in_at:
                raise ValidationError("يوجد تسجيل حضور فعلي لهذا اليوم؛ استخدم تصحيح الحضور بدلاً من تسجيل الغياب.")
            rec.status = 'absent'
            rec.notes = notes or rec.notes
            rec.save(update_fields=['status', 'notes', 'updated_at'])
        return rec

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
        record = AttendanceRecord.objects.select_for_update().get(pk=record.pk)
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
        AttendanceCorrectionLog.objects.create(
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

"""
Work Schedule Management & Effective-Dated Employee Schedule Assignment Service.
Approved Decision 2 (A): Working days per schedule, break minutes, overnight shifts,
effective-dated EmployeeWorkScheduleHistory, immutable AttendanceRecord snapshots,
and scalable bulk assignment with strict DataScope & overlap protection.
"""

from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Optional

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.permissions import can_user_access_object, get_scoped_queryset, has_perm_or_admin
from accounts.services import AuditLogService
from hr.models import (
    AttendanceRecord,
    Employee,
    EmployeeWorkScheduleHistory,
    HRSettings,
    WorkSchedule,
    default_working_days,
)


class WorkScheduleService:
    @classmethod
    def validate_schedule_data(
        cls,
        *,
        name: str,
        start_time,
        end_time,
        working_days: List[int],
        break_minutes: int = 0,
        is_overnight: bool = False,
    ):
        if not (name or '').strip():
            raise ValidationError("اسم جدول العمل مطلوب.")
        if not isinstance(working_days, list) or not working_days:
            raise ValidationError("يجب اختيار يوم عمل واحد على الأقل في جدول العمل.")
        clean_days = sorted({int(d) for d in working_days if str(d).isdigit() and 0 <= int(d) <= 6})
        if not clean_days:
            raise ValidationError("أيام العمل المختارة غير صالحة (يجب أن تكون بين 0 و 6).")
        if break_minutes < 0 or break_minutes > 480:
            raise ValidationError("مدة الراحة يجب أن تكون بين 0 و 480 دقيقة.")

        ref_day = date(2026, 1, 1)
        dt_start = datetime.combine(ref_day, start_time)
        dt_end = datetime.combine(ref_day + (timedelta(days=1) if is_overnight else timedelta(days=0)), end_time)
        if not is_overnight and dt_end <= dt_start:
            raise ValidationError("وقت نهاية العمل يجب أن يكون بعد وقت البداية، أو قم بتفعيل خيار (وردية ليلية).")
        if is_overnight and dt_end <= dt_start:
            dt_end = datetime.combine(ref_day + timedelta(days=1), end_time)
        shift_minutes = int((dt_end - dt_start).total_seconds() // 60)
        if break_minutes >= shift_minutes:
            raise ValidationError("مدة الراحة يجب أن تكون أقل من إجمالي مدة الوردية.")
        return clean_days

    @classmethod
    def get_effective_schedule(
        cls,
        employee: Employee,
        target_date: Optional[date] = None,
        allow_default_fallback: bool = True,
    ) -> Optional[WorkSchedule]:
        """
        Resolve the work schedule effective for `employee` on `target_date`.
        Order:
        1. `EmployeeWorkScheduleHistory` covering `target_date`.
        2. `employee.work_schedule` (legacy/current pointer, if active).
        3. Active default `WorkSchedule` (only when `allow_default_fallback=True`).
        Returns None cleanly without raising if no schedule is configured.
        """
        t_date = target_date or timezone.localdate()
        hist = (
            EmployeeWorkScheduleHistory.objects.select_related('schedule')
            .filter(
                employee=employee,
                effective_from__lte=t_date,
            )
            .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=t_date))
            .order_by('-effective_from', '-id')
            .first()
        )
        if hist and hist.schedule_id:
            return hist.schedule

        if employee.work_schedule_id and employee.work_schedule.is_active:
            return employee.work_schedule

        if allow_default_fallback:
            return (
                WorkSchedule.objects.filter(is_default=True, is_active=True).first()
                or WorkSchedule.objects.filter(is_active=True).first()
            )
        return None

    @classmethod
    def is_working_day_for_employee(
        cls,
        employee: Employee,
        w_date: date,
        schedule: Optional[WorkSchedule] = None,
        holidays_set: Optional[set] = None,
    ) -> bool:
        if holidays_set is not None:
            if w_date in holidays_set:
                return False
        else:
            from hr.models import PublicHoliday
            if PublicHoliday.objects.filter(date=w_date).exists():
                return False
        sched = schedule or cls.get_effective_schedule(employee, w_date, allow_default_fallback=False)
        if sched is not None:
            return sched.is_working_day(w_date)
        hr_cfg = HRSettings.get_settings()
        weekend = hr_cfg.weekend_days if isinstance(hr_cfg.weekend_days, list) else [4, 5]
        return w_date.weekday() not in weekend

    @classmethod
    @transaction.atomic
    def assign_schedule(
        cls,
        *,
        employee: Employee,
        schedule: WorkSchedule,
        effective_from: date,
        actor,
        reason: str = '',
        request=None,
    ) -> EmployeeWorkScheduleHistory:
        if not has_perm_or_admin(actor, 'hr:employees/edit'):
            raise ValidationError("ليس لديك صلاحية تعيين أو تعديل جدول عمل الموظف.")
        if not can_user_access_object(actor, employee, 'manage'):
            raise ValidationError("الموظف خارج نطاق الصلاحيات المسموح به.")
        if not schedule.is_active:
            raise ValidationError(f"لا يمكن تعيين جدول عمل غير مفعل ({schedule.name}).")
        if employee.employment_status in ('dismissed', 'resigned'):
            raise ValidationError(f"لا يمكن تعيين جدول عمل لموظف منتهي خدمته ({employee.full_name}).")

        # Lock employee schedule history rows
        existing_rows = list(
            EmployeeWorkScheduleHistory.objects.select_for_update()
            .filter(employee=employee)
            .order_by('effective_from', 'id')
        )

        # Prevent duplicate/overlapping future or same-day assignments
        for row in existing_rows:
            if row.effective_from == effective_from:
                raise ValidationError(
                    f"يوجد بالفعل تعيين جدول عمل للموظف {employee.full_name} يبدأ في نفس التاريخ ({effective_from})."
                )
            if row.effective_from > effective_from:
                raise ValidationError(
                    f"يوجد تعيين مستقبلي لاحق للموظف {employee.full_name} بتاريخ {row.effective_from}؛ يرجى اختيار تاريخ بعد {row.effective_from}."
                )
            if row.effective_to is not None and row.effective_from < effective_from <= row.effective_to:
                raise ValidationError(
                    f"التاريخ {effective_from} يتداخل مع فترة جدول سابقة ({row.effective_from} ← {row.effective_to})."
                )

        # Close any currently open-ended assignment that started before effective_from
        for row in existing_rows:
            if row.effective_to is None and row.effective_from < effective_from:
                row.effective_to = effective_from - timedelta(days=1)
                row.save(update_fields=['effective_to'])

        hist = EmployeeWorkScheduleHistory.objects.create(
            employee=employee,
            schedule=schedule,
            effective_from=effective_from,
            effective_to=None,
            assigned_by=actor,
            reason=(reason or '').strip()[:255],
        )

        # Sync fast pointer when effective immediately (today or earlier)
        if effective_from <= timezone.localdate():
            employee.work_schedule = schedule
            employee.save(update_fields=['work_schedule', 'updated_at'])

        AuditLogService.log(
            action_type='EMPLOYEE_SCHEDULE_ASSIGNED',
            module='hr',
            actor=actor,
            record_id=employee.pk,
            record_name=employee.employee_code,
            new_values={
                'schedule_id': schedule.pk,
                'schedule_name': schedule.name,
                'effective_from': effective_from.isoformat(),
            },
            reason=reason,
            description=f"تعيين جدول العمل ({schedule.name}) للموظف {employee.full_name} اعتباراً من {effective_from}",
            request=request,
        )
        return hist

    @classmethod
    def bulk_assign_schedule(
        cls,
        *,
        employee_ids: Iterable[int],
        schedule: WorkSchedule,
        effective_from: date,
        actor,
        reason: str = '',
        request=None,
    ) -> Dict:
        """
        Scalable, DataScope-enforced bulk work schedule assignment.
        Independently verifies every employee against actor's manage DataScope,
        prevents overlapping/terminated assignments, and executes valid assignments atomically.
        """
        if not has_perm_or_admin(actor, 'hr:employees/edit'):
            raise ValidationError("ليس لديك صلاحية تعيين جداول العمل للموظفين.")
        if not schedule.is_active:
            raise ValidationError(f"لا يمكن تعيين جدول عمل غير مفعل ({schedule.name}).")

        clean_ids = list(dict.fromkeys(int(x) for x in employee_ids if str(x).isdigit()))
        if not clean_ids:
            raise ValidationError("يرجى اختيار موظف واحد على الأقل.")

        scoped_emps = {
            e.pk: e
            for e in get_scoped_queryset(
                Employee.objects.select_related('work_schedule', 'department', 'assigned_branch'),
                actor, 'employee', 'manage',
            ).filter(pk__in=clean_ids)
        }

        succeeded: List[Dict] = []
        skipped: List[Dict] = []
        today = timezone.localdate()

        # Pre-fetch existing histories in one query to avoid N+1
        hist_by_emp: Dict[int, List[EmployeeWorkScheduleHistory]] = {}
        for h in EmployeeWorkScheduleHistory.objects.filter(employee_id__in=list(scoped_emps.keys())).order_by('effective_from', 'id'):
            hist_by_emp.setdefault(h.employee_id, []).append(h)

        to_close: List[EmployeeWorkScheduleHistory] = []
        to_create: List[EmployeeWorkScheduleHistory] = []
        emp_ids_to_sync: List[int] = []

        for eid in clean_ids:
            emp = scoped_emps.get(eid)
            if emp is None:
                skipped.append({'employee_id': eid, 'name': f'#{eid}', 'reason': 'خارج نطاق الصلاحيات أو غير موجود'})
                continue
            if emp.employment_status in ('dismissed', 'resigned'):
                skipped.append({'employee_id': eid, 'name': emp.full_name, 'reason': 'موظف منتهي خدمته'})
                continue

            existing_rows = hist_by_emp.get(eid, [])
            conflict_msg = None
            for row in existing_rows:
                if row.effective_from == effective_from:
                    conflict_msg = f'يوجد تعيين بنفس التاريخ ({effective_from})'
                    break
                if row.effective_from > effective_from:
                    conflict_msg = f'يوجد تعيين مستقبلي لاحق بتاريخ {row.effective_from}'
                    break
                if row.effective_to is not None and row.effective_from < effective_from <= row.effective_to:
                    conflict_msg = f'يتداخل مع فترة سابقة ({row.effective_from} ← {row.effective_to})'
                    break
            if conflict_msg:
                skipped.append({'employee_id': eid, 'name': emp.full_name, 'reason': conflict_msg})
                continue

            for row in existing_rows:
                if row.effective_to is None and row.effective_from < effective_from:
                    row.effective_to = effective_from - timedelta(days=1)
                    to_close.append(row)

            to_create.append(EmployeeWorkScheduleHistory(
                employee=emp,
                schedule=schedule,
                effective_from=effective_from,
                effective_to=None,
                assigned_by=actor,
                reason=(reason or '').strip()[:255],
            ))
            if effective_from <= today:
                emp_ids_to_sync.append(emp.pk)
            succeeded.append({'employee_id': emp.pk, 'code': emp.employee_code, 'name': emp.full_name})

        if to_create:
            with transaction.atomic():
                if to_close:
                    EmployeeWorkScheduleHistory.objects.bulk_update(to_close, ['effective_to'], batch_size=200)
                EmployeeWorkScheduleHistory.objects.bulk_create(to_create, batch_size=200)
                if emp_ids_to_sync:
                    Employee.objects.filter(pk__in=emp_ids_to_sync).update(
                        work_schedule=schedule,
                        updated_at=timezone.now(),
                    )
                AuditLogService.log(
                    action_type='EMPLOYEE_SCHEDULE_BULK_ASSIGNED',
                    module='hr',
                    actor=actor,
                    record_id=schedule.pk,
                    record_name=schedule.name,
                    new_values={
                        'schedule_id': schedule.pk,
                        'schedule_name': schedule.name,
                        'effective_from': effective_from.isoformat(),
                        'assigned_count': len(succeeded),
                        'skipped_count': len(skipped),
                        'employee_ids': [s['employee_id'] for s in succeeded[:100]],
                    },
                    reason=reason,
                    description=f"تعيين جماعي لجدول العمل ({schedule.name}) لعدد {len(succeeded)} موظف اعتباراً من {effective_from}",
                    request=request,
                )

        return {
            'assigned_count': len(succeeded),
            'skipped_count': len(skipped),
            'succeeded': succeeded,
            'skipped': skipped,
        }

    @classmethod
    @transaction.atomic
    def delete_schedule(cls, schedule: WorkSchedule, actor, request=None):
        if not has_perm_or_admin(actor, 'settings:hr/manage'):
            raise ValidationError("ليس لديك صلاحية حذف جداول العمل.")
        if Employee.objects.filter(work_schedule=schedule).exists():
            raise ValidationError("لا يمكن حذف جدول العمل لارتباطه بموظفين حاليين. يمكنك تعطيله بدلاً من الحذف.")
        if EmployeeWorkScheduleHistory.objects.filter(schedule=schedule).exists():
            raise ValidationError("لا يمكن حذف جدول العمل لوجود سجل تعيينات تاريخي مرتبط به. يمكنك تعطيله بدلاً من الحذف.")
        if AttendanceRecord.objects.filter(schedule=schedule).exists():
            raise ValidationError("لا يمكن حذف جدول العمل لارتباطه بسجلات حضور تاريخية. يمكنك تعطيله بدلاً من الحذف.")

        name = schedule.name
        pk = schedule.pk
        schedule.delete()
        AuditLogService.log(
            action_type='HR_SETTINGS_UPDATED',
            module='hr',
            actor=actor,
            record_id=pk,
            record_name=name,
            description=f"حذف جدول عمل غير مستخدم ({name})",
            request=request,
        )

    @classmethod
    @transaction.atomic
    def delete_future_assignment(
        cls,
        *,
        employee: Employee,
        history_id: int,
        actor,
        request=None,
    ) -> dict:
        if not has_perm_or_admin(actor, 'hr:employees/edit'):
            raise ValidationError("ليس لديك صلاحية حذف تعيين جدول عمل.")
        if not can_user_access_object(actor, employee, 'manage'):
            raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")
        row = EmployeeWorkScheduleHistory.objects.select_for_update().select_related('schedule').filter(
            pk=history_id, employee=employee
        ).first()
        if not row:
            raise ValidationError("سجل جدول العمل غير موجود أو لا يتبع هذا الموظف.")
        today = timezone.localdate()
        if row.effective_from <= today:
            raise ValidationError("لا يمكن حذف سجل جدول عمل سارٍ أو تاريخي حفاظاً على دقة سجلات الحضور.")

        prev_row = (
            EmployeeWorkScheduleHistory.objects.select_for_update()
            .filter(employee=employee, effective_from__lt=row.effective_from)
            .order_by('-effective_from', '-id')
            .first()
        )
        next_row = (
            EmployeeWorkScheduleHistory.objects.select_for_update()
            .filter(employee=employee, effective_from__gt=row.effective_from)
            .order_by('effective_from', 'id')
            .first()
        )
        snapshot = {
            'history_id': row.pk,
            'schedule_name': row.schedule.name,
            'effective_from': row.effective_from.isoformat(),
        }
        row.delete()
        if prev_row is not None:
            prev_row.effective_to = (next_row.effective_from - timedelta(days=1)) if next_row else None
            prev_row.save(update_fields=['effective_to'])

        AuditLogService.log(
            action_type='EMPLOYEE_SCHEDULE_ASSIGNED',
            module='hr',
            actor=actor,
            record_id=employee.pk,
            record_name=employee.employee_code,
            previous_values=snapshot,
            description=f"إلغاء تعيين جدول العمل المستقبلي ({snapshot['schedule_name']}) للموظف {employee.full_name}",
            request=request,
        )
        return snapshot

    @classmethod
    @transaction.atomic
    def update_future_assignment(
        cls,
        *,
        employee: Employee,
        history_id: int,
        schedule: WorkSchedule,
        effective_from: date,
        reason: str = '',
        actor,
        request=None,
    ) -> EmployeeWorkScheduleHistory:
        if not has_perm_or_admin(actor, 'hr:employees/edit'):
            raise ValidationError("ليس لديك صلاحية تعديل تعيين جدول عمل.")
        if not can_user_access_object(actor, employee, 'manage'):
            raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")
        row = EmployeeWorkScheduleHistory.objects.select_for_update().select_related('schedule').filter(
            pk=history_id, employee=employee
        ).first()
        if not row:
            raise ValidationError("سجل جدول العمل غير موجود أو لا يتبع هذا الموظف.")
        today = timezone.localdate()
        if row.effective_from <= today:
            raise ValidationError("لا يمكن تعديل سجل جدول عمل سارٍ أو تاريخي حفاظاً على دقة سجلات الحضور.")
        if effective_from <= today:
            raise ValidationError("يجب أن يكون تاريخ السريان الجديد في المستقبل (بعد اليوم).")
        if not schedule or not schedule.is_active:
            raise ValidationError("جدول العمل المختار غير مفعل.")

        prev_row = (
            EmployeeWorkScheduleHistory.objects.select_for_update()
            .filter(employee=employee, effective_from__lt=row.effective_from)
            .exclude(pk=row.pk)
            .order_by('-effective_from', '-id')
            .first()
        )
        next_row = (
            EmployeeWorkScheduleHistory.objects.select_for_update()
            .filter(employee=employee, effective_from__gt=row.effective_from)
            .exclude(pk=row.pk)
            .order_by('effective_from', 'id')
            .first()
        )
        if prev_row and effective_from <= prev_row.effective_from:
            raise ValidationError(f"تاريخ السريان يجب أن يكون بعد تاريخ التعيين السابق ({prev_row.effective_from}).")
        if next_row and effective_from >= next_row.effective_from:
            raise ValidationError(f"تاريخ السريان يجب أن يكون قبل تاريخ التعيين اللاحق ({next_row.effective_from}).")

        prev_vals = {
            'schedule_id': row.schedule_id,
            'schedule_name': row.schedule.name,
            'effective_from': row.effective_from.isoformat(),
            'reason': row.reason,
        }
        row.schedule = schedule
        row.effective_from = effective_from
        row.effective_to = (next_row.effective_from - timedelta(days=1)) if next_row else None
        row.reason = (reason or '').strip()
        row.save(update_fields=['schedule', 'effective_from', 'effective_to', 'reason'])

        if prev_row is not None:
            prev_row.effective_to = effective_from - timedelta(days=1)
            prev_row.save(update_fields=['effective_to'])

        AuditLogService.log(
            action_type='EMPLOYEE_SCHEDULE_ASSIGNED',
            module='hr',
            actor=actor,
            record_id=employee.pk,
            record_name=employee.employee_code,
            previous_values=prev_vals,
            new_values={
                'schedule_id': schedule.pk,
                'schedule_name': schedule.name,
                'effective_from': effective_from.isoformat(),
                'reason': row.reason,
            },
            description=f"تعديل تعيين جدول عمل مستقبلي للموظف {employee.full_name} إلى ({schedule.name}) بدءاً من {effective_from}",
            request=request,
        )
        return row

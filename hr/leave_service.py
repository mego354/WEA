from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from accounts.permissions import can_user_access_object, has_perm_or_admin
from accounts.services import AuditLogService
from hr.models import (
    Employee,
    HRSettings,
    LeaveApprovalLog,
    LeaveBalance,
    LeaveRequest,
    LeaveType,
    PublicHoliday,
)
from hr.services import HRSeedService


class LeaveService:
    @classmethod
    def calculate_working_days(cls, start_date: date, end_date: date) -> Decimal:
        """
        Approved Q4.1: Excludes configured weekly holidays (default Friday=4, Saturday=5)
        and all PublicHoliday dates within [start_date, end_date].
        """
        if end_date < start_date:
            raise ValidationError("تاريخ نهاية الإجازة يجب أن يكون بعد أو يساوي تاريخ البداية.")
        hr_cfg = HRSettings.get_settings()
        weekends = set(hr_cfg.weekend_days if isinstance(hr_cfg.weekend_days, list) else [4, 5])
        holidays = set(
            PublicHoliday.objects.filter(date__gte=start_date, date__lte=end_date).values_list('date', flat=True)
        )
        days = 0
        curr = start_date
        while curr <= end_date:
            if curr.weekday() not in weekends and curr not in holidays:
                days += 1
            curr += timedelta(days=1)
        return Decimal(str(days))

    @classmethod
    @transaction.atomic
    def ensure_employee_balances(cls, employee: Employee, year: int):
        """Creates provisional annual/casual/sick balances for the given year (casual strictly separate from annual)."""
        HRSeedService.ensure_defaults()
        balances = []
        for lt in LeaveType.objects.filter(is_active=True):
            bal, _ = LeaveBalance.objects.get_or_create(
                employee=employee,
                leave_type=lt,
                year=year,
                defaults={
                    'entitled_days': lt.default_annual_quota,
                    'carried_over_days': Decimal('0.0'),
                    'adjustment_days': Decimal('0.0'),
                    'used_days': Decimal('0.0'),
                    'pending_days': Decimal('0.0'),
                },
            )
            balances.append(bal)
        return balances

    @classmethod
    @transaction.atomic
    def approve_carryover(
        cls,
        *,
        employee: Employee,
        leave_type: LeaveType,
        from_year: int,
        to_year: int,
        days: Decimal,
        actor,
        notes: str = '',
        request=None,
    ) -> LeaveBalance:
        """Approved Q4.3: Manual HR carry-over approval only (never automatic)."""
        if not leave_type.allow_carry_over:
            raise ValidationError(f"نوع الإجازة ({leave_type.name}) لا يقبل ترحيل الرصيد.")
        if to_year <= from_year:
            raise ValidationError("سنة الترحيل المستهدفة يجب أن تكون أحدث من السنة المصدر.")
        days = Decimal(str(days))
        if days <= 0:
            raise ValidationError("عدد الأيام المرحّلة يجب أن يكون أكبر من صفر.")
        cls.ensure_employee_balances(employee, from_year)
        cls.ensure_employee_balances(employee, to_year)

        src = LeaveBalance.objects.select_for_update().get(employee=employee, leave_type=leave_type, year=from_year)
        if days > src.remaining_days:
            raise ValidationError(
                f"الأيام المطلوب ترحيلها ({days}) تتجاوز الرصيد المتبقي لعام {from_year} ({src.remaining_days})."
            )
        src.adjustment_days -= days
        src.save(update_fields=['adjustment_days', 'updated_at'])

        dst = LeaveBalance.objects.select_for_update().get(employee=employee, leave_type=leave_type, year=to_year)
        dst.carried_over_days += days
        dst.carryover_approved_by = actor
        dst.carryover_approved_at = timezone.now()
        dst.save(update_fields=['carried_over_days', 'carryover_approved_by', 'carryover_approved_at', 'updated_at'])

        AuditLogService.log(
            action_type='EMPLOYEE_UPDATED',
            module='hr',
            actor=actor,
            record_id=dst.pk,
            record_name=str(dst),
            new_values={'from_year': from_year, 'to_year': to_year, 'carried_over_days': str(days)},
            reason=notes,
            description=f"اعتماد ترحيل {days} يوم إجازة ({leave_type.name}) للموظف {employee.employee_code} من {from_year} إلى {to_year}",
            request=request,
        )
        return dst

    @classmethod
    def _next_request_number(cls, year: int) -> str:
        prefix = f"LR-{year}-"
        last_val = LeaveRequest.objects.select_for_update().filter(request_number__startswith=prefix).aggregate(m=Max('request_number'))['m']
        seq = 1
        if last_val:
            try:
                seq = int(last_val.split('-')[-1]) + 1
            except (ValueError, IndexError):
                seq = LeaveRequest.objects.filter(request_number__startswith=prefix).count() + 1
        return f"{prefix}{seq:04d}"

    @classmethod
    @transaction.atomic
    def submit_request(
        cls,
        *,
        employee: Employee,
        leave_type: LeaveType,
        start_date: date,
        end_date: date,
        actor,
        reason: str = '',
        attachment=None,
        request=None,
    ) -> LeaveRequest:
        if employee.employment_status in ('dismissed', 'resigned'):
            raise ValidationError("لا يمكن تقديم طلب إجازة لموظف منتهي خدمته.")
        if end_date < start_date:
            raise ValidationError("تاريخ النهاية يجب أن يكون بعد أو يساوي تاريخ البداية.")
        if leave_type.requires_attachment and not attachment:
            raise ValidationError(f"نوع الإجازة ({leave_type.name}) يتطلب إرفاق مستند أو تقرير طبي.")

        days_count = cls.calculate_working_days(start_date, end_date)
        if days_count <= 0:
            raise ValidationError("الفترة المختارة تقع بالكامل ضمن العطلات الأسبوعية أو الرسمية (0 أيام عمل).")
        if leave_type.max_consecutive_days and days_count > leave_type.max_consecutive_days:
            raise ValidationError(f"الحد الأقصى المتصل لإجازة ({leave_type.name}) هو {leave_type.max_consecutive_days} أيام.")

        # Overlap validation
        overlap = LeaveRequest.objects.select_for_update().filter(
            employee=employee,
            status__in=('pending', 'approved'),
            start_date__lte=end_date,
            end_date__gte=start_date,
        ).exists()
        if overlap:
            raise ValidationError("يوجد طلب إجازة آخر متداخل مع نفس الفترة لهذا الموظف.")

        cls.ensure_employee_balances(employee, start_date.year)
        bal = LeaveBalance.objects.select_for_update().get(
            employee=employee, leave_type=leave_type, year=start_date.year
        )
        if leave_type.is_paid and leave_type.default_annual_quota > 0 and days_count > bal.remaining_days:
            raise ValidationError(
                f"رصيد إجازة ({leave_type.name}) المتبقي ({bal.remaining_days} يوم) لا يكفي للمدة المطلوبة ({days_count} يوم)."
            )

        req_num = cls._next_request_number(start_date.year)
        lr = LeaveRequest.objects.create(
            request_number=req_num,
            employee=employee,
            leave_type=leave_type,
            start_date=start_date,
            end_date=end_date,
            days_count=days_count,
            reason=(reason or '').strip(),
            attachment=attachment,
            status='pending',
            created_by=actor,
        )

        bal.pending_days += days_count
        bal.save(update_fields=['pending_days', 'updated_at'])

        LeaveApprovalLog.objects.create(
            leave_request=lr,
            action='submitted',
            actor=actor,
            status_before='',
            status_after='pending',
            is_self_approval=False,
            notes=lr.reason,
        )
        AuditLogService.log(
            action_type='LEAVE_REQUESTED',
            module='hr',
            actor=actor,
            record_id=lr.pk,
            record_name=lr.request_number,
            new_values={'employee': employee.employee_code, 'leave_type': leave_type.code, 'days': str(days_count)},
            description=f"تقديم طلب إجازة {lr.request_number} للموظف {employee.full_name} ({days_count} يوم)",
            request=request,
        )
        return lr

    @classmethod
    @transaction.atomic
    def approve_request(cls, lr: LeaveRequest, actor, notes: str = '', request=None) -> LeaveRequest:
        """
        Approved Q4.4: Self-approval IS permitted when the actor holds hr:leaves/approve within DataScope.
        Approved Q5: Does NOT mutate employee.employment_status for short leaves (derived active_leave_today badge).
        """
        if not has_perm_or_admin(actor, 'hr:leaves/approve'):
            raise ValidationError("ليس لديك صلاحية اعتماد طلبات الإجازات.")
        if not can_user_access_object(actor, lr, 'approve'):
            raise ValidationError("طلب الإجازة خارج نطاق الصلاحيات الجغرافي/الإداري الخاص بك.")

        lr = LeaveRequest.objects.select_for_update().select_related('employee', 'leave_type').get(pk=lr.pk)
        if lr.status != 'pending':
            raise ValidationError("يمكن اعتماد الطلبات قيد المراجعة فقط.")

        hr_cfg = HRSettings.get_settings()
        is_self = bool(lr.employee.user_id and actor and actor.pk == lr.employee.user_id)
        if is_self and not hr_cfg.allow_self_leave_approval and not getattr(actor, 'is_super_admin', False):
            raise ValidationError("الاعتماد الذاتي للإجازات معطّل حالياً في الإعدادات.")

        bal = LeaveBalance.objects.select_for_update().get(
            employee=lr.employee, leave_type=lr.leave_type, year=lr.start_date.year
        )
        bal.pending_days = max(Decimal('0.0'), bal.pending_days - lr.days_count)
        bal.used_days += lr.days_count
        bal.save(update_fields=['pending_days', 'used_days', 'updated_at'])

        prev_status = lr.status
        lr.status = 'approved'
        lr.approved_by = actor
        lr.approved_at = timezone.now()
        lr.decision_notes = (notes or '').strip()
        lr.save(update_fields=['status', 'approved_by', 'approved_at', 'decision_notes', 'updated_at'])

        LeaveApprovalLog.objects.create(
            leave_request=lr,
            action='approved',
            actor=actor,
            status_before=prev_status,
            status_after='approved',
            is_self_approval=is_self,
            notes=lr.decision_notes,
        )
        AuditLogService.log(
            action_type='LEAVE_APPROVED',
            module='hr',
            actor=actor,
            record_id=lr.pk,
            record_name=lr.request_number,
            new_values={'status': 'approved', 'is_self_approval': is_self},
            description=f"اعتماد طلب الإجازة {lr.request_number} للموظف {lr.employee.full_name}",
            request=request,
        )
        return lr

    @classmethod
    @transaction.atomic
    def reject_request(cls, lr: LeaveRequest, actor, notes: str = '', request=None) -> LeaveRequest:
        if not has_perm_or_admin(actor, 'hr:leaves/approve'):
            raise ValidationError("ليس لديك صلاحية رفض طلبات الإجازات.")
        if not can_user_access_object(actor, lr, 'approve'):
            raise ValidationError("طلب الإجازة خارج نطاق الصلاحيات الجغرافي/الإداري الخاص بك.")
        lr = LeaveRequest.objects.select_for_update().select_related('employee', 'leave_type').get(pk=lr.pk)
        if lr.status != 'pending':
            raise ValidationError("يمكن رفض الطلبات قيد المراجعة فقط.")

        bal = LeaveBalance.objects.select_for_update().get(
            employee=lr.employee, leave_type=lr.leave_type, year=lr.start_date.year
        )
        bal.pending_days = max(Decimal('0.0'), bal.pending_days - lr.days_count)
        bal.save(update_fields=['pending_days', 'updated_at'])

        prev = lr.status
        lr.status = 'rejected'
        lr.approved_by = actor
        lr.approved_at = timezone.now()
        lr.decision_notes = (notes or '').strip()
        lr.save(update_fields=['status', 'approved_by', 'approved_at', 'decision_notes', 'updated_at'])

        LeaveApprovalLog.objects.create(
            leave_request=lr,
            action='rejected',
            actor=actor,
            status_before=prev,
            status_after='rejected',
            is_self_approval=bool(lr.employee.user_id and actor and actor.pk == lr.employee.user_id),
            notes=lr.decision_notes,
        )
        AuditLogService.log(
            action_type='LEAVE_REJECTED',
            module='hr',
            actor=actor,
            record_id=lr.pk,
            record_name=lr.request_number,
            reason=lr.decision_notes,
            new_values={'status': 'rejected'},
            description=f"رفض طلب الإجازة {lr.request_number}",
            request=request,
        )
        return lr

    @classmethod
    @transaction.atomic
    def cancel_request(cls, lr: LeaveRequest, actor, reason: str = '', request=None) -> LeaveRequest:
        lr = LeaveRequest.objects.select_for_update().select_related('employee', 'leave_type').get(pk=lr.pk)
        if lr.status in ('cancelled', 'rejected'):
            raise ValidationError("طلب الإجازة ملغي أو مرفوض بالفعل.")

        is_owner = bool(actor and ((lr.employee.user_id and lr.employee.user_id == actor.pk) or lr.created_by_id == actor.pk))
        can_admin_cancel = bool(actor and has_perm_or_admin(actor, 'hr:leaves/approve') and can_user_access_object(actor, lr, 'approve'))
        if not can_admin_cancel and not (is_owner and lr.status == 'pending'):
            raise ValidationError("غير مصرح لك بإلغاء طلب الإجازة هذا.")

        bal = LeaveBalance.objects.select_for_update().get(
            employee=lr.employee, leave_type=lr.leave_type, year=lr.start_date.year
        )
        if lr.status == 'pending':
            bal.pending_days = max(Decimal('0.0'), bal.pending_days - lr.days_count)
        elif lr.status == 'approved':
            bal.used_days = max(Decimal('0.0'), bal.used_days - lr.days_count)
        bal.save(update_fields=['pending_days', 'used_days', 'updated_at'])

        prev = lr.status
        lr.status = 'cancelled'
        lr.decision_notes = (reason or '').strip()
        lr.save(update_fields=['status', 'decision_notes', 'updated_at'])

        LeaveApprovalLog.objects.create(
            leave_request=lr,
            action='cancelled',
            actor=actor,
            status_before=prev,
            status_after='cancelled',
            notes=lr.decision_notes,
        )
        AuditLogService.log(
            action_type='LEAVE_CANCELLED',
            module='hr',
            actor=actor,
            record_id=lr.pk,
            record_name=lr.request_number,
            reason=lr.decision_notes,
            new_values={'status': 'cancelled'},
            description=f"إلغاء طلب الإجازة {lr.request_number}",
            request=request,
        )
        return lr

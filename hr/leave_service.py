from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Optional, Tuple

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone

from accounts.permissions import can_user_access_object, has_perm_or_admin
from accounts.services import AuditLogService
from hr.models import (
    Employee,
    HRSettings,
    LeaveApprovalLog,
    LeaveBalance,
    LeaveBalanceLedger,
    LeaveEntitlementRule,
    LeaveRequest,
    LeaveType,
    PublicHoliday,
)
from hr.services import HRSeedService


def _emit_hr_notification(event_code: str, target_obj, actor, title: str, body: str, dedupe_key: str = ''):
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
        # Notification failure must never roll back a committed HR transaction
        pass


class LeaveService:
    @classmethod
    def _round_days(cls, val: Decimal, rounding_step: str = '0.5') -> Decimal:
        step_map = {
            '0.5': Decimal('0.5'),
            '1.0': Decimal('1.0'),
            '0.1': Decimal('0.1'),
        }
        step = step_map.get(str(rounding_step), Decimal('0.5'))
        units = (val / step).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        return (units * step).quantize(Decimal('0.1'))

    @classmethod
    def get_service_years(cls, employee: Employee, as_of_date: date) -> Decimal:
        """Exact completed service years including prior_experience_years (Egypt Labor Law 14/2025 Art. 124)."""
        prior = Decimal(str(getattr(employee, 'prior_experience_years', 0) or '0'))
        if not employee or not employee.hiring_date or as_of_date <= employee.hiring_date:
            return prior.quantize(Decimal('0.01'))
        days = (as_of_date - employee.hiring_date).days
        curr = Decimal(str(days)) / Decimal('365.25')
        return (curr + prior).quantize(Decimal('0.01'))

    @classmethod
    def get_service_months(cls, employee: Employee, as_of_date: date) -> int:
        if not employee or not employee.hiring_date or as_of_date <= employee.hiring_date:
            return 0
        months = (as_of_date.year - employee.hiring_date.year) * 12 + (as_of_date.month - employee.hiring_date.month)
        if as_of_date.day < employee.hiring_date.day:
            months -= 1
        return max(0, months)

    @classmethod
    def get_employee_age(cls, employee: Employee, as_of_date: date) -> Optional[int]:
        if not employee or not employee.date_of_birth:
            return None
        dob = employee.date_of_birth
        age = as_of_date.year - dob.year - ((as_of_date.month, as_of_date.day) < (dob.month, dob.day))
        return max(0, age)

    @classmethod
    def resolve_entitlement_rule(
        cls,
        employee: Employee,
        leave_type: LeaveType,
        as_of_date: date,
    ) -> Optional[LeaveEntitlementRule]:
        """
        Resolves the highest-priority active effective-dated LeaveEntitlementRule
        for an employee on `as_of_date`.
        """
        rules = (
            LeaveEntitlementRule.objects.filter(
                leave_type=leave_type,
                is_active=True,
                effective_from__lte=as_of_date,
            )
            .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=as_of_date))
            .order_by('-priority', '-min_service_years', '-id')
        )
        service_years = cls.get_service_years(employee, as_of_date)
        age = cls.get_employee_age(employee, as_of_date)
        is_disabled = bool(getattr(employee, 'is_person_with_disability', False))

        for rule in rules:
            if rule.requires_disability_flag and not is_disabled:
                continue
            if rule.min_age_years is not None and (age is None or age < rule.min_age_years):
                continue
            if service_years < rule.min_service_years:
                continue
            if rule.max_service_years is not None and service_years >= rule.max_service_years:
                continue
            return rule
        return None

    @classmethod
    def calculate_annual_entitlement(
        cls,
        employee: Employee,
        leave_type: LeaveType,
        year: int,
        as_of_date: Optional[date] = None,
    ) -> Tuple[Decimal, Optional[LeaveEntitlementRule], Dict]:
        """
        Computes annual entitlement days for (employee, leave_type, year) using
        effective-dated rules, mid-year join proration, and HRSettings.bracket_change_policy
        (default: `prorated_mid_year`).
        Falls back to `leave_type.default_annual_quota` when no rules are configured.
        """
        hr_cfg = HRSettings.get_settings()
        jan_1 = date(year, 1, 1)
        dec_31 = date(year, 12, 31)
        total_year_days = Decimal(str((dec_31 - jan_1).days + 1))
        eval_date = as_of_date or timezone.localdate()

        # Check if any active rule exists for this leave_type at all during `year`
        has_rules = LeaveEntitlementRule.objects.filter(
            leave_type=leave_type,
            is_active=True,
            effective_from__lte=dec_31,
        ).filter(Q(effective_to__isnull=True) | Q(effective_to__gte=jan_1)).exists()

        if not has_rules:
            return leave_type.default_annual_quota, None, {'source': 'default_annual_quota'}

        hiring_date = employee.hiring_date
        if hiring_date and hiring_date > dec_31:
            return Decimal('0.0'), None, {'source': 'not_yet_hired'}

        # Mid-year joiner
        if hiring_date and hiring_date.year == year:
            rule = cls.resolve_entitlement_rule(employee, leave_type, hiring_date)
            if not rule:
                return leave_type.default_annual_quota, None, {'source': 'fallback_no_matching_rule'}
            days = rule.annual_days
            if rule.prorate_on_join:
                active_days = Decimal(str((dec_31 - hiring_date).days + 1))
                days = cls._round_days((days * active_days) / total_year_days, hr_cfg.proration_rounding)
            return days, rule, {
                'source': 'rule_join_year',
                'rule_id': rule.pk,
                'rule_name': rule.name,
                'prorated': rule.prorate_on_join,
            }

        # Existing employee across full calendar year
        rule_start = cls.resolve_entitlement_rule(employee, leave_type, jan_1)
        # Compute anniversary date in `year`
        anniv_date = None
        if hiring_date:
            try:
                anniv_date = date(year, hiring_date.month, hiring_date.day)
            except ValueError:
                # Feb 29 -> Feb 28 in non-leap years
                anniv_date = date(year, 2, 28)

        rule_after = cls.resolve_entitlement_rule(employee, leave_type, anniv_date) if anniv_date else rule_start

        if rule_start is None and rule_after is None:
            return leave_type.default_annual_quota, None, {'source': 'fallback_no_matching_rule'}

        base_days = rule_start.annual_days if rule_start else leave_type.default_annual_quota
        after_days = rule_after.annual_days if rule_after else base_days
        applied_rule = rule_after or rule_start

        if anniv_date and anniv_date > jan_1 and rule_after and rule_start and rule_after.pk != rule_start.pk and after_days != base_days:
            policy = hr_cfg.bracket_change_policy or 'prorated_mid_year'
            if policy == 'prorated_mid_year':
                days_before = Decimal(str((anniv_date - jan_1).days))
                days_after = total_year_days - days_before
                blended = ((days_before * base_days) + (days_after * after_days)) / total_year_days
                entitled = cls._round_days(blended, hr_cfg.proration_rounding)
                return entitled, rule_after, {
                    'source': 'prorated_mid_year',
                    'old_rule_id': rule_start.pk,
                    'new_rule_id': rule_after.pk,
                    'anniversary': anniv_date.isoformat(),
                    'old_days': str(base_days),
                    'new_days': str(after_days),
                }
            elif policy == 'immediate_full_upgrade':
                if eval_date >= anniv_date:
                    return after_days, rule_after, {
                        'source': 'immediate_full_upgrade',
                        'rule_id': rule_after.pk,
                        'anniversary': anniv_date.isoformat(),
                    }
                return base_days, rule_start, {'source': 'pre_anniversary_base', 'rule_id': rule_start.pk}
            else:  # 'next_year'
                return base_days, rule_start, {'source': 'next_year_policy', 'rule_id': rule_start.pk}

        return base_days, applied_rule, {
            'source': 'rule_full_year',
            'rule_id': applied_rule.pk if applied_rule else None,
            'rule_name': applied_rule.name if applied_rule else '',
        }

    @classmethod
    def calculate_working_days(
        cls,
        start_date: date,
        end_date: date,
        leave_type: Optional[LeaveType] = None,
        employee: Optional[Employee] = None,
        is_half_day: bool = False,
    ) -> Decimal:
        """
        Excludes configured weekly holidays / employee effective work-schedule rest days
        and all PublicHoliday dates within [start_date, end_date], unless `leave_type` has
        `counts_weekends_and_holidays=True` (e.g. calendar-day maternity/sick leave).
        Supports optional single-working-day half-day requests (`0.5`).
        """
        if end_date < start_date:
            raise ValidationError("تاريخ نهاية الإجازة يجب أن يكون بعد أو يساوي تاريخ البداية.")
        if is_half_day:
            if start_date != end_date:
                raise ValidationError("إجازة نصف اليوم مسموحة ليوم عمل واحد فقط (تاريخ البداية يساوي تاريخ النهاية).")
            full_days = cls.calculate_working_days(
                start_date, end_date, leave_type=leave_type, employee=employee, is_half_day=False
            )
            if full_days < Decimal('1'):
                return Decimal('0')
            return Decimal('0.5')

        if leave_type is not None and getattr(leave_type, 'counts_weekends_and_holidays', False):
            return Decimal(str((end_date - start_date).days + 1))

        holidays = set(
            PublicHoliday.objects.filter(date__gte=start_date, date__lte=end_date).values_list('date', flat=True)
        )
        if employee is not None:
            from hr.schedule_service import WorkScheduleService
            days = 0
            curr = start_date
            while curr <= end_date:
                if WorkScheduleService.is_working_day_for_employee(employee, curr, holidays_set=holidays):
                    days += 1
                curr += timedelta(days=1)
            return Decimal(str(days))

        hr_cfg = HRSettings.get_settings()
        weekends = set(hr_cfg.weekend_days if isinstance(hr_cfg.weekend_days, list) else [4, 5])
        days = 0
        curr = start_date
        while curr <= end_date:
            if curr.weekday() not in weekends and curr not in holidays:
                days += 1
            curr += timedelta(days=1)
        return Decimal(str(days))

    @classmethod
    def _iter_working_dates(cls, employee: Employee, start_date: date, end_date: date, leave_type: LeaveType):
        from hr.schedule_service import WorkScheduleService
        counts_all = bool(getattr(leave_type, 'counts_weekends_and_holidays', False))
        holidays = set() if counts_all else set(
            PublicHoliday.objects.filter(date__gte=start_date, date__lte=end_date).values_list('date', flat=True)
        )
        curr = start_date
        while curr <= end_date:
            if counts_all or WorkScheduleService.is_working_day_for_employee(employee, curr, holidays_set=holidays):
                yield curr
            curr += timedelta(days=1)

    @classmethod
    def _sync_attendance_on_leave_approved(cls, lr: LeaveRequest, actor=None, request=None):
        """
        Synchronizes AttendanceRecord rows for an approved full-day LeaveRequest:
        - Blocks if actual punched attendance exists on any covered working day.
        - Converts unpunched `absent` records to `on_leave` and voids unapplied auto-absence penalties.
        - Creates `on_leave` records for uncovered working days.
        Half-day leaves do not create full-day `on_leave` rows (employee can still punch in for the other half).
        """
        if lr.is_half_day:
            return
        from hr.attendance_service import AttendanceService
        from hr.models import AttendanceRecord
        from hr.penalty_service import PenaltyEvaluationService

        work_dates = list(cls._iter_working_dates(lr.employee, lr.start_date, lr.end_date, lr.leave_type))
        if not work_dates:
            return

        existing_map = {
            r.work_date: r
            for r in AttendanceRecord.objects.select_for_update().filter(
                employee=lr.employee, work_date__in=work_dates
            )
        }
        punched_dates = [
            d.isoformat() for d, r in existing_map.items()
            if r.check_in_at is not None or r.check_out_at is not None
        ]
        if punched_dates:
            raise ValidationError(
                f"لا يمكن اعتماد إجازة يوم كامل لوجود بصمة حضور فعلية للموظف في التواريخ: {', '.join(punched_dates)}. "
                "يرجى تعديل تواريخ الإجازة أو تصحيح سجل الحضور أولاً."
            )

        for d in work_dates:
            rec = existing_map.get(d)
            if rec:
                if rec.status != 'on_leave':
                    rec.status = 'on_leave'
                    rec.is_approved = True
                    rec.approved_by = actor
                    rec.notes = f"{rec.notes}\nإجازة معتمدة: {lr.request_number}".strip()
                    rec.save(update_fields=['status', 'is_approved', 'approved_by', 'notes', 'updated_at'])
                PenaltyEvaluationService.void_auto_penalties_for_attendance(
                    rec,
                    actor=actor,
                    reason=f"اعتماد إجازة {lr.request_number} لنفس التاريخ",
                    request=request,
                )
            else:
                sched = AttendanceService.get_schedule_for_employee(lr.employee, work_date=d)
                rec = AttendanceRecord(
                    employee=lr.employee,
                    work_date=d,
                    schedule=sched,
                    assigned_branch_snapshot=lr.employee.assigned_branch,
                    status='on_leave',
                    is_approved=True,
                    approved_by=actor,
                    notes=f"إجازة معتمدة: {lr.request_number}",
                )
                AttendanceService._snapshot_schedule(rec, sched)
                rec.save()

    @classmethod
    def _sync_draft_payroll_for_leave(cls, lr: LeaveRequest, extra_ranges=None, actor=None, request=None):
        """Auto-sync matching draft PayrollRuns overlapping the leave's period(s)."""
        from hr.models import PayrollRun
        from hr.payroll_service import PayrollService
        ranges = [(lr.start_date, lr.end_date)]
        if extra_ranges:
            ranges.extend(extra_ranges)
        seen_ids = set()
        for s_d, e_d in ranges:
            runs = PayrollRun.objects.select_for_update().filter(
                status='draft',
                period_start__lte=e_d,
                period_end__gte=s_d,
                entries__employee=lr.employee,
            ).distinct()
            for run in runs:
                if run.pk not in seen_ids:
                    seen_ids.add(run.pk)
                    PayrollService.sync_draft_run(run, actor=actor, request=request)

    @classmethod
    def _record_ledger(
        cls,
        *,
        balance: LeaveBalance,
        entry_type: str,
        delta_days: Decimal,
        reason: str = '',
        actor=None,
        leave_request: Optional[LeaveRequest] = None,
        rule_snapshot: Optional[Dict] = None,
    ):
        LeaveBalanceLedger.objects.create(
            balance=balance,
            employee=balance.employee,
            leave_type=balance.leave_type,
            year=balance.year,
            entry_type=entry_type,
            delta_days=delta_days,
            balance_after=balance.remaining_days,
            rule_snapshot=rule_snapshot or {},
            leave_request=leave_request,
            reason=reason,
            actor=actor,
        )

    @classmethod
    @transaction.atomic
    def ensure_employee_balances(cls, employee: Employee, year: int, actor=None):
        """
        Idempotently creates LeaveBalance rows for active LeaveTypes for `year`
        using effective-dated LeaveEntitlementRules (or default_annual_quota fallback).
        Never retroactively mutates existing balances for historical years.
        """
        HRSeedService.ensure_defaults()
        balances = []
        for lt in LeaveType.objects.filter(is_active=True):
            existing = LeaveBalance.objects.filter(employee=employee, leave_type=lt, year=year).first()
            if existing:
                balances.append(existing)
                continue
            entitled, rule, meta = cls.calculate_annual_entitlement(employee, lt, year)
            bal = LeaveBalance.objects.create(
                employee=employee,
                leave_type=lt,
                year=year,
                entitled_days=entitled,
                carried_over_days=Decimal('0.0'),
                adjustment_days=Decimal('0.0'),
                used_days=Decimal('0.0'),
                pending_days=Decimal('0.0'),
                applied_rule=rule,
                last_recalculated_at=timezone.now(),
            )
            cls._record_ledger(
                balance=bal,
                entry_type='initial_grant',
                delta_days=entitled,
                reason=f"استحقاق سنوي تلقائي لعام {year}",
                actor=actor,
                rule_snapshot=meta,
            )
            balances.append(bal)
        return balances

    @classmethod
    @transaction.atomic
    def recalculate_balance(cls, employee: Employee, leave_type: LeaveType, year: int, actor=None, reason: str = '', request=None) -> LeaveBalance:
        """
        Explicitly recalculates a current/future year's entitled_days against current rules
        (blocks mutating closed historical years < current year and blocks dropping total below used+pending).
        """
        if year < timezone.localdate().year:
            raise ValidationError("لا يمكن إعادة احتساب أرصدة السنوات السابقة حفاظاً على الدقة التاريخية.")
        cls.ensure_employee_balances(employee, year, actor=actor)
        bal = LeaveBalance.objects.select_for_update().get(employee=employee, leave_type=leave_type, year=year)
        entitled, rule, meta = cls.calculate_annual_entitlement(employee, leave_type, year)
        new_total = entitled + bal.carried_over_days + bal.adjustment_days
        if new_total < (bal.used_days + bal.pending_days):
            raise ValidationError(
                f"لا يمكن خفض الاستحقاق الإجمالي للموظف {employee.full_name} ({new_total} يوم) "
                f"عن الأيام المستهلكة والمعلقة ({bal.used_days + bal.pending_days} يوم)."
            )
        delta = entitled - bal.entitled_days
        if delta != Decimal('0.0'):
            prev_entitled = bal.entitled_days
            bal.entitled_days = entitled
            bal.applied_rule = rule
            bal.last_recalculated_at = timezone.now()
            bal.save(update_fields=['entitled_days', 'applied_rule', 'last_recalculated_at', 'updated_at'])
            cls._record_ledger(
                balance=bal,
                entry_type='bracket_upgrade' if delta > 0 else 'proration',
                delta_days=delta,
                reason=reason or f"إعادة احتساب الاستحقاق لعام {year}",
                actor=actor,
                rule_snapshot=meta,
            )
            if actor is not None:
                AuditLogService.log(
                    action_type='LEAVE_BALANCE_RECALCULATED',
                    module='hr',
                    actor=actor,
                    record_id=bal.pk,
                    record_name=f"{employee.employee_code} - {leave_type.code} ({year})",
                    previous_values={'entitled_days': str(prev_entitled)},
                    new_values={'entitled_days': str(entitled), 'delta_days': str(delta)},
                    reason=reason or f"إعادة احتساب الاستحقاق لعام {year}",
                    description=f"إعادة احتساب رصيد ({leave_type.name}) للموظف {employee.full_name} لعام {year}: {prev_entitled} -> {entitled}",
                    request=request,
                )
        return bal

    @classmethod
    @transaction.atomic
    def adjust_balance(
        cls,
        *,
        employee: Employee,
        leave_type: LeaveType,
        year: int,
        delta_days: Optional[Decimal] = None,
        target_remaining: Optional[Decimal] = None,
        reason: str = '',
        actor,
        request=None,
    ) -> LeaveBalance:
        """
        Manually adjusts an employee's vacation balance (requires `hr:leaves/manage_balances` + DataScope).
        Writes an immutable LeaveBalanceLedger(entry_type='manual_adjustment') + SecurityAuditLog + notification.
        """
        if not has_perm_or_admin(actor, 'hr:leaves/manage_balances'):
            raise ValidationError("ليس لديك صلاحية تعديل أرصدة الإجازات.")
        if not can_user_access_object(actor, employee, 'manage'):
            raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")
        reason_clean = (reason or '').strip()
        if not reason_clean:
            raise ValidationError("يجب إدخال سبب تعديل رصيد الإجازات.")

        pool_lt = cls._get_balance_leave_type(leave_type)
        cls.ensure_employee_balances(employee, year, actor=actor)
        bal = LeaveBalance.objects.select_for_update().get(employee=employee, leave_type=pool_lt, year=year)

        if target_remaining is not None:
            t_rem = Decimal(str(target_remaining)).quantize(Decimal('0.1'))
            delta = (t_rem - bal.remaining_days).quantize(Decimal('0.1'))
        elif delta_days is not None:
            delta = Decimal(str(delta_days)).quantize(Decimal('0.1'))
        else:
            raise ValidationError("يجب تحديد مقدار التعديل أو الرصيد المستهدف.")

        if delta == Decimal('0.0'):
            return bal

        new_total = bal.entitled_days + bal.carried_over_days + bal.adjustment_days + delta
        if new_total < (bal.used_days + bal.pending_days):
            raise ValidationError(
                f"لا يمكن خفض الرصيد الإجمالي ({new_total} يوم) عن الأيام المستهلكة والمعلقة ({bal.used_days + bal.pending_days} يوم)."
            )

        prev_rem = bal.remaining_days
        bal.adjustment_days = (bal.adjustment_days + delta).quantize(Decimal('0.1'))
        bal.save(update_fields=['adjustment_days', 'updated_at'])

        ledger = LeaveBalanceLedger.objects.create(
            balance=bal,
            employee=bal.employee,
            leave_type=bal.leave_type,
            year=bal.year,
            entry_type='manual_adjustment',
            delta_days=delta,
            balance_after=bal.remaining_days,
            reason=reason_clean,
            actor=actor,
        )
        AuditLogService.log(
            action_type='LEAVE_BALANCE_ADJUSTED',
            module='hr',
            actor=actor,
            record_id=bal.pk,
            record_name=f"{employee.employee_code} - {pool_lt.code} ({year})",
            previous_values={'remaining_days': str(prev_rem)},
            new_values={'remaining_days': str(bal.remaining_days), 'delta_days': str(delta)},
            reason=reason_clean,
            description=f"تعديل رصيد ({pool_lt.name}) للموظف {employee.full_name} بمقدار {delta:+} يوم (الرصيد الجديد: {bal.remaining_days})",
            request=request,
        )
        _emit_hr_notification(
            'hr.leave_balance_adjusted',
            bal,
            actor,
            title=f"تم تعديل رصيد إجازاتك ({pool_lt.name} - {year})",
            body=f"تم تعديل رصيدك بمقدار {delta:+} يوم ليصبح الرصيد المتبقي {bal.remaining_days} يوم. السبب: {reason_clean}",
            dedupe_key=f"hr.leave_balance_adjusted:ledger:{ledger.pk}",
        )
        return bal

    @classmethod
    def _get_balance_leave_type(cls, leave_type: LeaveType) -> LeaveType:
        """If leave_type deducts from a parent pool (e.g. Casual -> Annual), return parent."""
        return leave_type.deducts_from_parent_type or leave_type

    @classmethod
    def preview_request(
        cls,
        *,
        employee: Employee,
        leave_type: LeaveType,
        start_date: date,
        end_date: date,
        is_half_day: bool = False,
        half_day_period: str = '',
        exclude_request_id: Optional[int] = None,
    ) -> Dict:
        """Read-only preview for AJAX form feedback (working days, balances, overlaps, warnings)."""
        errors = []
        warnings = []
        if end_date < start_date:
            return {'valid': False, 'errors': ['تاريخ النهاية يجب أن يكون بعد أو يساوي تاريخ البداية.']}
        if start_date.year != end_date.year:
            return {
                'valid': False,
                'errors': [
                    'لا يمكن أن يمتد طلب الإجازة الواحد عبر سنتين ميلاديتين مختلفتين. '
                    'يرجى إنشاء طلبين منفصلين (طلب حتى 31 ديسمبر وطلب يبدأ من 1 يناير).'
                ],
            }
        if is_half_day:
            if start_date != end_date:
                return {'valid': False, 'errors': ['إجازة نصف اليوم مسموحة ليوم عمل واحد فقط (تاريخ البداية يساوي تاريخ النهاية).']}
            if half_day_period not in ('first_half', 'second_half'):
                errors.append('يرجى تحديد فترة نصف اليوم (النصف الأول أو النصف الثاني).')

        days_count = cls.calculate_working_days(
            start_date, end_date, leave_type=leave_type, employee=employee, is_half_day=is_half_day
        )
        if days_count <= 0:
            errors.append('الفترة المختارة تقع بالكامل ضمن العطلات الأسبوعية أو الرسمية (0 أيام عمل).')
        if leave_type.max_consecutive_days and days_count > leave_type.max_consecutive_days:
            errors.append(f'الحد الأقصى المتصل لإجازة ({leave_type.name}) هو {leave_type.max_consecutive_days} أيام.')

        # Min service months check
        if leave_type.min_service_months_to_use:
            svc_months = cls.get_service_months(employee, start_date)
            if svc_months < leave_type.min_service_months_to_use:
                errors.append(
                    f'يتطلب نوع الإجازة ({leave_type.name}) إتمام {leave_type.min_service_months_to_use} أشهر خدمة على الأقل (الحالي: {svc_months} شهر).'
                )

        # Max career occurrences check
        if leave_type.max_occurrences_career:
            occ_qs = LeaveRequest.objects.filter(
                employee=employee, leave_type=leave_type, status__in=('pending', 'approved')
            )
            if exclude_request_id:
                occ_qs = occ_qs.exclude(pk=exclude_request_id)
            if occ_qs.count() >= leave_type.max_occurrences_career:
                errors.append(
                    f'تم استنفاد الحد الأقصى لمرات استخدام ({leave_type.name}) طوال مدة الخدمة ({leave_type.max_occurrences_career}).'
                )

        # Overlap check
        overlap_qs = LeaveRequest.objects.filter(
            employee=employee,
            status__in=('pending', 'approved'),
            start_date__lte=end_date,
            end_date__gte=start_date,
        )
        if exclude_request_id:
            overlap_qs = overlap_qs.exclude(pk=exclude_request_id)
        if overlap_qs.exists():
            errors.append('يوجد طلب إجازة آخر متداخل مع نفس الفترة لهذا الموظف.')

        # Balance check (respects parent pool if deducts_from_parent_type is set)
        pool_lt = cls._get_balance_leave_type(leave_type)
        entitled, rule, _ = cls.calculate_annual_entitlement(employee, pool_lt, start_date.year)
        bal = LeaveBalance.objects.filter(employee=employee, leave_type=pool_lt, year=start_date.year).first()
        remaining = bal.remaining_days if bal else entitled

        if leave_type.deducts_from_parent_type_id:
            warnings.append(f'سيتم خصم هذه الإجازة من رصيد ({pool_lt.name}) وفقاً لإعدادات النظام.')
            # Also check child annual cap if default_annual_quota > 0
            if leave_type.default_annual_quota > 0:
                used_child_qs = LeaveRequest.objects.filter(
                    employee=employee,
                    leave_type=leave_type,
                    start_date__year=start_date.year,
                    status__in=('pending', 'approved'),
                )
                if exclude_request_id:
                    used_child_qs = used_child_qs.exclude(pk=exclude_request_id)
                used_child = used_child_qs.aggregate(s=Sum('days_count'))['s'] or Decimal('0.0')
                if used_child + days_count > leave_type.default_annual_quota:
                    errors.append(
                        f'تتجاوز المدة الحد السنوي المسموح لـ ({leave_type.name}) وهو {leave_type.default_annual_quota} يوم (المستخدم/المعلق: {used_child}).'
                    )

        if leave_type.is_paid and (pool_lt.default_annual_quota > 0 or entitled > 0) and days_count > remaining:
            errors.append(
                f'رصيد إجازة ({pool_lt.name}) المتبقي ({remaining} يوم) لا يكفي للمدة المطلوبة ({days_count} يوم).'
            )

        return {
            'valid': len(errors) == 0,
            'days_count': str(days_count),
            'pool_leave_type': pool_lt.name,
            'entitled_days': str(bal.entitled_days if bal else entitled),
            'remaining_days': str(remaining),
            'service_years': str(cls.get_service_years(employee, start_date)),
            'applied_rule': rule.name if rule else 'الرصيد الافتراضي',
            'requires_attachment': leave_type.requires_attachment,
            'errors': errors,
            'warnings': warnings,
        }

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
        if actor is not None:
            if not has_perm_or_admin(actor, 'hr:leaves/manage_balances'):
                raise ValidationError("ليس لديك صلاحية ترحيل أرصدة الإجازات.")
            if not can_user_access_object(actor, employee, 'manage'):
                raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")
        if not leave_type.allow_carry_over:
            raise ValidationError(f"نوع الإجازة ({leave_type.name}) لا يقبل ترحيل الرصيد.")
        if to_year <= from_year:
            raise ValidationError("سنة الترحيل المستهدفة يجب أن تكون أحدث من السنة المصدر.")
        days = Decimal(str(days))
        if days <= 0:
            raise ValidationError("عدد الأيام المرحّلة يجب أن يكون أكبر من صفر.")
        cls.ensure_employee_balances(employee, from_year, actor=actor)
        cls.ensure_employee_balances(employee, to_year, actor=actor)

        src = LeaveBalance.objects.select_for_update().get(employee=employee, leave_type=leave_type, year=from_year)
        if days > src.remaining_days:
            raise ValidationError(
                f"الأيام المطلوب ترحيلها ({days}) تتجاوز الرصيد المتبقي لعام {from_year} ({src.remaining_days})."
            )
        dst = LeaveBalance.objects.select_for_update().get(employee=employee, leave_type=leave_type, year=to_year)
        if leave_type.max_carryover_days is not None and (dst.carried_over_days + days) > leave_type.max_carryover_days:
            raise ValidationError(
                f"الحد الأقصى للترحيل المسموح لـ ({leave_type.name}) هو {leave_type.max_carryover_days} يوم "
                f"(المرحل حالياً: {dst.carried_over_days} يوم)."
            )
        src.adjustment_days -= days
        src.save(update_fields=['adjustment_days', 'updated_at'])
        cls._record_ledger(
            balance=src,
            entry_type='carryover_out',
            delta_days=-days,
            reason=notes or f"ترحيل إلى عام {to_year}",
            actor=actor,
        )

        dst.carried_over_days += days
        dst.carryover_approved_by = actor
        dst.carryover_approved_at = timezone.now()
        dst.save(update_fields=['carried_over_days', 'carryover_approved_by', 'carryover_approved_at', 'updated_at'])
        cls._record_ledger(
            balance=dst,
            entry_type='carryover_in',
            delta_days=days,
            reason=notes or f"ترحيل من عام {from_year}",
            actor=actor,
        )

        AuditLogService.log(
            action_type='LEAVE_CARRYOVER_APPROVED',
            module='hr',
            actor=actor,
            record_id=dst.pk,
            record_name=str(dst),
            new_values={'from_year': from_year, 'to_year': to_year, 'carried_over_days': str(days)},
            reason=notes,
            description=f"اعتماد ترحيل {days} يوم إجازة ({leave_type.name}) للموظف {employee.employee_code} من {from_year} إلى {to_year}",
            request=request,
        )
        _emit_hr_notification(
            'hr.leave_balance_adjusted',
            dst,
            actor,
            title=f"تم ترحيل رصيد إجازاتك ({leave_type.name} - {to_year})",
            body=f"تم ترحيل {days} يوم من عام {from_year} إلى عام {to_year} ليصبح الرصيد المتبقي {dst.remaining_days} يوم.",
            dedupe_key=f"hr.leave_carryover:{dst.pk}:{from_year}:{to_year}:{dst.carried_over_days}",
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
    def _validate_request_rules(
        cls,
        *,
        employee: Employee,
        leave_type: LeaveType,
        start_date: date,
        end_date: date,
        attachment,
        is_half_day: bool = False,
        half_day_period: str = '',
        exclude_request_id: Optional[int] = None,
        allow_inactive_leave_type_id: Optional[int] = None,
    ) -> Tuple[Decimal, LeaveBalance]:
        if not leave_type.is_active and leave_type.pk != allow_inactive_leave_type_id:
            raise ValidationError(f"نوع الإجازة ({leave_type.name}) غير نشط حالياً ولا يمكن استخدامه.")
        if employee.employment_status in ('dismissed', 'resigned'):
            raise ValidationError("لا يمكن تقديم طلب إجازة لموظف منتهي خدمته.")
        if end_date < start_date:
            raise ValidationError("تاريخ النهاية يجب أن يكون بعد أو يساوي تاريخ البداية.")
        if start_date.year != end_date.year:
            raise ValidationError(
                "لا يمكن أن يمتد طلب الإجازة الواحد عبر سنتين ميلاديتين مختلفتين. "
                "يرجى إنشاء طلبين منفصلين (طلب حتى 31 ديسمبر وطلب يبدأ من 1 يناير)."
            )
        if is_half_day:
            if start_date != end_date:
                raise ValidationError("إجازة نصف اليوم مسموحة ليوم عمل واحد فقط (تاريخ البداية يساوي تاريخ النهاية).")
            if half_day_period not in ('first_half', 'second_half'):
                raise ValidationError("يجب تحديد فترة نصف اليوم (النصف الأول أو النصف الثاني).")
        if leave_type.requires_attachment and not attachment:
            raise ValidationError(f"نوع الإجازة ({leave_type.name}) يتطلب إرفاق مستند أو تقرير طبي.")

        days_count = cls.calculate_working_days(
            start_date, end_date, leave_type=leave_type, employee=employee, is_half_day=is_half_day
        )
        if days_count <= 0:
            raise ValidationError("الفترة المختارة تقع بالكامل ضمن العطلات الأسبوعية أو الرسمية (0 أيام عمل).")
        if leave_type.max_consecutive_days and days_count > leave_type.max_consecutive_days:
            raise ValidationError(f"الحد الأقصى المتصل لإجازة ({leave_type.name}) هو {leave_type.max_consecutive_days} أيام.")

        if leave_type.min_service_months_to_use:
            svc_months = cls.get_service_months(employee, start_date)
            if svc_months < leave_type.min_service_months_to_use:
                raise ValidationError(
                    f"يتطلب نوع الإجازة ({leave_type.name}) إتمام {leave_type.min_service_months_to_use} أشهر خدمة على الأقل."
                )

        if leave_type.max_occurrences_career:
            occ_qs = LeaveRequest.objects.select_for_update().filter(
                employee=employee, leave_type=leave_type, status__in=('pending', 'approved')
            )
            if exclude_request_id:
                occ_qs = occ_qs.exclude(pk=exclude_request_id)
            if occ_qs.count() >= leave_type.max_occurrences_career:
                raise ValidationError(
                    f"تم استنفاد الحد الأقصى لمرات استخدام ({leave_type.name}) طوال مدة الخدمة ({leave_type.max_occurrences_career})."
                )

        # Overlap validation
        overlap_qs = LeaveRequest.objects.select_for_update().filter(
            employee=employee,
            status__in=('pending', 'approved'),
            start_date__lte=end_date,
            end_date__gte=start_date,
        )
        if exclude_request_id:
            overlap_qs = overlap_qs.exclude(pk=exclude_request_id)
        if overlap_qs.exists():
            raise ValidationError("يوجد طلب إجازة آخر متداخل مع نفس الفترة لهذا الموظف.")

        # Child annual cap when deducting from parent type
        if leave_type.deducts_from_parent_type_id and leave_type.default_annual_quota > 0:
            used_child_qs = LeaveRequest.objects.select_for_update().filter(
                employee=employee,
                leave_type=leave_type,
                start_date__year=start_date.year,
                status__in=('pending', 'approved'),
            )
            if exclude_request_id:
                used_child_qs = used_child_qs.exclude(pk=exclude_request_id)
            used_child = used_child_qs.aggregate(s=Sum('days_count'))['s'] or Decimal('0.0')
            if used_child + days_count > leave_type.default_annual_quota:
                raise ValidationError(
                    f"المدة المطلوبة تتجاوز الحد السنوي لـ ({leave_type.name}) وهو {leave_type.default_annual_quota} يوم."
                )

        pool_lt = cls._get_balance_leave_type(leave_type)
        cls.ensure_employee_balances(employee, start_date.year)
        bal = LeaveBalance.objects.select_for_update().get(
            employee=employee, leave_type=pool_lt, year=start_date.year
        )
        if leave_type.is_paid and (pool_lt.default_annual_quota > 0 or bal.entitled_days > 0) and days_count > bal.remaining_days:
            raise ValidationError(
                f"رصيد إجازة ({pool_lt.name}) المتبقي ({bal.remaining_days} يوم) لا يكفي للمدة المطلوبة ({days_count} يوم)."
            )
        return days_count, bal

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
        is_half_day: bool = False,
        half_day_period: str = '',
        request=None,
    ) -> LeaveRequest:
        norm_period = (half_day_period or '').strip() if is_half_day else ''
        days_count, bal = cls._validate_request_rules(
            employee=employee,
            leave_type=leave_type,
            start_date=start_date,
            end_date=end_date,
            attachment=attachment,
            is_half_day=is_half_day,
            half_day_period=norm_period,
        )

        req_num = cls._next_request_number(start_date.year)
        is_self = bool(employee.user_id and actor and actor.pk == employee.user_id)
        can_auto_approve = bool(
            actor
            and has_perm_or_admin(actor, 'hr:leaves/approve')
            and can_user_access_object(actor, employee, 'manage')
        )

        clean_attachment = None
        if attachment is not None:
            from django.core.files.base import ContentFile
            from master_data.media_service import optimize_image_bytes, validate_uploaded_file
            safe_name, detected_mime, raw_bytes = validate_uploaded_file(attachment)
            final_bytes = optimize_image_bytes(raw_bytes, detected_mime)
            clean_attachment = ContentFile(final_bytes, name=safe_name)

        if not leave_type.is_paid:
            from hr.models import PayrollEntry
            locked = PayrollEntry.objects.filter(
                employee=employee,
                payroll_run__status__in=('approved', 'partially_paid', 'paid'),
                payroll_run__period_start__lte=end_date,
                payroll_run__period_end__gte=start_date,
            ).select_related('payroll_run').first()
            if locked:
                pr = locked.payroll_run
                raise ValidationError(
                    f"لا يمكن تسجيل إجازة غير مدفوعة ضمن فترة كشف مرتبات معتمد "
                    f"({pr.run_code} — الفترة {pr.period_start} إلى {pr.period_end}). "
                    "يرجى تسجيل تسوية/خصم في شهر مرتب مفتوح بدلاً من ذلك."
                )

        now = timezone.now()
        lr = LeaveRequest.objects.create(
            request_number=req_num,
            employee=employee,
            leave_type=leave_type,
            start_date=start_date,
            end_date=end_date,
            is_half_day=bool(is_half_day),
            half_day_period=norm_period,
            days_count=days_count,
            reason=(reason or '').strip(),
            attachment=clean_attachment,
            status='approved' if can_auto_approve else 'pending',
            approved_by=actor if can_auto_approve else None,
            approved_at=now if can_auto_approve else None,
            decision_notes='اعتماد تلقائي لصلاحية مقدم الطلب' if can_auto_approve else '',
            created_by=actor,
        )

        if can_auto_approve:
            cls._sync_attendance_on_leave_approved(lr, actor=actor, request=request)
            bal.used_days += days_count
            bal.save(update_fields=['used_days', 'updated_at'])
            cls._record_ledger(
                balance=bal,
                entry_type='leave_approved',
                delta_days=-days_count,
                reason=f"اعتماد تلقائي لطلب إجازة {lr.request_number} ({leave_type.name})",
                actor=actor,
                leave_request=lr,
            )
            LeaveApprovalLog.objects.create(
                leave_request=lr,
                action='approved',
                actor=actor,
                status_before='',
                status_after='approved',
                is_self_approval=is_self,
                notes=lr.reason or 'اعتماد تلقائي',
            )
            AuditLogService.log(
                action_type='LEAVE_APPROVED',
                module='hr',
                actor=actor,
                record_id=lr.pk,
                record_name=lr.request_number,
                new_values={'employee': employee.employee_code, 'leave_type': leave_type.code, 'days': str(days_count), 'auto_approved': True},
                description=f"اعتماد تلقائي لطلب إجازة {lr.request_number} للموظف {employee.full_name} ({days_count} يوم)",
                request=request,
            )
            if not is_self:
                _emit_hr_notification(
                    'hr.leave_approved',
                    lr,
                    actor,
                    title=f"تم اعتماد إجازتك ({lr.request_number})",
                    body=f"تم تسجيل واعتماد إجازة ({leave_type.name}) لمدة {days_count} يوم من {start_date} إلى {end_date}.",
                )
            cls._sync_draft_payroll_for_leave(lr, actor=actor, request=request)
        else:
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
            _emit_hr_notification(
                'hr.leave_requested',
                lr,
                actor,
                title=f"طلب إجازة جديد ({lr.request_number})",
                body=f"قدم {employee.full_name} طلب إجازة ({leave_type.name}) لمدة {days_count} يوم من {start_date} إلى {end_date}.",
            )
        return lr

    @classmethod
    def get_locking_payroll_run(
        cls,
        lr: LeaveRequest,
        *,
        new_start: date = None,
        new_end: date = None,
        new_leave_type: LeaveType = None,
    ):
        """Returns the finalized PayrollRun locking this leave's old or new period, or None."""
        from hr.models import PayrollEntry
        check_unpaid = (not lr.leave_type.is_paid) or (new_leave_type is not None and not new_leave_type.is_paid)
        if not check_unpaid:
            return None
        ranges = [(lr.start_date, lr.end_date)]
        if new_start is not None and new_end is not None:
            ranges.append((new_start, new_end))
        for s_d, e_d in ranges:
            entry = (
                PayrollEntry.objects.select_related('payroll_run')
                .filter(
                    employee=lr.employee,
                    payroll_run__status__in=('approved', 'partially_paid', 'paid'),
                    payroll_run__period_start__lte=e_d,
                    payroll_run__period_end__gte=s_d,
                )
                .first()
            )
            if entry:
                return entry.payroll_run
        return None

    @classmethod
    def is_leave_locked_by_payroll(
        cls,
        lr: LeaveRequest,
        *,
        new_start: date = None,
        new_end: date = None,
        new_leave_type: LeaveType = None,
    ) -> bool:
        """Returns True if an approved/partially_paid/paid PayrollRun locks this leave's old or new period."""
        return cls.get_locking_payroll_run(
            lr, new_start=new_start, new_end=new_end, new_leave_type=new_leave_type
        ) is not None

    @classmethod
    def can_edit_request(cls, lr: LeaveRequest, actor) -> bool:
        if not actor or not lr:
            return False
        if lr.status == 'pending':
            is_owner = bool((lr.employee.user_id and lr.employee.user_id == actor.pk) or lr.created_by_id == actor.pk)
            can_manage = bool(has_perm_or_admin(actor, 'hr:leaves/edit') and can_user_access_object(actor, lr, 'manage'))
            if not (can_manage or (is_owner and has_perm_or_admin(actor, 'hr:leaves/edit'))):
                return False
            return not cls.is_leave_locked_by_payroll(lr)
        if lr.status == 'approved':
            can_approve = bool(has_perm_or_admin(actor, 'hr:leaves/approve') and can_user_access_object(actor, lr, 'approve'))
            if not can_approve:
                return False
            return not cls.is_leave_locked_by_payroll(lr)
        return False

    @classmethod
    @transaction.atomic
    def update_request(
        cls,
        *,
        lr: LeaveRequest,
        leave_type: LeaveType,
        start_date: date,
        end_date: date,
        actor,
        reason: str = '',
        attachment=None,
        is_half_day: Optional[bool] = None,
        half_day_period: Optional[str] = None,
        request=None,
    ) -> LeaveRequest:
        """
        Atomically edits a PENDING or APPROVED leave request:
        - `pending`: enforces ownership / DataScope + hr:leaves/edit + payroll lock; releases old pending_days, validates, reserves new pending_days.
        - `approved`: requires hr:leaves/approve within approve DataScope; blocks if locked by a finalized payroll run;
          atomically refunds old used_days (+ ledger), clears unpunched auto-created on_leave AttendanceRecords,
          re-validates overlaps/balances, deducts new used_days (+ ledger), syncs new on_leave AttendanceRecords,
          syncs draft payroll, emits `hr.leave_updated`, and preserves audit history.
        - Any ValidationError rolls back the entire transaction cleanly.
        """
        lr = LeaveRequest.objects.select_for_update().select_related('employee', 'leave_type').get(pk=lr.pk)
        if lr.status not in ('pending', 'approved'):
            raise ValidationError("يمكن تعديل طلبات الإجازات قيد المراجعة أو المعتمدة فقط.")

        is_owner = bool(actor and ((lr.employee.user_id and lr.employee.user_id == actor.pk) or lr.created_by_id == actor.pk))
        can_manage = bool(actor and has_perm_or_admin(actor, 'hr:leaves/edit') and can_user_access_object(actor, lr, 'manage'))
        can_approve = bool(actor and has_perm_or_admin(actor, 'hr:leaves/approve') and can_user_access_object(actor, lr, 'approve'))

        if lr.status == 'pending':
            if not can_manage and not (is_owner and has_perm_or_admin(actor, 'hr:leaves/edit')):
                raise ValidationError("غير مصرح لك بتعديل طلب الإجازة هذا.")
        else:  # approved
            if not can_approve:
                raise ValidationError("تعديل الإجازة المعتمدة يتطلب صلاحية اعتماد الإجازات ضمن نطاق صلاحياتك.")

        locked_run = cls.get_locking_payroll_run(lr, new_start=start_date, new_end=end_date, new_leave_type=leave_type)
        if locked_run:
            raise ValidationError(
                f"لا يمكن تعديل إجازة بدون أجر مرتبطة بفترة كشف مرتبات معتمد "
                f"({locked_run.run_code} — الفترة {locked_run.period_start} إلى {locked_run.period_end})."
            )

        eff_half_day = lr.is_half_day if is_half_day is None else bool(is_half_day)
        eff_period = (lr.half_day_period if half_day_period is None else (half_day_period or '').strip()) if eff_half_day else ''

        old_status = lr.status
        old_start = lr.start_date
        old_end = lr.end_date
        old_days = lr.days_count
        old_leave_type = lr.leave_type
        old_values = {
            'leave_type': old_leave_type.code,
            'start_date': old_start.isoformat(),
            'end_date': old_end.isoformat(),
            'days_count': str(old_days),
            'is_half_day': lr.is_half_day,
            'status': old_status,
        }

        # Step 1: Release old balance reservation / refund old used_days
        old_pool_lt = cls._get_balance_leave_type(old_leave_type)
        old_bal = LeaveBalance.objects.select_for_update().filter(
            employee=lr.employee, leave_type=old_pool_lt, year=old_start.year
        ).first()
        if old_bal:
            if old_status == 'pending':
                old_bal.pending_days = max(Decimal('0.0'), old_bal.pending_days - old_days)
                old_bal.save(update_fields=['pending_days', 'updated_at'])
            else:
                old_bal.used_days = max(Decimal('0.0'), old_bal.used_days - old_days)
                old_bal.save(update_fields=['used_days', 'updated_at'])
                cls._record_ledger(
                    balance=old_bal,
                    entry_type='leave_cancelled',
                    delta_days=old_days,
                    reason=f"استرداد رصيد لتعديل إجازة معتمدة {lr.request_number}",
                    actor=actor,
                    leave_request=lr,
                )

        # Step 2: If approved, clear unpunched on_leave AttendanceRecords for old date range
        if old_status == 'approved':
            from hr.models import AttendanceRecord
            AttendanceRecord.objects.filter(
                employee=lr.employee,
                status='on_leave',
                check_in_at__isnull=True,
                check_out_at__isnull=True,
                work_date__gte=old_start,
                work_date__lte=old_end,
            ).delete()

        # Step 3: Validate new dates, type, overlaps & balance (rolls back Steps 1-2 on failure)
        effective_attachment = attachment if attachment is not None else lr.attachment
        days_count, new_bal = cls._validate_request_rules(
            employee=lr.employee,
            leave_type=leave_type,
            start_date=start_date,
            end_date=end_date,
            attachment=effective_attachment,
            is_half_day=eff_half_day,
            half_day_period=eff_period,
            exclude_request_id=lr.pk,
            allow_inactive_leave_type_id=old_leave_type.pk,
        )

        # Step 4: Persist updated leave request
        lr.leave_type = leave_type
        lr.start_date = start_date
        lr.end_date = end_date
        lr.is_half_day = eff_half_day
        lr.half_day_period = eff_period
        lr.days_count = days_count
        lr.reason = (reason or '').strip()
        old_attachment_key = lr.attachment.name if lr.attachment else ''
        if attachment is not None:
            from django.core.files.base import ContentFile
            from master_data.media_service import optimize_image_bytes, schedule_storage_deletion, validate_uploaded_file
            safe_name, detected_mime, raw_bytes = validate_uploaded_file(attachment)
            final_bytes = optimize_image_bytes(raw_bytes, detected_mime)
            lr.attachment = ContentFile(final_bytes, name=safe_name)
        lr.save(update_fields=[
            'leave_type', 'start_date', 'end_date', 'is_half_day', 'half_day_period',
            'days_count', 'reason', 'attachment', 'updated_at',
        ])
        if attachment is not None and old_attachment_key and old_attachment_key != (lr.attachment.name if lr.attachment else ''):
            schedule_storage_deletion(old_attachment_key)

        # Step 5: Apply new balance reservation or deduction + attendance sync
        if old_status == 'pending':
            new_bal.pending_days += days_count
            new_bal.save(update_fields=['pending_days', 'updated_at'])
        else:
            cls._sync_attendance_on_leave_approved(lr, actor=actor, request=request)
            new_bal.used_days += days_count
            new_bal.save(update_fields=['used_days', 'updated_at'])
            cls._record_ledger(
                balance=new_bal,
                entry_type='leave_approved',
                delta_days=-days_count,
                reason=f"إعادة خصم رصيد بعد تعديل إجازة معتمدة {lr.request_number} ({leave_type.name})",
                actor=actor,
                leave_request=lr,
            )

        LeaveApprovalLog.objects.create(
            leave_request=lr,
            action='edited',
            actor=actor,
            status_before=old_status,
            status_after=old_status,
            notes=lr.reason,
        )
        AuditLogService.log(
            action_type='LEAVE_UPDATED',
            module='hr',
            actor=actor,
            record_id=lr.pk,
            record_name=lr.request_number,
            previous_values=old_values,
            new_values={
                'leave_type': leave_type.code,
                'start_date': start_date.isoformat(),
                'end_date': end_date.isoformat(),
                'days_count': str(days_count),
                'is_half_day': eff_half_day,
                'status': old_status,
            },
            description=f"تعديل طلب الإجازة ({lr.get_status_display()}) {lr.request_number}",
            request=request,
        )
        if old_status == 'approved':
            _emit_hr_notification(
                'hr.leave_updated',
                lr,
                actor,
                title=f"تم تعديل إجازتك المعتمدة ({lr.request_number})",
                body=f"تم تعديل إجازة ({leave_type.name}) إلى {days_count} يوم من {start_date} إلى {end_date}.",
                dedupe_key=f"hr.leave_updated:leaverequest:{lr.pk}:{timezone.now().strftime('%Y%m%d%H%M%S')}",
            )
            cls._sync_draft_payroll_for_leave(lr, extra_ranges=[(old_start, old_end)], actor=actor, request=request)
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

        locked_run = cls.get_locking_payroll_run(lr)
        if locked_run:
            raise ValidationError(
                f"لا يمكن اعتماد إجازة بدون أجر ضمن فترة كشف مرتبات معتمد "
                f"({locked_run.run_code} — الفترة {locked_run.period_start} إلى {locked_run.period_end})."
            )

        is_self = bool(lr.employee.user_id and actor and actor.pk == lr.employee.user_id)

        cls._sync_attendance_on_leave_approved(lr, actor=actor, request=request)

        pool_lt = cls._get_balance_leave_type(lr.leave_type)
        cls.ensure_employee_balances(lr.employee, lr.start_date.year, actor=actor)
        bal = LeaveBalance.objects.select_for_update().get(
            employee=lr.employee, leave_type=pool_lt, year=lr.start_date.year
        )
        bal.pending_days = max(Decimal('0.0'), bal.pending_days - lr.days_count)
        bal.used_days += lr.days_count
        bal.save(update_fields=['pending_days', 'used_days', 'updated_at'])

        cls._record_ledger(
            balance=bal,
            entry_type='leave_approved',
            delta_days=-lr.days_count,
            reason=f"اعتماد طلب إجازة {lr.request_number} ({lr.leave_type.name})",
            actor=actor,
            leave_request=lr,
        )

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
        _emit_hr_notification(
            'hr.leave_approved',
            lr,
            actor,
            title=f"تم اعتماد إجازتك ({lr.request_number})",
            body=f"تم اعتماد طلب إجازة ({lr.leave_type.name}) لمدة {lr.days_count} يوم من {lr.start_date} إلى {lr.end_date}.",
        )
        cls._sync_draft_payroll_for_leave(lr, actor=actor, request=request)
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

        pool_lt = cls._get_balance_leave_type(lr.leave_type)
        bal = LeaveBalance.objects.select_for_update().filter(
            employee=lr.employee, leave_type=pool_lt, year=lr.start_date.year
        ).first()
        if bal:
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
        _emit_hr_notification(
            'hr.leave_rejected',
            lr,
            actor,
            title=f"تم رفض طلب الإجازة ({lr.request_number})",
            body=f"تم رفض طلب إجازة ({lr.leave_type.name}). السبب: {lr.decision_notes or '—'}",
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

        if lr.status == 'approved':
            locked_run = cls.get_locking_payroll_run(lr)
            if locked_run:
                raise ValidationError(
                    f"لا يمكن إلغاء إجازة بدون أجر معتمدة بعد اعتماد كشف مرتبات الفترة المرتبطة بها "
                    f"({locked_run.run_code} — الفترة {locked_run.period_start} إلى {locked_run.period_end})."
                )

        pool_lt = cls._get_balance_leave_type(lr.leave_type)
        bal = LeaveBalance.objects.select_for_update().filter(
            employee=lr.employee, leave_type=pool_lt, year=lr.start_date.year
        ).first()
        if bal:
            if lr.status == 'pending':
                bal.pending_days = max(Decimal('0.0'), bal.pending_days - lr.days_count)
            elif lr.status == 'approved':
                bal.used_days = max(Decimal('0.0'), bal.used_days - lr.days_count)
            bal.save(update_fields=['pending_days', 'used_days', 'updated_at'])
            if lr.status == 'approved':
                cls._record_ledger(
                    balance=bal,
                    entry_type='leave_cancelled',
                    delta_days=lr.days_count,
                    reason=f"استرداد رصيد إلغاء طلب إجازة {lr.request_number}",
                    actor=actor,
                    leave_request=lr,
                )

        prev = lr.status
        lr.status = 'cancelled'
        lr.decision_notes = (reason or '').strip()
        lr.save(update_fields=['status', 'decision_notes', 'updated_at'])

        if prev == 'approved':
            from hr.models import AttendanceRecord
            AttendanceRecord.objects.filter(
                employee=lr.employee,
                status='on_leave',
                check_in_at__isnull=True,
                check_out_at__isnull=True,
                work_date__gte=lr.start_date,
                work_date__lte=lr.end_date,
            ).delete()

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
        _emit_hr_notification(
            'hr.leave_cancelled',
            lr,
            actor,
            title=f"تم إلغاء طلب الإجازة ({lr.request_number})",
            body=f"تم إلغاء طلب إجازة ({lr.leave_type.name}) للموظف {lr.employee.full_name}.",
        )
        if prev == 'approved':
            cls._sync_draft_payroll_for_leave(lr, actor=actor, request=request)
        return lr

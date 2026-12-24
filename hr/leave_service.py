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
    def format_weekend_days_ar(cls, hr_cfg: Optional[HRSettings] = None) -> str:
        """Human-readable Arabic names for configured HRSettings.weekend_days."""
        if hr_cfg is None:
            hr_cfg = HRSettings.get_settings()
        day_names = {6: 'الأحد', 0: 'الإثنين', 1: 'الثلاثاء', 2: 'الأربعاء', 3: 'الخميس', 4: 'الجمعة', 5: 'السبت'}
        days = hr_cfg.weekend_days if isinstance(hr_cfg.weekend_days, list) else [4, 5]
        order = [4, 5, 6, 0, 1, 2, 3]
        labels = [day_names[d] for d in order if d in days]
        return ' و'.join(labels) if len(labels) == 2 else '، '.join(labels)

    @classmethod
    def get_effective_paid_percentage(cls, lr: LeaveRequest) -> Decimal:
        """
        Authoritative paid percentage for a LeaveRequest.
        Freezes on `lr.policy_snapshot` when captured so future LeaveType edits never
        retroactively alter historical payroll deductions; falls back cleanly for legacy rows.
        """
        snap = lr.policy_snapshot if isinstance(getattr(lr, 'policy_snapshot', None), dict) else {}
        if 'paid_percentage' in snap:
            if not snap.get('is_paid', True):
                return Decimal('0.00')
            try:
                pct = Decimal(str(snap['paid_percentage']))
                return max(Decimal('0.00'), min(Decimal('100.00'), pct))
            except Exception:
                pass
        if not lr.leave_type.is_paid:
            return Decimal('0.00')
        pct = Decimal(str(getattr(lr.leave_type, 'paid_percentage', Decimal('100.00'))))
        return max(Decimal('0.00'), min(Decimal('100.00'), pct))

    @classmethod
    def _build_policy_snapshot(cls, leave_type: LeaveType, hr_cfg: HRSettings) -> Dict:
        eff_paid_pct = (
            max(Decimal('0.00'), min(Decimal('100.00'), Decimal(str(leave_type.paid_percentage))))
            if leave_type.is_paid else Decimal('0.00')
        )
        return {
            'leave_type_code': leave_type.code,
            'leave_type_name': leave_type.name,
            'is_paid': bool(leave_type.is_paid),
            'paid_percentage': str(eff_paid_pct),
            'accrual_mode': leave_type.accrual_mode,
            'counts_weekends_and_holidays': bool(leave_type.counts_weekends_and_holidays),
            'allow_half_day': bool(leave_type.allow_half_day),
            'min_days_per_request': str(leave_type.min_days_per_request) if leave_type.min_days_per_request is not None else None,
            'max_consecutive_days': leave_type.max_consecutive_days,
            'min_notice_days': int(leave_type.min_notice_days or 0),
            'allow_backdated_requests': bool(leave_type.allow_backdated_requests),
            'max_backdate_days': leave_type.max_backdate_days,
            'max_future_booking_days': hr_cfg.max_future_booking_days,
            'requires_attachment': bool(leave_type.requires_attachment),
            'attachment_required_after_days': str(leave_type.attachment_required_after_days) if leave_type.attachment_required_after_days is not None else None,
            'requires_reason': bool(leave_type.requires_reason),
            'allow_negative_balance': bool(leave_type.allow_negative_balance),
            'max_negative_balance_days': str(leave_type.max_negative_balance_days) if leave_type.max_negative_balance_days is not None else None,
            'max_requests_per_year': leave_type.max_requests_per_year,
            'min_service_months_to_use': int(leave_type.min_service_months_to_use or 0),
            'max_occurrences_career': leave_type.max_occurrences_career,
            'allow_self_leave_approval': bool(hr_cfg.allow_self_leave_approval),
            'allow_complementary_half_day_overlap': bool(hr_cfg.allow_complementary_half_day_overlap),
            'lock_paid_leaves_in_finalized_payroll': bool(hr_cfg.lock_paid_leaves_in_finalized_payroll),
            'weekend_days': list(hr_cfg.weekend_days) if isinstance(hr_cfg.weekend_days, list) else [4, 5],
            'captured_at': timezone.now().isoformat(),
        }

    @classmethod
    def _compute_accrued_available(
        cls,
        *,
        employee: Employee,
        pool_lt: LeaveType,
        year: int,
        entitled_days: Decimal,
        carried_over_days: Decimal,
        adjustment_days: Decimal,
        used_days: Decimal,
        pending_days: Decimal,
        as_of_date: date,
        hr_cfg: HRSettings,
    ) -> Tuple[Decimal, bool]:
        """
        Computes available balance respecting `LeaveType.accrual_mode`:
        - `annual_grant`: full annual entitlement is available immediately.
        - `monthly_prorated`: prorates `entitled_days` across elapsed months up to `as_of_date.month`
          (historical past years always accrue 100%).
        Returns `(available_days, is_monthly_prorated)`.
        """
        if getattr(pool_lt, 'accrual_mode', 'annual_grant') != 'monthly_prorated':
            avail = entitled_days + carried_over_days + adjustment_days - used_days - pending_days
            return avail.quantize(Decimal('0.1')), False

        if as_of_date.year > year:
            accrued_entitled = entitled_days
        elif as_of_date.year < year:
            accrued_entitled = Decimal('0.0')
        else:
            start_month = 1
            if employee.hiring_date and employee.hiring_date.year == year:
                start_month = employee.hiring_date.month
            total_months = max(1, 13 - start_month)
            elapsed_months = max(0, min(total_months, as_of_date.month - start_month + 1))
            accrued_entitled = cls._round_days(
                (entitled_days * Decimal(str(elapsed_months))) / Decimal(str(total_months)),
                hr_cfg.proration_rounding or '0.5',
            )
            accrued_entitled = min(entitled_days, accrued_entitled)

        avail = accrued_entitled + carried_over_days + adjustment_days - used_days - pending_days
        return avail.quantize(Decimal('0.1')), True

    @classmethod
    def _evaluate_policy_rules(
        cls,
        *,
        employee: Employee,
        leave_type: LeaveType,
        start_date: date,
        end_date: date,
        is_half_day: bool = False,
        half_day_period: str = '',
        reason: str = '',
        has_attachment: bool = True,
        check_attachment: bool = True,
        check_reason: bool = True,
        exclude_request_id: Optional[int] = None,
        allow_inactive_leave_type_id: Optional[int] = None,
        for_update: bool = False,
        pending_self_days: Decimal = Decimal('0.0'),
        reference_date: Optional[date] = None,
    ) -> Dict:
        """
        Single source of truth for vacation policy evaluation (reused by preview, submit, edit, approve).
        Separates:
        - `hard_errors`: integrity / legal / accounting constraints that can NEVER be overridden.
        - `soft_errors`: configurable HR policy restrictions that may be overridden ONLY with
          `hr:leaves/override_rules` + `manage` scope + mandatory `override_reason`.
        - `warnings`: informational notices (parent pool deduction, monthly accrual cap, negative balance).
        """
        hr_cfg = HRSettings.get_settings()
        today = reference_date or timezone.localdate()
        hard_errors = []
        soft_errors = []
        warnings = []

        if not leave_type.is_active and leave_type.pk != allow_inactive_leave_type_id:
            hard_errors.append(f"نوع الإجازة ({leave_type.name}) غير نشط حالياً ولا يمكن استخدامه.")
        if employee.employment_status in ('dismissed', 'resigned'):
            hard_errors.append("لا يمكن تقديم طلب إجازة لموظف منتهي خدمته.")
        if end_date < start_date:
            hard_errors.append("تاريخ النهاية يجب أن يكون بعد أو يساوي تاريخ البداية.")
            return {
                'hard_errors': hard_errors,
                'soft_errors': soft_errors,
                'warnings': warnings,
                'days_count': Decimal('0.0'),
                'requires_attachment_effective': bool(leave_type.requires_attachment),
                'requires_reason_effective': bool(leave_type.requires_reason),
                'allow_half_day': bool(leave_type.allow_half_day),
                'paid_percentage': str(leave_type.paid_percentage if leave_type.is_paid else Decimal('0.00')),
            }
        if start_date.year != end_date.year:
            hard_errors.append(
                "لا يمكن أن يمتد طلب الإجازة الواحد عبر سنتين ميلاديتين مختلفتين. "
                "يرجى إنشاء طلبين منفصلين (طلب حتى 31 ديسمبر وطلب يبدأ من 1 يناير)."
            )
        if is_half_day:
            if not leave_type.allow_half_day:
                soft_errors.append(f"نوع الإجازة ({leave_type.name}) لا يسمح بطلب إجازة نصف يوم.")
            if start_date != end_date:
                hard_errors.append("إجازة نصف اليوم مسموحة ليوم عمل واحد فقط (تاريخ البداية يساوي تاريخ النهاية).")
            elif half_day_period not in ('first_half', 'second_half'):
                hard_errors.append("يجب تحديد فترة نصف اليوم (النصف الأول أو النصف الثاني).")

        if hard_errors and (start_date.year != end_date.year or (is_half_day and start_date != end_date)):
            return {
                'hard_errors': hard_errors,
                'soft_errors': soft_errors,
                'warnings': warnings,
                'days_count': Decimal('0.0'),
                'requires_attachment_effective': bool(leave_type.requires_attachment),
                'requires_reason_effective': bool(leave_type.requires_reason),
                'allow_half_day': bool(leave_type.allow_half_day),
                'paid_percentage': str(leave_type.paid_percentage if leave_type.is_paid else Decimal('0.00')),
            }

        days_count = cls.calculate_working_days(
            start_date, end_date, leave_type=leave_type, employee=employee, is_half_day=is_half_day
        )
        if days_count <= 0:
            hard_errors.append("الفترة المختارة تقع بالكامل ضمن العطلات الأسبوعية أو الرسمية (0 أيام عمل).")

        # Duration min/max rules (soft)
        if leave_type.min_days_per_request is not None and days_count > 0 and days_count < leave_type.min_days_per_request:
            soft_errors.append(
                f"الحد الأدنى لمدة طلب إجازة ({leave_type.name}) هو {leave_type.min_days_per_request} يوم (المطلوب: {days_count} يوم)."
            )
        if leave_type.max_consecutive_days and days_count > leave_type.max_consecutive_days:
            soft_errors.append(
                f"الحد الأقصى المتصل لإجازة ({leave_type.name}) هو {leave_type.max_consecutive_days} أيام."
            )

        # Notice period, backdating & future booking horizon (soft)
        delta_from_today = (start_date - today).days
        if delta_from_today < 0:
            days_back = abs(delta_from_today)
            if not leave_type.allow_backdated_requests:
                soft_errors.append(f"نوع الإجازة ({leave_type.name}) لا يسمح بتقديم طلبات بأثر رجعي (تاريخ سابق لليوم).")
            elif leave_type.max_backdate_days is not None and days_back > leave_type.max_backdate_days:
                soft_errors.append(
                    f"الحد الأقصى لتقديم إجازة ({leave_type.name}) بأثر رجعي هو {leave_type.max_backdate_days} يوم (التأخير: {days_back} يوم)."
                )
        else:
            if leave_type.min_notice_days and delta_from_today < leave_type.min_notice_days:
                soft_errors.append(
                    f"يتطلب نوع الإجازة ({leave_type.name}) إشعاراً مسبقاً لا يقل عن {leave_type.min_notice_days} يوم قبل تاريخ البداية."
                )
            if hr_cfg.max_future_booking_days is not None and delta_from_today > hr_cfg.max_future_booking_days:
                soft_errors.append(
                    f"لا يمكن التقديم المسبق للإجازة قبل أكثر من {hr_cfg.max_future_booking_days} يوماً من تاريخ البداية."
                )

        # Attachment & reason rules (soft)
        att_threshold = leave_type.attachment_required_after_days
        requires_att_eff = bool(
            leave_type.requires_attachment
            or (att_threshold is not None and days_count > att_threshold)
        )
        if check_attachment and requires_att_eff and not has_attachment:
            if leave_type.requires_attachment:
                soft_errors.append(f"نوع الإجازة ({leave_type.name}) يتطلب إرفاق مستند أو تقرير طبي.")
            else:
                soft_errors.append(
                    f"إجازة ({leave_type.name}) التي تتجاوز {att_threshold} يوم تتطلب إرفاق مستند أو تقرير طبي."
                )
        elif not check_attachment and requires_att_eff:
            if att_threshold is not None and not leave_type.requires_attachment:
                warnings.append(f"تتجاوز المدة {att_threshold} يوم؛ يُلزم إرفاق مستند أو تقرير طبي عند التقديم.")

        requires_reason_eff = bool(leave_type.requires_reason)
        if check_reason and requires_reason_eff and not (reason or '').strip():
            soft_errors.append(f"نوع الإجازة ({leave_type.name}) يتطلب كتابة سبب الإجازة.")

        # Min service months (soft)
        if leave_type.min_service_months_to_use:
            svc_months = cls.get_service_months(employee, start_date)
            if svc_months < leave_type.min_service_months_to_use:
                soft_errors.append(
                    f"يتطلب نوع الإجازة ({leave_type.name}) إتمام {leave_type.min_service_months_to_use} أشهر خدمة على الأقل (الحالي: {svc_months} شهر)."
                )

        # Max requests per year (soft)
        if leave_type.max_requests_per_year:
            yr_qs = LeaveRequest.objects.filter(
                employee=employee,
                leave_type=leave_type,
                start_date__year=start_date.year,
                status__in=('pending', 'approved'),
            )
            if for_update:
                yr_qs = yr_qs.select_for_update()
            if exclude_request_id:
                yr_qs = yr_qs.exclude(pk=exclude_request_id)
            if yr_qs.count() >= leave_type.max_requests_per_year:
                soft_errors.append(
                    f"تم الوصول للحد الأقصى لعدد طلبات ({leave_type.name}) في السنة ({leave_type.max_requests_per_year} طلب)."
                )

        # Max career occurrences (soft)
        if leave_type.max_occurrences_career:
            occ_qs = LeaveRequest.objects.filter(
                employee=employee, leave_type=leave_type, status__in=('pending', 'approved')
            )
            if for_update:
                occ_qs = occ_qs.select_for_update()
            if exclude_request_id:
                occ_qs = occ_qs.exclude(pk=exclude_request_id)
            if occ_qs.count() >= leave_type.max_occurrences_career:
                soft_errors.append(
                    f"تم استنفاد الحد الأقصى لمرات استخدام ({leave_type.name}) طوال مدة الخدمة ({leave_type.max_occurrences_career})."
                )

        # Overlap check (hard — except complementary half-day overlap when configured)
        overlap_qs = LeaveRequest.objects.filter(
            employee=employee,
            status__in=('pending', 'approved'),
            start_date__lte=end_date,
            end_date__gte=start_date,
        )
        if for_update:
            overlap_qs = overlap_qs.select_for_update()
        if exclude_request_id:
            overlap_qs = overlap_qs.exclude(pk=exclude_request_id)
        overlapping = list(overlap_qs)
        if overlapping:
            allow_comp = bool(hr_cfg.allow_complementary_half_day_overlap)
            is_clean_complementary = (
                allow_comp
                and is_half_day
                and start_date == end_date
                and half_day_period in ('first_half', 'second_half')
                and all(
                    ov.is_half_day
                    and ov.start_date == start_date
                    and ov.end_date == end_date
                    and ov.half_day_period in ('first_half', 'second_half')
                    and ov.half_day_period != half_day_period
                    for ov in overlapping
                )
            )
            if is_clean_complementary:
                warnings.append("يوجد طلب نصف يوم آخر متكامل في نفس اليوم (مسموح به وفق سياسات الإجازات).")
            else:
                hard_errors.append("يوجد طلب إجازة آخر متداخل مع نفس الفترة لهذا الموظف.")

        # Parent pool & child annual cap
        pool_lt = cls._get_balance_leave_type(leave_type)
        if leave_type.deducts_from_parent_type_id:
            warnings.append(f"سيتم خصم هذه الإجازة من رصيد ({pool_lt.name}) وفقاً لإعدادات النظام.")
            if leave_type.default_annual_quota > 0:
                used_child_qs = LeaveRequest.objects.filter(
                    employee=employee,
                    leave_type=leave_type,
                    start_date__year=start_date.year,
                    status__in=('pending', 'approved'),
                )
                if for_update:
                    used_child_qs = used_child_qs.select_for_update()
                if exclude_request_id:
                    used_child_qs = used_child_qs.exclude(pk=exclude_request_id)
                used_child = used_child_qs.aggregate(s=Sum('days_count'))['s'] or Decimal('0.0')
                if used_child + days_count > leave_type.default_annual_quota:
                    soft_errors.append(
                        f"المدة المطلوبة تتجاوز الحد السنوي المسموح لـ ({leave_type.name}) وهو {leave_type.default_annual_quota} يوم (المستخدم/المعلق: {used_child})."
                    )

        # Balance check (honors monthly_prorated accrual & allow_negative_balance)
        entitled, rule, _ = cls.calculate_annual_entitlement(employee, pool_lt, start_date.year)
        bal = None
        if for_update:
            cls.ensure_employee_balances(employee, start_date.year)
            bal = LeaveBalance.objects.select_for_update().get(
                employee=employee, leave_type=pool_lt, year=start_date.year
            )
        else:
            bal = LeaveBalance.objects.filter(employee=employee, leave_type=pool_lt, year=start_date.year).first()

        eff_entitled = bal.entitled_days if bal else entitled
        eff_carry = bal.carried_over_days if bal else Decimal('0.0')
        eff_adj = bal.adjustment_days if bal else Decimal('0.0')
        eff_used = bal.used_days if bal else Decimal('0.0')
        eff_pending = max(Decimal('0.0'), (bal.pending_days if bal else Decimal('0.0')) - pending_self_days)

        available_days, is_monthly_prorated = cls._compute_accrued_available(
            employee=employee,
            pool_lt=pool_lt,
            year=start_date.year,
            entitled_days=eff_entitled,
            carried_over_days=eff_carry,
            adjustment_days=eff_adj,
            used_days=eff_used,
            pending_days=eff_pending,
            as_of_date=start_date,
            hr_cfg=hr_cfg,
        )
        if is_monthly_prorated:
            warnings.append(
                f"يُحتسب رصيد ({pool_lt.name}) بنظام الاستحقاق الشهري النسبي (المتاح حتى شهر {start_date.month}: {available_days} يوم)."
            )

        if leave_type.is_paid and (pool_lt.default_annual_quota > 0 or eff_entitled > 0):
            projected_after = (available_days - days_count).quantize(Decimal('0.1'))
            if days_count > available_days:
                if leave_type.allow_negative_balance:
                    max_neg = leave_type.max_negative_balance_days
                    if max_neg is not None and abs(projected_after) > max_neg:
                        soft_errors.append(
                            f"تتجاوز المدة الحد الأقصى للرصيد السالب المسموح لـ ({leave_type.name}) وهو -{max_neg} يوم (المتبقي بعد الطلب: {projected_after} يوم)."
                        )
                    else:
                        warnings.append(
                            f"سيؤدي هذا الطلب إلى رصيد سالب ({projected_after} يوم) وهو مسموح به لنوع ({leave_type.name})."
                        )
                else:
                    soft_errors.append(
                        f"رصيد إجازة ({pool_lt.name}) المتاح ({available_days} يوم) لا يكفي للمدة المطلوبة ({days_count} يوم)."
                    )

        if leave_type.is_paid and leave_type.paid_percentage < Decimal('100.00'):
            warnings.append(f"هذه الإجازة مدفوعة بنسبة {leave_type.paid_percentage}% من الأجر الأساسي.")

        return {
            'hard_errors': hard_errors,
            'soft_errors': soft_errors,
            'warnings': warnings,
            'days_count': days_count,
            'balance': bal,
            'pool_lt': pool_lt,
            'entitled_days': eff_entitled,
            'available_days': available_days,
            'applied_rule': rule,
            'requires_attachment_effective': requires_att_eff,
            'requires_reason_effective': requires_reason_eff,
            'allow_half_day': bool(leave_type.allow_half_day),
            'paid_percentage': str(leave_type.paid_percentage if leave_type.is_paid else Decimal('0.00')),
        }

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
        reason: str = '',
        exclude_request_id: Optional[int] = None,
    ) -> Dict:
        """Read-only preview for AJAX form feedback (working days, balances, overlaps, warnings, policy rules)."""
        ev = cls._evaluate_policy_rules(
            employee=employee,
            leave_type=leave_type,
            start_date=start_date,
            end_date=end_date,
            is_half_day=is_half_day,
            half_day_period=half_day_period,
            reason=reason,
            has_attachment=True,
            check_attachment=False,
            check_reason=False,
            exclude_request_id=exclude_request_id,
            for_update=False,
        )
        all_errors = ev['hard_errors'] + ev['soft_errors']
        pool_lt = ev.get('pool_lt') or cls._get_balance_leave_type(leave_type)
        rule = ev.get('applied_rule')
        return {
            'valid': len(all_errors) == 0,
            'can_override_errors': len(ev['hard_errors']) == 0 and len(ev['soft_errors']) > 0,
            'days_count': str(ev.get('days_count', Decimal('0.0'))),
            'pool_leave_type': pool_lt.name,
            'entitled_days': str(ev.get('entitled_days', Decimal('0.0'))),
            'remaining_days': str(ev.get('available_days', Decimal('0.0'))),
            'service_years': str(cls.get_service_years(employee, start_date)),
            'applied_rule': rule.name if rule else 'الرصيد الافتراضي',
            'requires_attachment': bool(ev.get('requires_attachment_effective', False)),
            'requires_reason': bool(ev.get('requires_reason_effective', False)),
            'allow_half_day': bool(ev.get('allow_half_day', True)),
            'paid_percentage': ev.get('paid_percentage', '100.00'),
            'errors': all_errors,
            'hard_errors': ev['hard_errors'],
            'soft_errors': ev['soft_errors'],
            'warnings': ev['warnings'],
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
        reason: str = '',
        is_half_day: bool = False,
        half_day_period: str = '',
        exclude_request_id: Optional[int] = None,
        allow_inactive_leave_type_id: Optional[int] = None,
        actor=None,
        override_rules: bool = False,
        override_reason: str = '',
        pending_self_days: Decimal = Decimal('0.0'),
    ) -> Tuple[Decimal, LeaveBalance, list]:
        ev = cls._evaluate_policy_rules(
            employee=employee,
            leave_type=leave_type,
            start_date=start_date,
            end_date=end_date,
            is_half_day=is_half_day,
            half_day_period=half_day_period,
            reason=reason,
            has_attachment=bool(attachment),
            check_attachment=True,
            check_reason=True,
            exclude_request_id=exclude_request_id,
            allow_inactive_leave_type_id=allow_inactive_leave_type_id,
            for_update=True,
            pending_self_days=pending_self_days,
        )
        if ev['hard_errors']:
            raise ValidationError(ev['hard_errors'][0])

        overridden_rules = []
        if ev['soft_errors']:
            if override_rules:
                if not actor or not has_perm_or_admin(actor, 'hr:leaves/override_rules'):
                    raise ValidationError("ليس لديك صلاحية تجاوز قيود سياسة الإجازات (hr:leaves/override_rules).")
                if not can_user_access_object(actor, employee, 'manage'):
                    raise ValidationError("الموظف خارج نطاق صلاحياتك لتجاوز قيود الإجازات.")
                if not (override_reason or '').strip():
                    raise ValidationError("يجب إدخال سبب واضح عند تجاوز قيود سياسة الإجازات.")
                overridden_rules = list(ev['soft_errors'])
            else:
                raise ValidationError(ev['soft_errors'][0])

        return ev['days_count'], ev['balance'], overridden_rules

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
        override_rules: bool = False,
        override_reason: str = '',
        request=None,
    ) -> LeaveRequest:
        hr_cfg = HRSettings.get_settings()
        norm_period = (half_day_period or '').strip() if is_half_day else ''
        clean_override_reason = (override_reason or '').strip()
        days_count, bal, overridden_rules = cls._validate_request_rules(
            employee=employee,
            leave_type=leave_type,
            start_date=start_date,
            end_date=end_date,
            attachment=attachment,
            reason=reason,
            is_half_day=is_half_day,
            half_day_period=norm_period,
            actor=actor,
            override_rules=override_rules,
            override_reason=clean_override_reason,
        )

        req_num = cls._next_request_number(start_date.year)
        is_self = bool(employee.user_id and actor and actor.pk == employee.user_id)
        can_auto_approve = bool(
            actor
            and has_perm_or_admin(actor, 'hr:leaves/approve')
            and can_user_access_object(actor, employee, 'manage')
            and (not is_self or hr_cfg.allow_self_leave_approval)
        )

        clean_attachment = None
        if attachment is not None:
            from django.core.files.base import ContentFile
            from master_data.media_service import optimize_image_bytes, validate_uploaded_file
            safe_name, detected_mime, raw_bytes = validate_uploaded_file(attachment)
            final_bytes = optimize_image_bytes(raw_bytes, detected_mime)
            clean_attachment = ContentFile(final_bytes, name=safe_name)

        # Finalized payroll lock (always for unpaid / partial-pay; also for paid when configured)
        needs_payroll_lock = (
            (not leave_type.is_paid)
            or (leave_type.paid_percentage < Decimal('100.00'))
            or bool(hr_cfg.lock_paid_leaves_in_finalized_payroll)
        )
        if needs_payroll_lock:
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
                    f"لا يمكن تسجيل هذه الإجازة ضمن فترة كشف مرتبات معتمد "
                    f"({pr.run_code} — الفترة {pr.period_start} إلى {pr.period_end})."
                )

        now = timezone.now()
        policy_snap = cls._build_policy_snapshot(leave_type, hr_cfg)
        used_override = bool(overridden_rules)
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
            policy_snapshot=policy_snap,
            override_used=used_override,
            override_reason=clean_override_reason if used_override else '',
            created_by=actor,
        )

        if used_override:
            AuditLogService.log(
                action_type='LEAVE_RULE_OVERRIDDEN',
                module='hr',
                actor=actor,
                record_id=lr.pk,
                record_name=lr.request_number,
                new_values={
                    'employee': employee.employee_code,
                    'leave_type': leave_type.code,
                    'overridden_rules': overridden_rules,
                    'override_reason': clean_override_reason,
                },
                reason=clean_override_reason,
                description=f"تجاوز قيود سياسة الإجازات لطلب {lr.request_number} للموظف {employee.full_name}: {clean_override_reason}",
                request=request,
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
        hr_cfg = HRSettings.get_settings()
        eff_old_pct = cls.get_effective_paid_percentage(lr)
        new_is_partial_or_unpaid = bool(
            new_leave_type is not None
            and ((not new_leave_type.is_paid) or new_leave_type.paid_percentage < Decimal('100.00'))
        )
        check_lock = (
            bool(hr_cfg.lock_paid_leaves_in_finalized_payroll)
            or (eff_old_pct < Decimal('100.00'))
            or new_is_partial_or_unpaid
        )
        if not check_lock:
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
        override_rules: bool = False,
        override_reason: str = '',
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
        clean_override_reason = (override_reason or '').strip()
        days_count, new_bal, overridden_rules = cls._validate_request_rules(
            employee=lr.employee,
            leave_type=leave_type,
            start_date=start_date,
            end_date=end_date,
            attachment=effective_attachment,
            reason=reason,
            is_half_day=eff_half_day,
            half_day_period=eff_period,
            exclude_request_id=lr.pk,
            allow_inactive_leave_type_id=old_leave_type.pk,
            actor=actor,
            override_rules=override_rules,
            override_reason=clean_override_reason,
        )

        # Step 4: Persist updated leave request & policy snapshot
        hr_cfg = HRSettings.get_settings()
        lr.leave_type = leave_type
        lr.start_date = start_date
        lr.end_date = end_date
        lr.is_half_day = eff_half_day
        lr.half_day_period = eff_period
        lr.days_count = days_count
        lr.reason = (reason or '').strip()
        lr.policy_snapshot = cls._build_policy_snapshot(leave_type, hr_cfg)
        if overridden_rules:
            lr.override_used = True
            lr.override_reason = clean_override_reason
        old_attachment_key = lr.attachment.name if lr.attachment else ''
        if attachment is not None:
            from django.core.files.base import ContentFile
            from master_data.media_service import optimize_image_bytes, schedule_storage_deletion, validate_uploaded_file
            safe_name, detected_mime, raw_bytes = validate_uploaded_file(attachment)
            final_bytes = optimize_image_bytes(raw_bytes, detected_mime)
            lr.attachment = ContentFile(final_bytes, name=safe_name)
        lr.save(update_fields=[
            'leave_type', 'start_date', 'end_date', 'is_half_day', 'half_day_period',
            'days_count', 'reason', 'attachment', 'policy_snapshot', 'override_used', 'override_reason', 'updated_at',
        ])
        if overridden_rules:
            AuditLogService.log(
                action_type='LEAVE_RULE_OVERRIDDEN',
                module='hr',
                actor=actor,
                record_id=lr.pk,
                record_name=lr.request_number,
                new_values={
                    'employee': lr.employee.employee_code,
                    'leave_type': leave_type.code,
                    'overridden_rules': overridden_rules,
                    'override_reason': clean_override_reason,
                },
                reason=clean_override_reason,
                description=f"تجاوز قيود سياسة الإجازات عند تعديل طلب {lr.request_number}: {clean_override_reason}",
                request=request,
            )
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
    def approve_request(
        cls,
        lr: LeaveRequest,
        actor,
        notes: str = '',
        override_rules: bool = False,
        override_reason: str = '',
        request=None,
    ) -> LeaveRequest:
        """
        Approves a PENDING leave request.
        Respects `HRSettings.allow_self_leave_approval`, `lock_paid_leaves_in_finalized_payroll`,
        and `apply_rule_changes_to_pending_requests` (with optional authorized `hr:leaves/override_rules`).
        Does NOT mutate employee.employment_status for short leaves (derived active_leave_today badge).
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
        if is_self and not hr_cfg.allow_self_leave_approval:
            raise ValidationError("سياسة الإجازات الحالية لا تسمح بالاعتماد الذاتي لطلبات الإجازة.")

        locked_run = cls.get_locking_payroll_run(lr)
        if locked_run:
            raise ValidationError(
                f"لا يمكن اعتماد هذه الإجازة ضمن فترة كشف مرتبات معتمد "
                f"({locked_run.run_code} — الفترة {locked_run.period_start} إلى {locked_run.period_end})."
            )

        overridden_on_approve = []
        clean_override_reason = (override_reason or '').strip()
        if hr_cfg.apply_rule_changes_to_pending_requests and not lr.override_used:
            _, _, overridden_on_approve = cls._validate_request_rules(
                employee=lr.employee,
                leave_type=lr.leave_type,
                start_date=lr.start_date,
                end_date=lr.end_date,
                attachment=lr.attachment,
                reason=lr.reason,
                is_half_day=lr.is_half_day,
                half_day_period=lr.half_day_period,
                exclude_request_id=lr.pk,
                allow_inactive_leave_type_id=lr.leave_type_id,
                actor=actor,
                override_rules=override_rules,
                override_reason=clean_override_reason,
                pending_self_days=lr.days_count,
            )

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
        update_flds = ['status', 'approved_by', 'approved_at', 'decision_notes', 'updated_at']
        if not lr.policy_snapshot or hr_cfg.apply_rule_changes_to_pending_requests:
            lr.policy_snapshot = cls._build_policy_snapshot(lr.leave_type, hr_cfg)
            update_flds.append('policy_snapshot')
        if overridden_on_approve:
            lr.override_used = True
            lr.override_reason = clean_override_reason
            update_flds.extend(['override_used', 'override_reason'])
        lr.save(update_fields=update_flds)

        if overridden_on_approve:
            AuditLogService.log(
                action_type='LEAVE_RULE_OVERRIDDEN',
                module='hr',
                actor=actor,
                record_id=lr.pk,
                record_name=lr.request_number,
                new_values={
                    'employee': lr.employee.employee_code,
                    'leave_type': lr.leave_type.code,
                    'overridden_rules': overridden_on_approve,
                    'override_reason': clean_override_reason,
                },
                reason=clean_override_reason,
                description=f"تجاوز قيود الإجازات عند اعتماد طلب {lr.request_number}: {clean_override_reason}",
                request=request,
            )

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
        hr_cfg = HRSettings.get_settings()
        if hr_cfg.require_rejection_reason and not (notes or '').strip():
            raise ValidationError("يجب إدخال سبب رفض طلب الإجازة وفقاً لإعدادات سياسة الإجازات.")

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
        hr_cfg = HRSettings.get_settings()
        if hr_cfg.require_cancellation_reason and not (reason or '').strip():
            raise ValidationError("يجب إدخال سبب إلغاء طلب الإجازة وفقاً لإعدادات سياسة الإجازات.")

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

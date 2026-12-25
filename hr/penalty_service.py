"""
Unified Configurable Automatic Penalty Engine (`hr.penalty_service.PenaltyEvaluationService`).

Generates standard `hr.EmployeeAdjustment(adjustment_type='penalty')` records for:
  - `attendance_absence` (daily work absence)
  - `attendance_late` (tiered daily check-in lateness)
  - `meeting_absence` (finalized meeting absence)
  - `meeting_late` (tiered meeting check-in lateness)

Key Financial & Data Integrity Guarantees:
  - Master kill-switch `HRSettings.auto_penalties_enabled` (default False).
  - Default status `pending` (configurable to `approved` in HR Settings).
  - Cross-DB idempotency (MySQL + SQLite): `EmployeeAdjustment.source_event_key` is unique nullable;
    when an auto-penalty is cancelled/rejected, `source_event_key` is cleared to NULL while preserving
    `original_source_event_key` in `rule_snapshot`.
  - Immutable `rule_snapshot` freezes rule parameters, occurrence count, salary basis, and amounts
    so future Settings edits NEVER alter historical penalties.
  - Finalized payroll protection: NEVER mutates approved/partially_paid/paid PayrollRuns; if an event
    falls in a finalized period, routes target settlement to the next open working period via
    `WorkingPeriodService.get_next_open_working_period`.
  - Double-deduction prevention: integrates with `HRSettings.auto_penalty_replace_base_absence_deduction`.
"""

from datetime import date
from master_data.formatting import get_currency_symbol as _curr
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Iterable, List, Optional

from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from accounts.services import AuditLogService
from hr.models import (
    AttendancePenaltyRule,
    AttendanceRecord,
    Employee,
    EmployeeAdjustment,
    EmployeeSalaryHistory,
    HRSettings,
    LeaveRequest,
    Meeting,
    MeetingAttendance,
    PayrollRun,
    PublicHoliday,
)
from hr.period_service import WorkingPeriodService

TWO_DP = Decimal('0.01')


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _emit_penalty_notification(adj: EmployeeAdjustment, actor, title: str, body: str):
    try:
        from notifications.services import NotificationService
        NotificationService.emit(
            event_code='hr.auto_penalty_generated',
            target_obj=adj,
            actor=actor,
            title=title,
            body=body,
            dedupe_key=f"hr.auto_penalty_generated:adj:{adj.pk}",
        )
    except Exception:
        pass


class PenaltyEvaluationService:
    @classmethod
    def _get_daily_salary_basis(cls, employee: Employee, eff_date: date, hr_cfg: HRSettings) -> Decimal:
        hist = (
            EmployeeSalaryHistory.objects.filter(employee=employee, effective_date__lte=eff_date)
            .order_by('-effective_date', '-id')
            .first()
        )
        basic = _q2(hist.new_basic_salary) if hist else _q2(employee.basic_salary)
        allowances = _q2(hist.new_allowances) if hist else _q2(employee.default_allowances)
        basis = basic + allowances if hr_cfg.auto_penalty_salary_basis == 'basic_plus_allowances' else basic
        if basis <= Decimal('0.00'):
            return Decimal('0.00')
        return _q2(basis / Decimal('30'))

    @classmethod
    def _count_period_occurrences(
        cls,
        employee: Employee,
        category: str,
        p_start: date,
        p_end: date,
        exclude_event_key: str = '',
    ) -> int:
        """
        Count active (non-cancelled, non-rejected) auto-penalties of `category`
        for `employee` inside the working period `[p_start, p_end]`.
        Returns 1-based next occurrence number (existing_count + 1).
        """
        qs = EmployeeAdjustment.objects.filter(
            employee=employee,
            is_auto_generated=True,
            source_category=category,
            effective_date__gte=p_start,
            effective_date__lte=p_end,
        ).exclude(status__in=('cancelled', 'rejected'))
        if exclude_event_key:
            qs = qs.exclude(source_event_key=exclude_event_key)
        return qs.count() + 1

    @classmethod
    def _select_matching_rule(
        cls,
        *,
        employee: Employee,
        category: str,
        eff_date: date,
        late_minutes: int,
        occurrence_num: int,
    ) -> Optional[AttendancePenaltyRule]:
        emp_role_id = employee.role_id or (employee.user.role_id if employee.user_id else None)
        rules = (
            AttendancePenaltyRule.objects.prefetch_related('applies_to_roles')
            .filter(
                category=category,
                is_active=True,
                effective_from__lte=eff_date,
            )
            .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=eff_date))
            .order_by('-priority', 'min_late_minutes', 'occurrence_from', 'id')
        )
        for rule in rules:
            role_ids = [r.pk for r in rule.applies_to_roles.all()]
            if role_ids and (emp_role_id is None or emp_role_id not in role_ids):
                continue
            if category in ('attendance_late', 'meeting_late'):
                if late_minutes < int(rule.min_late_minutes or 0):
                    continue
                if rule.max_late_minutes is not None and late_minutes > int(rule.max_late_minutes):
                    continue
            if occurrence_num < int(rule.occurrence_from or 1):
                continue
            if rule.occurrence_to is not None and occurrence_num > int(rule.occurrence_to):
                continue
            return rule
        return None

    @classmethod
    def _compute_penalty_amount(
        cls,
        rule: AttendancePenaltyRule,
        *,
        daily_rate: Decimal,
        late_minutes: int,
        employee: Employee,
        eff_date: date,
        p_start: date,
        p_end: date,
        hr_cfg: HRSettings,
    ) -> Decimal:
        if rule.calc_type == 'warning_only':
            return Decimal('0.00')
        val = _q2(rule.value)
        if rule.calc_type == 'fixed_amount':
            amt = val
        elif rule.calc_type == 'fraction_of_day':
            amt = _q2(daily_rate * val)
        elif rule.calc_type == 'per_minute':
            amt = _q2(Decimal(max(0, int(late_minutes))) * val)
        elif rule.calc_type == 'per_hour':
            amt = _q2((Decimal(max(0, int(late_minutes))) / Decimal('60')) * val)
        else:
            amt = Decimal('0.00')

        if rule.max_amount is not None and amt > rule.max_amount:
            amt = _q2(rule.max_amount)

        # Apply daily cap if configured
        if hr_cfg.auto_penalty_daily_cap_amount is not None:
            existing_day = (
                EmployeeAdjustment.objects.filter(
                    employee=employee,
                    is_auto_generated=True,
                    effective_date=eff_date,
                )
                .exclude(status__in=('cancelled', 'rejected'))
                .aggregate(s=Sum('amount'))['s']
                or Decimal('0.00')
            )
            rem_day = max(Decimal('0.00'), _q2(hr_cfg.auto_penalty_daily_cap_amount) - existing_day)
            amt = min(amt, rem_day)

        # Apply monthly/period cap in days if configured
        if hr_cfg.auto_penalty_monthly_cap_days is not None and daily_rate > Decimal('0.00'):
            max_period_amt = _q2(daily_rate * Decimal(str(hr_cfg.auto_penalty_monthly_cap_days)))
            existing_period = (
                EmployeeAdjustment.objects.filter(
                    employee=employee,
                    is_auto_generated=True,
                    effective_date__gte=p_start,
                    effective_date__lte=p_end,
                )
                .exclude(status__in=('cancelled', 'rejected'))
                .aggregate(s=Sum('amount'))['s']
                or Decimal('0.00')
            )
            rem_period = max(Decimal('0.00'), max_period_amt - existing_period)
            amt = min(amt, rem_period)

        return _q2(max(Decimal('0.00'), amt))

    @classmethod
    def preview_lateness_penalty(
        cls,
        *,
        employee: Optional[Employee],
        category: str,
        eff_date: date,
        late_minutes: int,
        schedule=None,
        hr_cfg: Optional[HRSettings] = None,
    ) -> Optional[Dict]:
        """
        Read-only preview of the automatic lateness penalty rule that would apply
        right now for `employee` at `late_minutes` on `eff_date`. Never mutates DB.
        """
        if not employee or (late_minutes or 0) <= 0:
            return None
        if hr_cfg is None:
            hr_cfg = HRSettings.get_settings()
        if not hr_cfg.auto_penalties_enabled:
            return None
        if category == 'attendance_late':
            from hr.schedule_service import WorkScheduleService
            if not WorkScheduleService.is_working_day_for_employee(employee, eff_date, schedule=schedule):
                return None
            if PublicHoliday.objects.filter(date=eff_date).exists():
                return None
            if LeaveRequest.objects.filter(
                employee=employee, status='approved', is_half_day=False,
                start_date__lte=eff_date, end_date__gte=eff_date,
            ).exists():
                return None

        _, _, p_start, p_end = WorkingPeriodService.resolve_period_for_date(eff_date, hr_cfg=hr_cfg)
        occ_num = cls._count_period_occurrences(employee, category, p_start, p_end)
        rule = cls._select_matching_rule(
            employee=employee,
            category=category,
            eff_date=eff_date,
            late_minutes=int(late_minutes),
            occurrence_num=occ_num,
        )
        if not rule:
            return None
        daily_rate = cls._get_daily_salary_basis(employee, eff_date, hr_cfg)
        amount = cls._compute_penalty_amount(
            rule,
            daily_rate=daily_rate,
            late_minutes=int(late_minutes),
            employee=employee,
            eff_date=eff_date,
            p_start=p_start,
            p_end=p_end,
            hr_cfg=hr_cfg,
        )
        return {
            'rule_name': rule.name,
            'calc_type': rule.calc_type,
            'calc_type_display': rule.get_calc_type_display(),
            'amount': amount,
            'is_warning': amount <= Decimal('0.00'),
            'occurrence': occ_num,
        }

    @classmethod
    @transaction.atomic
    def _create_auto_penalty(
        cls,
        *,
        employee: Employee,
        category: str,
        eff_date: date,
        source_event_key: str,
        late_minutes: int = 0,
        source_attendance: Optional[AttendanceRecord] = None,
        source_meeting_attendance: Optional[MeetingAttendance] = None,
        reason_text: str = '',
        actor=None,
        request=None,
    ) -> Optional[EmployeeAdjustment]:
        hr_cfg = HRSettings.get_settings()
        if not hr_cfg.auto_penalties_enabled:
            return None

        # Cross-DB idempotency: if active adjustment already exists for source_event_key, do not duplicate
        existing = EmployeeAdjustment.objects.select_for_update().filter(source_event_key=source_event_key).first()
        if existing:
            return existing

        y, m, p_start, p_end = WorkingPeriodService.resolve_period_for_date(eff_date, hr_cfg=hr_cfg)
        occ_num = cls._count_period_occurrences(employee, category, p_start, p_end, exclude_event_key=source_event_key)
        rule = cls._select_matching_rule(
            employee=employee,
            category=category,
            eff_date=eff_date,
            late_minutes=late_minutes,
            occurrence_num=occ_num,
        )
        if not rule:
            return None

        daily_rate = cls._get_daily_salary_basis(employee, eff_date, hr_cfg)
        amount = cls._compute_penalty_amount(
            rule,
            daily_rate=daily_rate,
            late_minutes=late_minutes,
            employee=employee,
            eff_date=eff_date,
            p_start=p_start,
            p_end=p_end,
            hr_cfg=hr_cfg,
        )

        # Warning-only or capped-to-zero rule: audit & notify without creating a 0 EGP financial adjustment
        if amount <= Decimal('0.00'):
            AuditLogService.log(
                action_type='HR_AUTO_PENALTY_WARNING',
                module='hr',
                actor=actor,
                record_id=employee.pk,
                record_name=employee.employee_code,
                new_values={
                    'category': category,
                    'rule_id': rule.pk,
                    'rule_name': rule.name,
                    'calc_type': rule.calc_type,
                    'late_minutes': late_minutes,
                    'occurrence': occ_num,
                    'effective_date': eff_date.isoformat(),
                    'source_event_key': source_event_key,
                },
                description=f"إنذار تلقائي ({rule.name}) للموظف {employee.full_name} بتاريخ {eff_date}",
                request=request,
            )
            return None

        # Finalized payroll protection: route to next open working period if nominal period is finalized
        target_y, target_m = None, None
        finalized = PayrollRun.objects.filter(
            status__in=('approved', 'partially_paid', 'paid'),
        ).filter(
            Q(year=y, month=m) | Q(period_start__lte=eff_date, period_end__gte=eff_date)
        ).first()
        settle_y, settle_m = y, m
        retro_note = ''
        if finalized:
            settle_y, settle_m, _, _ = WorkingPeriodService.get_next_open_working_period(eff_date, hr_cfg=hr_cfg)
            target_y, target_m = settle_y, settle_m
            retro_note = f" (ترحيل تسوية لدورة {settle_y}-{settle_m:02d} لاعتماد دورة {finalized.run_code})"

        from hr.adjustment_service import AdjustmentService
        default_status = 'approved' if hr_cfg.auto_penalty_default_status == 'approved' else 'pending'
        now = timezone.now()
        snapshot = {
            'rule_id': rule.pk,
            'rule_name': rule.name,
            'category': category,
            'calc_type': rule.calc_type,
            'rule_value': str(rule.value),
            'late_minutes': int(late_minutes),
            'occurrence': int(occ_num),
            'daily_rate': str(daily_rate),
            'salary_basis': hr_cfg.auto_penalty_salary_basis,
            'calculated_amount': str(amount),
            'working_period': f"{y}-{m:02d}",
            'period_start': p_start.isoformat(),
            'period_end': p_end.isoformat(),
            'original_source_event_key': source_event_key,
        }

        try:
            with transaction.atomic():
                adj = EmployeeAdjustment.objects.create(
                    adjustment_number=AdjustmentService._next_number(eff_date.year),
                    employee=employee,
                    adjustment_type='penalty',
                    amount=amount,
                    effective_date=eff_date,
                    target_payroll_year=target_y,
                    target_payroll_month=target_m,
                    reason=f"{reason_text}{retro_note}".strip(),
                    status=default_status,
                    is_auto_generated=True,
                    source_category=category,
                    source_attendance=source_attendance,
                    source_meeting_attendance=source_meeting_attendance,
                    source_penalty_rule=rule,
                    rule_snapshot=snapshot,
                    source_event_key=source_event_key,
                    created_by=actor,
                    approved_by=actor if default_status == 'approved' else None,
                    approved_at=now if default_status == 'approved' else None,
                    decision_notes='اعتماد تلقائي حسب إعدادات الجزاءات التلقائية' if default_status == 'approved' else '',
                )
        except IntegrityError:
            return EmployeeAdjustment.objects.filter(source_event_key=source_event_key).first()

        if default_status == 'approved':
            AdjustmentService._sync_matching_draft_runs(employee, settle_y, settle_m, actor=actor, request=request)

        AuditLogService.log(
            action_type='HR_AUTO_PENALTY_GENERATED',
            module='hr',
            actor=actor,
            record_id=adj.pk,
            record_name=adj.adjustment_number,
            new_values={
                'employee': employee.employee_code,
                'category': category,
                'amount': str(amount),
                'status': default_status,
                'rule_name': rule.name,
                'occurrence': occ_num,
                'source_event_key': source_event_key,
            },
            description=f"توليد جزاء تلقائي ({adj.adjustment_number}) للموظف {employee.full_name}: {amount:,.2f} {_curr()} ({rule.name})",
            request=request,
        )
        notif_title = f"جزاء تلقائي جديد ({adj.adjustment_number})"
        notif_body = (
            f"تم تسجيل جزاء تلقائي ({rule.name}) للموظف {employee.full_name} "
            f"بقيمة {amount:,.2f} {_curr()} بتاريخ {eff_date} ({adj.get_status_display()})."
        )
        transaction.on_commit(lambda: _emit_penalty_notification(adj, actor, title=notif_title, body=notif_body))
        return adj

    @classmethod
    def evaluate_attendance_lateness(cls, record: AttendanceRecord, *, actor=None, request=None) -> Optional[EmployeeAdjustment]:
        if not record or not record.check_in_at or (record.late_minutes or 0) <= 0:
            return None
        if record.status in ('on_leave', 'holiday', 'absent'):
            return None
        from hr.schedule_service import WorkScheduleService
        if not WorkScheduleService.is_working_day_for_employee(record.employee, record.work_date, schedule=record.schedule):
            return None
        if PublicHoliday.objects.filter(date=record.work_date).exists():
            return None
        if LeaveRequest.objects.filter(
            employee=record.employee, status='approved', is_half_day=False,
            start_date__lte=record.work_date, end_date__gte=record.work_date,
        ).exists():
            return None
        key = f"auto_pen:att_late:{record.employee_id}:{record.work_date.isoformat()}"
        return cls._create_auto_penalty(
            employee=record.employee,
            category='attendance_late',
            eff_date=record.work_date,
            source_event_key=key,
            late_minutes=int(record.late_minutes),
            source_attendance=record,
            reason_text=f"جزاء تلقائي: تأخير حضور ({record.late_minutes} دقيقة) بتاريخ {record.work_date}",
            actor=actor,
            request=request,
        )

    @classmethod
    def evaluate_attendance_absence(cls, record: AttendanceRecord, *, actor=None, request=None) -> Optional[EmployeeAdjustment]:
        if not record or record.status != 'absent' or record.check_in_at is not None:
            return None
        from hr.schedule_service import WorkScheduleService
        if not WorkScheduleService.is_working_day_for_employee(record.employee, record.work_date, schedule=record.schedule):
            return None
        if PublicHoliday.objects.filter(date=record.work_date).exists():
            return None
        if LeaveRequest.objects.filter(
            employee=record.employee, status='approved',
            start_date__lte=record.work_date, end_date__gte=record.work_date,
        ).exists():
            return None
        key = f"auto_pen:att_absent:{record.employee_id}:{record.work_date.isoformat()}"
        return cls._create_auto_penalty(
            employee=record.employee,
            category='attendance_absence',
            eff_date=record.work_date,
            source_event_key=key,
            late_minutes=0,
            source_attendance=record,
            reason_text=f"جزاء تلقائي: غياب عن يوم عمل بتاريخ {record.work_date}",
            actor=actor,
            request=request,
        )

    @classmethod
    def evaluate_meeting_lateness(cls, att: MeetingAttendance, *, actor=None, request=None) -> Optional[EmployeeAdjustment]:
        if not att or att.status != 'late' or (att.late_minutes or 0) <= 0:
            return None
        mtg = att.meeting
        if not mtg or mtg.status == 'cancelled':
            return None
        key = f"auto_pen:mtg_late:{mtg.pk}:{att.employee_id}"
        return cls._create_auto_penalty(
            employee=att.employee,
            category='meeting_late',
            eff_date=mtg.meeting_date,
            source_event_key=key,
            late_minutes=int(att.late_minutes),
            source_meeting_attendance=att,
            reason_text=f"جزاء تلقائي: تأخير عن اجتماع ({mtg.meeting_number}: {mtg.title}) بـ {att.late_minutes} دقيقة",
            actor=actor,
            request=request,
        )

    @classmethod
    def evaluate_meeting_absence(cls, att: MeetingAttendance, *, actor=None, request=None) -> Optional[EmployeeAdjustment]:
        if not att or att.status != 'absent':
            return None
        mtg = att.meeting
        if not mtg or mtg.status == 'cancelled':
            return None
        key = f"auto_pen:mtg_absent:{mtg.pk}:{att.employee_id}"
        return cls._create_auto_penalty(
            employee=att.employee,
            category='meeting_absence',
            eff_date=mtg.meeting_date,
            source_event_key=key,
            late_minutes=0,
            source_meeting_attendance=att,
            reason_text=f"جزاء تلقائي: غياب عن اجتماع ({mtg.meeting_number}: {mtg.title}) بتاريخ {mtg.meeting_date}",
            actor=actor,
            request=request,
        )

    @classmethod
    @transaction.atomic
    def _void_unapplied_penalties(cls, qs, *, actor=None, reason: str = '', request=None) -> int:
        """
        Safely cancels unapplied auto-penalties (status in pending/approved and NOT in a finalized payroll),
        clears `source_event_key` to NULL for cross-DB uniqueness, preserves audit history, and syncs draft runs.
        NEVER mutates applied/finalized payroll penalties.
        """
        from hr.payroll_service import PayrollService
        voided = 0
        draft_runs_to_sync = {}
        now = timezone.now()
        for adj in qs.select_for_update().select_related('payroll_entry__payroll_run', 'employee'):
            if adj.status in ('applied', 'cancelled', 'rejected'):
                continue
            if adj.payroll_entry_id and adj.payroll_entry.payroll_run.status != 'draft':
                continue
            if adj.payroll_entry_id and adj.payroll_entry.payroll_run.status == 'draft':
                dr = adj.payroll_entry.payroll_run
                draft_runs_to_sync[dr.pk] = dr
            snap = dict(adj.rule_snapshot or {})
            if adj.source_event_key and 'original_source_event_key' not in snap:
                snap['original_source_event_key'] = adj.source_event_key
            adj.status = 'cancelled'
            adj.payroll_entry = None
            adj.source_event_key = None
            adj.rule_snapshot = snap
            adj.cancelled_by = actor
            adj.cancelled_at = now
            adj.cancellation_reason = (reason or 'إلغاء تلقائي بعد تصحيح السجل المصدر').strip()
            adj.save(update_fields=[
                'status', 'payroll_entry', 'source_event_key', 'rule_snapshot',
                'cancelled_by', 'cancelled_at', 'cancellation_reason', 'updated_at',
            ])
            AuditLogService.log(
                action_type='HR_AUTO_PENALTY_REVERSED',
                module='hr',
                actor=actor,
                record_id=adj.pk,
                record_name=adj.adjustment_number,
                reason=adj.cancellation_reason,
                new_values={'status': 'cancelled', 'voided_automatically': True},
                description=f"إلغاء جزاء تلقائي ({adj.adjustment_number}) للموظف {adj.employee.full_name}: {adj.cancellation_reason}",
                request=request,
            )
            voided += 1

        for dr in draft_runs_to_sync.values():
            PayrollService.sync_draft_run(dr, actor=actor, request=request)
        return voided

    @classmethod
    def void_auto_penalties_for_attendance(
        cls,
        record: AttendanceRecord,
        *,
        categories: Optional[Iterable[str]] = None,
        actor=None,
        reason: str = '',
        request=None,
    ) -> int:
        if not record:
            return 0
        qs = EmployeeAdjustment.objects.filter(
            is_auto_generated=True,
            employee_id=record.employee_id,
        ).filter(
            Q(source_attendance_id=record.pk)
            | Q(source_event_key__in=[
                f"auto_pen:att_absent:{record.employee_id}:{record.work_date.isoformat()}",
                f"auto_pen:att_late:{record.employee_id}:{record.work_date.isoformat()}",
            ])
        )
        if categories:
            qs = qs.filter(source_category__in=list(categories))
        return cls._void_unapplied_penalties(qs, actor=actor, reason=reason, request=request)

    @classmethod
    def void_auto_penalties_for_meeting_attendance(
        cls,
        att: MeetingAttendance,
        *,
        categories: Optional[Iterable[str]] = None,
        actor=None,
        reason: str = '',
        request=None,
    ) -> int:
        if not att:
            return 0
        qs = EmployeeAdjustment.objects.filter(
            is_auto_generated=True,
            employee_id=att.employee_id,
        ).filter(
            Q(source_meeting_attendance_id=att.pk)
            | Q(source_event_key__in=[
                f"auto_pen:mtg_absent:{att.meeting_id}:{att.employee_id}",
                f"auto_pen:mtg_late:{att.meeting_id}:{att.employee_id}",
            ])
        )
        if categories:
            qs = qs.filter(source_category__in=list(categories))
        return cls._void_unapplied_penalties(qs, actor=actor, reason=reason, request=request)

    @classmethod
    def void_auto_penalties_for_meeting(cls, meeting: Meeting, *, actor=None, reason: str = '', request=None) -> int:
        if not meeting:
            return 0
        qs = EmployeeAdjustment.objects.filter(
            is_auto_generated=True,
            source_meeting_attendance__meeting_id=meeting.pk,
        )
        return cls._void_unapplied_penalties(qs, actor=actor, reason=reason, request=request)

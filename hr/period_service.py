"""
Canonical HR Working Period / Payroll Cycle Resolution Service.

Single source of truth for computing monthly payroll/working period bounds
for NEW payroll runs, date-to-period resolution, HR date presets, and safe
transition clamping when HRSettings working-period configuration changes.

CRITICAL INVARIANT:
- Existing PayrollRun.period_start and PayrollRun.period_end are ALWAYS authoritative.
- Changing HRSettings NEVER mutates, reopens, or re-labels existing payroll runs.
"""

import calendar
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from django.core.exceptions import ValidationError
from django.utils import timezone

from hr.models import HRSettings


class WorkingPeriodService:
    @classmethod
    def _get_config(cls, hr_cfg: Optional[HRSettings] = None) -> Tuple[bool, int, str]:
        cfg = hr_cfg or HRSettings.get_settings()
        enabled = bool(getattr(cfg, 'use_custom_working_period', False))
        start_day = int(getattr(cfg, 'working_period_start_day', 1) or 1)
        if not enabled or start_day <= 1:
            return False, 1, 'end_month'
        start_day = max(1, min(28, start_day))
        label_mode = getattr(cfg, 'working_period_label_mode', 'end_month') or 'end_month'
        if label_mode not in ('end_month', 'start_month'):
            label_mode = 'end_month'
        return True, start_day, label_mode

    @classmethod
    def _prev_ym(cls, year: int, month: int) -> Tuple[int, int]:
        return (year - 1, 12) if month == 1 else (year, month - 1)

    @classmethod
    def _next_ym(cls, year: int, month: int) -> Tuple[int, int]:
        return (year + 1, 1) if month == 12 else (year, month + 1)

    @classmethod
    def get_derived_end_day(cls, start_day: int) -> Optional[int]:
        """Returns derived end day (start_day - 1) for custom start_day in 2..28, or None for calendar month."""
        s = int(start_day or 1)
        if s <= 1:
            return None
        return min(28, s) - 1

    @classmethod
    def get_period_bounds(
        cls,
        year: int,
        month: int,
        *,
        hr_cfg: Optional[HRSettings] = None,
    ) -> Tuple[date, date]:
        """
        Compute inclusive (period_start, period_end) for the nominal (year, month) cycle.
        - Calendar month (default or start_day == 1): (year-month-01, year-month-last_day).
        - Custom start_day S in 2..28:
          * label_mode == 'end_month' (default): (prev_month-S, year-month-(S-1))
            e.g. S=15, (2027, 1) -> (2026-12-15, 2027-01-14)
          * label_mode == 'start_month': (year-month-S, next_month-(S-1))
            e.g. S=15, (2026, 12) -> (2026-12-15, 2027-01-14)
        Guaranteed mathematically: next.period_start == prev.period_end + 1 day (zero gaps/overlaps).
        """
        if month < 1 or month > 12:
            raise ValidationError("الشهر غير صالح (يجب أن يكون بين 1 و 12).")
        enabled, start_day, label_mode = cls._get_config(hr_cfg)
        if not enabled or start_day == 1:
            last_day = calendar.monthrange(year, month)[1]
            return date(year, month, 1), date(year, month, last_day)

        end_day = start_day - 1
        if label_mode == 'end_month':
            py, pm = cls._prev_ym(year, month)
            return date(py, pm, start_day), date(year, month, end_day)
        else:
            ny, nm = cls._next_ym(year, month)
            return date(year, month, start_day), date(ny, nm, end_day)

    @classmethod
    def resolve_period_for_date(
        cls,
        target_date: date,
        *,
        hr_cfg: Optional[HRSettings] = None,
        prefer_existing_run: bool = True,
    ) -> Tuple[int, int, date, date]:
        """
        Resolve which payroll (year, month, period_start, period_end) owns `target_date`.
        When `prefer_existing_run=True`, checks stored non-reversed PayrollRun bounds first
        so historical/existing runs remain 100% authoritative even after HRSettings changes.
        """
        if prefer_existing_run:
            from hr.models import PayrollRun
            existing = (
                PayrollRun.objects.exclude(status='reversed')
                .filter(period_start__lte=target_date, period_end__gte=target_date)
                .order_by('-id')
                .first()
            )
            if existing:
                return existing.year, existing.month, existing.period_start, existing.period_end

        enabled, start_day, label_mode = cls._get_config(hr_cfg)
        if not enabled or start_day == 1:
            p_start, p_end = cls.get_period_bounds(target_date.year, target_date.month, hr_cfg=hr_cfg)
            return target_date.year, target_date.month, p_start, p_end

        if label_mode == 'end_month':
            if target_date.day >= start_day:
                y, m = cls._next_ym(target_date.year, target_date.month)
            else:
                y, m = target_date.year, target_date.month
        else:  # start_month
            if target_date.day >= start_day:
                y, m = target_date.year, target_date.month
            else:
                y, m = cls._prev_ym(target_date.year, target_date.month)

        p_start, p_end = cls.get_period_bounds(y, m, hr_cfg=hr_cfg)
        return y, m, p_start, p_end

    @classmethod
    def get_current_working_period(
        cls,
        ref_date: Optional[date] = None,
        *,
        hr_cfg: Optional[HRSettings] = None,
    ) -> Tuple[int, int, date, date]:
        ref = ref_date or timezone.localdate()
        return cls.resolve_period_for_date(ref, hr_cfg=hr_cfg, prefer_existing_run=False)

    @classmethod
    def get_previous_working_period(
        cls,
        ref_date: Optional[date] = None,
        *,
        hr_cfg: Optional[HRSettings] = None,
    ) -> Tuple[int, int, date, date]:
        y, m, _, _ = cls.get_current_working_period(ref_date=ref_date, hr_cfg=hr_cfg)
        py, pm = cls._prev_ym(y, m)
        p_start, p_end = cls.get_period_bounds(py, pm, hr_cfg=hr_cfg)
        return py, pm, p_start, p_end

    @classmethod
    def get_next_open_working_period(
        cls,
        from_date: date,
        *,
        hr_cfg: Optional[HRSettings] = None,
    ) -> Tuple[int, int, date, date]:
        """Find the earliest working period on/after `from_date` that is NOT finalized."""
        from hr.models import PayrollRun
        y, m, p_start, p_end = cls.resolve_period_for_date(from_date, hr_cfg=hr_cfg, prefer_existing_run=False)
        for _ in range(36):
            locked = PayrollRun.objects.filter(
                status__in=('approved', 'partially_paid', 'paid'),
            ).filter(
                year=y, month=m
            ).exists()
            if not locked:
                return y, m, p_start, p_end
            y, m = cls._next_ym(y, m)
            p_start, p_end = cls.get_period_bounds(y, m, hr_cfg=hr_cfg)
        return y, m, p_start, p_end

    @classmethod
    def get_period_bounds_for_new_run(
        cls,
        year: int,
        month: int,
        *,
        hr_cfg: Optional[HRSettings] = None,
    ) -> Dict:
        """
        Compute safe (period_start, period_end) for generating a NEW PayrollRun(year, month).
        Protects against overlaps with existing non-reversed runs:
        - If an immediately preceding run ends inside [computed_start, computed_end - 1],
          clamps period_start = prev_run.period_end + 1 day as an explicit transition period.
        - If ANY other overlap remains (e.g. with a later run or full containment), raises ValidationError.
        Returns dict: {period_start, period_end, computed_start, computed_end, is_transition, transition_note}.
        """
        from hr.models import PayrollRun

        # Unconditionally block duplicate (year, month) even if legacy dates no longer overlap
        same_ym = PayrollRun.objects.exclude(status='reversed').filter(year=year, month=month).first()
        if same_ym:
            raise ValidationError(f"يوجد كشف مرتبات مسجل بالفعل لشهر {year}-{month:02d} ({same_ym.run_code}).")

        c_start, c_end = cls.get_period_bounds(year, month, hr_cfg=hr_cfg)
        p_start, p_end = c_start, c_end
        is_transition = False
        transition_note = ''

        overlapping = list(
            PayrollRun.objects.exclude(status='reversed')
            .filter(period_start__lte=c_end, period_end__gte=c_start)
            .order_by('period_start', 'id')
        )
        if overlapping:
            # Allow clean transition clamping ONLY when overlapping run(s) strictly end BEFORE c_end
            # (i.e. a previous cycle ended mid-window after switching start_day).
            max_prev_end = None
            for ov in overlapping:
                if ov.period_end >= c_end:
                    raise ValidationError(
                        f"فترة الكشف المحسوبة ({c_start} ← {c_end}) تتداخل مع كشف المرتبات القائم "
                        f"{ov.run_code} ({ov.period_start} ← {ov.period_end})."
                    )
                if max_prev_end is None or ov.period_end > max_prev_end:
                    max_prev_end = ov.period_end

            if max_prev_end is not None:
                clamped_start = max_prev_end + timedelta(days=1)
                if clamped_start > c_end:
                    raise ValidationError(
                        f"لا توجد أيام متبقية غير مشمولة في دورة {year}-{month:02d} بعد الكشف السابق المنتهي في {max_prev_end}."
                    )
                p_start = clamped_start
                is_transition = True
                transition_note = (
                    f"فترة انتقالية معدّلة تلقائياً ({p_start} ← {p_end}) لمنع التداخل مع الكشف السابق "
                    f"المنتهي في {max_prev_end} بعد تغيير دورة العمل."
                )

            # Final defensive overlap check against ALL non-reversed runs
            conflict = (
                PayrollRun.objects.exclude(status='reversed')
                .filter(period_start__lte=p_end, period_end__gte=p_start)
                .first()
            )
            if conflict:
                raise ValidationError(
                    f"فترة الكشف ({p_start} ← {p_end}) تتداخل مع كشف المرتبات {conflict.run_code} "
                    f"({conflict.period_start} ← {conflict.period_end})."
                )

        # Guard against silent gaps with immediately adjacent (prev/next) chronological PayrollRuns
        py, pm = cls._prev_ym(year, month)
        prev_run = PayrollRun.objects.exclude(status='reversed').filter(year=py, month=pm).first()
        if prev_run and prev_run.period_end + timedelta(days=1) < p_start:
            gap_from = prev_run.period_end + timedelta(days=1)
            gap_to = p_start - timedelta(days=1)
            raise ValidationError(
                f"إنشاء كشف {year}-{month:02d} ({p_start} ← {p_end}) سيترك فجوة زمنية غير مغطاة "
                f"({gap_from} ← {gap_to}) بعد الكشف السابق {prev_run.run_code} المنتهي في {prev_run.period_end}. "
                "يرجى مراجعة إعدادات بداية/تسمية دورة العمل قبل الإنشاء."
            )

        ny, nm = cls._next_ym(year, month)
        next_run = PayrollRun.objects.exclude(status='reversed').filter(year=ny, month=nm).first()
        if next_run and p_end + timedelta(days=1) < next_run.period_start:
            gap_from = p_end + timedelta(days=1)
            gap_to = next_run.period_start - timedelta(days=1)
            raise ValidationError(
                f"إنشاء كشف {year}-{month:02d} ({p_start} ← {p_end}) سيترك فجوة زمنية غير مغطاة "
                f"({gap_from} ← {gap_to}) قبل الكشف اللاحق {next_run.run_code} الذي يبدأ في {next_run.period_start}."
            )

        return {
            'period_start': p_start,
            'period_end': p_end,
            'computed_start': c_start,
            'computed_end': c_end,
            'is_transition': is_transition,
            'transition_note': transition_note,
        }

    @classmethod
    def preview_upcoming_periods(
        cls,
        count: int = 4,
        ref_date: Optional[date] = None,
        *,
        hr_cfg: Optional[HRSettings] = None,
    ) -> List[Dict]:
        """Returns current + next (count-1) consecutive periods for HR Settings UI preview."""
        y, m, _, _ = cls.get_current_working_period(ref_date=ref_date, hr_cfg=hr_cfg)
        items = []
        for _ in range(max(1, count)):
            ps, pe = cls.get_period_bounds(y, m, hr_cfg=hr_cfg)
            items.append({
                'year': y,
                'month': m,
                'label': f"{y}-{m:02d}",
                'period_start': ps,
                'period_end': pe,
                'days': (pe - ps).days + 1,
            })
            y, m = cls._next_ym(y, m)
        return items

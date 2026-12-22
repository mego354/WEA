"""
Read-only diagnostic command to audit historical HR financial records without mutating DB:
1. Approved EmployeeAdjustments unlinked to payroll whose effective_date month is already finalized.
2. Confirmed EmployeeIncentiveAwards unlinked to payroll whose target payroll month is already finalized.
3. Pending EmployeeAdvanceInstallments belonging to past months on active advances.
"""

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from hr.models import (
    EmployeeAdjustment,
    EmployeeAdvanceInstallment,
    EmployeeIncentiveAward,
    PayrollRun,
)


class Command(BaseCommand):
    help = "Read-only diagnostic report for orphaned historical HR adjustments, awards, and past advance installments."

    def handle(self, *args, **options):
        today = timezone.localdate()
        finalized_periods = set(
            PayrollRun.objects.filter(status__in=('approved', 'partially_paid', 'paid'))
            .values_list('year', 'month')
        )

        orphaned_adjs = []
        for adj in EmployeeAdjustment.objects.filter(status='approved', payroll_entry__isnull=True).select_related('employee'):
            ty = adj.target_payroll_year or adj.effective_date.year
            tm = adj.target_payroll_month or adj.effective_date.month
            if (ty, tm) in finalized_periods:
                orphaned_adjs.append((adj, ty, tm))

        orphaned_awards = []
        for aw in EmployeeIncentiveAward.objects.filter(status='confirmed', payroll_entry__isnull=True).select_related('employee', 'target_rule'):
            if (aw.payroll_year, aw.payroll_month) in finalized_periods:
                orphaned_awards.append(aw)

        past_installments = list(
            EmployeeAdvanceInstallment.objects.filter(status='pending')
            .filter(Q(year__lt=today.year) | Q(year=today.year, month__lt=today.month))
            .filter(
                Q(advance__payout_mode='vault_disbursement', advance__status__in=('disbursed', 'partially_repaid'))
                | Q(advance__payout_mode='payroll_only', advance__status__in=('approved', 'partially_repaid'))
            )
            .select_related('advance', 'advance__employee')
            .order_by('year', 'month', 'id')
        )

        self.stdout.write("=== HR Historical Data Read-Only Diagnostic ===")
        self.stdout.write(f"Finalized payroll periods: {len(finalized_periods)}")
        self.stdout.write(f"1. Orphaned Approved Adjustments (in finalized months): {len(orphaned_adjs)}")
        for adj, ty, tm in orphaned_adjs[:50]:
            self.stdout.write(
                f"   - {adj.adjustment_number} | {adj.employee.full_name} | {adj.adjustment_type} | {adj.amount} | eff={adj.effective_date} (target {ty}-{tm:02d})"
            )

        self.stdout.write(f"2. Orphaned Confirmed Incentive Awards (in finalized months): {len(orphaned_awards)}")
        for aw in orphaned_awards[:50]:
            self.stdout.write(
                f"   - {aw.award_number} | {aw.employee.full_name} | {aw.incentive_amount} | payroll={aw.payroll_year}-{aw.payroll_month:02d}"
            )

        self.stdout.write(f"3. Past-Due Pending Advance Installments (auto-carried to next open payroll): {len(past_installments)}")
        for inst in past_installments[:50]:
            rem = inst.scheduled_amount - inst.paid_amount
            self.stdout.write(
                f"   - {inst.advance.advance_number} | {inst.advance.employee.full_name} | {inst.year}-{inst.month:02d} | remaining={rem}"
            )
        self.stdout.write("=== End Diagnostic (0 records modified) ===")

"""
Read-only HR Attendance, Leaves & Payroll Cycle Diagnostic Command.
Inspects historical records without modifying any database rows.
"""

from django.core.management.base import BaseCommand
from django.db.models import F, Q
from django.utils import timezone

from hr.models import AttendanceRecord, LeaveBalance, LeaveRequest, PayrollRun


class Command(BaseCommand):
    help = (
        "Strictly read-only diagnostic reporting unclosed past attendance, missing branch snapshots, "
        "approved leaves overlapping attendance, negative leave balances, and overlapping payroll periods."
    )

    def handle(self, *args, **options):
        today = timezone.localdate()

        missing_snapshots = AttendanceRecord.objects.filter(
            check_in_branch__isnull=False, check_in_branch_name_snapshot=''
        ).count()
        unclosed_past = AttendanceRecord.objects.filter(
            work_date__lt=today, check_in_at__isnull=False, check_out_at__isnull=True
        ).count()
        negative_balances = LeaveBalance.objects.annotate(
            rem=F('entitled_days') + F('carried_over_days') + F('adjustment_days') - F('used_days') - F('pending_days')
        ).filter(leave_type__is_paid=True, rem__lt=0).count()

        # Overlapping approved full-day leaves vs punched/absent attendance
        overlap_count = 0
        for lr in LeaveRequest.objects.filter(status='approved', is_half_day=False).only('employee_id', 'start_date', 'end_date')[:500]:
            if AttendanceRecord.objects.filter(
                employee_id=lr.employee_id,
                work_date__gte=lr.start_date,
                work_date__lte=lr.end_date,
            ).filter(Q(check_in_at__isnull=False) | Q(status='absent')).exists():
                overlap_count += 1

        # Overlapping non-reversed PayrollRun periods
        runs = list(PayrollRun.objects.exclude(status='reversed').order_by('period_start', 'id'))
        overlapping_runs = []
        for i in range(len(runs) - 1):
            if runs[i].period_end >= runs[i + 1].period_start:
                overlapping_runs.append((runs[i].run_code, runs[i + 1].run_code))

        self.stdout.write("=== HR Attendance, Leaves & Payroll Cycle Diagnostic (READ-ONLY) ===")
        self.stdout.write(f"  1. Attendance records missing scalar branch snapshot: {missing_snapshots}")
        self.stdout.write(f"  2. Unclosed past attendance records (missing checkout): {unclosed_past}")
        self.stdout.write(f"  3. Approved leaves overlapping punched/absent attendance: {overlap_count}")
        self.stdout.write(f"  4. Paid leave balances with negative remaining_days: {negative_balances}")
        self.stdout.write(f"  5. Overlapping non-reversed PayrollRuns: {len(overlapping_runs)}")
        for a, b in overlapping_runs[:10]:
            self.stdout.write(f"     - Overlap: {a} <-> {b}")
        self.stdout.write(self.style.SUCCESS("Diagnostic complete (0 records modified)."))

"""
Comprehensive tests for HR Attendance, Vacations/Leaves, Automatic Penalties,
and Configurable Working Period / Payroll Cycle.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, RoleModuleScope, User
from hr.attendance_service import AttendanceService
from hr.leave_service import LeaveService
from hr.meeting_service import MeetingService
from hr.models import (
    AttendancePenaltyRule,
    AttendanceRecord,
    CompanyBranch,
    Employee,
    EmployeeAdjustment,
    EmployeeBranchAssignment,
    HRSettings,
    LeaveBalance,
    LeaveRequest,
    LeaveType,
    Meeting,
    PayrollEntry,
    PayrollRun,
    PublicHoliday,
    WorkSchedule,
)
from hr.payroll_service import PayrollService
from hr.penalty_service import PenaltyEvaluationService
from hr.period_service import WorkingPeriodService
from hr.services import HRSeedService
from master_data.date_filter_utils import resolve_date_range


class HRAttendanceLeavesPenaltiesCycleTests(TestCase):
    def setUp(self):
        HRSeedService.ensure_defaults()
        self.super_role = Role.objects.get(name='superadmin')
        self.rep_role = Role.objects.get(name='rep')
        self.admin = User.objects.create_user(
            username='hr_phase2_admin',
            password='Password123!',
            name='HR Admin',
            role=self.super_role,
            is_superuser=True,
            is_staff=True,
        )
        self.rep_user = User.objects.create_user(
            username='hr_phase2_rep',
            password='Password123!',
            name='Field Rep',
            role=self.rep_role,
        )
        self.branch_a = CompanyBranch.objects.create(
            code='BR-A',
            name='الفرع الرئيسي',
            latitude=Decimal('30.044400'),
            longitude=Decimal('31.235700'),
            gps_tolerance_meters=200,
            is_active=True,
        )
        self.branch_b = CompanyBranch.objects.create(
            code='BR-B',
            name='فرع الإسكندرية',
            latitude=Decimal('31.200100'),
            longitude=Decimal('29.918700'),
            gps_tolerance_meters=200,
            is_active=True,
        )
        self.day_schedule = WorkSchedule.objects.create(
            name='صباحي 9-18',
            start_time=time(9, 0),
            end_time=time(18, 0),
            working_days=[6, 0, 1, 2, 3],  # Sun-Thu
            break_minutes=60,
            standard_work_hours=Decimal('8.00'),
            grace_minutes=15,
            min_half_day_hours=Decimal('4.00'),
            is_overnight=False,
            require_gps=True,
            is_active=True,
        )
        self.night_schedule = WorkSchedule.objects.create(
            name='ليلي 22-06',
            start_time=time(22, 0),
            end_time=time(6, 0),
            working_days=[6, 0, 1, 2, 3],
            break_minutes=0,
            standard_work_hours=Decimal('8.00'),
            grace_minutes=10,
            min_half_day_hours=Decimal('4.00'),
            is_overnight=True,
            require_gps=False,
            is_active=True,
        )
        self.emp = Employee.objects.create(
            employee_code='EMP-T001',
            full_name='أحمد علي',
            user=self.rep_user,
            role=self.rep_role,
            assigned_branch=self.branch_a,
            work_schedule=self.day_schedule,
            hiring_date=date(2024, 1, 1),
            basic_salary=Decimal('9000.00'),
            default_allowances=Decimal('1000.00'),
            attendance_gps_mode='branch_required',
            employment_status='active',
        )
        self.annual_lt = LeaveType.objects.get(code='annual')
        self.unpaid_lt = LeaveType.objects.get(code='unpaid')
        self.client = Client()
        self.client.force_login(self.admin)

    # ------------------------------------------------------------------
    # 1. Configurable Working Period / Payroll Cycle
    # ------------------------------------------------------------------
    def test_working_period_15_to_14_continuous_and_leap_year(self):
        cfg = HRSettings.get_settings()
        cfg.use_custom_working_period = True
        cfg.working_period_start_day = 15
        cfg.working_period_label_mode = 'end_month'
        cfg.save()

        expected = [
            ((2026, 12), (date(2026, 11, 15), date(2026, 12, 14))),
            ((2027, 1), (date(2026, 12, 15), date(2027, 1, 14))),
            ((2027, 2), (date(2027, 1, 15), date(2027, 2, 14))),
            ((2027, 3), (date(2027, 2, 15), date(2027, 3, 14))),
            ((2028, 3), (date(2028, 2, 15), date(2028, 3, 14))),
        ]
        prev_end = None
        for (y, m), (exp_s, exp_e) in expected:
            s, e = WorkingPeriodService.get_period_bounds(y, m)
            self.assertEqual((s, e), (exp_s, exp_e))
            # Round-trip resolve_period_for_date at both endpoints
            self.assertEqual(WorkingPeriodService.resolve_period_for_date(s)[:2], (y, m))
            self.assertEqual(WorkingPeriodService.resolve_period_for_date(e)[:2], (y, m))
            if prev_end and y == 2027:
                self.assertEqual(s, prev_end + timedelta(days=1))
            prev_end = e

    def test_working_period_transition_clamping_protects_existing_runs(self):
        # Create calendar Dec 2026 payroll run
        dec_run = PayrollService.generate_payroll_run(year=2026, month=12, actor=self.admin)
        self.assertEqual(dec_run.period_start, date(2026, 12, 1))
        self.assertEqual(dec_run.period_end, date(2026, 12, 31))

        # Switch to 15th-14th custom working period
        cfg = HRSettings.get_settings()
        cfg.use_custom_working_period = True
        cfg.working_period_start_day = 15
        cfg.working_period_label_mode = 'end_month'
        cfg.save()

        # Existing run MUST NOT change
        dec_run.refresh_from_db()
        self.assertEqual((dec_run.period_start, dec_run.period_end), (date(2026, 12, 1), date(2026, 12, 31)))

        # Generating Jan 2027 must clamp safely to 2027-01-01 -> 2027-01-14
        b1 = WorkingPeriodService.get_period_bounds_for_new_run(2027, 1)
        self.assertTrue(b1['is_transition'])
        self.assertEqual((b1['period_start'], b1['period_end']), (date(2027, 1, 1), date(2027, 1, 14)))
        self.assertTrue(bool(b1['transition_note']))

        jan_run = PayrollService.generate_payroll_run(year=2027, month=1, actor=self.admin)
        self.assertEqual((jan_run.period_start, jan_run.period_end), (date(2027, 1, 1), date(2027, 1, 14)))

        # Feb 2027 returns to full custom bounds 2027-01-15 -> 2027-02-14
        b2 = WorkingPeriodService.get_period_bounds_for_new_run(2027, 2)
        self.assertFalse(b2['is_transition'])
        self.assertEqual((b2['period_start'], b2['period_end']), (date(2027, 1, 15), date(2027, 2, 14)))

    def test_hr_work_period_date_presets(self):
        cfg = HRSettings.get_settings()
        cfg.use_custom_working_period = True
        cfg.working_period_start_day = 15
        cfg.working_period_label_mode = 'end_month'
        cfg.save()

        class _FakeReq:
            GET = {'preset': 'current_work_period'}

        s, e, preset, _, _ = resolve_date_range(_FakeReq(), default_preset='all_time')
        self.assertEqual(preset, 'current_work_period')
        _, _, exp_s, exp_e = WorkingPeriodService.get_current_working_period()
        self.assertEqual((s, e), (exp_s, exp_e))

    # ------------------------------------------------------------------
    # 2. Attendance: Monotonicity, Multi-Branch, Snapshots, Overnight
    # ------------------------------------------------------------------
    def test_worked_minutes_strictly_monotonic(self):
        tz = timezone.get_current_timezone()
        w_date = date(2026, 5, 10)  # Sunday
        ci = timezone.make_aware(datetime.combine(w_date, time(9, 0)), tz)
        prev_worked = -1
        for mins in range(0, 601, 15):
            rec = AttendanceRecord(
                employee=self.emp,
                work_date=w_date,
                schedule=self.day_schedule,
                check_in_at=ci,
                check_out_at=ci + timedelta(minutes=mins),
            )
            AttendanceService._snapshot_schedule(rec, self.day_schedule)
            AttendanceService._compute_metrics(rec)
            self.assertGreaterEqual(rec.worked_minutes, 0)
            self.assertGreaterEqual(
                rec.worked_minutes,
                prev_worked,
                f"Non-monotonic worked_minutes at {mins}m: {rec.worked_minutes} < {prev_worked}",
            )
            prev_worked = rec.worked_minutes

    def test_multi_branch_union_and_immutable_branch_snapshots(self):
        EmployeeBranchAssignment.objects.create(employee=self.emp, branch=self.branch_b, is_primary=False)
        authorized = list(AttendanceService.get_authorized_branches(self.emp))
        self.assertEqual({b.pk for b in authorized}, {self.branch_a.pk, self.branch_b.pk})

        tz = timezone.get_current_timezone()
        w_date = date(2026, 5, 10)
        rec = AttendanceService.check_in(
            employee=self.emp,
            actor=self.rep_user,
            work_date=w_date,
            timestamp=timezone.make_aware(datetime.combine(w_date, time(9, 5)), tz),
            lat=Decimal('31.200150'),
            lng=Decimal('29.918750'),
            accuracy_m=15,
        )
        self.assertEqual(rec.check_in_branch_id, self.branch_b.pk)
        self.assertEqual(rec.check_in_branch_name_snapshot, 'فرع الإسكندرية')
        self.assertEqual(rec.check_in_tolerance_m_snapshot, 200)

        # Mutate branch later -> historical snapshot must stay unchanged
        self.branch_b.name = 'فرع جديد معدل'
        self.branch_b.gps_tolerance_meters = 50
        self.branch_b.save()
        rec.refresh_from_db()
        self.assertEqual(rec.check_in_branch_name_snapshot, 'فرع الإسكندرية')
        self.assertEqual(rec.check_in_tolerance_m_snapshot, 200)

    def test_overnight_checkout_resolves_previous_day(self):
        self.emp.work_schedule = self.night_schedule
        self.emp.attendance_gps_mode = 'exempt'
        self.emp.save()
        tz = timezone.get_current_timezone()
        d_start = date(2026, 5, 10)  # Sunday
        ci_ts = timezone.make_aware(datetime.combine(d_start, time(22, 0)), tz)
        co_ts = timezone.make_aware(datetime.combine(d_start + timedelta(days=1), time(6, 0)), tz)

        rec = AttendanceService.check_in(employee=self.emp, actor=self.rep_user, work_date=d_start, timestamp=ci_ts)
        # Call check_out WITHOUT work_date, using timestamp on D+1
        rec_out = AttendanceService.check_out(employee=self.emp, actor=self.rep_user, timestamp=co_ts)
        self.assertEqual(rec_out.pk, rec.pk)
        self.assertEqual(rec_out.work_date, d_start)
        self.assertEqual(rec_out.worked_minutes, 480)
        self.assertEqual(rec_out.status, 'present')

    # ------------------------------------------------------------------
    # 3. Automatic Absence Detection & Automatic Penalties
    # ------------------------------------------------------------------
    def test_auto_absence_detection_disabled_by_default_and_idempotent(self):
        target_d = date(2026, 5, 10)  # Sunday (working day)
        res_off = AttendanceService.detect_absences_for_date(target_date=target_d, actor=self.admin)
        self.assertFalse(res_off['enabled'])
        self.assertEqual(res_off['created_count'], 0)

        cfg = HRSettings.get_settings()
        cfg.auto_absence_detection_enabled = True
        cfg.save()

        # Public holiday must be skipped
        PublicHoliday.objects.create(name='إجازة رسمية', date=target_d)
        res_hol = AttendanceService.detect_absences_for_date(target_date=target_d, actor=self.admin)
        self.assertEqual(res_hol['created_count'], 0)
        PublicHoliday.objects.filter(date=target_d).delete()

        # First run creates 1 absence
        res1 = AttendanceService.detect_absences_for_date(target_date=target_d, actor=self.admin)
        self.assertEqual(res1['created_count'], 1)
        att = AttendanceRecord.objects.get(employee=self.emp, work_date=target_d)
        self.assertEqual(att.status, 'absent')
        self.assertTrue(att.is_auto_detected)

        # Second run is idempotent -> 0 new absences
        res2 = AttendanceService.detect_absences_for_date(target_date=target_d, actor=self.admin)
        self.assertEqual(res2['created_count'], 0)

    def test_auto_penalties_lateness_absence_and_no_double_deduction_in_payroll(self):
        cfg = HRSettings.get_settings()
        cfg.auto_penalties_enabled = True
        cfg.auto_penalty_default_status = 'pending'
        cfg.auto_penalty_replace_base_absence_deduction = True
        cfg.save()

        # Create lateness tier rule (30..60 min -> 100 EGP) and absence rule (1.5 day = 450 EGP on 9000/30)
        AttendancePenaltyRule.objects.create(
            name='تأخير 30-60 د',
            category='attendance_late',
            min_late_minutes=30,
            max_late_minutes=60,
            calc_type='fixed_amount',
            value=Decimal('100.00'),
            effective_from=date(2026, 1, 1),
            is_active=True,
        )
        AttendancePenaltyRule.objects.create(
            name='غياب يوم ونصف',
            category='attendance_absence',
            calc_type='fraction_of_day',
            value=Decimal('1.50'),
            effective_from=date(2026, 1, 1),
            is_active=True,
        )

        # Late check-in (45 min late -> pending 100 EGP penalty)
        self.emp.attendance_gps_mode = 'exempt'
        self.emp.save()
        tz = timezone.get_current_timezone()
        d1 = date(2026, 5, 10)
        AttendanceService.check_in(
            employee=self.emp,
            actor=self.rep_user,
            work_date=d1,
            timestamp=timezone.make_aware(datetime.combine(d1, time(9, 45)), tz),
        )
        late_adj = EmployeeAdjustment.objects.filter(employee=self.emp, source_category='attendance_late').first()
        self.assertIsNotNone(late_adj)
        self.assertEqual(late_adj.status, 'pending')
        self.assertEqual(late_adj.amount, Decimal('100.00'))

        # Mark absent on May 11 -> creates pending 450 EGP auto-absence penalty
        d2 = date(2026, 5, 11)
        AttendanceService.mark_absent(employee=self.emp, work_date=d2, actor=self.admin, notes='غياب بدون إذن')
        abs_adj = EmployeeAdjustment.objects.filter(employee=self.emp, source_category='attendance_absence').first()
        self.assertIsNotNone(abs_adj)
        self.assertEqual(abs_adj.amount, Decimal('450.00'))
        self.assertEqual(abs_adj.status, 'pending')

        # Approve absence auto-penalty -> payroll must include 450 in penalties_amount and 0 in base absence deduction
        from hr.adjustment_service import AdjustmentService
        AdjustmentService.approve_adjustment(abs_adj, actor=self.admin)

        run = PayrollService.generate_payroll_run(year=2026, month=5, actor=self.admin)
        entry = PayrollEntry.objects.get(payroll_run=run, employee=self.emp)
        # Pending late penalty must NOT be included
        self.assertEqual(entry.penalties_amount, Decimal('450.00'))
        # Base absence deduction must be 0.00 because replace_base_absence_deduction=True
        self.assertEqual(entry.absence_unpaid_deduction_amount, Decimal('0.00'))

    def test_meeting_auto_penalty_and_void_on_cancel(self):
        cfg = HRSettings.get_settings()
        cfg.auto_penalties_enabled = True
        cfg.auto_penalty_default_status = 'pending'
        cfg.save()

        AttendancePenaltyRule.objects.create(
            name='تأخير اجتماع',
            category='meeting_late',
            min_late_minutes=5,
            calc_type='fixed_amount',
            value=Decimal('75.00'),
            effective_from=date(2026, 1, 1),
            is_active=True,
        )
        m_date = date(2026, 5, 12)
        meeting = MeetingService.create_meeting(
            title='اجتماع مبيعات',
            meeting_date=m_date,
            start_time=time(10, 0),
            end_time=time(11, 0),
            location_mode='no_gps',
            grace_minutes=5,
            participant_ids=[self.emp.pk],
            actor=self.admin,
        )
        tz = timezone.get_current_timezone()
        MeetingService.check_in_participant(
            meeting=meeting,
            employee=self.emp,
            actor=self.rep_user,
            timestamp=timezone.make_aware(datetime.combine(m_date, time(10, 20)), tz),
        )
        m_adj = EmployeeAdjustment.objects.filter(employee=self.emp, source_category='meeting_late').first()
        self.assertIsNotNone(m_adj)
        self.assertEqual(m_adj.amount, Decimal('75.00'))

        # Cancelling the meeting must void the unapplied penalty and clear source_event_key
        MeetingService.cancel_meeting(meeting, actor=self.admin, reason='إلغاء الاجتماع')
        m_adj.refresh_from_db()
        self.assertEqual(m_adj.status, 'cancelled')
        self.assertIsNone(m_adj.source_event_key)
        self.assertTrue(bool(m_adj.rule_snapshot.get('original_source_event_key')))

    # ------------------------------------------------------------------
    # 4. Vacations / Leaves: Cross-Year, Half-Day, Attendance Sync, Lock
    # ------------------------------------------------------------------
    def test_cross_year_leave_rejected(self):
        with self.assertRaises(ValidationError):
            LeaveService.submit_request(
                employee=self.emp,
                leave_type=self.annual_lt,
                start_date=date(2026, 12, 30),
                end_date=date(2027, 1, 2),
                actor=self.admin,
            )

    def test_half_day_leave_and_unpaid_payroll_deduction(self):
        d = date(2026, 6, 7)  # Sunday
        lr = LeaveService.submit_request(
            employee=self.emp,
            leave_type=self.unpaid_lt,
            start_date=d,
            end_date=d,
            actor=self.admin,
            is_half_day=True,
            half_day_period='first_half',
            reason='ظرف شخصي صباحي',
        )
        self.assertEqual(lr.status, 'approved')
        self.assertTrue(lr.is_half_day)
        self.assertEqual(lr.days_count, Decimal('0.5'))

        # Half-day leave does NOT block check-in for the second half of the day
        self.emp.attendance_gps_mode = 'exempt'
        self.emp.save()
        tz = timezone.get_current_timezone()
        att = AttendanceService.check_in(
            employee=self.emp,
            actor=self.rep_user,
            work_date=d,
            timestamp=timezone.make_aware(datetime.combine(d, time(13, 0)), tz),
        )
        self.assertIsNotNone(att.check_in_at)

        # Unpaid half-day deducts 0.5 * (9000 / 30) = 150.00 EGP in payroll
        run = PayrollService.generate_payroll_run(year=2026, month=6, actor=self.admin)
        entry = PayrollEntry.objects.get(payroll_run=run, employee=self.emp)
        self.assertEqual(entry.unpaid_leave_days, Decimal('0.5'))
        self.assertEqual(entry.absence_unpaid_deduction_amount, Decimal('150.00'))

    def test_full_day_leave_syncs_attendance_blocks_checkin_and_avoids_double_deduction(self):
        d = date(2026, 7, 5)  # Sunday
        # Pre-existing unpunched absent record
        AttendanceService.mark_absent(employee=self.emp, work_date=d, actor=self.admin, notes='غياب مبدئي')
        # Approve paid annual leave on the same date -> converts absent to on_leave
        lr = LeaveService.submit_request(
            employee=self.emp,
            leave_type=self.annual_lt,
            start_date=d,
            end_date=d,
            actor=self.admin,
            reason='إجازة سنوية',
        )
        self.assertEqual(lr.status, 'approved')
        att = AttendanceRecord.objects.get(employee=self.emp, work_date=d)
        self.assertEqual(att.status, 'on_leave')

        # Attempting check-in on approved full-day leave must be blocked
        self.emp.attendance_gps_mode = 'exempt'
        self.emp.save()
        with self.assertRaises(ValidationError):
            AttendanceService.check_in(employee=self.emp, actor=self.rep_user, work_date=d)

    def test_leave_balance_recalculate_bulk_and_leaves_export_views(self):
        # Bulk recalculate POST without employee param (previously 404!)
        cur_y = timezone.localdate().year
        resp = self.client.post(reverse('hr_leave_balance_recalculate'), {'year': str(cur_y)})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(LeaveBalance.objects.filter(employee=self.emp, year=cur_y).exists())

        # Leaves Excel export view
        exp_resp = self.client.get(reverse('hr_leaves_export'))
        self.assertEqual(exp_resp.status_code, 200)
        self.assertIn('spreadsheetml', exp_resp['Content-Type'])

    def test_attendance_delete_requires_dedicated_permission(self):
        d = date(2026, 7, 12)
        rec = AttendanceService.mark_absent(employee=self.emp, work_date=d, actor=self.admin, notes='يدوي')
        # Custom role with hr:attendance/correct but WITHOUT hr:attendance/delete
        custom_role = Role.objects.create(name='hr_corr_only', display_name='Correct Only', is_active=True)
        corr_perm = Permission.objects.get(codename='hr:attendance/correct')
        custom_role.permissions.add(corr_perm)
        RoleModuleScope.objects.create(role=custom_role, module='hr', view_scope='all', manage_scope='all')
        corr_user = User.objects.create_user(username='corr_only_u', password='Password123!', name='Corr', role=custom_role)

        with self.assertRaises(ValidationError):
            AttendanceService.delete_manual_record(rec, actor=corr_user, reason='محاولة حذف')

        # Admin holding hr:attendance/delete succeeds
        snap = AttendanceService.delete_manual_record(rec, actor=self.admin, reason='حذف مصرح')
        self.assertEqual(snap['status'], 'absent')
        self.assertFalse(AttendanceRecord.objects.filter(pk=rec.pk).exists())

    def test_diagnostic_command_is_read_only(self):
        out = StringIO()
        call_command('hr_audit_attendance_leaves', stdout=out)
        self.assertIn('HR Attendance, Leaves & Payroll Cycle Diagnostic (READ-ONLY)', out.getvalue())

    # ------------------------------------------------------------------
    # 5. Phase 3 Independent Audit Regression Tests
    # ------------------------------------------------------------------
    def test_hr_detect_absences_cli_command_and_pending_exception_skip(self):
        from hr.models import AttendanceExceptionRequest
        d1 = date(2026, 8, 9)  # Sunday
        # Pending check-in exception must prevent auto-absence marking
        tz = timezone.get_current_timezone()
        AttendanceExceptionRequest.objects.create(
            request_number='ATTEX-2026-9901',
            employee=self.emp,
            work_date=d1,
            action_type='check_in',
            attempted_at=timezone.make_aware(datetime.combine(d1, time(9, 5)), tz),
            employee_reason='مأمورية خارجية',
            status='pending',
        )
        out = StringIO()
        call_command('hr_detect_absences', '--date', d1.isoformat(), '--apply', '--force', stdout=out)
        self.assertFalse(AttendanceRecord.objects.filter(employee=self.emp, work_date=d1).exists())
        self.assertIn('absences=0', out.getvalue())

        # On a clean working day, CLI dry-run writes 0, --apply writes 1, second --apply writes 0
        d2 = date(2026, 8, 10)  # Monday
        out_dry = StringIO()
        call_command('hr_detect_absences', '--date', d2.isoformat(), '--force', stdout=out_dry)
        self.assertFalse(AttendanceRecord.objects.filter(employee=self.emp, work_date=d2).exists())
        self.assertIn('absences=1', out_dry.getvalue())

        out_app = StringIO()
        call_command('hr_detect_absences', '--date', d2.isoformat(), '--apply', '--force', stdout=out_app)
        self.assertTrue(AttendanceRecord.objects.filter(employee=self.emp, work_date=d2, status='absent', is_auto_detected=True).exists())

        out_dup = StringIO()
        call_command('hr_detect_absences', '--date', d2.isoformat(), '--apply', '--force', stdout=out_dup)
        self.assertIn('absences=0', out_dup.getvalue())

    def test_working_period_blocks_unsafe_gap_and_preserves_calendar_this_month(self):
        PayrollService.generate_payroll_run(year=2026, month=12, actor=self.admin)
        cfg = HRSettings.get_settings()
        cfg.use_custom_working_period = True
        cfg.working_period_start_day = 15
        cfg.working_period_label_mode = 'start_month'
        cfg.save()

        # Nominal Jan 2027 (2027-01-15..2027-02-14) leaves an uncovered 14-day gap after Dec 2026 (..12-31)
        with self.assertRaises(ValidationError) as ctx:
            WorkingPeriodService.get_period_bounds_for_new_run(2027, 1)
        self.assertIn('فجوة زمنية', ' '.join(ctx.exception.messages))

        # Shared ERP `this_month` preset MUST still return calendar 1st..last_day
        class _CalReq:
            GET = {'preset': 'this_month'}

        s, e, preset, _, _ = resolve_date_range(_CalReq(), default_preset='all_time')
        self.assertEqual(preset, 'this_month')
        self.assertEqual(s.day, 1)

    def test_draft_payroll_auto_syncs_on_attendance_and_leave_mutations(self):
        d = date(2026, 9, 6)  # Sunday
        run = PayrollService.generate_payroll_run(year=2026, month=9, actor=self.admin)
        entry = PayrollEntry.objects.get(payroll_run=run, employee=self.emp)
        self.assertEqual(entry.absent_days, 0)
        self.assertEqual(entry.absence_unpaid_deduction_amount, Decimal('0.00'))

        # Mark absent -> draft payroll MUST sync automatically
        AttendanceService.mark_absent(employee=self.emp, work_date=d, actor=self.admin, notes='غياب')
        entry.refresh_from_db()
        self.assertEqual(entry.absent_days, 1)
        self.assertEqual(entry.absence_unpaid_deduction_amount, Decimal('300.00'))

        # Approve paid annual leave for the same day -> converts absent to on_leave & clears deduction automatically
        LeaveService.submit_request(
            employee=self.emp, leave_type=self.annual_lt, start_date=d, end_date=d, actor=self.admin, reason='إجازة'
        )
        entry.refresh_from_db()
        self.assertEqual(entry.absent_days, 0)
        self.assertEqual(entry.absence_unpaid_deduction_amount, Decimal('0.00'))

    def test_half_day_first_half_leave_punch_not_penalized_as_late(self):
        cfg = HRSettings.get_settings()
        cfg.auto_penalties_enabled = True
        cfg.save()
        AttendancePenaltyRule.objects.create(
            name='تأخير 15+ د',
            category='attendance_late',
            min_late_minutes=15,
            calc_type='fixed_amount',
            value=Decimal('50.00'),
            effective_from=date(2026, 1, 1),
            is_active=True,
        )
        d = date(2026, 10, 4)  # Sunday
        LeaveService.submit_request(
            employee=self.emp,
            leave_type=self.annual_lt,
            start_date=d,
            end_date=d,
            actor=self.admin,
            is_half_day=True,
            half_day_period='first_half',
            reason='نصف يوم صباحي',
        )
        self.emp.attendance_gps_mode = 'exempt'
        self.emp.save()
        tz = timezone.get_current_timezone()
        # Shift 09:00-18:00 -> midpoint 13:30; checking in at 13:35 is within 15m grace
        rec = AttendanceService.check_in(
            employee=self.emp,
            actor=self.rep_user,
            work_date=d,
            timestamp=timezone.make_aware(datetime.combine(d, time(13, 35)), tz),
        )
        self.assertEqual(rec.late_minutes, 0)
        self.assertEqual(rec.status, 'present')
        self.assertFalse(EmployeeAdjustment.objects.filter(employee=self.emp, source_category='attendance_late').exists())

    def test_empty_source_event_key_normalized_to_null_and_finalized_adj_update_blocked(self):
        from hr.adjustment_service import AdjustmentService
        # Two manual adjustments saved with empty string source_event_key must NOT collide
        a1 = EmployeeAdjustment.objects.create(
            adjustment_number='ADJ-2026-9001',
            employee=self.emp,
            adjustment_type='reward',
            amount=Decimal('100.00'),
            effective_date=date(2026, 10, 5),
            reason='مكافأة 1',
            source_event_key='',
        )
        a2 = EmployeeAdjustment.objects.create(
            adjustment_number='ADJ-2026-9002',
            employee=self.emp,
            adjustment_type='reward',
            amount=Decimal('200.00'),
            effective_date=date(2026, 10, 6),
            reason='مكافأة 2',
            source_event_key='',
        )
        self.assertIsNone(a1.source_event_key)
        self.assertIsNone(a2.source_event_key)

        # Finalize Oct 2026 payroll and try to edit Nov adjustment's effective_date into Oct 2026
        run_oct = PayrollService.generate_payroll_run(year=2026, month=10, actor=self.admin)
        PayrollRun.objects.filter(pk=run_oct.pk).update(status='approved')
        nov_adj = AdjustmentService.create_adjustment(
            employee=self.emp,
            adjustment_type='reward',
            amount=Decimal('50.00'),
            effective_date=date(2026, 11, 5),
            reason='مكافأة نوفمبر',
            actor=self.admin,
        )
        with self.assertRaises(ValidationError):
            AdjustmentService.update_adjustment(
                nov_adj, effective_date=date(2026, 10, 15), actor=self.admin
            )

    def test_gps_privacy_attendance_kpis_and_settings_preview_render(self):
        tz = timezone.get_current_timezone()
        d1 = date(2026, 11, 1)  # Sunday
        d2 = date(2026, 11, 2)  # Monday
        d3 = date(2026, 11, 3)  # Tuesday
        rec1 = AttendanceService.check_in(
            employee=self.emp,
            actor=self.rep_user,
            work_date=d1,
            timestamp=timezone.make_aware(datetime.combine(d1, time(9, 5)), tz),
            lat=Decimal('30.044410'),
            lng=Decimal('31.235710'),
            accuracy_m=10,
        )
        AttendanceService.check_out(
            employee=self.emp,
            actor=self.rep_user,
            work_date=d1,
            timestamp=timezone.make_aware(datetime.combine(d1, time(18, 0)), tz),
            lat=Decimal('30.044410'),
            lng=Decimal('31.235710'),
            accuracy_m=10,
        )
        # Missing checkout on d2 (not counted in completed worked hours)
        AttendanceService.check_in(
            employee=self.emp,
            actor=self.rep_user,
            work_date=d2,
            timestamp=timezone.make_aware(datetime.combine(d2, time(9, 0)), tz),
            lat=Decimal('30.044410'),
            lng=Decimal('31.235710'),
            accuracy_m=10,
        )
        # On leave on d3 (excluded from attendance rate denominator)
        LeaveService.submit_request(
            employee=self.emp, leave_type=self.annual_lt, start_date=d3, end_date=d3, actor=self.admin
        )

        # Rep (without hr:attendance/view_gps_details) must NOT see exact coordinates in HTML
        rep_client = Client()
        rep_client.force_login(self.rep_user)
        resp_rep = rep_client.get(reverse('hr_attendance_list'))
        self.assertEqual(resp_rep.status_code, 200)
        html_rep = resp_rep.content.decode('utf-8')
        self.assertNotIn('30.044410', html_rep)

        # Admin (with hr:attendance/view_gps_details) sees exact coords + KPIs (2 attended, 0 absent -> 100.0%, 1 missing checkout)
        resp_adm = self.client.get(reverse('hr_attendance_list'), {'employee': self.emp.pk})
        self.assertEqual(resp_adm.status_code, 200)
        stats = resp_adm.context['att_stats']
        self.assertEqual(stats['attended_count'], 2)
        self.assertEqual(stats['missing_checkout_count'], 1)
        self.assertEqual(stats['attendance_rate'], 100.0)
        self.assertIn('30.044410', resp_adm.content.decode('utf-8'))

        # HR Settings general & penalties tabs render cleanly with working period preview dates
        s_gen = self.client.get(reverse('hr_settings'), {'tab': 'general'})
        self.assertEqual(s_gen.status_code, 200)
        self.assertIn('202', s_gen.content.decode('utf-8'))
        s_pen = self.client.get(reverse('hr_settings'), {'tab': 'penalties'})
        self.assertEqual(s_pen.status_code, 200)

    def test_leave_attachment_idor_blocked_and_finalized_payroll_lock_message(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        other_user = User.objects.create_user(
            username='other_rep_idor', password='Password123!', name='Other Rep', role=self.rep_role
        )
        d = date(2026, 11, 8)
        lr = LeaveService.submit_request(
            employee=self.emp,
            leave_type=self.unpaid_lt,
            start_date=d,
            end_date=d,
            actor=self.rep_user,
            attachment=SimpleUploadedFile('doc.pdf', b'%PDF-1.4\n%%EOF\n', content_type='application/pdf'),
        )
        # Other rep cannot download attachment (403)
        c_other = Client()
        c_other.force_login(other_user)
        resp = c_other.get(reverse('hr_leave_attachment_download', args=[lr.pk]))
        self.assertEqual(resp.status_code, 403)

        # Finalize Nov 2026 payroll -> approving unpaid leave must fail with run_code in message
        run_nov = PayrollService.generate_payroll_run(year=2026, month=11, actor=self.admin)
        PayrollRun.objects.filter(pk=run_nov.pk).update(status='approved')
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.approve_request(lr, actor=self.admin)
        self.assertIn(run_nov.run_code, ' '.join(ctx.exception.messages))

    def test_auto_penalty_in_finalized_period_routes_to_next_open_period(self):
        cfg = HRSettings.get_settings()
        cfg.auto_penalties_enabled = True
        cfg.auto_penalty_default_status = 'approved'
        cfg.save()
        AttendancePenaltyRule.objects.create(
            name='تأخير اجتماع 50 ج.م',
            category='meeting_late',
            min_late_minutes=5,
            calc_type='fixed_amount',
            value=Decimal('50.00'),
            effective_from=date(2026, 1, 1),
            is_active=True,
        )
        run_nov = PayrollService.generate_payroll_run(year=2026, month=11, actor=self.admin)
        PayrollRun.objects.filter(pk=run_nov.pk).update(status='approved')
        orig_net = run_nov.total_net

        m_date = date(2026, 11, 10)
        mtg = MeetingService.create_meeting(
            title='اجتماع نوفمبر',
            meeting_date=m_date,
            start_time=time(10, 0),
            end_time=time(11, 0),
            location_mode='no_gps',
            grace_minutes=5,
            participant_ids=[self.emp.pk],
            actor=self.admin,
        )
        tz = timezone.get_current_timezone()
        MeetingService.check_in_participant(
            meeting=mtg,
            employee=self.emp,
            actor=self.rep_user,
            timestamp=timezone.make_aware(datetime.combine(m_date, time(10, 20)), tz),
        )
        adj = EmployeeAdjustment.objects.get(employee=self.emp, source_category='meeting_late')
        self.assertEqual(adj.effective_date, m_date)
        self.assertEqual((adj.target_payroll_year, adj.target_payroll_month), (2026, 12))
        run_nov.refresh_from_db()
        self.assertEqual(run_nov.total_net, orig_net)

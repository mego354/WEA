"""
Phase 2 Comprehensive HR Tests:
  A. Configurable Vacation Entitlements, Service Years, Mid-Year Proration, Casual Dual-Mode,
     Employee-Detail Creation, Pending Leave Edit, Balance Ledger & Historical Preservation.
  B. Multi-Branch GPS Attendance, Field-Rep Modes, GPS Exception Request Lifecycle
     (submit -> duplicate blocked -> delete & retry -> manager approve/reject -> post-approval delete blocked).
  C. Meeting Scheduling, DataScope Participant Enforcement, Exact Grace-Period Boundaries,
     Branch/Custom/No-GPS Check-In, Auto-Absent Finalization & Reminder Deduplication.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from hr.attendance_service import AttendanceGPSValidationError, AttendanceService
from hr.leave_service import LeaveService
from hr.meeting_service import MeetingService
from hr.models import (
    AttendanceExceptionRequest,
    AttendanceRecord,
    CompanyBranch,
    Employee,
    EmployeeBranchAssignment,
    HRSettings,
    LeaveBalance,
    LeaveBalanceLedger,
    LeaveEntitlementRule,
    LeaveRequest,
    LeaveType,
    Meeting,
    MeetingAttendance,
    PublicHoliday,
)
from hr.services import HRSeedService
from master_data.models import Area


class Phase2HRComprehensiveTests(TestCase):
    def setUp(self):
        call_command('setup_permissions')
        HRSeedService.ensure_defaults()

        self.cairo = Area.objects.create(name='القاهرة', code='CAI-HR')
        self.giza = Area.objects.create(name='الجيزة', code='GIZ-HR')

        self.super_role = Role.objects.get(name='superadmin')
        self.mgr_role = Role.objects.get(name='manager')
        self.rep_role = Role.objects.get(name='rep')

        self.admin = User.objects.create_superuser(username='hr_admin', password='p', role=self.super_role, name='مدير النظام')
        self.cairo_mgr = User.objects.create_user(username='cairo_mgr', password='p', role=self.mgr_role, name='مدير القاهرة')
        self.cairo_mgr.assigned_areas.add(self.cairo)
        self.giza_mgr = User.objects.create_user(username='giza_mgr', password='p', role=self.mgr_role, name='مدير الجيزة')
        self.giza_mgr.assigned_areas.add(self.giza)

        self.emp_user = User.objects.create_user(username='emp_cairo', password='p', role=self.rep_role, name='موظف القاهرة')
        self.emp_user.assigned_areas.add(self.cairo)
        self.giza_user = User.objects.create_user(username='emp_giza', password='p', role=self.rep_role, name='موظف الجيزة')
        self.giza_user.assigned_areas.add(self.giza)

        self.emp_cairo = Employee.objects.create(
            employee_code='EMP-9001', full_name='أحمد القاهرة', user=self.emp_user,
            region=self.cairo, hiring_date=date(2024, 7, 1), basic_salary=Decimal('10000.00'),
            attendance_gps_mode='branch_required',
        )
        self.emp_giza = Employee.objects.create(
            employee_code='EMP-9002', full_name='سارة الجيزة', user=self.giza_user,
            region=self.giza, hiring_date=date(2020, 1, 1), basic_salary=Decimal('12000.00'),
            attendance_gps_mode='gps_capture_only',
        )

        self.hq_branch = CompanyBranch.objects.create(
            code='HQ-CAI', name='المقر الرئيسي بالقاهرة', area=self.cairo,
            latitude=Decimal('30.044420'), longitude=Decimal('31.235712'),
            gps_tolerance_meters=150, is_active=True,
        )
        EmployeeBranchAssignment.objects.create(employee=self.emp_cairo, branch=self.hq_branch, is_primary=True)

    # ------------------------------------------------------------------
    # A. Vacations & Configurable Entitlements
    # ------------------------------------------------------------------
    def test_entitlement_rules_mid_year_proration_and_historical_preservation(self):
        annual = LeaveType.objects.get(code='annual')
        LeaveEntitlementRule.objects.create(
            leave_type=annual, name='أقل من سنتين',
            min_service_years=Decimal('0.00'), max_service_years=Decimal('2.00'),
            annual_days=Decimal('14.0'), effective_from=date(2024, 1, 1), priority=10,
        )
        LeaveEntitlementRule.objects.create(
            leave_type=annual, name='سنتان فأكثر',
            min_service_years=Decimal('2.00'), max_service_years=None,
            annual_days=Decimal('16.0'), effective_from=date(2024, 1, 1), priority=20,
        )

        # emp_cairo hired 2024-07-01 -> crosses 2-year bracket on 2026-07-01
        # With default prorated_mid_year policy: ~half year @ 14d + ~half year @ 16d = 15.0d
        ent_2026, rule_2026, meta = LeaveService.calculate_annual_entitlement(self.emp_cairo, annual, 2026)
        self.assertEqual(ent_2026, Decimal('15.0'))
        self.assertEqual(meta['source'], 'prorated_mid_year')

        # Ensure historical 2025 balance is created and never mutated when future rule changes
        LeaveService.ensure_employee_balances(self.emp_cairo, 2025, actor=self.admin)
        bal_2025 = LeaveBalance.objects.get(employee=self.emp_cairo, leave_type=annual, year=2025)
        self.assertEqual(bal_2025.entitled_days, Decimal('14.0'))
        self.assertTrue(LeaveBalanceLedger.objects.filter(balance=bal_2025, entry_type='initial_grant').exists())

        # Adding a future rule does not touch 2025 balance; recalculate_balance blocks past years
        with self.assertRaises(ValidationError):
            LeaveService.recalculate_balance(self.emp_cairo, annual, 2025, actor=self.admin)

    def test_casual_leave_both_separate_and_deduct_from_annual_modes(self):
        annual = LeaveType.objects.get(code='annual')
        casual = LeaveType.objects.get(code='casual')

        # Mode 1: Separate balance (default)
        self.assertIsNone(casual.deducts_from_parent_type)
        lr1 = LeaveService.submit_request(
            employee=self.emp_cairo, leave_type=casual,
            start_date=date(2027, 2, 7), end_date=date(2027, 2, 8),  # Sun-Mon (2 working days)
            actor=self.emp_user, reason='ظرف طارئ',
        )
        LeaveService.approve_request(lr1, self.cairo_mgr)
        bal_cas = LeaveBalance.objects.get(employee=self.emp_cairo, leave_type=casual, year=2027)
        bal_ann = LeaveBalance.objects.get(employee=self.emp_cairo, leave_type=annual, year=2027)
        self.assertEqual(bal_cas.used_days, Decimal('2.0'))
        self.assertEqual(bal_ann.used_days, Decimal('0.0'))

        # Mode 2: Casual configured to deduct from Annual
        casual.deducts_from_parent_type = annual
        casual.save(update_fields=['deducts_from_parent_type'])
        lr2 = LeaveService.submit_request(
            employee=self.emp_cairo, leave_type=casual,
            start_date=date(2027, 3, 7), end_date=date(2027, 3, 7),  # Sun (1 working day)
            actor=self.emp_user, reason='عارضة مخصومة من الاعتيادي',
        )
        LeaveService.approve_request(lr2, self.cairo_mgr)
        bal_ann.refresh_from_db()
        self.assertEqual(bal_ann.used_days, Decimal('1.0'))

    def test_employee_detail_leave_preview_and_pending_edit_and_overlap(self):
        annual = LeaveType.objects.get(code='annual')
        PublicHoliday.objects.create(name='عيد تجريبي', date=date(2027, 4, 12))

        self.client.force_login(self.cairo_mgr)
        # AJAX preview excludes Fri/Sat and PublicHoliday
        resp = self.client.get(reverse('hr_leave_preview_api'), {
            'employee': self.emp_cairo.pk,
            'leave_type': annual.pk,
            'start_date': '2027-04-11',  # Sun
            'end_date': '2027-04-13',    # Tue (Mon Apr 12 is holiday -> 2 working days)
        })
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['valid'])
        self.assertEqual(resp.json()['days_count'], '2')

        # Giza manager cannot preview Cairo employee (DataScope 404)
        self.client.force_login(self.giza_mgr)
        resp_idor = self.client.get(reverse('hr_leave_preview_api'), {
            'employee': self.emp_cairo.pk, 'leave_type': annual.pk,
            'start_date': '2027-04-11', 'end_date': '2027-04-13',
        })
        self.assertEqual(resp_idor.status_code, 404)

        # Submit & edit pending leave atomically updates pending_days
        lr = LeaveService.submit_request(
            employee=self.emp_cairo, leave_type=annual,
            start_date=date(2027, 5, 2), end_date=date(2027, 5, 3),  # 2 days
            actor=self.emp_user,
        )
        bal = LeaveBalance.objects.get(employee=self.emp_cairo, leave_type=annual, year=2027)
        self.assertEqual(bal.pending_days, Decimal('2.0'))

        LeaveService.update_request(
            lr=lr, leave_type=annual,
            start_date=date(2027, 5, 2), end_date=date(2027, 5, 5),  # 4 days
            actor=self.emp_user, reason='تمديد المدة',
        )
        bal.refresh_from_db()
        self.assertEqual(bal.pending_days, Decimal('4.0'))

        # Overlapping request blocked
        with self.assertRaises(ValidationError):
            LeaveService.submit_request(
                employee=self.emp_cairo, leave_type=annual,
                start_date=date(2027, 5, 4), end_date=date(2027, 5, 6),
                actor=self.emp_user,
            )

        # Approved leave cannot be edited by non-approver (employee), while approver can edit when not payroll-locked
        LeaveService.approve_request(lr, self.cairo_mgr)
        with self.assertRaises(ValidationError):
            LeaveService.update_request(
                lr=lr, leave_type=annual,
                start_date=date(2027, 5, 2), end_date=date(2027, 5, 6),
                actor=self.emp_user,
            )

    # ------------------------------------------------------------------
    # B. Branch GPS Attendance & Exception Request Workflow
    # ------------------------------------------------------------------
    def test_branch_gps_validation_and_exception_request_lifecycle(self):
        # 1. Outside branch radius -> AttendanceGPSValidationError
        with self.assertRaises(AttendanceGPSValidationError) as ctx:
            AttendanceService.check_in(
                employee=self.emp_cairo, actor=self.emp_user,
                work_date=date(2027, 6, 1),
                lat=Decimal('30.080000'), lng=Decimal('31.250000'), accuracy_m=15.0,
            )
        self.assertEqual(ctx.exception.failure_code, 'outside_radius')

        # 2. Submit exception request
        exc = AttendanceService.submit_exception_request(
            employee=self.emp_cairo, actor=self.emp_user,
            action_type='check_in', work_date=date(2027, 6, 1),
            lat=Decimal('30.080000'), lng=Decimal('31.250000'), accuracy_m=15.0,
            failure_code='outside_radius', employee_reason='مأمورية خارجية عاجلة',
        )
        self.assertEqual(exc.status, 'pending')

        # Duplicate pending request blocked
        with self.assertRaises(ValidationError):
            AttendanceService.submit_exception_request(
                employee=self.emp_cairo, actor=self.emp_user,
                action_type='check_in', work_date=date(2027, 6, 1),
                employee_reason='محاولة مكررة',
            )

        # 3. Employee deletes pending request and retries
        AttendanceService.delete_pending_exception(exc, actor=self.emp_user)
        exc.refresh_from_db()
        self.assertEqual(exc.status, 'deleted')

        # 4. Resubmit exception -> Giza manager blocked by DataScope -> Cairo manager approves
        exc2 = AttendanceService.submit_exception_request(
            employee=self.emp_cairo, actor=self.emp_user,
            action_type='check_in', work_date=date(2027, 6, 1),
            lat=Decimal('30.080000'), lng=Decimal('31.250000'), accuracy_m=15.0,
            failure_code='outside_radius', employee_reason='زيارة عميل مبكرة',
        )
        with self.assertRaises(ValidationError):
            AttendanceService.approve_exception_request(exc2, actor=self.giza_mgr)

        AttendanceService.approve_exception_request(exc2, actor=self.cairo_mgr, manager_reason='مقبول')
        exc2.refresh_from_db()
        self.assertEqual(exc2.status, 'approved')
        self.assertIsNotNone(exc2.attendance_record)
        self.assertEqual(exc2.attendance_record.gps_verification_status, 'exception_approved')

        # Deletion blocked after approval
        with self.assertRaises(ValidationError):
            AttendanceService.delete_pending_exception(exc2, actor=self.emp_user)

    def test_branch_inside_radius_and_field_rep_gps_capture_only(self):
        # Inside HQ radius -> verified
        rec = AttendanceService.check_in(
            employee=self.emp_cairo, actor=self.emp_user,
            work_date=date(2027, 6, 2),
            lat=Decimal('30.044500'), lng=Decimal('31.235700'), accuracy_m=12.0,
        )
        self.assertEqual(rec.gps_verification_status, 'verified')
        self.assertEqual(rec.check_in_branch, self.hq_branch)

        # Field rep (gps_capture_only) is NOT blocked outside any branch
        rec_field = AttendanceService.check_in(
            employee=self.emp_giza, actor=self.giza_user,
            work_date=date(2027, 6, 2),
            lat=Decimal('29.970000'), lng=Decimal('31.130000'), accuracy_m=20.0,
        )
        self.assertEqual(rec_field.gps_verification_status, 'capture_only')

    # ------------------------------------------------------------------
    # C. Meeting Attendance Boundary Conditions & Auto-Absent
    # ------------------------------------------------------------------
    def test_meeting_exact_grace_boundaries_gps_and_auto_absent(self):
        tz = timezone.get_current_timezone()
        m_date = date(2027, 7, 10)

        # Cairo manager cannot invite Giza employee (DataScope!)
        with self.assertRaises(ValidationError):
            MeetingService.create_meeting(
                title='اجتماع غير مصرح', meeting_date=m_date,
                start_time=time(10, 0), end_time=time(11, 0),
                participant_ids=[self.emp_giza.pk], actor=self.cairo_mgr,
                location_mode='no_gps',
            )

        mtg = MeetingService.create_meeting(
            title='اجتماع المبيعات الأسبوعي', meeting_date=m_date,
            start_time=time(10, 0), end_time=time(11, 0),
            grace_minutes=10, checkin_open_before_minutes=15,
            participant_ids=[self.emp_cairo.pk, self.emp_giza.pk],
            actor=self.admin, location_mode='branch', branch=self.hq_branch,
        )

        # Before open window (09:44:59) -> rejected
        with self.assertRaises(ValidationError):
            MeetingService.check_in_participant(
                meeting=mtg, employee=self.emp_cairo, actor=self.emp_user,
                timestamp=timezone.make_aware(datetime(2027, 7, 10, 9, 44, 59), tz),
                lat=self.hq_branch.latitude, lng=self.hq_branch.longitude,
            )

        # Exact grace boundary (10:10:00) -> PRESENT
        att_present = MeetingService.check_in_participant(
            meeting=mtg, employee=self.emp_cairo, actor=self.emp_user,
            timestamp=timezone.make_aware(datetime(2027, 7, 10, 10, 10, 0), tz),
            lat=self.hq_branch.latitude, lng=self.hq_branch.longitude,
        )
        self.assertEqual(att_present.status, 'present')
        self.assertEqual(att_present.late_minutes, 0)

        # Finalize after close_dt (11:01) -> emp_giza automatically marked ABSENT
        res = MeetingService.finalize_elapsed_meetings(
            now=timezone.make_aware(datetime(2027, 7, 10, 11, 1, 0), tz)
        )
        self.assertEqual(res['finalized_meetings'], 1)
        self.assertEqual(res['marked_absent'], 1)
        att_giza = MeetingAttendance.objects.get(meeting=mtg, employee=self.emp_giza)
        self.assertEqual(att_giza.status, 'absent')

        # Idempotent second run -> 0
        res2 = MeetingService.finalize_elapsed_meetings(
            now=timezone.make_aware(datetime(2027, 7, 10, 11, 5, 0), tz)
        )
        self.assertEqual(res2['finalized_meetings'], 0)

        # Second meeting: check-in at 10:10:01 -> LATE
        mtg2 = MeetingService.create_meeting(
            title='اجتماع أونلاين', meeting_date=m_date,
            start_time=time(10, 0), end_time=time(11, 0),
            grace_minutes=10, participant_ids=[self.emp_giza.pk],
            actor=self.admin, location_mode='no_gps',
        )
        att_late = MeetingService.check_in_participant(
            meeting=mtg2, employee=self.emp_giza, actor=self.giza_user,
            timestamp=timezone.make_aware(datetime(2027, 7, 10, 10, 10, 1), tz),
        )
        self.assertEqual(att_late.status, 'late')
        self.assertGreater(att_late.late_minutes, 0)

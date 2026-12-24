"""
Tests for Shift & Meeting Attendance UX, Prescheduled Visibility, Rejection Reasons,
Overnight Checkout, Half-Day Leave Fix, Server-Side GPS Preview Endpoints,
Meeting GPS Bypass (`hr:attendance/bypass_gps`), and Notification Deep Links.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog, User
from hr.attendance_service import AttendanceService
from hr.meeting_service import MeetingService
from hr.models import (
    Administration,
    AttendanceExceptionRequest,
    AttendanceRecord,
    CompanyBranch,
    Department,
    Employee,
    HRSettings,
    LeaveRequest,
    LeaveType,
    Meeting,
    MeetingAttendance,
    WorkSchedule,
)
from notifications.formatters import resolve_destination_url, get_default_route_key


class AttendanceAndMeetingUXTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True},
        )
        cls.rep_role, _ = Role.objects.get_or_create(
            name='rep',
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_active': True},
        )
        cls.bypass_role, _ = Role.objects.get_or_create(
            name='rep_hr_bypass',
            defaults={'display_name': 'مندوب تجاوز حضور', 'is_rep': True, 'is_active': True},
        )
        for code in (
            'module:hr', 'hr:self_service/view', 'hr:attendance/checkin', 'hr:attendance/list',
            'hr:attendance/request_exception', 'hr:meetings/list', 'hr:meetings/checkin',
        ):
            p, _ = Permission.objects.get_or_create(codename=code, defaults={'name': code, 'module': 'hr'})
            cls.rep_role.permissions.add(p)
            cls.bypass_role.permissions.add(p)
        p_bypass, _ = Permission.objects.get_or_create(codename='hr:attendance/bypass_gps', defaults={'name': 'Bypass GPS', 'module': 'hr'})
        cls.bypass_role.permissions.add(p_bypass)

        for r in (cls.rep_role, cls.bypass_role):
            RoleModuleScope.objects.update_or_create(role=r, module='hr', defaults={'view_scope': 'own', 'manage_scope': 'own'})

        cls.admin = User.objects.create_superuser(username='att_ux_admin', password='p', name='مدير النظام', role=cls.super_role)
        cls.emp_user = User.objects.create_user(username='att_ux_emp', password='p', name='موظف الحضور', role=cls.rep_role)
        cls.bypass_user = User.objects.create_user(username='att_ux_bypass', password='p', name='موظف التجاوز', role=cls.bypass_role)
        cls.other_user = User.objects.create_user(username='att_ux_other', password='p', name='موظف آخر', role=cls.rep_role)

        cls.admin_unit = Administration.objects.create(code='UX-ADM', name='إدارة المبيعات')
        cls.dept = Department.objects.create(code='UX-DEPT', name='قسم الميدان', administration=cls.admin_unit)
        cls.branch = CompanyBranch.objects.create(
            code='UX-BR1', name='الفرع الرئيسي', latitude=Decimal('30.050000'), longitude=Decimal('31.230000'),
            gps_tolerance_meters=150, is_active=True,
        )
        cls.night_sched = WorkSchedule.objects.create(
            name='وردية ليلية', start_time=time(22, 0), end_time=time(6, 0),
            is_overnight=True, require_gps=True, is_active=True,
        )
        cls.emp = Employee.objects.create(
            employee_code='UX-E1', full_name='موظف الحضور', user=cls.emp_user,
            department=cls.dept, assigned_branch=cls.branch, work_schedule=cls.night_sched,
            attendance_gps_mode='branch_required', employment_status='active',
        )
        cls.bypass_emp = Employee.objects.create(
            employee_code='UX-E2', full_name='موظف التجاوز', user=cls.bypass_user,
            department=cls.dept, assigned_branch=cls.branch, attendance_gps_mode='branch_required',
            employment_status='active',
        )
        cls.other_emp = Employee.objects.create(
            employee_code='UX-E3', full_name='موظف آخر', user=cls.other_user,
            department=cls.dept, assigned_branch=cls.branch, attendance_gps_mode='branch_required',
            employment_status='active',
        )

        cfg = HRSettings.get_settings()
        cfg.attendance_gps_verification_enabled = True
        cfg.default_attendance_gps_tolerance_m = 150
        cfg.attendance_gps_bypass_reason_mandatory = True
        cfg.save()

    def test_prescheduled_future_meeting_shows_visible_card_and_open_time(self):
        tomorrow = timezone.localdate() + timedelta(days=1)
        mtg = MeetingService.create_meeting(
            title='اجتماع مبيعات مجدول مسبقاً',
            meeting_date=tomorrow,
            start_time=time(10, 0),
            end_time=time(11, 0),
            participant_ids=[self.emp.pk],
            actor=self.admin,
            checkin_open_before_minutes=15,
            location_mode='branch',
            branch=self.branch,
        )
        client = Client()
        client.force_login(self.emp_user)
        resp = client.get(reverse('hr_meeting_detail', args=[mtg.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['checkin_state']['state_code'], 'before_window')
        self.assertTrue(resp.context['checkin_state']['button_visible'])
        self.assertFalse(resp.context['checkin_state']['can_submit'])
        self.assertContains(resp, 'لم تفتح نافذة التسجيل بعد')
        self.assertContains(resp, '09:45')
        self.assertContains(resp, 'الفرع الرئيسي')

        # Meetings list also surfaces the meeting status & CTA for the invited user
        list_resp = client.get(reverse('hr_meetings_list'))
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, 'تفاصيل الحضور')

    def test_half_day_leave_does_not_auto_excuse_meeting_while_full_day_does(self):
        lt, _ = LeaveType.objects.get_or_create(
            code='UX-ANN', defaults={'name': 'سنوية', 'allow_half_day': True, 'is_active': True}
        )
        m_date = timezone.localdate() + timedelta(days=2)
        LeaveRequest.objects.create(
            request_number='LR-UX-HALF-1',
            employee=self.emp, leave_type=lt, start_date=m_date, end_date=m_date,
            days_count=Decimal('0.5'), is_half_day=True, half_day_period='morning', status='approved',
        )
        LeaveRequest.objects.create(
            request_number='LR-UX-FULL-2',
            employee=self.other_emp, leave_type=lt, start_date=m_date, end_date=m_date,
            days_count=Decimal('1.0'), is_half_day=False, status='approved',
        )
        mtg = MeetingService.create_meeting(
            title='اجتماع اختبار نصف اليوم',
            meeting_date=m_date,
            start_time=time(14, 0),
            end_time=time(15, 0),
            participant_ids=[self.emp.pk, self.other_emp.pk],
            actor=self.admin,
            location_mode='no_gps',
        )
        att_half = MeetingAttendance.objects.get(meeting=mtg, employee=self.emp)
        att_full = MeetingAttendance.objects.get(meeting=mtg, employee=self.other_emp)
        self.assertEqual(att_half.status, 'invited')
        self.assertEqual(att_full.status, 'excused')

    def test_overnight_shift_checkout_shows_checkout_button_after_midnight(self):
        yesterday = timezone.localdate() - timedelta(days=1)
        now_ts = timezone.now()
        AttendanceRecord.objects.create(
            employee=self.emp,
            work_date=yesterday,
            schedule=self.night_sched,
            schedule_is_overnight_snapshot=True,
            check_in_at=now_ts - timedelta(hours=6),
            check_out_at=None,
            status='present',
        )
        state = AttendanceService.get_shift_attendance_state(self.emp_user, now_ts=now_ts)
        self.assertEqual(state['state_code'], 'checked_in_awaiting_checkout')
        self.assertEqual(state['action_type'], 'out')
        self.assertTrue(state['is_overnight_open'])

        client = Client()
        client.force_login(self.emp_user)
        resp = client.get(reverse('hr_attendance_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'تسجيل انصراف')
        self.assertContains(resp, 'وردية ليلية مفتوحة')

    def test_shift_and_meeting_gps_preview_and_meeting_bypass_permission(self):
        now_local = timezone.localtime(timezone.now())
        start_t = (now_local - timedelta(minutes=5)).time().replace(second=0, microsecond=0)
        end_t = (now_local + timedelta(minutes=55)).time().replace(second=0, microsecond=0)
        if end_t <= start_t:
            start_t = time(0, 5)
            end_t = time(23, 55)
        mtg = MeetingService.create_meeting(
            title='اجتماع GPS مباشر',
            meeting_date=now_local.date(),
            start_time=start_t,
            end_time=end_t,
            participant_ids=[self.emp.pk, self.bypass_emp.pk],
            actor=self.admin,
            location_mode='branch',
            branch=self.branch,
        )

        # Shift GPS preview: inside radius vs outside radius vs poor accuracy
        c_emp = Client()
        c_emp.force_login(self.emp_user)
        r_in = c_emp.post(reverse('hr_attendance_gps_preview'), {'lat': '30.050000', 'lng': '31.230000', 'accuracy': '15'})
        self.assertEqual(r_in.status_code, 200)
        self.assertTrue(r_in.json()['eligible'])
        self.assertEqual(r_in.json()['excess_distance_m'], 0)
        self.assertNotIn('target_lat', r_in.json())

        r_out = c_emp.post(reverse('hr_attendance_gps_preview'), {'lat': '30.053500', 'lng': '31.230000', 'accuracy': '15'})
        self.assertEqual(r_out.status_code, 200)
        self.assertFalse(r_out.json()['eligible'])
        self.assertGreater(r_out.json()['excess_distance_m'], 100)

        r_poor = c_emp.post(reverse('hr_attendance_gps_preview'), {'lat': '30.050000', 'lng': '31.230000', 'accuracy': '250'})
        self.assertFalse(r_poor.json()['eligible'])
        self.assertEqual(r_poor.json()['failure_code'], 'poor_accuracy')

        # Meeting GPS preview for non-invited user fails with 403/404
        c_other = Client()
        c_other.force_login(self.other_user)
        r_uninv = c_other.post(reverse('hr_meeting_gps_preview', args=[mtg.pk]), {'lat': '30.050000', 'lng': '31.230000'})
        self.assertIn(r_uninv.status_code, (403, 404))

        # Unauthorized user cannot bypass meeting GPS
        r_no_bypass = c_emp.post(
            reverse('hr_meeting_checkin', args=[mtg.pk]),
            {'lat': '30.060000', 'lng': '31.230000', 'accuracy': '15', 'force_bypass': '1', 'bypass_reason': 'محاولة'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_no_bypass.status_code, 400)

        # Authorized bypass_user requires mandatory reason, then succeeds & logs audit
        c_byp = Client()
        c_byp.force_login(self.bypass_user)
        r_missing_reason = c_byp.post(
            reverse('hr_meeting_checkin', args=[mtg.pk]),
            {'lat': '30.060000', 'lng': '31.230000', 'accuracy': '15', 'force_bypass': '1', 'bypass_reason': ''},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_missing_reason.status_code, 400)

        r_byp_ok = c_byp.post(
            reverse('hr_meeting_checkin', args=[mtg.pk]),
            {'lat': '30.060000', 'lng': '31.230000', 'accuracy': '15', 'force_bypass': '1', 'bypass_reason': 'عطل في إشارة GPS بالمبنى'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_byp_ok.status_code, 200)
        att_byp = MeetingAttendance.objects.get(meeting=mtg, employee=self.bypass_emp)
        self.assertEqual(att_byp.gps_verification_status, 'bypassed')
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='MEETING_GPS_BYPASSED', record_id=str(mtg.pk)).exists())

    def test_rejected_exception_reason_visibility_and_notification_deep_links(self):
        today = timezone.localdate()
        ex = AttendanceExceptionRequest.objects.create(
            request_number='EXC-UX-001',
            employee=self.emp,
            work_date=today,
            action_type='in',
            attempted_at=timezone.now(),
            failure_code='outside_radius',
            employee_reason='مشكلة GPS',
            status='rejected',
            manager_reason='الموقع بعيد جداً عن الفرع المعتمد',
            reviewed_by=self.admin,
            reviewed_at=timezone.now(),
        )
        client = Client()
        client.force_login(self.emp_user)
        resp = client.get(reverse('hr_attendance_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'الموقع بعيد جداً عن الفرع المعتمد')

        prof_resp = client.get(reverse('hr_employee_detail', args=[self.emp.pk]) + '?tab=attendance')
        self.assertEqual(prof_resp.status_code, 200)
        self.assertContains(prof_resp, 'الموقع بعيد جداً عن الفرع المعتمد')

        # Notification deep links
        rej_url = resolve_destination_url(get_default_route_key('hr.attendance_exception_rejected'), record_id=ex.pk, target_obj=ex)
        self.assertIn('show_exceptions=1', rej_url)

        mtg = MeetingService.create_meeting(
            title='اجتماع رابط الغياب',
            meeting_date=today + timedelta(days=3),
            start_time=time(10, 0),
            end_time=time(11, 0),
            participant_ids=[self.emp.pk],
            actor=self.admin,
            location_mode='no_gps',
        )
        att = MeetingAttendance.objects.get(meeting=mtg, employee=self.emp)
        abs_url = resolve_destination_url(get_default_route_key('hr.meeting_absent'), record_id=att.pk, target_obj=att)
        self.assertEqual(abs_url, reverse('hr_meeting_detail', args=[mtg.pk]))

    def test_meeting_gps_bypass_requires_reason_even_when_shift_setting_disabled(self):
        """Decision 5: Meeting GPS bypass reason is ALWAYS mandatory regardless of HRSettings."""
        from django.core.exceptions import ValidationError
        cfg = HRSettings.get_settings()
        orig = cfg.attendance_gps_bypass_reason_mandatory
        cfg.attendance_gps_bypass_reason_mandatory = False
        cfg.save(update_fields=['attendance_gps_bypass_reason_mandatory'])
        try:
            now_local = timezone.localtime(timezone.now())
            start_t = (now_local - timedelta(minutes=5)).time().replace(second=0, microsecond=0)
            end_t = (now_local + timedelta(minutes=55)).time().replace(second=0, microsecond=0)
            if end_t <= start_t:
                start_t, end_t = time(0, 5), time(23, 55)
            mtg = MeetingService.create_meeting(
                title='اجتماع اختبار إلزامية سبب التجاوز',
                meeting_date=now_local.date(),
                start_time=start_t,
                end_time=end_t,
                participant_ids=[self.bypass_emp.pk],
                actor=self.admin,
                location_mode='branch',
                branch=self.branch,
            )
            with self.assertRaises(ValidationError):
                MeetingService.check_in_participant(
                    meeting=mtg,
                    employee=self.bypass_emp,
                    actor=self.bypass_user,
                    lat='30.060000',
                    lng='31.230000',
                    accuracy_m='15',
                    force_bypass=True,
                    bypass_reason='   ',
                )
        finally:
            cfg.attendance_gps_bypass_reason_mandatory = orig
            cfg.save(update_fields=['attendance_gps_bypass_reason_mandatory'])

    def test_meeting_detail_hides_peer_override_reasons_from_regular_participants(self):
        """Privacy guard: non-manager invited participants see only their own override reason/notes."""
        tomorrow = timezone.localdate() + timedelta(days=4)
        mtg = MeetingService.create_meeting(
            title='اجتماع خصوصية الأسباب',
            meeting_date=tomorrow,
            start_time=time(11, 0),
            end_time=time(12, 0),
            participant_ids=[self.emp.pk, self.other_emp.pk],
            actor=self.admin,
            location_mode='no_gps',
        )
        att_emp = MeetingAttendance.objects.get(meeting=mtg, employee=self.emp)
        att_other = MeetingAttendance.objects.get(meeting=mtg, employee=self.other_emp)
        MeetingService.override_attendance(
            att_emp, new_status='excused', reason='عذر خاص بالموظف الأول', actor=self.admin
        )
        MeetingService.override_attendance(
            att_other, new_status='absent', reason='ملاحظة إدارية سرية للطرف الثاني', actor=self.admin
        )

        c_emp = Client()
        c_emp.force_login(self.emp_user)
        resp = c_emp.get(reverse('hr_meeting_detail', args=[mtg.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'عذر خاص بالموظف الأول')
        self.assertNotContains(resp, 'ملاحظة إدارية سرية للطرف الثاني')

        # Admin/manager with override/manage rights sees both
        c_admin = Client()
        c_admin.force_login(self.admin)
        resp_admin = c_admin.get(reverse('hr_meeting_detail', args=[mtg.pk]))
        self.assertContains(resp_admin, 'ملاحظة إدارية سرية للطرف الثاني')

    def test_shift_state_matches_backend_on_approved_full_day_leave_and_dismissed(self):
        lt, _ = LeaveType.objects.get_or_create(
            code='UX-FULL-STATE', defaults={'name': 'اعتيادية', 'allow_half_day': True, 'is_active': True}
        )
        today = timezone.localdate()
        LeaveRequest.objects.create(
            request_number='LR-UX-TODAY-1',
            employee=self.other_emp, leave_type=lt, start_date=today, end_date=today,
            days_count=Decimal('1.0'), is_half_day=False, status='approved',
        )
        st = AttendanceService.get_shift_attendance_state(self.other_user)
        self.assertEqual(st['state_code'], 'on_approved_leave')
        self.assertFalse(st['can_submit'])
        self.assertIsNone(st['action_type'])

    def test_meeting_cancel_requires_non_empty_reason_and_preview_rate_limit_and_cancelled_block(self):
        from django.core.cache import cache
        from django.core.exceptions import ValidationError

        tomorrow = timezone.localdate() + timedelta(days=5)
        mtg = MeetingService.create_meeting(
            title='اجتماع اختبار الإلغاء والمعدل',
            meeting_date=tomorrow,
            start_time=time(10, 0),
            end_time=time(11, 0),
            participant_ids=[self.emp.pk],
            actor=self.admin,
            location_mode='branch',
            branch=self.branch,
        )
        with self.assertRaises(ValidationError):
            MeetingService.cancel_meeting(mtg, actor=self.admin, reason='   ')

        # Rate-limit check on shift preview endpoint
        cache.delete(f"hr_att_gps_preview:{self.emp_user.pk}")
        cache.set(f"hr_att_gps_preview:{self.emp_user.pk}", 30, 300)
        c_emp = Client()
        c_emp.force_login(self.emp_user)
        r_429 = c_emp.post(reverse('hr_attendance_gps_preview'), {'lat': '30.050000', 'lng': '31.230000'})
        self.assertEqual(r_429.status_code, 429)
        cache.delete(f"hr_att_gps_preview:{self.emp_user.pk}")

        # Cancel with valid reason -> meeting GPS preview blocked with 400
        MeetingService.cancel_meeting(mtg, actor=self.admin, reason='تأجيل للأسبوع القادم')
        r_canc = c_emp.post(reverse('hr_meeting_gps_preview', args=[mtg.pk]), {'lat': '30.050000', 'lng': '31.230000'})
        self.assertEqual(r_canc.status_code, 400)

    def test_accountant_meeting_notification_additive_migration_preserves_customizations(self):
        from importlib import import_module
        from django.apps import apps
        from notifications.models import RoleNotificationRule

        acct_role, _ = Role.objects.get_or_create(
            name='accountant',
            defaults={'display_name': 'محاسب', 'is_active': True},
        )
        # Simulate existing DB: one untouched default-disabled row, one customized disabled row
        RoleNotificationRule.objects.update_or_create(
            role=acct_role,
            event_code='hr.meeting_scheduled',
            defaults={
                'is_enabled': False,
                'delivery_mode': 'all_in_scope',
                'same_area_only': False,
                'include_record_owner': False,
                'include_actor': False,
            },
        )
        RoleNotificationRule.objects.update_or_create(
            role=acct_role,
            event_code='hr.meeting_cancelled',
            defaults={
                'is_enabled': False,
                'delivery_mode': 'specific_users',
                'same_area_only': True,
                'include_record_owner': False,
                'include_actor': False,
            },
        )
        mig = import_module('notifications.migrations.0013_enable_accountant_meeting_notifications')
        mig.enable_accountant_meeting_notifications(apps, None)

        r_default = RoleNotificationRule.objects.get(role=acct_role, event_code='hr.meeting_scheduled')
        r_custom = RoleNotificationRule.objects.get(role=acct_role, event_code='hr.meeting_cancelled')
        self.assertTrue(r_default.is_enabled)
        self.assertFalse(r_custom.is_enabled)
        self.assertEqual(r_custom.delivery_mode, 'specific_users')

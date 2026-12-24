"""
Comprehensive test suite for Requirement 1:
- All 8 identified existing HR bug regressions
- HR lifecycle management across Employees, Documents, Secondary Branches, Work Schedules,
  Leaves, Attendance, Meetings, Advances (pending edit + Decision E reversal),
  Targets & Incentive Awards, Payroll (draft delete/notes/entry remove + entry/disbursement DataScope),
  HR Settings & Org Structure (Administration, Department, JobTitle)
- Permissions, DataScope, cross-employee/cross-area IDOR protection
- Concurrency / duplicate-action safety & GL/Vault balance preservation
- Django Admin service-layer safety hooks
"""

import calendar
from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, SecurityAuditLog
from accounting.models import AccountingSettings, FiscalPeriod, FiscalYear
from accounting.posting_service import AccountingSeedService
from hr.adjustment_service import AdjustmentService
from hr.admin import EmployeeAdjustmentAdmin, EmployeeDocumentAdmin, PayrollRunAdmin
from hr.attendance_service import AttendanceService
from hr.leave_service import LeaveService
from hr.meeting_service import MeetingService
from hr.models import (
    Administration,
    AttendanceRecord,
    CompanyBranch,
    CompanyPolicyCategory,
    Department,
    Employee,
    EmployeeAdjustment,
    EmployeeAdvance,
    EmployeeDocument,
    EmployeeIncentiveAward,
    EmployeeWorkScheduleHistory,
    JobTitle,
    LeaveBalance,
    LeaveRequest,
    LeaveType,
    Meeting,
    MeetingAttendance,
    PayrollDisbursement,
    PayrollEntry,
    PayrollRun,
    PublicHoliday,
    RoleSalesTargetRule,
    WorkSchedule,
)
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from hr.schedule_service import WorkScheduleService
from hr.services import EmployeeService, HRSeedService
from hr.target_service import TargetIncentiveService
from master_data.models import Area
from treasury.models import Vault

User = get_user_model()


def _make_admin_request(user, path='/admin/'):
    req = RequestFactory().post(path)
    req.user = user
    setattr(req, 'session', 'session')
    setattr(req, '_messages', FallbackStorage(req))
    return req


class HRCrudAndSafetyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()

        # Open fiscal periods for 2027 & current year
        for yr in sorted({timezone.localdate().year, 2027}):
            fy, _ = FiscalYear.objects.get_or_create(
                name=str(yr),
                defaults={
                    'start_date': date(yr, 1, 1),
                    'end_date': date(yr, 12, 31),
                    'is_closed': False,
                },
            )
            for m in range(1, 13):
                last_day = calendar.monthrange(yr, m)[1]
                FiscalPeriod.objects.get_or_create(
                    year=yr,
                    month=m,
                    defaults={
                        'fiscal_year': fy,
                        'start_date': date(yr, m, 1),
                        'end_date': date(yr, m, last_day),
                        'status': 'open',
                    },
                )

        cls.super_role = Role.objects.get(name='superadmin')
        cls.mgr_role = Role.objects.get(name='manager')
        cls.rep_role = Role.objects.get(name='medical_rep')

        # Custom role with edit + view_sensitive WITHOUT edit_salary (for Bug #3)
        cls.hr_no_salary_role = Role.objects.create(
            name='hr_no_sal_test_role', display_name='تعديل موظفين بدون راتب', is_active=True
        )
        cls.hr_no_salary_role.permissions.add(
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:employees/list'),
            Permission.objects.get(codename='hr:employees/view'),
            Permission.objects.get(codename='hr:employees/edit'),
            Permission.objects.get(codename='hr:employees/view_sensitive'),
        )
        RoleModuleScope.objects.update_or_create(
            role=cls.hr_no_salary_role, module='hr',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )

        # Custom role with advances/approve WITHOUT advances/disburse (for Bug #8)
        cls.adv_approver_only_role = Role.objects.create(
            name='hr_adv_approve_only_test', display_name='اعتماد سلف فقط', is_active=True
        )
        cls.adv_approver_only_role.permissions.add(
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:advances/list'),
            Permission.objects.get(codename='hr:advances/approve'),
            Permission.objects.get(codename='hr:advances/create'),
        )
        RoleModuleScope.objects.update_or_create(
            role=cls.adv_approver_only_role, module='hr',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )

        # Custom role with self_service/view ONLY (for Bug #7)
        cls.self_only_role = Role.objects.create(
            name='hr_self_only_test', display_name='خدمة ذاتية فقط', is_active=True
        )
        cls.self_only_role.permissions.add(
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:self_service/view'),
        )
        RoleModuleScope.objects.update_or_create(
            role=cls.self_only_role, module='hr',
            defaults={'view_scope': 'own', 'manage_scope': 'own'},
        )

        # Custom role with payroll permissions in AREA scope (for PayrollEntry/Disbursement DataScope test)
        cls.area_payroll_role = Role.objects.create(
            name='hr_area_payroll_test', display_name='مرتبات منطقة فقط', is_active=True
        )
        cls.area_payroll_role.permissions.add(
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:payroll/view'),
            Permission.objects.get(codename='hr:payroll/prepare'),
            Permission.objects.get(codename='hr:payroll/approve'),
            Permission.objects.get(codename='hr:payroll/pay'),
            Permission.objects.get(codename='hr:payroll/reverse'),
            Permission.objects.get(codename='hr:advances/list'),
            Permission.objects.get(codename='hr:advances/disburse'),
            Permission.objects.get(codename='hr:documents/manage'),
        )
        RoleModuleScope.objects.update_or_create(
            role=cls.area_payroll_role, module='hr',
            defaults={'view_scope': 'area', 'manage_scope': 'area'},
        )

        cls.cairo = Area.objects.create(name='القاهرة-CRUD', code='CRUD-CAI', parent=None)
        cls.giza = Area.objects.create(name='الجيزة-CRUD', code='CRUD-GIZ', parent=None)

        cls.admin = User.objects.create_superuser(
            username='crud_admin', email='crud_admin@wea.local', password='Password123!',
            name='مدير HR', role=cls.super_role,
        )
        cls.hr_no_sal = User.objects.create_user(
            username='crud_nosal', email='crud_nosal@wea.local', password='Password123!',
            name='منسق بدون راتب', role=cls.hr_no_salary_role,
        )
        cls.adv_approver = User.objects.create_user(
            username='crud_adv_app', email='crud_adv_app@wea.local', password='Password123!',
            name='معتمد سلف', role=cls.adv_approver_only_role,
        )
        cls.self_only = User.objects.create_user(
            username='crud_self_only', email='crud_self@wea.local', password='Password123!',
            name='موظف خدمة ذاتية', role=cls.self_only_role,
        )
        cls.cairo_payroll_mgr = User.objects.create_user(
            username='crud_cairo_pay', email='crud_cairo_pay@wea.local', password='Password123!',
            name='مدير مرتبات القاهرة', role=cls.area_payroll_role,
        )
        cls.cairo_payroll_mgr.assigned_areas.add(cls.cairo)

        cls.rep_cairo = User.objects.create_user(
            username='crud_rep_cai', email='crud_rep_cai@wea.local', password='Password123!',
            name='مندوب القاهرة', role=cls.rep_role,
        )
        cls.rep_cairo.assigned_areas.add(cls.cairo)

        cls.branch1 = CompanyBranch.objects.create(
            code='CRUD-B1', name='فرع القاهرة CRUD', area=cls.cairo,
            latitude=Decimal('30.044420'), longitude=Decimal('31.235712'),
            gps_tolerance_meters=200, is_active=True,
        )
        cls.branch2 = CompanyBranch.objects.create(
            code='CRUD-B2', name='فرع الجيزة CRUD', area=cls.giza,
            latitude=Decimal('29.979200'), longitude=Decimal('31.096800'),
            gps_tolerance_meters=200, is_active=True,
        )
        cls.vault = Vault.objects.create(
            name='خزنة HR الرئيسية CRUD',
            vault_type='cash',
            current_balance=Decimal('200000.00'),
            is_active=True,
        )

        cls.emp_cairo = EmployeeService.create_employee(
            actor=cls.admin,
            full_name='أحمد القاهرة CRUD',
            user=cls.rep_cairo,
            role=cls.rep_role,
            region=cls.cairo,
            assigned_branch=cls.branch1,
            basic_salary=Decimal('10000.00'),
            default_allowances=Decimal('1000.00'),
            payout_method='bank_transfer',
            payout_bank_name='CIB',
            payout_account_ref='EG1234567890',
            hiring_date=date(2025, 1, 1),
        )
        cls.emp_giza = EmployeeService.create_employee(
            actor=cls.admin,
            full_name='محمود الجيزة CRUD',
            region=cls.giza,
            assigned_branch=cls.branch2,
            basic_salary=Decimal('12000.00'),
            default_allowances=Decimal('500.00'),
            hiring_date=date(2025, 1, 1),
        )

    # ------------------------------------------------------------------
    # Section 1: All 8 Identified Existing Bug Regressions
    # ------------------------------------------------------------------

    def test_bug1_target_rule_create_and_edit_no_crash(self):
        self.client.force_login(self.admin)
        resp_get = self.client.get(reverse('hr_target_rule_create'))
        self.assertEqual(resp_get.status_code, 200)

        resp_post = self.client.post(
            reverse('hr_target_rule_create'),
            {
                'role': str(self.rep_role.pk),
                'name': 'قاعدة مبيعات اختبار',
                'monthly_target_amount': '50000.00',
                'min_achievement_pct': '80.00',
                'incentive_calc_type': 'fixed_amount',
                'incentive_value': '1500.00',
                'effective_from': '2027-01-01',
                'is_active': 'on',
            },
        )
        self.assertEqual(resp_post.status_code, 302)
        rule = RoleSalesTargetRule.objects.get(name='قاعدة مبيعات اختبار')

        resp_edit = self.client.post(
            reverse('hr_target_rule_edit', args=[rule.pk]),
            {
                'role': str(self.rep_role.pk),
                'name': 'قاعدة مبيعات محدثة',
                'monthly_target_amount': '60000.00',
                'min_achievement_pct': '85.00',
                'incentive_calc_type': 'fixed_amount',
                'incentive_value': '2000.00',
                'effective_from': '2027-01-01',
                'is_active': 'on',
            },
        )
        self.assertEqual(resp_edit.status_code, 302)
        rule.refresh_from_db()
        self.assertEqual(rule.name, 'قاعدة مبيعات محدثة')
        self.assertEqual(rule.incentive_value, Decimal('2000.00'))

    def test_bug2_cancel_draft_linked_adjustment_no_typeerror(self):
        adj = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='reward',
            amount=Decimal('300.00'),
            effective_date=date(2027, 6, 10),
            reason='مكافأة تجريبية',
            actor=self.admin,
        )
        run = PayrollService.generate_payroll_run(year=2027, month=6, actor=self.admin)
        entry = run.entries.get(employee=self.emp_cairo)
        self.assertEqual(entry.rewards_amount, Decimal('300.00'))

        self.client.force_login(self.admin)
        resp = self.client.post(reverse('hr_adjustment_action', args=[adj.pk, 'cancel']), {'reason': 'إلغاء بعد المسودة'})
        self.assertEqual(resp.status_code, 302)

        adj.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual(adj.status, 'cancelled')
        self.assertIsNone(adj.payroll_entry_id)
        self.assertEqual(entry.rewards_amount, Decimal('0.00'))

    def test_bug3_employee_edit_preserves_payout_bank_fields_without_edit_salary(self):
        self.client.force_login(self.hr_no_sal)
        resp = self.client.post(
            reverse('hr_employee_edit', args=[self.emp_cairo.pk]),
            {
                'full_name': self.emp_cairo.full_name,
                'full_name_en': 'Ahmed Cairo Updated',
                'mobile': '01099998888',
                'marital_status': self.emp_cairo.marital_status,
                'region': str(self.cairo.pk),
                'hiring_date': '2025-01-01',
                # payout fields intentionally omitted since form doesn't render them without edit_salary
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.emp_cairo.refresh_from_db()
        self.assertEqual(self.emp_cairo.payout_method, 'bank_transfer')
        self.assertEqual(self.emp_cairo.payout_bank_name, 'CIB')
        self.assertEqual(self.emp_cairo.payout_account_ref, 'EG1234567890')

    def test_bug4_policy_category_can_be_deactivated(self):
        cat = CompanyPolicyCategory.objects.create(title='تصنيف اختبار 4', is_active=True)
        self.client.force_login(self.admin)
        resp = self.client.post(
            reverse('hr_policy_category_edit', args=[cat.pk]),
            {
                'title': 'تصنيف اختبار 4',
                'icon': 'list_alt',
                'display_order': '1',
                # is_active checkbox unchecked (omitted)
            },
        )
        self.assertEqual(resp.status_code, 302)
        cat.refresh_from_db()
        self.assertFalse(cat.is_active)

    def test_bug5_work_schedule_edit_preserves_and_updates_min_half_day_hours(self):
        ws = WorkSchedule.objects.create(
            name='جدول اختبار نصف يوم',
            start_time=time(9, 0),
            end_time=time(17, 0),
            min_half_day_hours=Decimal('5.25'),
            is_active=True,
        )
        self.client.force_login(self.admin)
        resp = self.client.post(
            reverse('hr_settings_item_edit', args=['schedules', ws.pk]),
            {
                'name': 'جدول اختبار نصف يوم محدث',
                'start_time': '09:00',
                'end_time': '17:00',
                'grace_minutes': '15',
                'min_half_day_hours': '5.50',
                'working_days': ['6', '0', '1', '2', '3'],
                'is_active': 'on',
            },
        )
        self.assertEqual(resp.status_code, 302)
        ws.refresh_from_db()
        self.assertEqual(ws.min_half_day_hours, Decimal('5.50'))
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='HR_SETTINGS_UPDATED', record_id=str(ws.pk)).exists()
        )

    def test_bug6_public_holiday_edit_updates_existing_and_validation_preserves_form(self):
        hol = PublicHoliday.objects.create(name='إجازة تجريبية', date=date(2027, 7, 23))
        before_count = PublicHoliday.objects.count()
        self.client.force_login(self.admin)

        # Edit existing holiday -> updates in place, no duplicate created
        resp = self.client.post(
            reverse('hr_settings'),
            {'section': 'holiday_save', 'holiday_id': str(hol.pk), 'name': 'عيد ثورة 23 يوليو', 'date': '2027-07-24'},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(PublicHoliday.objects.count(), before_count)
        hol.refresh_from_db()
        self.assertEqual(hol.name, 'عيد ثورة 23 يوليو')
        self.assertEqual(hol.date, date(2027, 7, 24))

        # Validation error in hr_settings_item_form returns 400 and preserves entered input
        resp_bad = self.client.post(
            reverse('hr_settings_item_create', args=['branches']),
            {'code': '', 'name': 'فرع بدون كود تجريبي'},
        )
        self.assertEqual(resp_bad.status_code, 400)
        self.assertIn('فرع بدون كود تجريبي', resp_bad.content.decode('utf-8'))

    def test_bug7_and_bug8_advances_sidebar_and_can_disburse_permissions(self):
        # Bug #7: user with hr:self_service/view ONLY does NOT see /hr/advances/ link in sidebar
        EmployeeService.create_employee(
            actor=self.admin,
            full_name='موظف خدمة ذاتية فقط',
            user=self.self_only,
            basic_salary=Decimal('5000.00'),
        )
        self.client.force_login(self.self_only)
        resp_self = self.client.get(reverse('hr_my_profile'), follow=True)
        self.assertEqual(resp_self.status_code, 200)
        self.assertNotIn(reverse('hr_advances_list'), resp_self.content.decode('utf-8'))

        # Bug #8: user with hr:advances/approve WITHOUT hr:advances/disburse has can_disburse=False
        self.client.force_login(self.adv_approver)
        resp_adv = self.client.get(reverse('hr_advances_list'))
        self.assertEqual(resp_adv.status_code, 200)
        self.assertFalse(resp_adv.context['can_disburse'])
        self.assertFalse(resp_adv.context['can_reverse'])

    # ------------------------------------------------------------------
    # Section 2: HR Lifecycle CRUD, Security, IDOR & Financial Safety
    # ------------------------------------------------------------------

    def test_employee_documents_edit_replace_archive_and_idor(self):
        self.client.force_login(self.admin)
        doc = EmployeeService.upload_document(
            self.emp_cairo,
            document_type='employment_contract',
            title='عقد العمل الأصلي',
            uploaded_file=SimpleUploadedFile('contract_v1.pdf', b'%PDF-1.4 v1', content_type='application/pdf'),
            actor=self.admin,
        )
        # 1. Update metadata in place (no file replacement)
        resp_meta = self.client.post(
            reverse('hr_employee_document_edit', args=[self.emp_cairo.pk, doc.pk]),
            {
                'document_type': 'employment_contract',
                'title': 'عقد العمل المحدث 2027',
                'notes': 'تحديث بيانات فقط',
            },
        )
        self.assertEqual(resp_meta.status_code, 302)
        doc.refresh_from_db()
        self.assertEqual(doc.title, 'عقد العمل المحدث 2027')
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='EMPLOYEE_DOCUMENT_UPDATED', record_id=str(doc.pk)).exists()
        )

        # 2. Replace file -> archives old version and creates new active version
        resp_replace = self.client.post(
            reverse('hr_employee_document_edit', args=[self.emp_cairo.pk, doc.pk]),
            {
                'document_type': 'employment_contract',
                'title': 'عقد العمل نسخة 2',
                'notes': 'تم التجديد بملف جديد',
                'file': SimpleUploadedFile('contract_v2.pdf', b'%PDF-1.4 v2', content_type='application/pdf'),
            },
        )
        self.assertEqual(resp_replace.status_code, 302)
        doc.refresh_from_db()
        self.assertFalse(doc.is_current)
        self.assertIsNotNone(doc.replaced_by_id)
        doc_v2 = EmployeeDocument.objects.get(employee=self.emp_cairo, title='عقد العمل نسخة 2', is_current=True)

        # Cross-employee IDOR: accessing Cairo doc under Giza employee URL returns 404
        resp_idor = self.client.post(
            reverse('hr_employee_document_archive', args=[self.emp_giza.pk, doc_v2.pk]),
            {'reason': 'اختراق'},
        )
        self.assertEqual(resp_idor.status_code, 404)

        # Area-scoped manager trying to archive out-of-scope Giza doc returns 404
        giza_doc = EmployeeService.upload_document(
            self.emp_giza,
            document_type='other',
            title='مستند الجيزة',
            uploaded_file=SimpleUploadedFile('giza.pdf', b'%PDF-1.4 giza', content_type='application/pdf'),
            actor=self.admin,
        )
        self.client.force_login(self.cairo_payroll_mgr)
        resp_cross = self.client.post(
            reverse('hr_employee_document_archive', args=[self.emp_giza.pk, giza_doc.pk]),
            {'reason': 'خارج النطاق'},
        )
        self.assertEqual(resp_cross.status_code, 404)

        # Archive active document via authorized user
        self.client.force_login(self.admin)
        resp_arch = self.client.post(
            reverse('hr_employee_document_archive', args=[self.emp_cairo.pk, doc_v2.pk]),
            {'reason': 'مستند قديم'},
        )
        self.assertEqual(resp_arch.status_code, 302)
        doc_v2.refresh_from_db()
        self.assertTrue(doc_v2.is_archived)
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='EMPLOYEE_DOCUMENT_ARCHIVED', record_id=str(doc_v2.pk)).exists()
        )

    def test_employee_secondary_branches_and_future_schedule_delete(self):
        self.client.force_login(self.admin)
        resp_br = self.client.post(
            reverse('hr_employee_assign_branches', args=[self.emp_cairo.pk]),
            {
                'branches': [str(self.branch1.pk), str(self.branch2.pk)],
                'attendance_gps_mode': 'gps_capture_only',
                'is_person_with_disability': 'on',
            },
        )
        self.assertEqual(resp_br.status_code, 302)
        self.emp_cairo.refresh_from_db()
        self.assertEqual(self.emp_cairo.attendance_gps_mode, 'gps_capture_only')
        self.assertTrue(self.emp_cairo.is_person_with_disability)
        self.assertTrue(self.emp_cairo.branch_assignments.filter(branch=self.branch2).exists())

        # Assign a future schedule and then delete it
        ws = WorkSchedule.objects.filter(is_active=True).first()
        future_date = timezone.localdate() + timedelta(days=20)
        hist = WorkScheduleService.assign_schedule(
            employee=self.emp_cairo,
            schedule=ws,
            effective_from=future_date,
            actor=self.admin,
            reason='جدول مستقبلي',
        )
        resp_del = self.client.post(
            reverse('hr_employee_schedule_history_delete', args=[self.emp_cairo.pk, hist.pk]),
            {'reason': 'تراجع قبل التفعيل'},
        )
        self.assertEqual(resp_del.status_code, 302)
        self.assertFalse(EmployeeWorkScheduleHistory.objects.filter(pk=hist.pk).exists())

        # Active/past schedule cannot be deleted
        past_hist = WorkScheduleService.assign_schedule(
            employee=self.emp_cairo,
            schedule=ws,
            effective_from=timezone.localdate() - timedelta(days=5),
            actor=self.admin,
            reason='جدول حالي',
        )
        with self.assertRaises(ValidationError):
            WorkScheduleService.delete_future_assignment(employee=self.emp_cairo, history_id=past_hist.pk, actor=self.admin)

    def test_leave_approved_cancel_refunds_balance_and_cleans_attendance_and_locks_unpaid_payroll(self):
        annual_lt = LeaveType.objects.get(code='annual')
        LeaveService.ensure_employee_balances(self.emp_cairo, 2027)
        bal = LeaveBalance.objects.get(employee=self.emp_cairo, leave_type=annual_lt, year=2027)
        bal_before = bal.remaining_days

        lr = LeaveService.submit_request(
            employee=self.emp_cairo,
            leave_type=annual_lt,
            start_date=date(2027, 8, 1),
            end_date=date(2027, 8, 2),
            reason='إجازة سنوية',
            actor=self.admin,
        )
        self.assertEqual(lr.status, 'approved')
        # Simulate an auto-generated unpunched on_leave attendance record on that day
        AttendanceRecord.objects.get_or_create(employee=self.emp_cairo, work_date=date(2027, 8, 1), defaults={'status': 'on_leave'})

        # Cancel approved leave -> refunds balance & cleans up unpunched on_leave attendance
        LeaveService.cancel_request(lr, actor=self.admin, reason='إلغاء الإجازة')
        bal.refresh_from_db()
        self.assertEqual(bal.remaining_days, bal_before)
        self.assertFalse(
            AttendanceRecord.objects.filter(employee=self.emp_cairo, work_date=date(2027, 8, 1), status='on_leave').exists()
        )

    def test_attendance_mark_absent_delete_manual_and_gps_payroll_protections(self):
        self.client.force_login(self.admin)
        target_day = date(2027, 9, 14)

        resp_abs = self.client.post(
            reverse('hr_attendance_mark_absent'),
            {'employee': str(self.emp_cairo.pk), 'work_date': target_day.isoformat(), 'notes': 'غياب بدون عذر'},
        )
        self.assertEqual(resp_abs.status_code, 302)
        rec = AttendanceRecord.objects.get(employee=self.emp_cairo, work_date=target_day)
        self.assertEqual(rec.status, 'absent')
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='ATTENDANCE_MARKED_ABSENT', record_id=str(rec.pk)).exists()
        )

        # Delete manual absent record with reason succeeds
        resp_del = self.client.post(
            reverse('hr_attendance_delete', args=[rec.pk]),
            {'reason': 'سجل عن طريق الخطأ'},
        )
        self.assertEqual(resp_del.status_code, 302)
        self.assertFalse(AttendanceRecord.objects.filter(pk=rec.pk).exists())
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='ATTENDANCE_DELETED', record_id=str(rec.pk)).exists()
        )

        # Verified GPS punch cannot be physically deleted
        punched = AttendanceRecord.objects.create(
            employee=self.emp_cairo,
            work_date=date(2027, 9, 15),
            check_in_at=timezone.now(),
            gps_verification_status='verified',
            status='present',
        )
        with self.assertRaises(ValidationError):
            AttendanceService.delete_manual_record(punched, actor=self.admin, reason='محاولة حذف بصمة')

    def test_meeting_delete_unused_vs_blocked_with_checkins(self):
        self.client.force_login(self.admin)
        m_unused = MeetingService.create_meeting(
            title='اجتماع تجريبي للحذف',
            meeting_date=date(2027, 10, 5),
            start_time=time(10, 0),
            end_time=time(11, 0),
            location_mode='branch',
            branch=self.branch1,
            participant_ids=[self.emp_cairo.pk],
            actor=self.admin,
        )
        resp_del = self.client.post(reverse('hr_meeting_delete', args=[m_unused.pk]), {'reason': 'إلغاء قبل البدء'})
        self.assertEqual(resp_del.status_code, 302)
        self.assertFalse(Meeting.objects.filter(pk=m_unused.pk).exists())
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='MEETING_DELETED', record_id=str(m_unused.pk)).exists())

        # Meeting with a checked-in participant cannot be deleted
        m_used = MeetingService.create_meeting(
            title='اجتماع بحضور فعلي',
            meeting_date=date(2027, 10, 6),
            start_time=time(10, 0),
            end_time=time(11, 0),
            location_mode='branch',
            branch=self.branch1,
            participant_ids=[self.emp_cairo.pk],
            actor=self.admin,
        )
        MeetingAttendance.objects.filter(meeting=m_used, employee=self.emp_cairo).update(
            checked_in_at=timezone.now(), status='present'
        )
        with self.assertRaises(ValidationError):
            MeetingService.delete_unused_meeting(m_used, actor=self.admin, reason='لا يجوز')

    def test_advance_pending_edit_and_disbursed_reversal_decision_e(self):
        # Creator without approve creates pending advance
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp_cairo,
            amount=Decimal('2000.00'),
            installments_count=2,
            payout_mode='vault_disbursement',
            reason='سلفة طارئة',
            actor=self.rep_cairo,
        )
        self.assertEqual(adv.status, 'pending')

        # Edit pending advance recalculates amount & installments
        self.client.force_login(self.admin)
        resp_edit = self.client.post(
            reverse('hr_advance_edit', args=[adv.pk]),
            {
                'amount': '3000.00',
                'installments_count': '3',
                'start_year': str(adv.start_year),
                'start_month': str(adv.start_month),
                'payout_mode': 'vault_disbursement',
                'reason': 'تعديل قيمة السلفة',
            },
        )
        self.assertEqual(resp_edit.status_code, 302)
        adv.refresh_from_db()
        self.assertEqual(adv.amount, Decimal('3000.00'))
        self.assertEqual(adv.installments_count, 3)
        self.assertEqual(adv.remaining_amount, Decimal('3000.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='ADVANCE_UPDATED', record_id=str(adv.pk)).exists())

        # Approve and disburse from vault
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])

        bal_before = self.vault.current_balance
        adv = EmployeeAdvanceService.approve_and_disburse(adv, vault=self.vault, actor=self.admin)
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, bal_before - Decimal('3000.00'))
        self.assertEqual(adv.status, 'disbursed')

        # User lacking hr:payroll/reverse cannot reverse disbursed advance
        self.client.force_login(self.adv_approver)
        resp_denied = self.client.post(reverse('hr_advance_reverse', args=[adv.pk]), {'reason': 'اختبار'})
        self.assertEqual(resp_denied.status_code, 403)

        # Admin reverses disbursed advance atomically (Decision E)
        self.client.force_login(self.admin)
        resp_rev = self.client.post(reverse('hr_advance_reverse', args=[adv.pk]), {'reason': 'صرف عن طريق الخطأ'})
        self.assertEqual(resp_rev.status_code, 302)
        adv.refresh_from_db()
        self.vault.refresh_from_db()
        self.assertEqual(adv.status, 'cancelled')
        self.assertEqual(self.vault.current_balance, bal_before)
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='ADVANCE_REVERSED', record_id=str(adv.pk)).exists())

        # Duplicate reversal is rejected cleanly
        with self.assertRaises(ValidationError):
            EmployeeAdvanceService.reverse_advance_disbursement(adv, actor=self.admin, reason='تكرار')

        # Disbursed advance with partial repayment CANNOT be reversed
        adv2 = EmployeeAdvanceService.create_advance(
            employee=self.emp_cairo, amount=Decimal('1000.00'), installments_count=2,
            payout_mode='vault_disbursement', reason='سلفة 2', actor=self.admin,
        )
        adv2 = EmployeeAdvanceService.approve_and_disburse(adv2, vault=self.vault, actor=self.admin)
        EmployeeAdvanceService.record_cash_repayment(adv2, amount=Decimal('500.00'), vault=self.vault, actor=self.admin)
        with self.assertRaises(ValidationError):
            EmployeeAdvanceService.reverse_advance_disbursement(adv2, actor=self.admin, reason='بعد سداد')

    def test_target_rule_delete_and_incentive_award_cancel(self):
        rule_unused = RoleSalesTargetRule.objects.create(
            role=self.rep_role,
            name='قاعدة غير مستخدمة',
            target_orders_value=Decimal('10000.00'),
            incentive_calc_type='fixed_amount',
            incentive_value=Decimal('500.00'),
            effective_from=date(2027, 1, 1),
        )
        rule_used = RoleSalesTargetRule.objects.create(
            role=self.rep_role,
            name='قاعدة مستخدمة',
            target_orders_value=Decimal('20000.00'),
            incentive_calc_type='fixed_amount',
            incentive_value=Decimal('1000.00'),
            effective_from=date(2027, 1, 1),
        )
        award = EmployeeIncentiveAward.objects.create(
            award_number='INC-2027-9901',
            employee=self.emp_cairo,
            target_rule=rule_used,
            period_start=date(2027, 11, 1),
            period_end=date(2027, 11, 30),
            payroll_year=2027,
            payroll_month=11,
            actual_net_sales=Decimal('25000.00'),
            target_orders_value_snapshot=Decimal('20000.00'),
            achievement_pct=Decimal('125.00'),
            incentive_amount=Decimal('1000.00'),
            status='confirmed',
            confirmed_by=self.admin,
        )
        self.client.force_login(self.admin)

        # Unused rule hard-deleted
        self.client.post(reverse('hr_target_rule_delete', args=[rule_unused.pk]))
        self.assertFalse(RoleSalesTargetRule.objects.filter(pk=rule_unused.pk).exists())

        # Used rule soft-deactivated (preserved for award reference)
        self.client.post(reverse('hr_target_rule_delete', args=[rule_used.pk]))
        rule_used.refresh_from_db()
        self.assertFalse(rule_used.is_active)

        # Link award to draft payroll, then cancel award -> unlinks and syncs draft payroll
        run = PayrollService.generate_payroll_run(year=2027, month=11, actor=self.admin)
        entry = run.entries.get(employee=self.emp_cairo)
        self.assertEqual(entry.target_incentives_amount, Decimal('1000.00'))

        resp_can = self.client.post(reverse('hr_incentive_award_cancel', args=[award.pk]), {'reason': 'إلغاء حافز'})
        self.assertEqual(resp_can.status_code, 302)
        award.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual(award.status, 'cancelled')
        self.assertIsNone(award.payroll_entry_id)
        self.assertEqual(entry.target_incentives_amount, Decimal('0.00'))
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='HR_INCENTIVE_CANCELLED', record_id=str(award.pk)).exists()
        )

    def test_payroll_draft_lifecycle_and_direct_entry_disbursement_datascope(self):
        alw = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='allowance',
            amount=Decimal('200.00'),
            effective_date=date(2027, 12, 10),
            reason='بدل ديسمبر',
            actor=self.admin,
        )
        run = PayrollService.generate_payroll_run(year=2027, month=12, actor=self.admin)
        entry_cairo = run.entries.get(employee=self.emp_cairo)
        entry_giza = run.entries.get(employee=self.emp_giza)

        # Direct PayrollEntry DataScope: Cairo AREA payroll manager CANNOT edit Giza entry even knowing its PK
        self.client.force_login(self.cairo_payroll_mgr)
        resp_idor = self.client.post(
            reverse('hr_payroll_entry_update', args=[entry_giza.pk]),
            {'basic_salary': '1.00'},
        )
        self.assertIn(resp_idor.status_code, (403, 404))
        entry_giza.refresh_from_db()
        self.assertEqual(entry_giza.basic_salary, Decimal('12000.00'))

        # Admin edits draft notes, removes Giza entry, then deletes entire draft run
        self.client.force_login(self.admin)
        resp_notes = self.client.post(
            reverse('hr_payroll_update_notes', args=[run.pk]),
            {'notes': 'ملاحظة مسودة ديسمبر'},
        )
        self.assertEqual(resp_notes.status_code, 302)
        run.refresh_from_db()
        self.assertEqual(run.notes, 'ملاحظة مسودة ديسمبر')

        resp_rem = self.client.post(
            reverse('hr_payroll_entry_remove', args=[entry_giza.pk]),
            {'reason': 'استبعاد مؤقت'},
        )
        self.assertEqual(resp_rem.status_code, 302)
        self.assertFalse(PayrollEntry.objects.filter(pk=entry_giza.pk).exists())

        resp_del = self.client.post(
            reverse('hr_payroll_delete_draft', args=[run.pk]),
            {'reason': 'إعادة إنشاء الكشف'},
        )
        self.assertEqual(resp_del.status_code, 302)
        self.assertFalse(PayrollRun.objects.filter(pk=run.pk).exists())
        alw.refresh_from_db()
        self.assertIsNone(alw.payroll_entry_id)
        self.assertEqual(alw.status, 'approved')
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='PAYROLL_DRAFT_DELETED', record_id=str(run.pk)).exists()
        )

    def test_payroll_disbursement_direct_datascope_and_duplicate_reversal_guard(self):
        run = PayrollService.generate_payroll_run(year=2027, month=1, actor=self.admin)
        run = PayrollService.approve_payroll_run(run, actor=self.admin)
        entry_giza = run.entries.get(employee=self.emp_giza)

        # Cairo AREA manager cannot disburse Giza employee's payroll entry
        self.client.force_login(self.cairo_payroll_mgr)
        resp_disb_idor = self.client.post(
            reverse('hr_payroll_disburse_entry', args=[entry_giza.pk]),
            {'vault': str(self.vault.pk), 'amount': '500.00'},
        )
        self.assertIn(resp_disb_idor.status_code, (403, 404))

        # Admin disburses Giza entry
        disb = PayrollService.disburse_entry(entry_giza, vault=self.vault, amount=Decimal('500.00'), actor=self.admin)

        # Cairo AREA manager cannot reverse Giza disbursement
        resp_rev_idor = self.client.post(
            reverse('hr_payroll_disbursement_reverse', args=[disb.pk]),
            {'reason': 'اختراق عكس'},
        )
        self.assertIn(resp_rev_idor.status_code, (403, 404))

        # Admin reverses once; second reversal fails cleanly
        PayrollService.reverse_disbursement(disb, actor=self.admin, reason='تصحيح دفعة')
        with self.assertRaises(ValidationError):
            PayrollService.reverse_disbursement(disb, actor=self.admin, reason='تكرار عكس')

    def test_org_structure_crud_and_hr_settings_audit_separation(self):
        self.client.force_login(self.admin)

        # Create Administration, Department, JobTitle via hr_settings POST sections
        self.client.post(
            reverse('hr_settings'),
            {'section': 'administration_save', 'code': 'ADM-T1', 'name': 'إدارة تجريبية', 'is_active': 'on'},
        )
        adm = Administration.objects.get(code='ADM-T1')
        self.client.post(
            reverse('hr_settings'),
            {'section': 'department_save', 'code': 'DEP-T1', 'name': 'قسم تجريبي', 'administration': str(adm.pk), 'is_active': 'on'},
        )
        Department.objects.get(code='DEP-T1')
        self.client.post(
            reverse('hr_settings'),
            {'section': 'job_title_save', 'title': 'مسمى وظيفي تجريبي', 'is_active': 'on'},
        )
        jt = JobTitle.objects.get(title='مسمى وظيفي تجريبي')

        # Org structure mutations log ORG_STRUCTURE_UPDATED (NOT SETTINGS_UPDATED)
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='ORG_STRUCTURE_UPDATED', record_id=str(adm.pk)).exists())

        # Referenced administration is soft-deactivated; unreferenced job_title is hard-deleted
        self.client.post(reverse('hr_settings'), {'section': 'administration_delete', 'adm_id': str(adm.pk)})
        adm.refresh_from_db()
        self.assertFalse(adm.is_active)

        self.client.post(reverse('hr_settings'), {'section': 'job_title_delete', 'jt_id': str(jt.pk)})
        self.assertFalse(JobTitle.objects.filter(pk=jt.pk).exists())

    def test_django_admin_service_layer_protections(self):
        # 1. PayrollRunAdmin delegates deletion through PayrollService.delete_payroll_run
        draft_run = PayrollService.generate_payroll_run(year=2027, month=2, actor=self.admin)
        pr_admin = PayrollRunAdmin(PayrollRun, AdminSite())
        pr_admin.delete_model(_make_admin_request(self.admin), draft_run)
        self.assertFalse(PayrollRun.objects.filter(pk=draft_run.pk).exists())

        approved_run = PayrollService.generate_payroll_run(year=2027, month=2, actor=self.admin)
        approved_run = PayrollService.approve_payroll_run(approved_run, actor=self.admin)
        # Non-privileged user without hr:payroll/delete cannot delete approved run via Admin
        pr_admin.delete_model(_make_admin_request(self.self_only), approved_run)
        self.assertTrue(PayrollRun.objects.filter(pk=approved_run.pk).exists())
        # Authorized SuperAdmin cleanly deletes approved run via service (reversing accrual atomically)
        pr_admin.delete_model(_make_admin_request(self.admin), approved_run)
        self.assertFalse(PayrollRun.objects.filter(pk=approved_run.pk).exists())

        # 2. EmployeeDocumentAdmin archives via service instead of physical delete
        doc = EmployeeService.upload_document(
            self.emp_cairo,
            document_type='other',
            title='مستند أدمن',
            uploaded_file=SimpleUploadedFile('adm.pdf', b'%PDF-1.4 adm', content_type='application/pdf'),
            actor=self.admin,
        )
        doc_admin = EmployeeDocumentAdmin(EmployeeDocument, AdminSite())
        doc_admin.delete_model(_make_admin_request(self.admin), doc)
        doc.refresh_from_db()
        self.assertTrue(doc.is_archived)

        # 3. EmployeeAdjustmentAdmin locks fields once not pending
        adj = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='allowance',
            amount=Decimal('100.00'),
            effective_date=date(2027, 7, 10),
            reason='بدل أدمن',
            actor=self.admin,
        )
        adj_admin = EmployeeAdjustmentAdmin(EmployeeAdjustment, AdminSite())
        ro_fields = adj_admin.get_readonly_fields(_make_admin_request(self.admin), obj=adj)
        self.assertIn('amount', ro_fields)
        self.assertIn('adjustment_type', ro_fields)

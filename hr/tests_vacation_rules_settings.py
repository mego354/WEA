"""
Comprehensive tests for Phase 3: Settings-Driven Vacation Rules, Per-LeaveType Restrictions,
Global HRSettings Leave Policies, Monthly Prorated Accrual, Partial-Pay Payroll Deductions,
Historical Policy Snapshots, Authorized `hr:leaves/override_rules`, and Settings Validation.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog
from accounting.models import AccountingSettings
from accounting.posting_service import AccountingSeedService
from hr.leave_service import LeaveService
from hr.models import (
    CompanyBranch,
    Employee,
    HRSettings,
    LeaveBalance,
    LeaveRequest,
    LeaveType,
    PayrollEntry,
    PayrollRun,
    WorkSchedule,
)
from hr.payroll_service import PayrollService
from hr.services import HRSeedService
from master_data.models import Area

User = get_user_model()


class ConfigurableVacationRulesTests(TestCase):
    def setUp(self):
        HRSeedService.ensure_defaults()
        AccountingSeedService.ensure_chart_of_accounts()
        cfg_acc = AccountingSettings.get_settings()
        cfg_acc.auto_post_operational_entries = True
        cfg_acc.save(update_fields=['auto_post_operational_entries'])

        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name='rep', defaults={'display_name': 'Rep', 'is_super': False}
        )
        self.admin = User.objects.create_superuser(
            username='vr_admin', email='vra@test.com', password='pass', role=self.super_role
        )
        self.rep_user = User.objects.create_user(
            username='vr_rep', email='vrr@test.com', password='pass', role=self.rep_role
        )
        self.gov = Area.objects.create(name='القاهرة', code='VR_CAI', area_type='governorate')
        self.branch = CompanyBranch.objects.create(
            name='فرع إجازات', code='VR-HQ', area=self.gov,
            latitude=Decimal('30.044400'), longitude=Decimal('31.235700'),
        )
        self.emp = Employee.objects.create(
            employee_code='EMP-VR-1',
            full_name='منى حسن',
            user=self.rep_user,
            hiring_date=date(2024, 1, 1),
            basic_salary=Decimal('9000.00'),  # 300/day
            default_allowances=Decimal('1000.00'),
            employment_status='active',
            region=self.gov,
            assigned_branch=self.branch,
        )
        self.annual_lt = LeaveType.objects.get(code='annual')
        self.client.force_login(self.admin)

    def _next_workday(self, start_from: date, offset_days: int = 0) -> date:
        d = start_from + timedelta(days=offset_days)
        while d.weekday() in (4, 5):  # skip Fri/Sat
            d += timedelta(days=1)
        return d

    def test_per_leave_type_restrictions_notice_backdate_half_day_min_reason_attachment_max_requests(self):
        today = timezone.localdate()
        # Use a custom leave type with all restrictions enabled
        lt = LeaveType.objects.create(
            code='custom_strict',
            name='إجازة مقيدة',
            is_paid=True,
            paid_percentage=Decimal('100.00'),
            default_annual_quota=Decimal('20.0'),
            allow_half_day=False,
            min_days_per_request=Decimal('2.0'),
            max_consecutive_days=5,
            min_notice_days=3,
            allow_backdated_requests=False,
            attachment_required_after_days=Decimal('2.0'),
            requires_reason=True,
            max_requests_per_year=1,
            is_active=True,
        )

        # 1. Half-day blocked
        future_day = self._next_workday(today, 10)
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.submit_request(
                employee=self.emp, leave_type=lt, start_date=future_day, end_date=future_day,
                actor=self.rep_user, is_half_day=True, half_day_period='first_half', reason='سبب',
            )
        self.assertIn('نصف يوم', str(ctx.exception))

        # 2. Backdated blocked (ensure 2 working days so min_days doesn't trigger first)
        past_day = today - timedelta(days=7)
        while past_day.weekday() in (4, 5):
            past_day -= timedelta(days=1)
        past_day_end = self._next_workday(past_day, 1)
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.submit_request(
                employee=self.emp, leave_type=lt, start_date=past_day, end_date=past_day_end,
                actor=self.rep_user, reason='سبب',
            )
        self.assertIn('أثر رجعي', str(ctx.exception))

        # 2b. Backdate allowed with max_backdate_days=2 blocks 7+ days ago
        lt.allow_backdated_requests = True
        lt.max_backdate_days = 2
        lt.save(update_fields=['allow_backdated_requests', 'max_backdate_days'])
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.submit_request(
                employee=self.emp, leave_type=lt, start_date=past_day, end_date=past_day_end,
                actor=self.rep_user, reason='سبب',
            )
        self.assertIn('بأثر رجعي', str(ctx.exception))

        # 3. Min notice days (3) blocks tomorrow
        near_day = self._next_workday(today, 1)
        if (near_day - today).days < 3:
            with self.assertRaises(ValidationError) as ctx:
                LeaveService.submit_request(
                    employee=self.emp, leave_type=lt, start_date=near_day, end_date=self._next_workday(near_day, 2),
                    actor=self.rep_user, reason='سبب',
                )
            self.assertIn('إشعار', str(ctx.exception))

        # 4. Min days per request (2.0) blocks 1-day request
        d1 = self._next_workday(today, 10)
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.submit_request(
                employee=self.emp, leave_type=lt, start_date=d1, end_date=d1,
                actor=self.rep_user, reason='سبب',
            )
        self.assertIn('الحد الأدنى', str(ctx.exception))

        # 5. Mandatory reason blocks empty reason
        d2 = self._next_workday(d1, 1)
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.submit_request(
                employee=self.emp, leave_type=lt, start_date=d1, end_date=d2,
                actor=self.rep_user, reason='',
            )
        self.assertIn('سبب', str(ctx.exception))

        # 6. Attachment required after 2 days blocks 3-day request without attachment
        d3 = self._next_workday(d2, 1)
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.submit_request(
                employee=self.emp, leave_type=lt, start_date=d1, end_date=d3,
                actor=self.rep_user, reason='إجازة طويلة',
            )
        self.assertIn('إرفاق', str(ctx.exception))

        # Succeeds with attachment (3 working days)
        pdf = SimpleUploadedFile('med.pdf', b'%PDF-1.4\n%%EOF\n', content_type='application/pdf')
        lr = LeaveService.submit_request(
            employee=self.emp, leave_type=lt, start_date=d1, end_date=d3,
            actor=self.rep_user, reason='إجازة مرفقة', attachment=pdf,
        )
        self.assertEqual(lr.status, 'pending')
        self.assertEqual(lr.policy_snapshot.get('leave_type_code'), 'custom_strict')

        # 7. Max requests per year (1) blocks 2nd request in same year
        d_next = self._next_workday(d3, 5)
        d_next2 = self._next_workday(d_next, 1)
        if d_next2.year == d1.year:
            with self.assertRaises(ValidationError) as ctx:
                LeaveService.submit_request(
                    employee=self.emp, leave_type=lt, start_date=d_next, end_date=d_next2,
                    actor=self.rep_user, reason='طلب ثاني',
                )
            self.assertIn('للحد الأقصى لعدد طلبات', str(ctx.exception))

    def test_global_policies_future_horizon_complementary_half_day_self_approval_reasons_and_pending_revalidation(self):
        today = timezone.localdate()
        cfg = HRSettings.get_settings()
        cfg.max_future_booking_days = 15
        cfg.allow_complementary_half_day_overlap = True
        cfg.allow_self_leave_approval = False
        cfg.require_rejection_reason = True
        cfg.require_cancellation_reason = True
        cfg.apply_rule_changes_to_pending_requests = True
        cfg.save()

        # 1. Max future booking horizon (15 days) blocks 40 days out
        far_day = self._next_workday(today, 40)
        if far_day.year == today.year:
            with self.assertRaises(ValidationError) as ctx:
                LeaveService.submit_request(
                    employee=self.emp, leave_type=self.annual_lt, start_date=far_day, end_date=far_day,
                    actor=self.rep_user, reason='بعيدة',
                )
            self.assertIn('التقديم المسبق', str(ctx.exception))

        # 2. Complementary half-day overlap allowed (first_half + second_half same day), duplicate first_half blocked
        d_half = self._next_workday(today, 3)
        lr_h1 = LeaveService.submit_request(
            employee=self.emp, leave_type=self.annual_lt, start_date=d_half, end_date=d_half,
            actor=self.rep_user, is_half_day=True, half_day_period='first_half', reason='صباحي',
        )
        lr_h2 = LeaveService.submit_request(
            employee=self.emp, leave_type=self.annual_lt, start_date=d_half, end_date=d_half,
            actor=self.rep_user, is_half_day=True, half_day_period='second_half', reason='مسائي',
        )
        self.assertEqual(lr_h1.days_count, Decimal('0.5'))
        self.assertEqual(lr_h2.days_count, Decimal('0.5'))
        with self.assertRaises(ValidationError):
            LeaveService.submit_request(
                employee=self.emp, leave_type=self.annual_lt, start_date=d_half, end_date=d_half,
                actor=self.rep_user, is_half_day=True, half_day_period='first_half', reason='مكرر',
            )

        # 3. Require rejection & cancellation reasons
        with self.assertRaises(ValidationError):
            LeaveService.reject_request(lr_h2, self.admin, notes='')
        lr_h2 = LeaveService.reject_request(lr_h2, self.admin, notes='تعارض مع مواعيد الفريق')
        self.assertEqual(lr_h2.status, 'rejected')

        with self.assertRaises(ValidationError):
            LeaveService.cancel_request(lr_h1, self.admin, reason='')
        lr_h1 = LeaveService.cancel_request(lr_h1, self.admin, reason='بطلب من الموظف')
        self.assertEqual(lr_h1.status, 'cancelled')

        # 4. allow_self_leave_approval=False prevents admin self-auto-approve and self-approve
        admin_emp = Employee.objects.create(
            employee_code='EMP-VR-ADM', full_name='مدير', user=self.admin,
            hiring_date=date(2024, 1, 1), basic_salary=Decimal('15000.00'),
            employment_status='active', region=self.gov, assigned_branch=self.branch,
        )
        d_adm = self._next_workday(today, 5)
        lr_adm = LeaveService.submit_request(
            employee=admin_emp, leave_type=self.annual_lt, start_date=d_adm, end_date=d_adm,
            actor=self.admin, reason='ذاتي',
        )
        self.assertEqual(lr_adm.status, 'pending')
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.approve_request(lr_adm, self.admin)
        self.assertIn('الاعتماد الذاتي', str(ctx.exception))

        # 5. apply_rule_changes_to_pending_requests re-validates pending request on approval
        d_pend = self._next_workday(today, 7)
        lr_pend = LeaveService.submit_request(
            employee=self.emp, leave_type=self.annual_lt, start_date=d_pend, end_date=d_pend,
            actor=self.rep_user, reason='',
        )
        # Tighten rule AFTER submission: require reason
        self.annual_lt.requires_reason = True
        self.annual_lt.save(update_fields=['requires_reason'])
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.approve_request(lr_pend, self.admin)
        self.assertIn('سبب', str(ctx.exception))
        # Authorized override succeeds on approval
        LeaveService.approve_request(
            lr_pend, self.admin, override_rules=True, override_reason='طلب مقدم قبل تفعيل القاعدة'
        )
        lr_pend.refresh_from_db()
        self.assertEqual(lr_pend.status, 'approved')
        self.assertTrue(lr_pend.override_used)

    def test_monthly_accrual_negative_balance_partial_pay_payroll_and_historical_snapshot_immutability(self):
        # 1. Monthly prorated accrual (12 days/year -> Feb 2027 = 2.0 days accrued)
        lt_monthly = LeaveType.objects.create(
            code='monthly_test',
            name='إجازة شهرية',
            is_paid=True,
            paid_percentage=Decimal('75.00'),  # 75% paid -> 25% deducted in payroll!
            default_annual_quota=Decimal('12.0'),
            accrual_mode='monthly_prorated',
            allow_negative_balance=False,
            is_active=True,
        )
        # In Feb 2027, 2 months elapsed -> 2.0 days accrued. 3 working days must fail!
        with self.assertRaises(ValidationError):
            LeaveService.submit_request(
                employee=self.emp, leave_type=lt_monthly,
                start_date=date(2027, 2, 7), end_date=date(2027, 2, 9),  # Sun-Tue = 3 days
                actor=self.rep_user,
            )
        # 2 working days in Feb 2027 succeeds (auto-approved by admin)
        lr_part = LeaveService.submit_request(
            employee=self.emp, leave_type=lt_monthly,
            start_date=date(2027, 2, 7), end_date=date(2027, 2, 8),  # 2 working days
            actor=self.admin,
        )
        self.assertEqual(lr_part.policy_snapshot.get('paid_percentage'), '75.00')

        # 2. Payroll computes exact 25% deduction: daily_rate = 9000/30 = 300; 2 days * 25% = 0.5 day = 150.00 EGP!
        run_feb = PayrollService.generate_payroll_run(year=2027, month=2, actor=self.admin)
        entry_feb = run_feb.entries.get(employee=self.emp)
        self.assertEqual(entry_feb.absence_unpaid_deduction_amount, Decimal('150.00'))
        self.assertEqual(entry_feb.unpaid_leave_days, Decimal('0.5'))

        # 3. Mutate LeaveType paid_percentage to 50% LATER -> frozen policy_snapshot keeps lr_part at 75% (150.00)!
        lt_monthly.paid_percentage = Decimal('50.00')
        lt_monthly.allow_negative_balance = True
        lt_monthly.max_negative_balance_days = Decimal('3.0')
        lt_monthly.save(update_fields=['paid_percentage', 'allow_negative_balance', 'max_negative_balance_days'])

        PayrollService.sync_draft_run(run_feb, actor=self.admin)
        entry_feb.refresh_from_db()
        self.assertEqual(entry_feb.absence_unpaid_deduction_amount, Decimal('150.00'))

        # 4. Negative balance allowed up to -3.0 days (0 remaining -> 2 days goes to -2.0 OK; 2 more goes to -4.0 blocked!)
        lr_neg = LeaveService.submit_request(
            employee=self.emp, leave_type=lt_monthly,
            start_date=date(2027, 2, 14), end_date=date(2027, 2, 15),  # 2 days -> -2.0
            actor=self.admin,
        )
        self.assertEqual(lr_neg.status, 'approved')
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.submit_request(
                employee=self.emp, leave_type=lt_monthly,
                start_date=date(2027, 2, 21), end_date=date(2027, 2, 22),  # would be -4.0 > 3.0 cap
                actor=self.admin,
            )
        self.assertIn('للرصيد السالب', str(ctx.exception))

        # 5. lock_paid_leaves_in_finalized_payroll locks paid annual leave in finalized run
        cfg = HRSettings.get_settings()
        cfg.lock_paid_leaves_in_finalized_payroll = True
        cfg.save(update_fields=['lock_paid_leaves_in_finalized_payroll'])
        run_feb = PayrollService.approve_payroll_run(run_feb, actor=self.admin)
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.submit_request(
                employee=self.emp, leave_type=self.annual_lt,
                start_date=date(2027, 2, 23), end_date=date(2027, 2, 23),
                actor=self.admin,
            )
        self.assertIn(run_feb.run_code, str(ctx.exception))

    def test_override_permission_audit_and_hard_guards_never_bypassed(self):
        today = timezone.localdate()
        self.annual_lt.min_notice_days = 10
        self.annual_lt.save(update_fields=['min_notice_days'])
        d_soon = self._next_workday(today, 1)

        # Rep lacks hr:leaves/override_rules -> blocked even with override_rules=True
        with self.assertRaises(ValidationError):
            LeaveService.submit_request(
                employee=self.emp, leave_type=self.annual_lt, start_date=d_soon, end_date=d_soon,
                actor=self.rep_user, override_rules=True, override_reason='محاولة غير مصرحة',
            )

        # Admin without override_reason -> blocked
        with self.assertRaises(ValidationError):
            LeaveService.submit_request(
                employee=self.emp, leave_type=self.annual_lt, start_date=d_soon, end_date=d_soon,
                actor=self.admin, override_rules=True, override_reason='',
            )

        # Admin with override_reason -> succeeds & logs LEAVE_RULE_OVERRIDDEN
        lr = LeaveService.submit_request(
            employee=self.emp, leave_type=self.annual_lt, start_date=d_soon, end_date=d_soon,
            actor=self.admin, override_rules=True, override_reason='موافقة المدير العام لظرف طارئ',
        )
        self.assertTrue(lr.override_used)
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='LEAVE_RULE_OVERRIDDEN', record_name=lr.request_number).exists()
        )

        # Hard guard (exact full-day overlap) CANNOT be bypassed even by SuperAdmin with override_rules=True!
        with self.assertRaises(ValidationError) as ctx:
            LeaveService.submit_request(
                employee=self.emp, leave_type=self.annual_lt, start_date=d_soon, end_date=d_soon,
                actor=self.admin, override_rules=True, override_reason='محاولة تجاوز التداخل',
            )
        self.assertIn('متداخل', str(ctx.exception))

    def test_hr_settings_validation_bugs_fixed_and_unauthorized_blocked(self):
        # 1. Unauthorized rep gets 403 on /settings/hr/
        self.client.force_login(self.rep_user)
        resp_forb = self.client.get(reverse('hr_settings'))
        self.assertEqual(resp_forb.status_code, 403)

        # 2. Penalties tab renders AUTO_PENALTY_DEFAULT_STATUS_CHOICES (fixed bug)
        self.client.force_login(self.admin)
        resp_pen = self.client.get(reverse('hr_settings'), {'tab': 'penalties'})
        self.assertEqual(resp_pen.status_code, 200)
        self.assertIn('قيد المراجعة', resp_pen.content.decode('utf-8'))

        # 3. Duplicate LeaveType code returns clean 400 with preserved form_data (no IntegrityError)
        resp_dup = self.client.post(
            reverse('hr_settings_item_create', args=['leave_types']),
            {'code': 'annual', 'name': 'مكررة', 'default_annual_quota': '10', 'is_paid': 'on', 'paid_percentage': '100'},
        )
        self.assertEqual(resp_dup.status_code, 400)
        self.assertIn('مكررة', resp_dup.content.decode('utf-8'))

        # 4. Multi-hop circular parent chain (A -> B -> A) blocked cleanly
        lt_a = LeaveType.objects.create(code='cyc_a', name='A', is_active=True)
        lt_b = LeaveType.objects.create(code='cyc_b', name='B', deducts_from_parent_type=lt_a, is_active=True)
        resp_cyc = self.client.post(
            reverse('hr_settings_item_edit', args=['leave_types', lt_a.pk]),
            {'code': 'cyc_a', 'name': 'A', 'deducts_from_parent_type': str(lt_b.pk), 'is_paid': 'on', 'paid_percentage': '100'},
        )
        self.assertEqual(resp_cyc.status_code, 400)

        # 5. Negative numeric input rejected cleanly
        resp_neg = self.client.post(
            reverse('hr_settings_item_create', args=['leave_types']),
            {'code': 'neg_lt', 'name': 'سالبة', 'min_notice_days': '-3', 'is_paid': 'on', 'paid_percentage': '100'},
        )
        self.assertEqual(resp_neg.status_code, 400)

        # 6. Leave form POST error re-renders HTTP 400 with entered reason preserved
        self.annual_lt.min_notice_days = 30
        self.annual_lt.save(update_fields=['min_notice_days'])
        d_bad = self._next_workday(timezone.localdate(), 1)
        resp_lf = self.client.post(
            reverse('hr_leave_create'),
            {
                'employee': str(self.emp.pk),
                'leave_type': str(self.annual_lt.pk),
                'start_date': d_bad.isoformat(),
                'end_date': d_bad.isoformat(),
                'reason': 'سبب محفوظ عند الخطأ',
            },
        )
        self.assertEqual(resp_lf.status_code, 400)
        self.assertIn('سبب محفوظ عند الخطأ', resp_lf.content.decode('utf-8'))

"""
Comprehensive test suite for Phase 2–4 HR Restructure:
- RoleSalaryDefault & non-retroactive salary rules
- CompanyBranch safe removal & EmployeeBranchHistory
- Attendance GPS policies (assigned_branch_only vs any_company_branch, no silent bypass, check-out GPS)
- Vacations (6d separate casual pool, prior_experience_years, adjust_balance, auto-approval)
- Advances (vault_disbursement + payroll_only, 100% cap & override)
- Penalties & Rewards (EmployeeAdjustment lifecycle & payroll integration)
- Role-based Sales Targets & Incentives (net of returns attributed to original rep, duplicate guard)
- Company Lists (visibility & revision history)
- Rendered HR page verification
"""

from datetime import date, time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from accounting.posting_service import AccountingSeedService
from catalog.models import Product
from contacts.models import Contact
from hr.adjustment_service import AdjustmentService
from hr.attendance_service import AttendanceGPSValidationError, AttendanceService
from hr.leave_service import LeaveService
from hr.models import (
    AttendanceRecord,
    CompanyBranch,
    CompanyPolicyCategory,
    CompanyPolicyItem,
    Employee,
    EmployeeAdjustment,
    EmployeeAdvance,
    EmployeeBranchHistory,
    EmployeeIncentiveAward,
    HRSettings,
    LeaveBalance,
    LeaveType,
    RoleSalaryDefault,
    RoleSalesTargetRule,
)
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from hr.policy_service import CompanyPolicyService
from hr.services import EmployeeService, HRSeedService
from hr.target_service import TargetIncentiveService
from inventory.models import Warehouse
from master_data.models import Area
from sales.models import SalesOrder, SalesReturnOrder
from treasury.models import Vault

User = get_user_model()


class HRRestructureComprehensiveTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()

        cls.super_role = Role.objects.get(name='superadmin')
        cls.rep_role = Role.objects.get(name='medical_rep')
        cls.mgr_role = Role.objects.get(name='manager')

        cls.cairo = Area.objects.create(name='القاهرة', code='HR-CAI', parent=None)
        cls.nasr = Area.objects.create(name='مدينة نصر', code='HR-NSR', parent=cls.cairo)
        cls.giza = Area.objects.create(name='الجيزة', code='HR-GIZ', parent=None)

        cls.admin = User.objects.create_superuser(
            username='hr_restruct_admin', email='hr_admin@wea.local', password='Password123!',
            name='مدير HR', role=cls.super_role,
        )
        cls.rep_user = User.objects.create_user(
            username='hr_restruct_rep', email='hr_rep@wea.local', password='Password123!',
            name='مندوب اختبار', role=cls.rep_role,
        )
        cls.rep_user.assigned_areas.add(cls.nasr)

        cls.br_hq = CompanyBranch.objects.create(
            code='HQ-01', name='المقر الرئيسي', area=cls.cairo, brick=cls.nasr,
            latitude=Decimal('30.044420'), longitude=Decimal('31.235712'),
            gps_tolerance_meters=200, is_active=True,
        )
        cls.br_alex = CompanyBranch.objects.create(
            code='ALX-01', name='فرع الإسكندرية', area=cls.giza,
            latitude=Decimal('31.200092'), longitude=Decimal('29.918739'),
            gps_tolerance_meters=200, is_active=True,
        )

        cls.vault = Vault.objects.create(
            name='خزينة HR الرئيسية', vault_type='cash', current_balance=Decimal('500000.00'),
            is_active=True,
        )

        cls.rsd = RoleSalaryDefault.objects.create(
            role=cls.rep_role,
            default_basic_salary=Decimal('6000.00'),
            default_allowances=Decimal('1000.00'),
            default_mobile_deduction=Decimal('150.00'),
            default_insurance_deduction=Decimal('450.00'),
        )

        cls.emp = EmployeeService.create_employee(
            full_name='أحمد المندوب',
            hiring_date=date(2024, 1, 1),
            user=cls.rep_user,
            role=cls.rep_role,
            assigned_branch=cls.br_hq,
            region=cls.cairo,
            brick=cls.nasr,
            prior_experience_years=Decimal('3.50'),
            actor=cls.admin,
        )

    def test_01_role_salary_default_autofill_and_non_retroactive(self):
        self.assertEqual(self.emp.basic_salary, Decimal('6000.00'))
        self.assertEqual(self.emp.default_allowances, Decimal('1000.00'))
        # Changing role default must NOT overwrite existing employee salary
        self.rsd.default_basic_salary = Decimal('8000.00')
        self.rsd.save()
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.basic_salary, Decimal('6000.00'))

    def test_02_branch_change_history_and_safe_removal(self):
        EmployeeService.change_branch(
            self.emp, new_branch=self.br_alex, effective_date=timezone.localdate(),
            reason='انتداب مؤقت', actor=self.admin,
        )
        hist = EmployeeBranchHistory.objects.filter(employee=self.emp).order_by('-id').first()
        self.assertIsNotNone(hist)
        self.assertEqual(hist.previous_branch, self.br_hq)
        self.assertEqual(hist.new_branch, self.br_alex)

        # Safe removal via Settings POST: br_alex is referenced -> deactivated, NOT deleted
        c = Client()
        c.force_login(self.admin)
        resp = c.post(reverse('hr_settings'), {'section': 'branch_delete', 'branch_id': self.br_alex.pk})
        self.assertEqual(resp.status_code, 302)
        self.br_alex.refresh_from_db()
        self.assertFalse(self.br_alex.is_active)

    def test_03_attendance_gps_policies_and_no_silent_bypass(self):
        cfg = HRSettings.get_settings()
        cfg.attendance_gps_verification_enabled = True
        cfg.attendance_branch_validation_policy = 'assigned_branch_only'
        cfg.save()

        today = timezone.localdate()
        # Missing GPS must NEVER silently bypass when enabled
        with self.assertRaises(AttendanceGPSValidationError):
            AttendanceService.check_in(employee=self.emp, actor=self.rep_user, work_date=today)

        # At br_alex when assigned to br_hq under assigned_branch_only -> rejected
        with self.assertRaises(AttendanceGPSValidationError):
            AttendanceService.check_in(
                employee=self.emp, actor=self.rep_user, work_date=today,
                lat=self.br_alex.latitude, lng=self.br_alex.longitude,
            )

        # Switching policy to any_company_branch allows check-in at br_alex
        cfg.attendance_branch_validation_policy = 'any_company_branch'
        cfg.save()
        rec = AttendanceService.check_in(
            employee=self.emp, actor=self.rep_user, work_date=today,
            lat=self.br_alex.latitude, lng=self.br_alex.longitude,
        )
        self.assertEqual(rec.gps_verification_status, 'verified')
        self.assertEqual(rec.assigned_branch_snapshot_id, self.br_hq.pk)
        self.assertEqual(rec.check_in_branch_id, self.br_alex.pk)

        # Check-out records separate check_out_gps_verification_status
        rec = AttendanceService.check_out(
            employee=self.emp, actor=self.rep_user, work_date=today,
            lat=self.br_alex.latitude, lng=self.br_alex.longitude,
        )
        self.assertEqual(rec.check_out_gps_verification_status, 'verified')

    def test_04_vacations_prior_experience_casual_pool_and_balance_adjust(self):
        svc_yrs = LeaveService.get_service_years(self.emp, date(2026, 1, 1))
        self.assertGreaterEqual(svc_yrs, Decimal('5.50'))  # 2 yrs tenure + 3.5 prior

        lt_casual = LeaveType.objects.get(code='casual')
        self.assertEqual(lt_casual.default_annual_quota, Decimal('6.0'))
        self.assertIsNone(lt_casual.deducts_from_parent_type)

        bal = LeaveService.adjust_balance(
            employee=self.emp, leave_type=lt_casual, year=2026,
            delta_days=Decimal('2.0'), reason='مكافأة رصيد', actor=self.admin,
        )
        self.assertEqual(bal.remaining_days, Decimal('8.0'))

    def test_05_advances_vault_and_payroll_only_with_salary_cap(self):
        # Exceeding 100% salary cap by rep (without approve perm) -> rejected
        with self.assertRaises(ValidationError):
            EmployeeAdvanceService.create_advance(
                employee=self.emp, amount=Decimal('9000.00'), installments_count=3,
                start_year=2026, start_month=5, actor=self.rep_user,
                payout_mode='vault_disbursement',
            )

        # Payroll-only advance created by admin -> auto-approved, zero vault movement
        adv_po = EmployeeAdvanceService.create_advance(
            employee=self.emp, amount=Decimal('1200.00'), installments_count=2,
            start_year=2026, start_month=5, actor=self.admin,
            payout_mode='payroll_only', reason='سلفة مرتب فقط',
        )
        self.assertEqual(adv_po.status, 'approved')
        self.assertIsNone(adv_po.vault)

        # Vault advance created by rep -> pending, then approved & disbursed
        adv_v = EmployeeAdvanceService.create_advance(
            employee=self.emp, amount=Decimal('1000.00'), installments_count=2,
            start_year=2026, start_month=5, actor=self.rep_user,
            payout_mode='vault_disbursement', reason='سلفة خزينة',
        )
        self.assertEqual(adv_v.status, 'pending')
        EmployeeAdvanceService.approve_advance(adv_v, actor=self.admin)
        adv_v.refresh_from_db()
        self.assertEqual(adv_v.status, 'approved')
        EmployeeAdvanceService.approve_and_disburse(adv_v, vault=self.vault, actor=self.admin)
        adv_v.refresh_from_db()
        self.assertEqual(adv_v.status, 'disbursed')

    def test_06_penalties_rewards_targets_and_payroll_integration(self):
        # Penalty & Reward
        rew = AdjustmentService.create_adjustment(
            employee=self.emp, adjustment_type='reward', amount=Decimal('500.00'),
            effective_date=date(2026, 6, 10), reason='أداء متميز', actor=self.admin,
        )
        pen = AdjustmentService.create_adjustment(
            employee=self.emp, adjustment_type='penalty', amount=Decimal('200.00'),
            effective_date=date(2026, 6, 12), reason='تأخير متكرر', actor=self.admin,
        )
        self.assertEqual(rew.status, 'approved')
        self.assertEqual(pen.status, 'approved')

        # Sales Target Rule + Actual SalesOrder net of SalesReturnOrder
        rule = RoleSalesTargetRule.objects.create(
            name='هدف المندوب الشهري', role=self.rep_role,
            metric_mode='order_value', target_orders_value=Decimal('10000.00'),
            deduct_returns=True, incentive_calc_type='fixed_amount',
            incentive_value=Decimal('1500.00'), effective_from=date(2026, 1, 1),
            is_active=True,
        )
        wh = Warehouse.objects.create(name='مخزن الأهداف', code='WH-TGT', is_active=True)
        cust = Contact.objects.create(name='صيدلية الأمل', is_customer=True, status='customer', area=self.nasr)
        so = SalesOrder.objects.create(
            order_number='SO-TGT-001', customer=cust, source_warehouse=wh, order_date=date(2026, 6, 5),
            status='delivered', grand_total=Decimal('12000.00'), created_by=self.rep_user,
        )
        SalesReturnOrder.objects.create(
            order_number='SRO-TGT-001', sales_order=so, customer=cust, target_warehouse=wh,
            order_date=date(2026, 6, 8), status='approved',
            grand_total=Decimal('1000.00'), created_by=self.admin,  # Return attributed to original rep!
        )

        calc = TargetIncentiveService.calculate_achievements(
            self.admin, period_start=date(2026, 6, 1), period_end=date(2026, 6, 30), employee_id=self.emp.pk
        )
        self.assertEqual(len(calc['rows']), 1)
        row = calc['rows'][0]
        self.assertEqual(row['net_orders_value'], Decimal('11000.00'))
        self.assertTrue(row['achieved'])
        self.assertEqual(row['incentive_amount'], Decimal('1500.00'))

        # Apply incentive to June 2026 payroll (with duplicate guard)
        created, skipped = TargetIncentiveService.apply_incentives_to_payroll(
            actor=self.admin, employee_ids=[self.emp.pk],
            period_start=date(2026, 6, 1), period_end=date(2026, 6, 30),
            payroll_year=2026, payroll_month=6,
        )
        self.assertEqual(len(created), 1)
        created2, skipped2 = TargetIncentiveService.apply_incentives_to_payroll(
            actor=self.admin, employee_ids=[self.emp.pk],
            period_start=date(2026, 6, 1), period_end=date(2026, 6, 30),
            payroll_year=2026, payroll_month=6,
        )
        self.assertEqual(len(created2), 0)
        self.assertEqual(len(skipped2), 1)

        # Generate June 2026 payroll -> includes reward (500), target incentive (1500), penalty (200)
        run = PayrollService.generate_payroll_run(year=2026, month=6, actor=self.admin)
        entry = run.entries.get(employee=self.emp)
        self.assertEqual(entry.rewards_amount, Decimal('500.00'))
        self.assertEqual(entry.target_incentives_amount, Decimal('1500.00'))
        self.assertEqual(entry.penalties_amount, Decimal('200.00'))
        self.assertEqual(entry.incentives_bonuses, Decimal('2000.00'))

    def test_07_company_lists_revisions_and_visibility(self):
        CompanyPolicyService.ensure_default_categories()
        cat = CompanyPolicyCategory.objects.first()
        item = CompanyPolicyService.create_item(
            category=cat, code='POL-TST', title='سياسة الحضور', content='الحضور 9 صباحاً',
            visible_role_ids=[self.rep_role.pk], actor=self.admin,
        )
        self.assertEqual(item.version, 1)
        CompanyPolicyService.update_item(
            item, category=cat, title='سياسة الحضور المحدثة', content='الحضور 9:15 صباحاً',
            visible_role_ids=[self.rep_role.pk], change_reason='تحديث رسمي', actor=self.admin,
        )
        item.refresh_from_db()
        self.assertEqual(item.version, 2)
        self.assertEqual(item.revisions.count(), 2)
        self.assertTrue(CompanyPolicyService.get_visible_items_queryset(self.rep_user).filter(pk=item.pk).exists())

    def test_08_rendered_hr_pages_status_200(self):
        c = Client()
        c.force_login(self.admin)
        urls = [
            reverse('hr_employees_list'),
            reverse('hr_employee_detail', args=[self.emp.pk]),
            f"{reverse('hr_employee_detail', args=[self.emp.pk])}?tab=financials",
            f"{reverse('hr_employee_detail', args=[self.emp.pk])}?tab=targets",
            reverse('hr_attendance_list'),
            reverse('hr_leaves_list'),
            reverse('hr_advances_list'),
            reverse('hr_adjustments_list'),
            reverse('hr_targets_list'),
            reverse('hr_company_lists'),
            reverse('hr_payroll_list'),
            f"{reverse('hr_settings')}?tab=general",
            f"{reverse('hr_settings')}?tab=branches",
            f"{reverse('hr_settings')}?tab=salaries",
            f"{reverse('hr_settings')}?tab=targets",
        ]
        for url in urls:
            resp = c.get(url)
            self.assertEqual(resp.status_code, 200, f"Expected 200 for {url}, got {resp.status_code}")

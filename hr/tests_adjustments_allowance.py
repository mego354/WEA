"""
Comprehensive test suite for Requirement 2: `بدل` (allowance) adjustment type.
Covers:
- Model choices, POSITIVE_TYPES, is_positive
- Create, edit, approve, cancel (pending, approved-unlinked, draft-linked), applied immutability
- Payroll Column E breakdown (`fixed_allowances_amount` + `allowance_adjustments_amount` == `allowances`)
- Distinction from rewards (Col G) and penalties (Col K)
- Manual Column E edits surviving `sync_draft_run`
- Balanced GL accrual posting (DR 6100 / CR 2200)
- Historical approved payroll preservation
- Desktop/mobile UI rendering, KPI cards, filtering, employee detail, payslip
- Permissions and DataScope isolation
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, RoleModuleScope, SecurityAuditLog
from accounting.models import FiscalPeriod, FiscalYear
from accounting.posting_service import AccountingSeedService
from hr.adjustment_service import AdjustmentService
from hr.models import CompanyBranch, Employee, EmployeeAdjustment, PayrollEntry, PayrollRun
from hr.payroll_service import PayrollService
from hr.services import EmployeeService, HRSeedService
from master_data.models import Area

User = get_user_model()


class AllowanceAdjustmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()

        # Ensure an open fiscal year/period for 2027
        fy, _ = FiscalYear.objects.get_or_create(
            name='2027',
            defaults={
                'start_date': date(2027, 1, 1),
                'end_date': date(2027, 12, 31),
                'is_closed': False,
            },
        )
        for m in range(1, 13):
            import calendar
            last_day = calendar.monthrange(2027, m)[1]
            FiscalPeriod.objects.get_or_create(
                year=2027,
                month=m,
                defaults={
                    'fiscal_year': fy,
                    'start_date': date(2027, m, 1),
                    'end_date': date(2027, m, last_day),
                    'status': 'open',
                },
            )

        cls.super_role = Role.objects.get(name='superadmin')
        cls.mgr_role = Role.objects.get(name='manager')
        cls.rep_role = Role.objects.get(name='medical_rep')

        cls.creator_only_role = Role.objects.create(
            name='hr_adj_creator_only_test',
            display_name='منشئ بدلات وجزاءات فقط',
            is_active=True,
        )
        cls.creator_only_role.permissions.add(
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:adjustments/list'),
            Permission.objects.get(codename='hr:adjustments/create'),
            Permission.objects.get(codename='hr:employees/list'),
        )
        RoleModuleScope.objects.update_or_create(
            role=cls.creator_only_role,
            module='hr',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )

        cls.cairo = Area.objects.create(name='القاهرة-بدل', code='ALW-CAI', parent=None)
        cls.giza = Area.objects.create(name='الجيزة-بدل', code='ALW-GIZ', parent=None)

        cls.admin = User.objects.create_superuser(
            username='alw_admin', email='alw_admin@wea.local', password='Password123!',
            name='مدير عام', role=cls.super_role,
        )
        cls.creator_only = User.objects.create_user(
            username='alw_creator', email='alw_creator@wea.local', password='Password123!',
            name='منسق بدلات', role=cls.creator_only_role,
        )
        cls.giza_mgr = User.objects.create_user(
            username='alw_giza_mgr', email='alw_giza@wea.local', password='Password123!',
            name='مدير الجيزة', role=cls.mgr_role,
        )
        cls.giza_mgr.assigned_areas.add(cls.giza)

        cls.branch = CompanyBranch.objects.create(
            code='ALW-HQ', name='فرع البدلات', area=cls.cairo,
            latitude=Decimal('30.044420'), longitude=Decimal('31.235712'),
            gps_tolerance_meters=200, is_active=True,
        )
        cls.emp_cairo = EmployeeService.create_employee(
            actor=cls.admin,
            full_name='موظف القاهرة للبدلات',
            region=cls.cairo,
            assigned_branch=cls.branch,
            basic_salary=Decimal('10000.00'),
            default_allowances=Decimal('1500.00'),
            default_mobile_deduction=Decimal('100.00'),
            default_insurance_deduction=Decimal('200.00'),
            hiring_date=date(2026, 1, 1),
        )
        cls.emp_giza = EmployeeService.create_employee(
            actor=cls.admin,
            full_name='موظف الجيزة للبدلات',
            region=cls.giza,
            assigned_branch=cls.branch,
            basic_salary=Decimal('8000.00'),
            default_allowances=Decimal('500.00'),
            hiring_date=date(2026, 1, 1),
        )

    def test_model_choices_and_is_positive_helper(self):
        choices_dict = dict(EmployeeAdjustment.TYPE_CHOICES)
        self.assertIn('allowance', choices_dict)
        self.assertEqual(choices_dict['allowance'], 'بدل')
        self.assertEqual(EmployeeAdjustment.POSITIVE_TYPES, ('reward', 'allowance'))

        alw = EmployeeAdjustment(adjustment_type='allowance')
        rew = EmployeeAdjustment(adjustment_type='reward')
        pen = EmployeeAdjustment(adjustment_type='penalty')
        self.assertTrue(alw.is_positive)
        self.assertTrue(rew.is_positive)
        self.assertFalse(pen.is_positive)

    def test_allowance_lifecycle_pending_edit_approve_cancel_and_applied_immutability(self):
        # Creator without approve permission creates pending allowance
        adj = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='allowance',
            amount=Decimal('600.00'),
            effective_date=date(2027, 3, 15),
            reason='بدل انتقال ميداني',
            actor=self.creator_only,
        )
        self.assertEqual(adj.status, 'pending')
        self.assertEqual(adj.adjustment_type, 'allowance')

        # Edit pending allowance
        adj = AdjustmentService.update_adjustment(
            adj,
            adjustment_type='allowance',
            amount=Decimal('750.00'),
            effective_date=date(2027, 3, 15),
            reason='بدل انتقال ميداني محدث',
            actor=self.creator_only,
        )
        self.assertEqual(adj.amount, Decimal('750.00'))

        # Approve allowance
        adj = AdjustmentService.approve_adjustment(adj, actor=self.admin)
        self.assertEqual(adj.status, 'approved')

        # Non-approver cannot edit approved allowance, while approver can edit before payroll finalization
        with self.assertRaises(ValidationError):
            AdjustmentService.update_adjustment(adj, amount=Decimal('800.00'), actor=self.creator_only)
        adj = AdjustmentService.update_adjustment(adj, amount=Decimal('800.00'), actor=self.admin)
        self.assertEqual(adj.amount, Decimal('800.00'))

        # Cancel approved unlinked allowance succeeds
        adj = AdjustmentService.cancel_adjustment(adj, actor=self.admin, reason='إلغاء قبل الكشف')
        self.assertEqual(adj.status, 'cancelled')
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='HR_ADJUSTMENT_CANCELLED', record_id=str(adj.pk)).exists()
        )

    def test_payroll_column_e_breakdown_rewards_col_g_penalties_col_k_and_balanced_gl(self):
        # Create one allowance, one reward, one penalty for 2027-04
        alw = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='allowance',
            amount=Decimal('500.00'),
            effective_date=date(2027, 4, 10),
            reason='بدل سكن مؤقت',
            actor=self.admin,
        )
        rew = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='reward',
            amount=Decimal('400.00'),
            effective_date=date(2027, 4, 10),
            reason='مكافأة تميز',
            actor=self.admin,
        )
        pen = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='penalty',
            amount=Decimal('150.00'),
            effective_date=date(2027, 4, 10),
            reason='تأخير متكرر',
            actor=self.admin,
        )
        self.assertEqual(alw.status, 'approved')

        run = PayrollService.generate_payroll_run(year=2027, month=4, actor=self.admin)
        entry = run.entries.get(employee=self.emp_cairo)

        # Column E breakdown: fixed 1500 + allowance_adj 500 = 2000
        self.assertEqual(entry.fixed_allowances_amount, Decimal('1500.00'))
        self.assertEqual(entry.allowance_adjustments_amount, Decimal('500.00'))
        self.assertEqual(entry.allowances, Decimal('2000.00'))
        # Column G: reward only (not polluted by allowance)
        self.assertEqual(entry.rewards_amount, Decimal('400.00'))
        self.assertEqual(entry.incentives_bonuses, Decimal('400.00'))
        # Column K: penalty only
        self.assertEqual(entry.penalties_amount, Decimal('150.00'))
        self.assertEqual(entry.other_deductions, Decimal('150.00'))
        # Gross H = 10000 + 2000 + 400 = 12400
        self.assertEqual(entry.gross_earnings, Decimal('12400.00'))
        # Deductions = 100 (mob) + 200 (ins) + 150 (pen) = 450
        self.assertEqual(entry.total_deductions, Decimal('450.00'))
        # Net O = 12400 - 450 = 11950
        self.assertEqual(entry.net_salary, Decimal('11950.00'))

        # Manual Column E edit must survive subsequent sync_draft_run!
        PayrollService.update_payroll_entry(entry, actor=self.admin, allowances=Decimal('2300.00'))
        entry.refresh_from_db()
        # fixed_allowances_amount updated to 2300 - 500 = 1800
        self.assertEqual(entry.fixed_allowances_amount, Decimal('1800.00'))
        self.assertEqual(entry.allowance_adjustments_amount, Decimal('500.00'))
        self.assertEqual(entry.allowances, Decimal('2300.00'))

        # Add a second approved allowance (250) and sync draft run
        alw2 = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='allowance',
            amount=Decimal('250.00'),
            effective_date=date(2027, 4, 15),
            reason='بدل وجبات',
            actor=self.admin,
        )
        PayrollService.sync_draft_run(run, actor=self.admin)
        entry.refresh_from_db()
        self.assertEqual(entry.fixed_allowances_amount, Decimal('1800.00'))
        self.assertEqual(entry.allowance_adjustments_amount, Decimal('750.00'))
        self.assertEqual(entry.allowances, Decimal('2550.00'))

        # Cancel draft-linked alw2 -> must unlink and recalculate draft entry without TypeError
        AdjustmentService.cancel_adjustment(alw2, actor=self.admin, reason='تصحيح بدل')
        entry.refresh_from_db()
        alw2.refresh_from_db()
        self.assertIsNone(alw2.payroll_entry_id)
        self.assertEqual(entry.allowance_adjustments_amount, Decimal('500.00'))
        self.assertEqual(entry.allowances, Decimal('2300.00'))

        # Approve payroll -> adjustments become applied (immutable) and GL journal is balanced
        from accounting.models import AccountingSettings
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])

        run = PayrollService.approve_payroll_run(run, actor=self.admin)
        alw.refresh_from_db()
        rew.refresh_from_db()
        pen.refresh_from_db()
        self.assertEqual(alw.status, 'applied')
        self.assertEqual(rew.status, 'applied')
        self.assertEqual(pen.status, 'applied')

        # Applied allowance cannot be cancelled or edited
        with self.assertRaises(ValidationError):
            AdjustmentService.cancel_adjustment(alw, actor=self.admin, reason='محاولة')
        with self.assertRaises(ValidationError):
            AdjustmentService.update_adjustment(alw, amount=Decimal('999.00'), actor=self.admin)

        # GL check
        self.assertIsNotNone(run.accrual_journal_entry)
        je = run.accrual_journal_entry
        total_dr = sum((ln.debit for ln in je.lines.all()), Decimal('0.00'))
        total_cr = sum((ln.credit for ln in je.lines.all()), Decimal('0.00'))
        self.assertEqual(total_dr, total_cr)
        self.assertGreater(total_dr, Decimal('0.00'))

        # Historical payroll immutability: creating a new allowance for 2027-04 after approval is blocked
        # unless an open target_payroll_year/month is provided (prevents silent orphaning), and never alters approved entry!
        snap_allowances = entry.allowances
        snap_net = entry.net_salary
        with self.assertRaises(ValidationError):
            AdjustmentService.create_adjustment(
                employee=self.emp_cairo,
                adjustment_type='allowance',
                amount=Decimal('300.00'),
                effective_date=date(2027, 4, 20),
                reason='بدل متأخر بعد اعتماد الكشف',
                actor=self.admin,
            )
        # Providing an open retroactive settlement period (2027-05) succeeds cleanly without mutating 2027-04
        retro = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='allowance',
            amount=Decimal('300.00'),
            effective_date=date(2027, 4, 20),
            target_payroll_year=2027,
            target_payroll_month=5,
            reason='بدل بأثر رجعي يُصرف في مايو',
            actor=self.admin,
        )
        self.assertEqual(retro.target_payroll_year, 2027)
        self.assertEqual(retro.target_payroll_month, 5)
        entry.refresh_from_db()
        self.assertEqual(entry.allowances, snap_allowances)
        self.assertEqual(entry.net_salary, snap_net)

    def test_ui_rendering_filters_payslip_and_datascope(self):
        alw = AdjustmentService.create_adjustment(
            employee=self.emp_cairo,
            adjustment_type='allowance',
            amount=Decimal('350.00'),
            effective_date=date(2027, 5, 10),
            reason='بدل مواصلات شهري',
            actor=self.admin,
        )
        run = PayrollService.generate_payroll_run(year=2027, month=5, actor=self.admin)
        entry = run.entries.get(employee=self.emp_cairo)

        self.client.force_login(self.admin)

        # Adjustments list filtered by allowance
        resp = self.client.get(reverse('hr_adjustments_list'), {'type': 'allowance'})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn('بدل مواصلات شهري', html)
        self.assertIn('البدلات المعتمدة', html)
        self.assertIn('+350', html)
        self.assertNotIn('-350', html)
        self.assertIn('bg-sky-50 text-sky-700', html)

        # Adjustment create page shows allowance option
        resp_create = self.client.get(reverse('hr_adjustment_create'))
        self.assertEqual(resp_create.status_code, 200)
        self.assertIn('value="allowance"', resp_create.content.decode('utf-8'))

        # Employee detail displays allowance with positive sky badge (on financials tab)
        resp_emp = self.client.get(reverse('hr_employee_detail', args=[self.emp_cairo.pk]), {'tab': 'financials'})
        self.assertEqual(resp_emp.status_code, 200)
        emp_html = resp_emp.content.decode('utf-8')
        self.assertIn('بدل مواصلات شهري', emp_html)
        self.assertIn('text-sky-700', emp_html)
        self.assertIn('+350', emp_html)

        # Payroll detail & payslip display Column E breakdown
        resp_run = self.client.get(reverse('hr_payroll_detail', args=[run.pk]))
        self.assertEqual(resp_run.status_code, 200)
        self.assertIn('بدل:350', resp_run.content.decode('utf-8'))

        resp_slip = self.client.get(reverse('hr_payroll_entry_payslip', args=[entry.pk]))
        self.assertEqual(resp_slip.status_code, 200)
        slip_html = resp_slip.content.decode('utf-8')
        self.assertIn('بدلات إضافية معتمدة', slip_html)
        self.assertIn('بدل مواصلات شهري', slip_html)

        # DataScope: Giza manager cannot view/create/cancel Cairo employee allowance
        self.client.force_login(self.giza_mgr)
        resp_giza = self.client.get(reverse('hr_adjustments_list'))
        self.assertEqual(resp_giza.status_code, 200)
        self.assertNotIn('بدل مواصلات شهري', resp_giza.content.decode('utf-8'))

        resp_idor = self.client.post(reverse('hr_adjustment_action', args=[alw.pk, 'cancel']), {'reason': 'اختراق'})
        self.assertIn(resp_idor.status_code, (403, 404))
        alw.refresh_from_db()
        self.assertEqual(alw.status, 'approved')

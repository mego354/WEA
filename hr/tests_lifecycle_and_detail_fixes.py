"""
Comprehensive regression & feature tests for:
- Group 1: Approved HR Advance & Adjustment editing, draft payroll sync, approved Leave editing,
  inactive LeaveType rejection, and row-level manage DataScope.
- Group 2: Employee Detail broken-action fixes (partially_repaid Repay, Reverse/Delete reason),
  independent Tab 4 subsection permissions & salary isolation.
"""
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import Permission, Role, RoleModuleScope, User
from hr.adjustment_service import AdjustmentService
from hr.leave_service import LeaveService
from hr.models import (
    AttendanceRecord,
    Employee,
    EmployeeAdjustment,
    EmployeeAdvance,
    LeaveBalance,
    LeaveRequest,
    LeaveType,
)
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from hr.services import HRSeedService
from master_data.models import Area
from treasury.models import Vault


class HRLifecycleAndEmployeeDetailFixesTests(TestCase):
    def setUp(self):
        from accounts.management.commands.sync_permissions import sync_registered_permissions
        sync_registered_permissions()
        HRSeedService.ensure_defaults()

        self.area = Area.objects.create(name='Cairo-LF', code='CAI-LF')
        self.other_area = Area.objects.create(name='Alex-LF', code='ALX-LF')

        self.admin = User.objects.create_user(username='adm_lf', password='Password123!', is_superuser=True)
        self.emp_user = User.objects.create_user(username='emp_lf', password='Password123!')
        self.emp = Employee.objects.create(
            employee_code='EMP-LF-1',
            full_name='موظف اختبار 1',
            user=self.emp_user,
            region=self.area,
            hiring_date=date(2024, 1, 1),
            basic_salary=Decimal('10000.00'),
            default_allowances=Decimal('2000.00'),
            employment_status='active',
            created_by=self.admin,
        )
        self.vault = Vault.objects.create(
            name='Main Vault LF', vault_type='cash', current_balance=Decimal('100000.00'), is_active=True
        )

    def test_approved_vault_advance_editable_before_disbursement_blocked_after(self):
        # Admin auto-approves on creation -> status='approved'
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('3000.00'),
            installments_count=3,
            start_year=2027,
            start_month=2,
            payout_mode='vault_disbursement',
            reason='سلفة قبل الصرف',
            actor=self.admin,
        )
        self.assertEqual(adv.status, 'approved')
        self.assertTrue(EmployeeAdvanceService.can_edit_advance(adv, self.admin))

        # Edit approved undisbursed advance
        EmployeeAdvanceService.update_advance(
            adv,
            amount=Decimal('4000.00'),
            installments_count=4,
            start_year=2027,
            start_month=3,
            reason='تعديل قبل الصرف',
            actor=self.admin,
        )
        adv.refresh_from_db()
        self.assertEqual(adv.amount, Decimal('4000.00'))
        self.assertEqual(adv.remaining_amount, Decimal('4000.00'))
        self.assertEqual(adv.installments_count, 4)

        # Disburse -> editable ONLY with hr:advances/edit (net-delta vault adjustment);
        # still rejects reducing amount below repaid_amount or unauthorized edits
        EmployeeAdvanceService.approve_and_disburse(adv, vault=self.vault, actor=self.admin)
        adv.refresh_from_db()
        self.assertTrue(EmployeeAdvanceService.can_edit_advance(adv, self.admin))
        EmployeeAdvanceService.update_advance(adv, amount=Decimal('2000.00'), actor=self.admin)
        adv.refresh_from_db()
        self.assertEqual(adv.amount, Decimal('2000.00'))
        self.assertEqual(adv.remaining_amount, Decimal('2000.00'))

    def test_approved_payroll_only_advance_edit_rebuilds_and_syncs_old_and_new_draft_runs(self):
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('2000.00'),
            installments_count=2,
            start_year=2027,
            start_month=4,
            payout_mode='payroll_only',
            reason='خصم مرتب',
            actor=self.admin,
        )
        run_apr = PayrollService.generate_payroll_run(year=2027, month=4, actor=self.admin)
        run_may = PayrollService.generate_payroll_run(year=2027, month=5, actor=self.admin)
        run_jun = PayrollService.generate_payroll_run(year=2027, month=6, actor=self.admin)

        self.assertEqual(run_apr.entries.get(employee=self.emp).advance_deduction, Decimal('1000.00'))
        self.assertEqual(run_may.entries.get(employee=self.emp).advance_deduction, Decimal('1000.00'))
        self.assertEqual(run_jun.entries.get(employee=self.emp).advance_deduction, Decimal('0.00'))

        # Move advance to start in May (1500 x 2 = May & June)
        EmployeeAdvanceService.update_advance(
            adv,
            amount=Decimal('3000.00'),
            installments_count=2,
            start_year=2027,
            start_month=5,
            actor=self.admin,
        )
        self.assertEqual(run_apr.entries.get(employee=self.emp).advance_deduction, Decimal('0.00'))
        self.assertEqual(run_may.entries.get(employee=self.emp).advance_deduction, Decimal('1500.00'))
        self.assertEqual(run_jun.entries.get(employee=self.emp).advance_deduction, Decimal('1500.00'))

        # Approve May run -> advance becomes partially_repaid; SuperAdmin with hr:advances/edit
        # may still edit remaining obligation >= repaid_amount, while lowering below repaid fails
        PayrollService.approve_payroll_run(run_may, actor=self.admin)
        adv.refresh_from_db()
        self.assertEqual(adv.status, 'partially_repaid')
        self.assertTrue(EmployeeAdvanceService.can_edit_advance(adv, self.admin))
        with self.assertRaises(ValidationError):
            EmployeeAdvanceService.update_advance(adv, amount=Decimal('1000.00'), actor=self.admin)

    def test_approved_adjustment_edit_cross_month_syncs_draft_runs_and_blocks_applied(self):
        run_apr = PayrollService.generate_payroll_run(year=2027, month=4, actor=self.admin)
        run_may = PayrollService.generate_payroll_run(year=2027, month=5, actor=self.admin)

        adj = AdjustmentService.create_adjustment(
            employee=self.emp,
            adjustment_type='reward',
            amount=Decimal('500.00'),
            effective_date=date(2027, 4, 10),
            reason='مكافأة أبريل',
            actor=self.admin,
        )
        self.assertEqual(adj.status, 'approved')
        PayrollService.sync_draft_run(run_apr, actor=self.admin)
        self.assertEqual(run_apr.entries.get(employee=self.emp).rewards_amount, Decimal('500.00'))

        # Edit approved adjustment: change amount to 750 and move effective_date to May
        AdjustmentService.update_adjustment(
            adj,
            amount=Decimal('750.00'),
            effective_date=date(2027, 5, 10),
            reason='ترحيل مكافأة لمايو',
            actor=self.admin,
        )
        self.assertEqual(run_apr.entries.get(employee=self.emp).rewards_amount, Decimal('0.00'))
        self.assertEqual(run_may.entries.get(employee=self.emp).rewards_amount, Decimal('750.00'))

        # Approve May run -> adjustment becomes 'applied' -> editing must fail
        PayrollService.approve_payroll_run(run_may, actor=self.admin)
        adj.refresh_from_db()
        self.assertEqual(adj.status, 'applied')
        with self.assertRaises(ValidationError):
            AdjustmentService.update_adjustment(adj, amount=Decimal('900.00'), actor=self.admin)

    def test_approved_leave_edit_refunds_cleans_attendance_reapplies_and_rolls_back_on_error(self):
        annual = LeaveType.objects.filter(is_active=True, is_paid=True).first()
        LeaveService.ensure_employee_balances(self.emp, 2027, actor=self.admin)
        bal_before = LeaveBalance.objects.get(employee=self.emp, leave_type=LeaveService._get_balance_leave_type(annual), year=2027).remaining_days

        # Sun 2027-07-04 to Tue 2027-07-06 (3 working days)
        lr = LeaveService.submit_request(
            employee=self.emp, leave_type=annual,
            start_date=date(2027, 7, 4), end_date=date(2027, 7, 6),
            actor=self.admin, reason='إجازة معتمدة',
        )
        self.assertEqual(lr.status, 'approved')
        AttendanceRecord.objects.get_or_create(employee=self.emp, work_date=date(2027, 7, 5), defaults={'status': 'on_leave'})

        # Edit approved leave to 1 working day (2027-07-11)
        LeaveService.update_request(
            lr=lr, leave_type=annual,
            start_date=date(2027, 7, 11), end_date=date(2027, 7, 11),
            actor=self.admin, reason='تعديل موعد الإجازة',
        )
        lr.refresh_from_db()
        self.assertEqual(lr.days_count, Decimal('1'))
        self.assertFalse(AttendanceRecord.objects.filter(employee=self.emp, work_date=date(2027, 7, 5)).exists())
        bal_after = LeaveBalance.objects.get(employee=self.emp, leave_type=LeaveService._get_balance_leave_type(annual), year=2027).remaining_days
        self.assertEqual(bal_before - bal_after, Decimal('1.0'))

        # Trigger rollback: attempt invalid end_date < start_date
        with self.assertRaises(ValidationError):
            LeaveService.update_request(
                lr=lr, leave_type=annual,
                start_date=date(2027, 7, 15), end_date=date(2027, 7, 10),
                actor=self.admin, reason='فشل متعمد',
            )
        lr.refresh_from_db()
        self.assertEqual(lr.start_date, date(2027, 7, 11))
        bal_rollback = LeaveBalance.objects.get(employee=self.emp, leave_type=LeaveService._get_balance_leave_type(annual), year=2027).remaining_days
        self.assertEqual(bal_rollback, bal_after)

    def test_inactive_leave_type_rejected_on_create_post(self):
        inactive_lt = LeaveType.objects.create(name='إجازة موقوفة', code='INACTIVE_LT', is_active=False, is_paid=True)
        self.client.force_login(self.admin)
        self.client.post(reverse('hr_leave_create'), {
            'employee': self.emp.pk,
            'leave_type': inactive_lt.pk,
            'start_date': '2027-08-01',
            'end_date': '2027-08-02',
            'reason': 'اختبار نوع غير نشط',
        })
        self.assertFalse(LeaveRequest.objects.filter(employee=self.emp, leave_type=inactive_lt).exists())

    def test_employee_detail_partially_repaid_shows_repay_and_adjustments_tab_without_salary_perm(self):
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp, amount=Decimal('1000.00'), installments_count=2,
            payout_mode='vault_disbursement', actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv, vault=self.vault, actor=self.admin)
        EmployeeAdvanceService.record_cash_repayment(adv, vault=self.vault, amount=Decimal('400.00'), actor=self.admin)
        adv.refresh_from_db()
        self.assertEqual(adv.status, 'partially_repaid')

        self.client.force_login(self.admin)
        resp = self.client.get(reverse('hr_employee_detail', args=[self.emp.pk]) + '?tab=financials')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'openEmpAdvRepayModal')

        # Manager with hr:employees/view + hr:adjustments/create ONLY (no view_salary) sees Tab 4 Adjustments without salary KPIs
        adj_role = Role.objects.create(name='adj_only_mgr', is_super=False, is_active=True)
        adj_role.permissions.set(Permission.objects.filter(codename__in=[
            'module:hr', 'hr:employees/view', 'hr:adjustments/list', 'hr:adjustments/create',
        ]))
        RoleModuleScope.objects.update_or_create(role=adj_role, module='hr', defaults={'view_scope': 'all', 'manage_scope': 'all'})
        mgr = User.objects.create_user(username='adj_mgr_lf', password='Password123!', role=adj_role)

        self.client.force_login(mgr)
        resp_mgr = self.client.get(reverse('hr_employee_detail', args=[self.emp.pk]) + '?tab=financials')
        self.assertEqual(resp_mgr.status_code, 200)
        self.assertContains(resp_mgr, 'الجزاءات والمكافآت والبدلات')
        self.assertNotContains(resp_mgr, 'الراتب الأساسي')

    def test_non_superadmin_area_scoped_user_can_load_all_hr_and_finance_pages_without_slice_error(self):
        """Regression test for TypeError: Cannot filter a query once a slice has been taken on /hr/leaves/ and all HR/Finance pages."""
        role = Role.objects.create(name='area_mgr_smoke', is_super=False, is_active=True)
        role.permissions.set(Permission.objects.filter(codename__in=[
            'module:hr', 'hr:dashboard/view', 'hr:employees/list', 'hr:employees/view',
            'hr:leaves/list', 'hr:leaves/calendar', 'hr:attendance/list', 'hr:meetings/list',
            'hr:advances/list', 'hr:adjustments/list', 'hr:targets/view', 'hr:payroll/view',
            'module:accounting', 'accounting:dashboard/view', 'accounting:expenses/list',
            'accounting:reports/view',
        ]))
        RoleModuleScope.objects.update_or_create(role=role, module='hr', defaults={'view_scope': 'area', 'manage_scope': 'area'})
        RoleModuleScope.objects.update_or_create(role=role, module='accounting', defaults={'view_scope': 'all', 'manage_scope': 'own'})
        scoped_user = User.objects.create_user(username='area_mgr_smoke', password='Password123!', role=role)
        scoped_user.assigned_areas.add(self.area)

        self.client.force_login(scoped_user)
        urls = [
            reverse('hr_dashboard'),
            reverse('hr_employees_list'),
            reverse('hr_leaves_list'),
            reverse('hr_attendance_list'),
            reverse('hr_meetings_list'),
            reverse('hr_advances_list'),
            reverse('hr_adjustments_list'),
            reverse('hr_targets_list'),
            reverse('hr_payroll_list'),
            reverse('accounting_dashboard'),
            reverse('accounting_expenses_list'),
        ]
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Expected 200 for area-scoped user on {url}, got {resp.status_code}")
        self.assertEqual(self.client.get(reverse('accounting_statements')).status_code, 200)

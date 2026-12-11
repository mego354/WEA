from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from accounting.posting_service import AccountingSeedService
from hr.attendance_service import AttendanceService
from hr.leave_service import LeaveService
from hr.models import (
    Administration,
    Department,
    Employee,
    EmployeeAdvance,
    JobTitle,
    LeaveBalance,
    LeaveType,
    PayrollEntry,
)
from hr.payroll_service import EmployeeAdvanceService, EndOfServiceService, PayrollService
from hr.services import EmployeeService, HRSeedService
from master_data.models import Area
from treasury.models import Vault


class HRAuditRemediationTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()

        self.super_role = Role.objects.get(name='superadmin')
        self.rep_role = Role.objects.get(name='rep')
        self.admin = User.objects.create_user(
            username='hr_aud_admin', password='Password123!', name='HR Admin',
            role=self.super_role, is_superuser=True, is_staff=True,
        )
        self.rep_user = User.objects.create_user(
            username='hr_aud_rep', password='Password123!', name='HR Rep',
            role=self.rep_role,
        )
        self.area = Area.objects.create(name='القاهرة', code='CAI-HR')
        self.adm = Administration.objects.create(name='المبيعات', code='SAL')
        self.dept = Department.objects.create(name='الدعاية الطبية', code='MED', administration=self.adm)
        self.job = JobTitle.objects.create(title='مندوب دعاية طبية', title_en='Medical Rep')

        self.emp = EmployeeService.create_employee(
            actor=self.admin,
            full_name='أحمد محمد',
            user=self.rep_user,
            administration=self.adm,
            department=self.dept,
            job_title=self.job,
            region=self.area,
            hiring_date=date(2026, 1, 1),
            basic_salary=Decimal('9000.00'),
            default_allowances=Decimal('1000.00'),
        )
        self.company_vault = Vault.objects.create(
            serial_num=950, name='الخزنة الرئيسية HR', vault_type='cash',
            current_balance=Decimal('100000.00'), is_active=True,
        )
        self.rep_vault = Vault.objects.create(
            serial_num=951, name='عهدة أحمد', vault_type='cash',
            assigned_user=self.rep_user, is_rep_vault=True,
            current_balance=Decimal('2500.00'), is_active=True,
        )
        self.client = Client()

    def test_aud008_leave_carryover_prevents_double_carryover_and_invalid_year(self):
        """AUD-008: Carryover must deduct from source year and reject to_year <= from_year."""
        annual = LeaveType.objects.get(code='annual')
        LeaveService.ensure_employee_balances(self.emp, 2026)
        with self.assertRaises(ValidationError):
            LeaveService.approve_carryover(
                employee=self.emp, leave_type=annual,
                from_year=2026, to_year=2026, days=Decimal('5.0'), actor=self.admin,
            )
        LeaveService.approve_carryover(
            employee=self.emp, leave_type=annual,
            from_year=2026, to_year=2027, days=Decimal('15.0'), actor=self.admin,
        )
        # Source year remaining is now 21 - 15 = 6; trying to carry over another 10 must fail
        with self.assertRaises(ValidationError):
            LeaveService.approve_carryover(
                employee=self.emp, leave_type=annual,
                from_year=2026, to_year=2027, days=Decimal('10.0'), actor=self.admin,
            )

    def test_aud007_cross_month_unpaid_leave_not_double_deducted(self):
        """AUD-007: Unpaid leave spanning Jan 28 -> Feb 2 must only deduct Jan working days in Jan payroll."""
        unpaid = LeaveType.objects.get(code='unpaid')
        # 2026-01-28 (Wed), 2026-01-29 (Thu), [Jan 30 Fri, Jan 31 Sat], 2026-02-01 (Sun), 2026-02-02 (Mon) -> 2 days in Jan, 2 in Feb
        lr = LeaveService.submit_request(
            employee=self.emp, leave_type=unpaid,
            start_date=date(2026, 1, 28), end_date=date(2026, 2, 2),
            actor=self.admin, reason='ظروف شخصية',
        )
        LeaveService.approve_request(lr, self.admin)
        run_jan = PayrollService.generate_payroll_run(year=2026, month=1, actor=self.admin)
        entry_jan = run_jan.entries.get(employee=self.emp)
        self.assertEqual(entry_jan.unpaid_leave_days, Decimal('2.0'))

    def test_aud006_eos_settlement_updates_advance_and_rep_custody_subledgers(self):
        """AUD-006: EOS advance_recovery & custody_recovery must atomically update EmployeeAdvance and rep Vault."""
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp, amount=Decimal('1000.00'), installments_count=2,
            start_year=2026, start_month=12, actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv, vault=self.company_vault, actor=self.admin)

        eos = EndOfServiceService.create_and_pay_settlement(
            employee=self.emp,
            prorated_salary=Decimal('5000.00'),
            advance_recovery=Decimal('1000.00'),
            custody_recovery=Decimal('500.00'),
            vault=self.company_vault,
            actor=self.admin,
        )
        adv.refresh_from_db()
        self.rep_vault.refresh_from_db()
        self.assertEqual(adv.remaining_amount, Decimal('0.00'))
        self.assertEqual(adv.status, 'repaid')
        self.assertEqual(self.rep_vault.current_balance, Decimal('2000.00'))
        self.assertEqual(eos.net_settlement, Decimal('3500.00'))

    def test_aud009_owner_can_cancel_own_pending_leave_via_ui(self):
        """AUD-009: Employee with leave-create/self-service (and NO hr:leaves/approve) can cancel own pending leave."""
        from accounts.models import Permission
        perms = Permission.objects.filter(codename__in=['module:hr', 'hr:self_service/view', 'hr:leaves/create'])
        self.rep_role.permissions.add(*perms)
        annual = LeaveType.objects.get(code='annual')
        lr = LeaveService.submit_request(
            employee=self.emp, leave_type=annual,
            start_date=date(2026, 12, 13), end_date=date(2026, 12, 14),
            actor=self.rep_user, reason='إجازة',
        )
        self.client.force_login(self.rep_user)
        resp = self.client.post(reverse('hr_leave_action', args=[lr.pk, 'cancel']))
        self.assertEqual(resp.status_code, 302)
        lr.refresh_from_db()
        self.assertEqual(lr.status, 'cancelled')

    def test_aud004_payroll_disburse_entry_blocks_unauthorized_user(self):
        """AUD-004: Rep must be denied 403 on payroll_disburse_entry."""
        run = PayrollService.generate_payroll_run(year=2026, month=11, actor=self.admin)
        PayrollService.approve_payroll_run(run, actor=self.admin)
        entry = run.entries.get(employee=self.emp)

        self.client.force_login(self.rep_user)
        resp = self.client.post(
            reverse('hr_payroll_disburse_entry', args=[entry.pk]),
            {'vault': self.company_vault.pk, 'amount': '100.00'},
        )
        self.assertEqual(resp.status_code, 403)

    def test_aud011_aud012_hr_templates_render_real_fields_and_new_routes_work(self):
        """AUD-011 & AUD-012: Verify job_title.title, clearance alert, payroll fields, sick leave input, edit/export/correct routes."""
        self.client.force_login(self.admin)

        # 1. Directory renders JobTitle.title and export works
        r_list = self.client.get(reverse('hr_employees_list'))
        self.assertEqual(r_list.status_code, 200)
        self.assertContains(r_list, 'مندوب دعاية طبية')
        r_exp = self.client.get(reverse('hr_employees_export'))
        self.assertEqual(r_exp.status_code, 200)
        self.assertIn('WEA_Employees_', r_exp['Content-Disposition'])

        # 2. Employee Detail renders JobTitle.title, edit link, and clearance alert (rep_vault has 2500)
        r_det = self.client.get(reverse('hr_employee_detail', args=[self.emp.pk]))
        self.assertEqual(r_det.status_code, 200)
        self.assertContains(r_det, 'مندوب دعاية طبية')
        self.assertContains(r_det, 'تنبيه إخلاء الطرف')
        self.assertContains(r_det, reverse('hr_employee_edit', args=[self.emp.pk]))

        # 3. Employee Edit works
        r_edit = self.client.post(reverse('hr_employee_edit', args=[self.emp.pk]), {
            'full_name': 'أحمد محمد المعدل',
            'marital_status': 'married',
            'hiring_date': '2026-01-01',
            'payout_method': 'instapay',
            'basic_salary': '9500.00',
            'default_allowances': '1000.00',
            'salary_reason': 'زيادة سنوية',
        })
        self.assertEqual(r_edit.status_code, 302)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.full_name, 'أحمد محمد المعدل')
        self.assertEqual(self.emp.basic_salary, Decimal('9500.00'))

        # 4. Leaves list has attachment file input
        r_leaves = self.client.get(reverse('hr_leaves_list'))
        self.assertEqual(r_leaves.status_code, 200)
        self.assertContains(r_leaves, 'name="attachment"')

        # 5. Attendance list + manual correction route
        rec = AttendanceService.check_in(employee=self.emp, actor=self.rep_user, work_date=date(2026, 12, 10))
        r_corr = self.client.post(reverse('hr_attendance_correct', args=[rec.pk]), {
            'check_in_time': '09:05',
            'check_out_time': '17:00',
            'reason': 'نسيان البصمة',
        })
        self.assertEqual(r_corr.status_code, 302)
        rec.refresh_from_db()
        self.assertTrue(rec.is_manual_correction)

        # 6. Payroll entry edit + detail renders gross_earnings, overtime, incentives_bonuses
        run = PayrollService.generate_payroll_run(year=2026, month=10, actor=self.admin)
        entry = run.entries.get(employee=self.emp)
        r_upd = self.client.post(reverse('hr_payroll_entry_update', args=[entry.pk]), {
            'overtime': '350.00',
            'incentives_bonuses': '500.00',
        })
        self.assertEqual(r_upd.status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.overtime, Decimal('350.00'))
        self.assertEqual(entry.incentives_bonuses, Decimal('500.00'))
        self.assertEqual(entry.gross_earnings, Decimal('11350.00'))
        r_pay = self.client.get(reverse('hr_payroll_detail', args=[run.pk]))
        self.assertEqual(r_pay.status_code, 200)
        self.assertContains(r_pay, '350')
        self.assertContains(r_pay, '500')
        self.assertContains(r_pay, '11350')

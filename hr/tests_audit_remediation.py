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
        if lr.status == 'pending':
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
        r_leaves_create = self.client.get(reverse('hr_leave_create'))
        self.assertEqual(r_leaves_create.status_code, 200)
        self.assertContains(r_leaves_create, 'name="attachment"')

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
        # Use a period on/after the salary raise effective_date (today) so historical salary resolution reflects 9500.00
        run = PayrollService.generate_payroll_run(year=2027, month=1, actor=self.admin)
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

    def test_regional_manager_datascope_excludes_hq_ceo_and_accountant(self):
        """P1 Security Fix: AREA manager must NOT see CEO/superadmin or HQ accountant via user.assigned_areas."""
        from accounts.permissions import get_scoped_queryset
        from accounts.models import RoleModuleScope

        mgr_role = Role.objects.get(name='manager')
        acc_role = Role.objects.get(name='accountant')
        RoleModuleScope.objects.update_or_create(
            role=mgr_role, module='hr', defaults={'view_scope': 'area', 'manage_scope': 'area'}
        )
        other_area = Area.objects.create(name='الجيزة', code='GIZ-HR')

        # Admin (CEO) has both areas assigned, region=None (HQ)
        self.admin.assigned_areas.add(self.area, other_area)
        ceo_emp = EmployeeService.create_employee(
            actor=self.admin, full_name='الرئيس التنفيذي', user=self.admin,
            basic_salary=Decimal('30000.00'), region=None, brick=None,
        )
        acc_user = User.objects.create_user(
            username='hr_hq_acc', password='Password123!', name='HQ Accountant', role=acc_role,
        )
        acc_user.assigned_areas.add(self.area, other_area)
        acc_emp = EmployeeService.create_employee(
            actor=self.admin, full_name='المحاسب العام', user=acc_user,
            basic_salary=Decimal('6000.00'), region=None, brick=None,
        )

        mgr_user = User.objects.create_user(
            username='hr_cairo_mgr', password='Password123!', name='Cairo Manager', role=mgr_role,
        )
        mgr_user.assigned_areas.add(self.area)
        mgr_emp = EmployeeService.create_employee(
            actor=self.admin, full_name='مدير القاهرة', user=mgr_user,
            basic_salary=Decimal('20000.00'), region=self.area,
        )

        scoped_ids = set(
            get_scoped_queryset(Employee.objects.all(), mgr_user, 'employee', 'view').values_list('id', flat=True)
        )
        self.assertIn(mgr_emp.pk, scoped_ids)
        self.assertIn(self.emp.pk, scoped_ids)  # self.emp is in self.area (Cairo)
        self.assertNotIn(ceo_emp.pk, scoped_ids)
        self.assertNotIn(acc_emp.pk, scoped_ids)

    def test_payslip_rbac_disbursement_reversal_carryover_attendance_export_and_advance_repay(self):
        """Verify payslip self-service + RBAC, disbursement reversal, carryover UI, attendance export/absent, advance cash repay."""
        from accounts.models import Permission

        # Grant self_service to rep_role and create peer rep
        self.rep_role.permissions.add(*Permission.objects.filter(codename__in=['module:hr', 'hr:self_service/view']))
        peer_user = User.objects.create_user(username='hr_peer_rep', password='Password123!', name='Peer', role=self.rep_role)

        run = PayrollService.generate_payroll_run(year=2026, month=9, actor=self.admin)
        PayrollService.approve_payroll_run(run, actor=self.admin)
        entry = run.entries.get(employee=self.emp)
        disb = PayrollService.disburse_entry(entry, vault=self.company_vault, amount=Decimal('1000.00'), actor=self.admin)

        # Own payslip -> 200; peer rep -> 403
        self.client.force_login(self.rep_user)
        self.assertEqual(self.client.get(reverse('hr_payroll_entry_payslip', args=[entry.pk])).status_code, 200)
        self.client.force_login(peer_user)
        self.assertEqual(self.client.get(reverse('hr_payroll_entry_payslip', args=[entry.pk])).status_code, 403)

        # Admin reverses disbursement -> paid_amount returns to 0
        self.client.force_login(self.admin)
        r_rev = self.client.post(reverse('hr_payroll_disbursement_reverse', args=[disb.pk]), {'reason': 'صرف بالخطأ'})
        self.assertEqual(r_rev.status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.paid_amount, Decimal('0.00'))

        # Leave carryover UI
        annual = LeaveType.objects.get(code='annual')
        LeaveService.ensure_employee_balances(self.emp, 2026)
        r_co = self.client.post(reverse('hr_leave_carryover'), {
            'employee': str(self.emp.pk), 'leave_type': str(annual.pk),
            'from_year': '2026', 'to_year': '2027', 'days': '5.0', 'notes': 'اعتماد سنوي',
        })
        self.assertEqual(r_co.status_code, 302)
        self.assertEqual(LeaveBalance.objects.get(employee=self.emp, leave_type=annual, year=2027).carried_over_days, Decimal('5.0'))

        # Mark absent + attendance Excel export
        r_abs = self.client.post(reverse('hr_attendance_mark_absent'), {
            'employee': str(self.emp.pk), 'work_date': '2026-12-08', 'notes': 'غياب بدون إذن',
        })
        self.assertEqual(r_abs.status_code, 302)
        r_aexp = self.client.get(reverse('hr_attendance_export') + f'?employee={self.emp.pk}')
        self.assertEqual(r_aexp.status_code, 200)
        self.assertIn('WEA_Attendance_', r_aexp['Content-Disposition'])

        # Advance cash repayment UI
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp, amount=Decimal('600.00'), installments_count=2, actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv, vault=self.company_vault, actor=self.admin)
        r_rep = self.client.post(reverse('hr_advance_repay', args=[adv.pk]), {
            'vault': str(self.company_vault.pk), 'amount': '600.00', 'notes': 'سداد كامل',
        })
        self.assertEqual(r_rep.status_code, 302)
        adv.refresh_from_db()
        self.assertEqual(adv.remaining_amount, Decimal('0.00'))

    def test_hr_bootstrap_employees_dry_run_apply_and_idempotency(self):
        """Verify PII-free hr_bootstrap_employees reads an external workbook, runs dry-run/apply idempotently."""
        import os
        import tempfile
        from io import StringIO
        import openpyxl
        from django.core.management import call_command
        from django.db.models import Sum

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'مرتبات 2027'
        ws.cell(6, 1, 1)
        ws.cell(6, 2, 'موظف تجريبي ١')
        ws.cell(6, 3, 'مندوب')
        ws.cell(6, 4, 10000)
        ws.cell(6, 5, 0)
        ws.cell(6, 9, 100)
        ws.cell(6, 10, 250)
        ws.cell(7, 1, 2)
        ws.cell(7, 2, 'موظف تجريبي ٢')
        ws.cell(7, 3, 'محاسب')
        ws.cell(7, 4, 15000)
        ws.cell(7, 5, 0)
        ws.cell(7, 9, 150)
        ws.cell(7, 10, 350)

        with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tf:
            wb_path = tf.name
        wb.save(wb_path)
        try:
            before_count = Employee.objects.count()
            out = StringIO()
            call_command('hr_bootstrap_employees', workbook=wb_path, stdout=out)
            self.assertEqual(Employee.objects.count(), before_count)
            self.assertIn('DRY-RUN COMPLETE', out.getvalue())

            out_apply = StringIO()
            call_command('hr_bootstrap_employees', workbook=wb_path, apply=True, confirm='IMPORT EMPLOYEES', stdout=out_apply)
            self.assertEqual(Employee.objects.count(), before_count + 2)
            self.assertTrue(Employee.objects.filter(full_name='موظف تجريبي ١', user__isnull=True).exists())

            # Re-run must be 100% idempotent
            call_command('hr_bootstrap_employees', workbook=wb_path, apply=True, confirm='IMPORT EMPLOYEES', stdout=StringIO())
            self.assertEqual(Employee.objects.count(), before_count + 2)

            wb_emps = Employee.objects.exclude(pk=self.emp.pk)
            agg = wb_emps.aggregate(b=Sum('basic_salary'), m=Sum('default_mobile_deduction'), i=Sum('default_insurance_deduction'))
            self.assertEqual(agg['b'], Decimal('25000.00'))
            self.assertEqual(agg['m'], Decimal('250.00'))
            self.assertEqual(agg['i'], Decimal('600.00'))
        finally:
            if os.path.exists(wb_path):
                os.unlink(wb_path)

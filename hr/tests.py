from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, User
from accounting.models import JournalEntryLine
from accounting.posting_service import AccountingSeedService
from hr.attendance_service import AttendanceService
from hr.leave_service import LeaveService
from hr.models import (
    Administration,
    AttendanceCorrectionLog,
    Department,
    Employee,
    EmployeeAdvance,
    EmployeeDocument,
    EmployeeSalaryHistory,
    EmployeeStatusHistory,
    JobTitle,
    LeaveBalance,
    LeaveType,
    PublicHoliday,
)
from hr.payroll_service import EmployeeAdvanceService, EndOfServiceService, PayrollService
from hr.services import EmployeeService, HRSeedService
from master_data.models import Area
from treasury.models import Vault


class HRPhases234ComprehensiveTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()

        self.sa_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_active': True},
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name='medical_rep',
            defaults={'display_name': 'مندوب دعاية طبية', 'is_rep': True, 'is_active': True},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='hr', defaults={'view_scope': 'own', 'manage_scope': 'own'}
        )

        self.admin_user = User.objects.create_user(
            username='hr_admin', password='Password123!', name='HR Admin',
            role=self.sa_role, is_superuser=True, is_staff=True,
        )
        self.rep_user = User.objects.create_user(
            username='hr_rep1', password='Password123!', name='Dina Ali',
            role=self.rep_role,
        )
        from accounting.models import AccountingSettings
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])
        self.area = Area.objects.create(name='بني سويف HR', code='HR-BSF', area_type='governorate')
        self.admin_org = Administration.objects.create(name='الإدارة التجارية', code='COMM')
        self.dept = Department.objects.create(name='الدعاية الطبية', code='MED', administration=self.admin_org)
        self.job = JobTitle.objects.create(job_family='دعاية', title='مندوب دعاية طبية', title_en='Medical Representative')

        self.bank_vault = Vault.objects.create(
            name='حساب ADIB مرتبات',
            vault_type='bank',
            bank_name='ADIB',
            account_number='100000633481',
            current_balance=Decimal('500000.00'),
            area=self.area,
        )
        self.rep_custody_vault = Vault.objects.create(
            name='خزنة عهدة د. دينا علي HR',
            vault_type='cash',
            is_rep_vault=True,
            assigned_user=self.rep_user,
            current_balance=Decimal('3360.00'),
            area=self.area,
        )

    def test_phase2_employee_profile_non_login_nid_salary_history_lifecycle_and_documents(self):
        # Employee WITHOUT login account (e.g. Sara Faisal)
        emp_no_login = EmployeeService.create_employee(
            actor=self.admin_user,
            full_name='سارة فيصل',
            full_name_en='Sara Faisal',
            national_id='29901011234567',
            administration=self.admin_org,
            department=self.dept,
            job_title=self.job,
            region=self.area,
            basic_salary=Decimal('3500.00'),
            user=None,
        )
        self.assertIsNone(emp_no_login.user)
        self.assertTrue(emp_no_login.employee_code.startswith('EMP-'))
        self.assertEqual(emp_no_login.masked_national_id, '**********4567')
        self.assertEqual(EmployeeSalaryHistory.objects.filter(employee=emp_no_login).count(), 1)

        # Duplicate Egyptian National ID rejected
        with self.assertRaises(ValidationError):
            EmployeeService.create_employee(
                actor=self.admin_user,
                full_name='موظف مكرر',
                national_id='29901011234567',
                basic_salary=Decimal('5000.00'),
            )

        # Salary edit records immutable history
        EmployeeService.update_employee(
            emp_no_login, actor=self.admin_user, can_edit_salary=True,
            basic_salary=Decimal('4000.00'), salary_reason='زيادة سنوية'
        )
        self.assertEqual(EmployeeSalaryHistory.objects.filter(employee=emp_no_login).count(), 2)

        # Document upload & versioned replacement (PDF magic bytes)
        pdf1 = SimpleUploadedFile('contract_v1.pdf', b'%PDF-1.4 sample content v1', content_type='application/pdf')
        doc1 = EmployeeService.upload_document(
            emp_no_login, uploaded_file=pdf1, document_type='employment_contract',
            title='عقد العمل 2027', actor=self.admin_user, expiry_date=date(2027, 12, 31)
        )
        pdf2 = SimpleUploadedFile('contract_v2.pdf', b'%PDF-1.4 sample content v2', content_type='application/pdf')
        doc2 = EmployeeService.upload_document(
            emp_no_login, uploaded_file=pdf2, document_type='employment_contract',
            title='عقد العمل المجدد', actor=self.admin_user, replace_document=doc1
        )
        doc1.refresh_from_db()
        self.assertFalse(doc1.is_current)
        self.assertEqual(doc1.replaced_by_id, doc2.pk)
        self.assertTrue(doc2.is_current)

        # Resignation requires reason & writes status history
        with self.assertRaises(ValidationError):
            EmployeeService.change_status(emp_no_login, new_status='resigned', actor=self.admin_user, reason='')
        EmployeeService.change_status(emp_no_login, new_status='resigned', actor=self.admin_user, reason='ظروف شخصية')
        emp_no_login.refresh_from_db()
        self.assertEqual(emp_no_login.employment_status, 'resigned')
        self.assertEqual(EmployeeStatusHistory.objects.filter(employee=emp_no_login).count(), 1)

    def test_phase3_leaves_weekends_holidays_carryover_self_approval_and_short_leave_status(self):
        emp = EmployeeService.create_employee(
            actor=self.admin_user, full_name='دينا علي', user=self.admin_user,
            region=self.area, basic_salary=Decimal('14000.00')
        )
        # Thursday Jan 7, 2027 is public holiday; Fri Jan 8 & Sat Jan 9 are weekends
        PublicHoliday.objects.create(name='عيد الميلاد', date=date(2027, 1, 7))
        # Range Jan 6 (Wed) to Jan 10 (Sun) -> Wed(1) + Thu(holiday=0) + Fri(wknd=0) + Sat(wknd=0) + Sun(1) = 2 working days
        days = LeaveService.calculate_working_days(date(2027, 1, 6), date(2027, 1, 10))
        self.assertEqual(days, Decimal('2'))

        lt_annual = LeaveType.objects.get(code='annual')
        lt_casual = LeaveType.objects.get(code='casual')
        self.assertNotEqual(lt_annual.pk, lt_casual.pk)  # Separate balances (Q4.2)

        lr = LeaveService.submit_request(
            employee=emp, leave_type=lt_annual,
            start_date=date(2027, 1, 6), end_date=date(2027, 1, 10),
            actor=self.admin_user, reason='إجازة عائلية'
        )
        # Approved Q4.4: Self-approval allowed when actor has hr:leaves/approve + DataScope
        # Auto-approved on submit when actor holds hr:leaves/approve in scope; approve_request if still pending
        if lr.status == 'pending':
            LeaveService.approve_request(lr, actor=self.admin_user, notes='موافقة')
        emp.refresh_from_db()
        # Approved Q5: Short leave keeps employment_status='active'
        self.assertEqual(emp.employment_status, 'active')
        self.assertTrue(lr.approval_logs.filter(action='approved', is_self_approval=True).exists())

        bal_2027 = LeaveBalance.objects.get(employee=emp, leave_type=lt_annual, year=2027)
        self.assertEqual(bal_2027.used_days, Decimal('2.0'))

        # Approved Q4.3: Manual HR carry-over approval
        bal_2028 = LeaveService.approve_carryover(
            employee=emp, leave_type=lt_annual, from_year=2027, to_year=2028,
            days=Decimal('5.0'), actor=self.admin_user
        )
        self.assertEqual(bal_2028.carried_over_days, Decimal('5.0'))

    def test_phase3_full_daily_attendance_checkin_checkout_late_overtime_and_correction(self):
        emp = EmployeeService.create_employee(
            actor=self.admin_user, full_name='أحمد عبد العظيم', region=self.area, basic_salary=Decimal('15000.00')
        )
        tz = timezone.get_current_timezone()
        d = date(2027, 1, 11)
        # Check-in at 09:30 (30 min late > 15 min grace)
        ci = timezone.make_aware(datetime(2027, 1, 11, 9, 30), tz)
        co = timezone.make_aware(datetime(2027, 1, 11, 18, 30), tz)  # 9h worked = 60 min overtime
        rec = AttendanceService.check_in(employee=emp, actor=self.admin_user, work_date=d, timestamp=ci)
        self.assertEqual(rec.status, 'late')
        self.assertEqual(rec.late_minutes, 30)

        # Duplicate check-in prevented
        with self.assertRaises(ValidationError):
            AttendanceService.check_in(employee=emp, actor=self.admin_user, work_date=d, timestamp=ci)

        rec = AttendanceService.check_out(employee=emp, actor=self.admin_user, work_date=d, timestamp=co)
        self.assertEqual(rec.worked_minutes, 540)
        self.assertEqual(rec.overtime_minutes, 60)

        # Manual correction writes immutable audit log
        AttendanceService.correct_attendance(rec, actor=self.admin_user, reason='مأمورية صباحية معتمدة', status='present')
        rec.refresh_from_db()
        self.assertTrue(rec.is_manual_correction)
        self.assertEqual(rec.status, 'present')
        self.assertEqual(AttendanceCorrectionLog.objects.filter(attendance=rec).count(), 1)

        summary = AttendanceService.get_monthly_summary(emp, 2027, 1)
        self.assertEqual(summary['present_days'], 1)
        self.assertEqual(summary['total_overtime_minutes'], 60)

    def test_phase4_payroll_q3_gross_accrual_advances_custody_offset_disbursement_and_reversal(self):
        emp = EmployeeService.create_employee(
            actor=self.admin_user,
            full_name='د. دينا علي',
            user=self.rep_user,
            region=self.area,
            basic_salary=Decimal('14000.00'),
            default_mobile_deduction=Decimal('150.00'),
            default_insurance_deduction=Decimal('250.00'),
            hiring_date=date(2026, 1, 1),
        )

        # 1. Disburse 2,000 EGP advance over 2 months (1,000/mo starting Jan 2027)
        adv = EmployeeAdvanceService.create_advance(
            employee=emp, amount=Decimal('2000.00'), installments_count=2,
            start_year=2027, start_month=1, advance_date=date(2027, 1, 5), actor=self.admin_user
        )
        EmployeeAdvanceService.approve_and_disburse(adv, vault=self.bank_vault, actor=self.admin_user, disburse_date=date(2027, 1, 5))
        self.bank_vault.refresh_from_db()
        self.assertEqual(self.bank_vault.current_balance, Decimal('498000.00'))

        # 2. Generate Jan 2027 Payroll Run (auto-pulls 1,000 EGP advance installment!)
        run = PayrollService.generate_payroll_run(year=2027, month=1, actor=self.admin_user)
        entry = run.entries.get(employee=emp)
        self.assertEqual(entry.basic_salary, Decimal('14000.00'))
        self.assertEqual(entry.advance_deduction, Decimal('1000.00'))

        # Apply 1,360 EGP Rep Collection Custody deduction (Col L) & 200 EGP penalty (Col K)
        PayrollService.update_payroll_entry(
            entry, actor=self.admin_user,
            collection_custody_deduction=Decimal('1360.00'),
            other_deductions=Decimal('200.00'),
        )
        entry.refresh_from_db()
        # Net = 14000 - (150 + 250 + 200 + 1360 + 1000) = 11040.00
        self.assertEqual(entry.net_salary, Decimal('11040.00'))

        # 3. Approve Payroll Run -> Q3 Gross Accrual GL + Rep Vault Offset + Advance Settlement!
        run = PayrollService.approve_payroll_run(run, actor=self.admin_user)
        self.rep_custody_vault.refresh_from_db()
        adv.refresh_from_db()
        # Rep vault reduced from 3360 to 2000 atomically!
        self.assertEqual(self.rep_custody_vault.current_balance, Decimal('2000.00'))
        # Advance reduced from 2000 to 1000!
        self.assertEqual(adv.remaining_amount, Decimal('1000.00'))
        self.assertEqual(adv.status, 'partially_repaid')

        # Verify Q3 GL lines: DR 6100 = 13800 (14000 - 200); CR 6200 = 150, CR 2210 = 250, CR 1130 = 1360, CR 1400 = 1000, CR 2200 = 11040
        je = run.accrual_journal_entry
        self.assertEqual(je.total_debit, Decimal('13800.00'))
        self.assertEqual(je.total_credit, Decimal('13800.00'))
        self.assertEqual(je.lines.get(account__code='6100').debit, Decimal('13800.00'))
        self.assertEqual(je.lines.get(account__code='2200').credit, Decimal('11040.00'))
        self.assertEqual(je.lines.get(account__code='1130').credit, Decimal('1360.00'))
        self.assertEqual(je.lines.get(account__code='1400').credit, Decimal('1000.00'))

        # 4. Partial & Full Disbursement
        d1 = PayrollService.disburse_entry(entry, vault=self.bank_vault, amount=Decimal('5000.00'), actor=self.admin_user, payment_date=date(2027, 1, 31))
        entry.refresh_from_db()
        self.assertEqual(entry.payment_status, 'partial')
        d2 = PayrollService.disburse_entry(entry, vault=self.bank_vault, amount=Decimal('6040.00'), actor=self.admin_user, payment_date=date(2027, 1, 31))
        entry.refresh_from_db()
        run.refresh_from_db()
        self.assertEqual(entry.payment_status, 'paid')
        self.assertEqual(run.status, 'paid')
        self.bank_vault.refresh_from_db()
        self.assertEqual(self.bank_vault.current_balance, Decimal('486960.00'))

        # 5. Reversing disbursements then reversing payroll run restores vaults & advances completely!
        PayrollService.reverse_disbursement(d1, actor=self.admin_user, reason='اختبار')
        PayrollService.reverse_disbursement(d2, actor=self.admin_user, reason='اختبار')
        PayrollService.reverse_payroll_run(run, actor=self.admin_user, reason='إعادة احتساب')
        self.rep_custody_vault.refresh_from_db()
        self.bank_vault.refresh_from_db()
        adv.refresh_from_db()
        self.assertEqual(self.rep_custody_vault.current_balance, Decimal('3360.00'))
        self.assertEqual(self.bank_vault.current_balance, Decimal('498000.00'))
        self.assertEqual(adv.remaining_amount, Decimal('2000.00'))

    def test_hr_datascope_prevents_rep_accessing_peer_employee(self):
        emp_self = EmployeeService.create_employee(
            actor=self.admin_user, full_name='دينا علي', user=self.rep_user, basic_salary=Decimal('14000.00')
        )
        emp_peer = EmployeeService.create_employee(
            actor=self.admin_user, full_name='زميل آخر', basic_salary=Decimal('15000.00')
        )
        from accounts.permissions import get_scoped_queryset
        visible = list(get_scoped_queryset(Employee.objects.all(), self.rep_user, 'employee', 'view'))
        self.assertEqual(visible, [emp_self])
        self.assertNotIn(emp_peer, visible)

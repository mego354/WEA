import io
from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
import fitz

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog, User
from hr.models import Administration, CompanyBranch, Department, Employee, EmployeeAdjustment, JobTitle, PayrollDisbursement, PayrollEntry, PayrollRun
from master_data.models import Area, CompanyProfile
from treasury.models import Vault


def _extract_pdf_text(pdf_bytes: bytes) -> tuple[str, int]:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        text = "\n".join(page.get_text("text") for page in doc)
        return text, len(doc)


class PayrollAndPayslipPdfTests(TestCase):
    """
    Comprehensive tests for unified ReportLab Payroll Run PDF (`/hr/payroll/<pk>/pdf/`),
    Individual Payslip PDF (`/hr/payroll/entry/<entry_id>/payslip/pdf/`), permissions reuse
    (Decision Q1-B), DataScope isolation, self-service rules, and `base.html` print shell fixes.
    """

    def setUp(self):
        CompanyProfile.objects.get_or_create(pk=1, defaults={'company_name': 'WEA Test Pharma'})

        self.cairo = Area.objects.create(name='القاهرة PDF', code='CAI-PPDF')
        self.giza = Area.objects.create(name='الجيزة PDF', code='GIZ-PPDF')
        self.admin_unit = Administration.objects.create(name='الإدارة التجارية', code='ADM-PDF')
        self.dept = Department.objects.create(name='المبيعات', code='SALES-PDF', administration=self.admin_unit)
        self.job = JobTitle.objects.create(title='مندوب طبي')
        self.branch_cairo = CompanyBranch.objects.create(
            name='فرع القاهرة', code='BR-CAI-PDF', area=self.cairo,
            latitude=Decimal('30.0444'), longitude=Decimal('31.2357'),
        )
        self.branch_giza = CompanyBranch.objects.create(
            name='فرع الجيزة', code='BR-GIZ-PDF', area=self.giza,
            latitude=Decimal('30.0131'), longitude=Decimal('31.2089'),
        )

        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True})
        self.area_mgr_role, _ = Role.objects.get_or_create(name='hr_area_pdf_mgr', defaults={'display_name': 'HR Area Mgr', 'is_super': False})
        self.view_only_role, _ = Role.objects.get_or_create(name='hr_view_no_export', defaults={'display_name': 'HR View Only', 'is_super': False})
        self.self_role, _ = Role.objects.get_or_create(name='emp_self_pdf', defaults={'display_name': 'Employee Self', 'is_super': False})

        mgr_perms = Permission.objects.filter(codename__in=[
            'module:hr', 'hr:payroll/view', 'hr:payroll/export', 'hr:employees/list', 'hr:employees/view',
        ])
        self.area_mgr_role.permissions.set(mgr_perms)
        RoleModuleScope.objects.update_or_create(
            role=self.area_mgr_role, module='hr', defaults={'view_scope': 'area', 'manage_scope': 'area'}
        )

        view_perms = Permission.objects.filter(codename__in=['module:hr', 'hr:payroll/view'])
        self.view_only_role.permissions.set(view_perms)
        RoleModuleScope.objects.update_or_create(
            role=self.view_only_role, module='hr', defaults={'view_scope': 'all', 'manage_scope': 'own'}
        )

        self_perms = Permission.objects.filter(codename__in=['module:hr', 'hr:self_service/view'])
        self.self_role.permissions.set(self_perms)
        RoleModuleScope.objects.update_or_create(
            role=self.self_role, module='hr', defaults={'view_scope': 'own', 'manage_scope': 'own'}
        )

        self.superadmin = User.objects.create_superuser(
            username='ppdf_super', email='ppdf_super@wea.com', password='TestPassword123!', role=self.super_role
        )
        self.cairo_mgr = User.objects.create_user(
            username='ppdf_cairo_mgr', email='ppdf_cairo_mgr@wea.com', password='TestPassword123!', role=self.area_mgr_role
        )
        self.cairo_mgr.assigned_areas.add(self.cairo)

        self.view_only_user = User.objects.create_user(
            username='ppdf_view_only', email='ppdf_view@wea.com', password='TestPassword123!', role=self.view_only_role
        )
        self.emp_user_cairo = User.objects.create_user(
            username='ppdf_emp_cairo', email='ppdf_ec@wea.com', password='TestPassword123!', role=self.self_role
        )
        self.emp_user_giza = User.objects.create_user(
            username='ppdf_emp_giza', email='ppdf_eg@wea.com', password='TestPassword123!', role=self.self_role
        )

        self.emp_cairo = Employee.objects.create(
            user=self.emp_user_cairo,
            employee_code='EMP-CAI-01',
            full_name='أحمد القاهري',
            department=self.dept,
            job_title=self.job,
            assigned_branch=self.branch_cairo,
            region=self.cairo,
            basic_salary=Decimal('5000.00'),
            default_allowances=Decimal('1000.00'),
            hiring_date=date(2025, 1, 1),
        )
        self.emp_giza = Employee.objects.create(
            user=self.emp_user_giza,
            employee_code='EMP-GIZ-01',
            full_name='محمود الجيزاوي',
            department=self.dept,
            job_title=self.job,
            assigned_branch=self.branch_giza,
            region=self.giza,
            basic_salary=Decimal('8000.00'),
            default_allowances=Decimal('2000.00'),
            hiring_date=date(2025, 1, 1),
        )

        self.vault = Vault.objects.create(
            name='خزنة الرواتب', vault_type='cash', current_balance=Decimal('50000.00')
        )

        self.run = PayrollRun.objects.create(
            run_code='PR-2027-01',
            year=2027,
            month=1,
            period_start=date(2027, 1, 1),
            period_end=date(2027, 1, 31),
            status='partially_paid',
            total_gross=Decimal('16000.00'),
            total_deductions=Decimal('1500.00'),
            total_net=Decimal('14500.00'),
            total_paid=Decimal('3000.00'),
            notes='ملاحظات كشف رواتب يناير',
            created_by=self.superadmin,
        )
        self.entry_cairo = PayrollEntry.objects.create(
            payroll_run=self.run,
            employee=self.emp_cairo,
            branch_snapshot=self.branch_cairo,
            basic_salary=Decimal('5000.00'),
            allowances=Decimal('1000.00'),
            fixed_allowances_amount=Decimal('1000.00'),
            gross_earnings=Decimal('6000.00'),
            mobile_deduction=Decimal('200.00'),
            insurance_deduction=Decimal('300.00'),
            total_deductions=Decimal('500.00'),
            net_salary=Decimal('5500.00'),
            paid_amount=Decimal('3000.00'),
            payment_status='partial',
            notes='ملاحظة الموظف القاهري',
        )
        self.entry_giza = PayrollEntry.objects.create(
            payroll_run=self.run,
            employee=self.emp_giza,
            branch_snapshot=self.branch_giza,
            basic_salary=Decimal('8000.00'),
            allowances=Decimal('2000.00'),
            fixed_allowances_amount=Decimal('2000.00'),
            gross_earnings=Decimal('10000.00'),
            other_deductions=Decimal('1000.00'),
            total_deductions=Decimal('1000.00'),
            net_salary=Decimal('9000.00'),
            paid_amount=Decimal('0.00'),
            payment_status='unpaid',
        )
        EmployeeAdjustment.objects.create(
            employee=self.emp_cairo,
            adjustment_type='reward',
            amount=Decimal('400.00'),
            effective_date=date(2027, 1, 15),
            reason='مكافأة أداء متميز',
            status='applied',
            payroll_entry=self.entry_cairo,
            created_by=self.superadmin,
        )
        PayrollDisbursement.objects.create(
            payroll_entry=self.entry_cairo,
            vault=self.vault,
            amount=Decimal('3000.00'),
            payment_date=date(2027, 1, 28),
            payment_method='cash',
            reference_number='DISB-001',
            created_by=self.superadmin,
        )

        # Draft run for self-service restriction test
        self.draft_run = PayrollRun.objects.create(
            run_code='PR-2027-02',
            year=2027,
            month=2,
            period_start=date(2027, 2, 1),
            period_end=date(2027, 2, 28),
            status='draft',
            total_gross=Decimal('6000.00'),
            total_net=Decimal('6000.00'),
            created_by=self.superadmin,
        )
        self.draft_entry_cairo = PayrollEntry.objects.create(
            payroll_run=self.draft_run,
            employee=self.emp_cairo,
            basic_salary=Decimal('5000.00'),
            allowances=Decimal('1000.00'),
            gross_earnings=Decimal('6000.00'),
            net_salary=Decimal('6000.00'),
        )

    def test_payroll_run_pdf_detailed_simple_inline_download_and_audit(self):
        self.client.force_login(self.superadmin)
        url = reverse('hr_payroll_pdf', args=[self.run.pk])

        # Detailed inline preview (default)
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/pdf')
        self.assertEqual(resp['X-Content-Type-Options'], 'nosniff')
        self.assertIn('inline;', resp['Content-Disposition'])
        self.assertTrue(resp.content.startswith(b'%PDF-'))
        self.assertIn(b'/Subtype /TrueType', resp.content)
        pdf_text, page_count = _extract_pdf_text(resp.content)
        self.assertGreaterEqual(page_count, 1)
        self.assertIn('PR-2027-01', pdf_text)
        self.assertIn('14,500.00', pdf_text)

        # Simple attachment download
        resp_dl = self.client.get(url, {'format': 'simple', 'download': '1', 'include_signatures': '1'})
        self.assertEqual(resp_dl.status_code, 200)
        self.assertIn('attachment;', resp_dl['Content-Disposition'])
        self.assertIn('simple.pdf', resp_dl['Content-Disposition'])
        self.assertTrue(resp_dl.content.startswith(b'%PDF-'))

        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='PDF_GENERATED', module='hr', record_id=str(self.run.pk)
            ).exists()
        )

    def test_payroll_run_pdf_permission_and_area_datascope_totals_isolation(self):
        url = reverse('hr_payroll_pdf', args=[self.run.pk])

        # User with hr:payroll/view but WITHOUT hr:payroll/export is rejected (Decision Q1-B)
        self.client.force_login(self.view_only_user)
        self.assertEqual(self.client.get(url).status_code, 403)

        # Area-scoped Cairo manager sees ONLY Cairo employee (5,500 net, 2,500 remaining) — NEVER Giza (9,000 / 14,500)
        self.client.force_login(self.cairo_mgr)
        resp = self.client.get(url, {'format': 'detailed'})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.content.startswith(b'%PDF-'))
        pdf_text, _ = _extract_pdf_text(resp.content)
        self.assertIn('EMP-CAI-01', pdf_text)
        self.assertIn('5,500.00', pdf_text)
        self.assertIn('2,500.00', pdf_text)
        self.assertNotIn('EMP-GIZ-01', pdf_text)
        self.assertNotIn('14,500.00', pdf_text)
        self.assertNotIn('9,000.00', pdf_text)

    def test_reversed_payroll_run_pdf_shows_zero_remaining(self):
        self.run.status = 'reversed'
        self.run.save(update_fields=['status'])
        self.client.force_login(self.superadmin)
        resp = self.client.get(reverse('hr_payroll_pdf', args=[self.run.pk]), {'format': 'simple'})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.content.startswith(b'%PDF-'))
        pdf_text, _ = _extract_pdf_text(resp.content)
        # Reversed run remaining is 0.00 (never 11,500.00)
        self.assertNotIn('11,500.00', pdf_text)
        self.assertIn('0.00', pdf_text)

    def test_payslip_pdf_dual_authorization_self_service_and_idor(self):
        cairo_url = reverse('hr_payroll_entry_payslip_pdf', args=[self.entry_cairo.pk])
        giza_url = reverse('hr_payroll_entry_payslip_pdf', args=[self.entry_giza.pk])
        draft_url = reverse('hr_payroll_entry_payslip_pdf', args=[self.draft_entry_cairo.pk])

        # 1. Employee self-service: own approved/partially_paid -> 200 PDF + audit
        self.client.force_login(self.emp_user_cairo)
        res_self = self.client.get(cairo_url)
        self.assertEqual(res_self.status_code, 200)
        self.assertEqual(res_self['Content-Type'], 'application/pdf')
        self.assertTrue(res_self.content.startswith(b'%PDF-'))
        self.assertIn(b'/Subtype /TrueType', res_self.content)
        pdf_text, _ = _extract_pdf_text(res_self.content)
        self.assertIn('EMP-CAI-01', pdf_text)
        self.assertIn('5,500.00', pdf_text)
        self.assertIn('3,000.00', pdf_text)
        self.assertIn('2,500.00', pdf_text)
        self.assertIn('DISB-001', pdf_text)

        # Direct download header
        res_dl = self.client.get(cairo_url, {'download': '1'})
        self.assertEqual(res_dl.status_code, 200)
        self.assertIn('attachment;', res_dl['Content-Disposition'])

        # 2. Employee self-service: own DRAFT payslip -> 403
        self.assertEqual(self.client.get(draft_url).status_code, 403)

        # 3. Employee self-service: ANOTHER employee's payslip (IDOR) -> 403
        self.assertEqual(self.client.get(giza_url).status_code, 403)

        # 4. HR view-only user (all scope, no hr:payroll/export) CAN print individual payslip (Decision Q1-B)
        self.client.force_login(self.view_only_user)
        self.assertEqual(self.client.get(giza_url).status_code, 200)

        # 5. Area-scoped Cairo manager: Cairo payslip -> 200, Giza payslip (IDOR) -> 403
        self.client.force_login(self.cairo_mgr)
        self.assertEqual(self.client.get(cairo_url).status_code, 200)
        self.assertEqual(self.client.get(giza_url).status_code, 403)

        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='PDF_GENERATED', module='hr', record_id=str(self.entry_cairo.pk)
            ).exists()
        )

    def test_payroll_ui_pdf_buttons_and_base_print_shell_fixes(self):
        self.client.force_login(self.superadmin)

        res_list = self.client.get(reverse('hr_payroll_list'))
        self.assertEqual(res_list.status_code, 200)
        self.assertContains(res_list, 'openPayrollPdfModal')

        res_detail = self.client.get(reverse('hr_payroll_detail', args=[self.run.pk]))
        self.assertEqual(res_detail.status_code, 200)
        self.assertContains(res_detail, 'openPayrollPdfModal')
        self.assertContains(res_detail, reverse('hr_payroll_entry_payslip_pdf', args=[self.entry_cairo.pk]))

        res_payslip = self.client.get(reverse('hr_payroll_entry_payslip', args=[self.entry_cairo.pk]))
        self.assertEqual(res_payslip.status_code, 200)
        self.assertContains(res_payslip, reverse('hr_payroll_entry_payslip_pdf', args=[self.entry_cairo.pk]))
        self.assertNotContains(res_payslip, 'window.print()')
        # Global base.html print shell protections
        self.assertContains(res_payslip, 'print:mr-0')
        self.assertContains(res_payslip, 'id="sidebar"')
        self.assertContains(res_payslip, 'print:hidden')

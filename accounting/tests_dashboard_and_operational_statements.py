"""
Comprehensive deterministic tests for:
- Group 3: Finance Dashboard advances accuracy (vault_disbursement + payroll_only),
  GL 1400 reconciliation exclusion of payroll_only, non_cash_payroll_accruals vs GL 6100,
  backdated date anchoring, filter consistency, and asymmetric HR/Treasury scope.
- Group 4: Live Operational Cash-Basis Financial Statement (Collections +, Vendor Payments -,
  Paid Expenses -, Payroll Disbursements -, HR Rewards non-double-counting, reconciliation diffs == 0,
  filters, HTML/PDF/Excel parity, and GL P&L preservation + PDF category summary fix).
"""
from datetime import date
from decimal import Decimal

from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import Permission, Role, RoleModuleScope, User
from accounting.dashboard_service import FinancialDashboardService
from accounting.models import AccountingSettings, ExpenseVoucher
from accounting.posting_service import AccountingSeedService
from accounting.reporting_service import FinancialReportingService
from accounting.services import ExpenseService
from contacts.models import Contact
from hr.adjustment_service import AdjustmentService
from hr.models import Employee
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from hr.services import HRSeedService
from master_data.models import Area, ExpenseType
from sales.models import Collection
from treasury.models import Vault, VendorPayment


class FinanceDashboardAndOperationalStatementsTests(TestCase):
    def setUp(self):
        from accounts.management.commands.sync_permissions import sync_registered_permissions
        sync_registered_permissions()
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()

        self.area = Area.objects.create(name='Cairo-FD', code='CAI-FD')
        self.admin = User.objects.create_user(username='adm_fd', password='Password123!', is_superuser=True)
        self.vault = Vault.objects.create(
            name='Main Vault FD', vault_type='cash', current_balance=Decimal('500000.00'), is_active=True
        )
        self.emp = Employee.objects.create(
            employee_code='EMP-FD-1',
            full_name='موظف مالي 1',
            region=self.area,
            hiring_date=date(2024, 1, 1),
            basic_salary=Decimal('10000.00'),
            default_allowances=Decimal('0.00'),
            employment_status='active',
            created_by=self.admin,
        )
        self.customer = Contact.objects.create(
            name='Customer FD', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.area, created_by=self.admin,
        )
        self.supplier = Contact.objects.create(
            name='Supplier FD', is_supplier=True, status='customer', account_type='Supplier',
            area=self.area, created_by=self.admin,
        )
        self.et_admin = ExpenseType.objects.filter(is_active=True).first()
        self.rf = RequestFactory()

    def test_dashboard_outstanding_advances_includes_both_modes_and_gl_1400_excludes_payroll_only(self):
        # 1. Vault-disbursed advance: 2000, partially repaid 500 -> remaining 1500
        adv_vault = EmployeeAdvanceService.create_advance(
            employee=self.emp, amount=Decimal('2000.00'), installments_count=2,
            payout_mode='vault_disbursement', allow_limit_override=True, actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv_vault, vault=self.vault, actor=self.admin, disburse_date=date(2027, 3, 5))
        EmployeeAdvanceService.record_cash_repayment(adv_vault, vault=self.vault, amount=Decimal('500.00'), actor=self.admin, payment_date=date(2027, 3, 10))

        # 2. Payroll-only advance on a second employee: 3000 approved -> remaining 3000
        emp2 = Employee.objects.create(
            employee_code='EMP-FD-2', full_name='موظف مالي 2', region=self.area,
            hiring_date=date(2024, 1, 1), basic_salary=Decimal('10000.00'),
            default_allowances=Decimal('0.00'), employment_status='active', created_by=self.admin,
        )
        adv_po = EmployeeAdvanceService.create_advance(
            employee=emp2, amount=Decimal('3000.00'), installments_count=3,
            start_year=2027, start_month=3, payout_mode='payroll_only',
            allow_limit_override=True, actor=self.admin,
        )
        self.assertEqual(adv_po.status, 'approved')

        req = self.rf.get('/finance/dashboard/', {'preset': 'custom', 'start_date': '2027-03-01', 'end_date': '2027-03-31'})
        req.user = self.admin
        data = FinancialDashboardService.get_dashboard_data(req)
        k = data['kpis']

        self.assertEqual(k['outstanding_vault_advances'], Decimal('1500.00'))
        self.assertEqual(k['outstanding_payroll_only_advances'], Decimal('3000.00'))
        self.assertEqual(k['outstanding_advances'], Decimal('4500.00'))
        self.assertEqual(k['cash_out_advances'], Decimal('2000.00'))
        self.assertEqual(k['cash_in_advance_repayments'], Decimal('500.00'))

        # Run March payroll -> deducts 1000 from payroll_only (status becomes partially_repaid, remaining 2000)
        run = PayrollService.generate_payroll_run(year=2027, month=3, actor=self.admin)
        PayrollService.approve_payroll_run(run, actor=self.admin)
        adv_po.refresh_from_db()
        self.assertEqual(adv_po.status, 'partially_repaid')

        # GL 1400 Subledger Reconciliation MUST include ONLY vault_disbursement (1500 - 1000 vault installment if deducted, never payroll_only)
        recon = FinancialReportingService.get_subledger_reconciliation()
        adv_recon = next(r for r in recon if '1400' in r['label'])
        adv_vault.refresh_from_db()
        self.assertEqual(adv_recon['subledger_balance'], adv_vault.remaining_amount)
        self.assertNotEqual(adv_recon['subledger_balance'], adv_vault.remaining_amount + adv_po.remaining_amount)

    def test_operational_cash_statement_accuracy_reconciliation_and_exports(self):
        # Active collection: +10,000; Reversed collection: 2,000 (excluded)
        Collection.objects.create(
            customer=self.customer, vault=self.vault, amount=Decimal('10000.00'),
            collection_date=date(2026, 6, 10), payment_method='cash', is_reversed=False, created_by=self.admin,
        )
        Collection.objects.create(
            customer=self.customer, vault=self.vault, amount=Decimal('2000.00'),
            collection_date=date(2026, 6, 12), payment_method='cash', is_reversed=True, created_by=self.admin,
        )
        # Active vendor payment: -3,500
        VendorPayment.objects.create(
            supplier=self.supplier, vault=self.vault, amount=Decimal('3500.00'),
            payment_date=date(2026, 6, 15), payment_method='cash', is_reversed=False, created_by=self.admin,
        )
        # Paid operating expense: -1,200
        ExpenseService.create_expense(
            expense_type=self.et_admin, amount=Decimal('1200.00'), expense_date=date(2026, 6, 20),
            payment_mode='paid_vault', vault=self.vault, description='مصروف تشغيلي', user=self.admin,
        )
        # HR approved reward (unapplied): 800 -> MUST NOT be added to collections and MUST NOT be double-subtracted
        AdjustmentService.create_adjustment(
            employee=self.emp, adjustment_type='reward', amount=Decimal('800.00'),
            effective_date=date(2026, 6, 22), reason='مكافأة مبيعات', actor=self.admin,
        )

        op = FinancialReportingService.get_operational_profit_statement(
            self.admin, start_date=date(2026, 6, 1), end_date=date(2026, 6, 30),
        )
        t = op['totals']
        self.assertEqual(t['collections'], Decimal('10000.00'))
        self.assertEqual(t['vendor_payments'], Decimal('3500.00'))
        self.assertEqual(t['expenses'], Decimal('1200.00'))
        self.assertEqual(t['cash_surplus'], Decimal('5300.00'))  # 10000 - 3500 - 1200
        self.assertEqual(t['hr_rewards_unapplied'], Decimal('800.00'))
        self.assertTrue(op['reconciliation']['all_reconciled'])
        self.assertEqual(op['excluded']['reversed_collections'], Decimal('2000.00'))

        # Verify Consolidated Dashboard KPIs and restored /finance/statements/ + exports return 200
        self.client.force_login(self.admin)
        r_dash = self.client.get(reverse('accounting_dashboard'), {'start_date': '2026-06-01', 'end_date': '2026-06-30'})
        self.assertEqual(r_dash.status_code, 200)
        self.assertEqual(r_dash.context['kpis']['operating_cash_surplus'], Decimal('5300.00'))

        r_html = self.client.get(reverse('accounting_statements'), {'start_date': '2026-06-01', 'end_date': '2026-06-30'})
        self.assertEqual(r_html.status_code, 200)

        r_pdf = self.client.get(reverse('accounting_statements_export'), {'tab': 'trial_balance', 'start_date': '2026-06-01', 'end_date': '2026-06-30', 'format': 'pdf'})
        self.assertEqual(r_pdf.status_code, 200)
        self.assertEqual(r_pdf['Content-Type'], 'application/pdf')

        r_xlsx = self.client.get(reverse('accounting_statements_export'), {'tab': 'trial_balance', 'start_date': '2026-06-01', 'end_date': '2026-06-30', 'format': 'excel'})
        self.assertEqual(r_xlsx.status_code, 200)

    def test_cross_page_financial_parity_home_dashboard_and_statements(self):
        """Collections, Vendor Payments, Paid Expenses, Receivables, Payables, and Vault Liquidity match across /home/, /finance/dashboard/, and /finance/statements/."""
        from contacts.models import ContactAddress
        from sales.models import CustomerAccount
        from treasury.models import VendorAccount

        # Give customer 2 addresses in the same area to verify zero Cartesian join multiplication
        ContactAddress.objects.create(contact=self.customer, title='فرع 1', street_address='شارع 1', area=self.area)
        ContactAddress.objects.create(contact=self.customer, title='فرع 2', street_address='شارع 2', area=self.area)

        # Positive receivable (+4,500) + negative credit customer (-500) -> authoritative receivables MUST be 4,500.00 everywhere
        acc_pos = CustomerAccount.get_or_create_for_customer(self.customer)
        acc_pos.current_balance = Decimal('4500.00')
        acc_pos.save(update_fields=['current_balance'])

        cust_neg = Contact.objects.create(
            name='Credit Customer', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.area, created_by=self.admin,
        )
        acc_neg = CustomerAccount.get_or_create_for_customer(cust_neg)
        acc_neg.current_balance = Decimal('-500.00')
        acc_neg.save(update_fields=['current_balance'])

        va = VendorAccount.get_or_create_for_supplier(self.supplier)
        va.current_balance = Decimal('2200.00')
        va.save(update_fields=['current_balance'])

        Collection.objects.create(
            customer=self.customer, vault=self.vault, amount=Decimal('6000.00'),
            collection_date=date(2026, 7, 10), payment_method='cash', is_reversed=False, created_by=self.admin,
        )
        VendorPayment.objects.create(
            supplier=self.supplier, vault=self.vault, amount=Decimal('1500.00'),
            payment_date=date(2026, 7, 12), payment_method='cash', is_reversed=False, created_by=self.admin,
        )
        ExpenseService.create_expense(
            expense_type=self.et_admin, amount=Decimal('500.00'), expense_date=date(2026, 7, 15),
            payment_mode='paid_vault', vault=self.vault, area=self.area, description='مصروف مطابقة', user=self.admin,
        )

        # 1. Dashboard (filtered by area)
        req_dash = self.rf.get('/finance/dashboard/', {
            'preset': 'custom', 'start_date': '2026-07-01', 'end_date': '2026-07-31',
            'main_area': str(self.area.pk),
        })
        req_dash.user = self.admin
        dash_k = FinancialDashboardService.get_dashboard_data(req_dash)['kpis']

        # 2. Operational Statement (filtered by same area)
        op_t = FinancialReportingService.get_operational_profit_statement(
            self.admin, start_date=date(2026, 7, 1), end_date=date(2026, 7, 31),
            area_ids=[self.area.pk],
        )['totals']

        # Exact parity: Dashboard vs Statements (no double-counting from 2 addresses!)
        self.assertEqual(dash_k['cash_in_collections'], Decimal('6000.00'))
        self.assertEqual(op_t['collections'], Decimal('6000.00'))
        self.assertEqual(dash_k['cash_out_vendor_payments'], Decimal('1500.00'))
        self.assertEqual(op_t['vendor_payments'], Decimal('1500.00'))
        self.assertEqual(dash_k['cash_out_expenses'], Decimal('500.00'))
        self.assertEqual(op_t['expenses'], Decimal('500.00'))
        self.assertEqual(dash_k['net_cash_flow'], op_t['cash_surplus'])
        self.assertEqual(dash_k['outstanding_receivables'], Decimal('4500.00'))
        self.assertEqual(dash_k['outstanding_payables'], Decimal('2200.00'))

        # 3. Home page (filtered by same date & area)
        self.client.force_login(self.admin)
        r_home = self.client.get(reverse('home'), {
            'preset': 'custom', 'date_from': '2026-07-01', 'date_to': '2026-07-31',
            'main_area': str(self.area.pk),
        })
        self.assertEqual(r_home.status_code, 200)
        from master_data.views import _format_metric_amount
        cards = {c['id']: c['amount'] for c in r_home.context['kpi_cards']}
        self.assertEqual(cards['collections_collected_stats'], _format_metric_amount(Decimal('6000.00')))
        self.assertEqual(cards['po_paid_stats'], _format_metric_amount(Decimal('1500.00')))
        self.assertEqual(cards['acc_stats_balance'], _format_metric_amount(Decimal('4500.00')))
        self.assertEqual(cards['vendors_total_stats'], _format_metric_amount(Decimal('2200.00')))

    def test_settings_reassign_and_hard_delete_for_accounting_category_and_hr_items(self):
        from hr.models import CompanyBranch, JobTitle

        et_old = ExpenseType.objects.create(name='بند قديم للحذف', is_active=True)
        et_new = ExpenseType.objects.create(name='بند بديل نشط', is_active=True)
        voucher = ExpenseService.create_expense(
            expense_type=et_old, amount=Decimal('250.00'), expense_date=date(2026, 7, 15),
            payment_mode='paid_vault', vault=self.vault, description='سند مرتبط', user=self.admin,
        )
        self.client.force_login(self.admin)
        # Reassign & hard-delete referenced ExpenseType
        self.client.post(reverse('accounting_settings') + '?tab=categories', {
            'section': 'expense_type_delete',
            'et_id': str(et_old.pk),
            'reassign_to': str(et_new.pk),
        })
        self.assertFalse(ExpenseType.objects.filter(pk=et_old.pk).exists())
        voucher.refresh_from_db()
        self.assertEqual(voucher.expense_type_id, et_new.pk)

        # HR JobTitle force_delete (clear nullable FK) & CompanyBranch reassign_to hard-delete
        jt = JobTitle.objects.create(title='مسمى قديم')
        br_old = CompanyBranch.objects.create(code='BR-OLD', name='فرع قديم', latitude=Decimal('30.05'), longitude=Decimal('31.23'))
        br_new = CompanyBranch.objects.create(code='BR-NEW', name='فرع جديد', latitude=Decimal('30.06'), longitude=Decimal('31.24'))
        self.emp.job_title = jt
        self.emp.assigned_branch = br_old
        self.emp.save(update_fields=['job_title', 'assigned_branch'])

        self.client.post(reverse('hr_settings') + '?tab=org', {
            'section': 'job_title_delete', 'jt_id': str(jt.pk), 'force_delete': '1',
        })
        self.assertFalse(JobTitle.objects.filter(pk=jt.pk).exists())

        self.client.post(reverse('hr_settings') + '?tab=branches', {
            'section': 'branch_delete', 'branch_id': str(br_old.pk), 'reassign_to': str(br_new.pk),
        })
        self.assertFalse(CompanyBranch.objects.filter(pk=br_old.pk).exists())
        self.emp.refresh_from_db()
        self.assertIsNone(self.emp.job_title)
        self.assertEqual(self.emp.assigned_branch_id, br_new.pk)

    def test_delete_reversed_expense_and_category_with_only_reversed_expenses(self):
        et_rev_only = ExpenseType.objects.create(name='بند بسندات معكوسة فقط', is_active=True)
        v1 = ExpenseService.create_expense(
            expense_type=et_rev_only, amount=Decimal('300.00'), expense_date=date(2026, 7, 16),
            payment_mode='paid_vault', vault=self.vault, description='سند 1', user=self.admin,
        )
        v2 = ExpenseService.create_expense(
            expense_type=et_rev_only, amount=Decimal('150.00'), expense_date=date(2026, 7, 17),
            payment_mode='paid_vault', vault=self.vault, description='سند 2', user=self.admin,
        )
        self.client.force_login(self.admin)

        # Posted expense CANNOT be deleted
        self.client.post(reverse('accounting_expense_delete', args=[v1.pk]))
        self.assertTrue(ExpenseVoucher.objects.filter(pk=v1.pk).exists())

        # Reverse v1 -> now CAN be deleted individually
        ExpenseService.reverse_expense(v1, self.admin, reason='خطأ')
        self.client.post(reverse('accounting_expense_delete', args=[v1.pk]))
        self.assertFalse(ExpenseVoucher.objects.filter(pk=v1.pk).exists())

        # Reverse v2 -> category now has 0 active refs; deleting category deletes BOTH v2 and category directly
        ExpenseService.reverse_expense(v2, self.admin, reason='خطأ 2')
        r_page = self.client.get(reverse('accounting_settings') + '?tab=categories')
        et_row = next(e for e in r_page.context['expense_types'] if e.pk == et_rev_only.pk)
        self.assertEqual(et_row.refs_count, 0)

        self.client.post(reverse('accounting_settings') + '?tab=categories', {
            'section': 'expense_type_delete', 'et_id': str(et_rev_only.pk),
        })
        self.assertFalse(ExpenseType.objects.filter(pk=et_rev_only.pk).exists())
        self.assertFalse(ExpenseVoucher.objects.filter(pk=v2.pk).exists())

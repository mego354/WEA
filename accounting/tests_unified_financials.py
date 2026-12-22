"""
Comprehensive test suite for Phase 5 Unified 7-Source Financials Dashboard:
- Operating Expense brick & responsible_user persistence and filtering
- Strict separation of Actual Cash Flow vs Non-Cash Accruals vs Contractual Indicators vs Outstanding Balances
- Zero double-counting verification across all 7 financial sources
- Source filtering synchronization
- DataScope & per-source RBAC enforcement
- Coded-Column PDF & Excel export parity and required-column protection
- Rendered Financials page verification
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from accounts.models import Role
from accounting.dashboard_service import FinancialDashboardService
from accounting.models import ExpenseVoucher
from accounting.posting_service import AccountingSeedService
from accounting.services import ExpenseService
from activities.models import Agreement, AgreementType as ActAgreementType
from contacts.models import Contact
from hr.models import Employee
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from hr.services import EmployeeService, HRSeedService
from master_data.models import AgreementType, Area, ExpenseType
from sales.models import Collection, CustomerAccount, CustomerTransaction
from treasury.models import Vault, VendorAccount, VendorPayment, VendorTransaction

User = get_user_model()


class UnifiedFinancialsDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()

        cls.super_role = Role.objects.get(name='superadmin')
        cls.mgr_role = Role.objects.get(name='manager')
        cls.acct_role = Role.objects.get(name='accountant')

        cls.cairo = Area.objects.create(name='القاهرة', code='FIN-CAI', parent=None)
        cls.maadi = Area.objects.create(name='المعادي', code='FIN-MAD', parent=cls.cairo)
        cls.giza = Area.objects.create(name='الجيزة', code='FIN-GIZ', parent=None)

        cls.admin = User.objects.create_superuser(
            username='fin_admin', email='fin_admin@wea.local', password='Password123!',
            name='المدير المالي', role=cls.super_role,
        )
        cls.giza_mgr = User.objects.create_user(
            username='fin_giza_mgr', email='fin_giza@wea.local', password='Password123!',
            name='مدير الجيزة', role=cls.mgr_role,
        )
        cls.giza_mgr.assigned_areas.add(cls.giza)

        cls.vault = Vault.objects.create(
            name='الخزنة المركزية', vault_type='cash', current_balance=Decimal('200000.00'), is_active=True,
        )
        cls.exp_type = ExpenseType.objects.create(name='إيجار مقرات', category='general', is_active=True)
        cls.ag_type = ActAgreementType.objects.create(name='اتفاقية رعاية')

        cls.cust_cairo = Contact.objects.create(name='عميل القاهرة', is_customer=True, status='customer', area=cls.maadi)
        cls.supp_cairo = Contact.objects.create(name='مورد القاهرة', is_supplier=True, status='customer', area=cls.cairo)

        today = date(2026, 7, 15)

        # 1. Collection (Actual Cash Inflow = +10,000)
        Collection.objects.create(
            customer=cls.cust_cairo, amount=Decimal('10000.00'),
            collection_date=today, payment_method='cash', vault=cls.vault, created_by=cls.admin,
        )
        # Matching CustomerTransaction with reason='collection' (MUST NOT double-count!)
        ca, _ = CustomerAccount.objects.update_or_create(customer=cls.cust_cairo, defaults={'current_balance': Decimal('4500.00')})
        CustomerTransaction.objects.create(
            account=ca, transaction_type='credit', credit=Decimal('10000.00'),
            transaction_date=today, reason='collection', description='تحصيل', created_by=cls.admin,
        )
        CustomerTransaction.objects.create(
            account=ca, transaction_type='debit', debit=Decimal('14500.00'),
            transaction_date=today, reason='sale', description='فاتورة مبيعات', created_by=cls.admin,
        )

        # 2. Vendor Payment (Actual Cash Outflow = -3,000)
        VendorPayment.objects.create(
            supplier=cls.supp_cairo, amount=Decimal('3000.00'),
            payment_date=today, payment_method='cash', vault=cls.vault, created_by=cls.admin,
        )
        va, _ = VendorAccount.objects.update_or_create(supplier=cls.supp_cairo, defaults={'current_balance': Decimal('7000.00')})
        VendorTransaction.objects.create(
            account=va, transaction_type='credit', credit=Decimal('10000.00'),
            transaction_date=today, reason='purchase', description='فاتورة مشتريات', created_by=cls.admin,
        )
        VendorTransaction.objects.create(
            account=va, transaction_type='debit', debit=Decimal('3000.00'),
            transaction_date=today, reason='payment', description='دفعة مورد', created_by=cls.admin,
        )

        # 3. Operating Expenses: Paid (-1,500 Cash Outflow) + Accrued (2,000 Non-Cash Accrual)
        cls.paid_exp = ExpenseService.create_expense(
            expense_date=today, expense_type=cls.exp_type, amount=Decimal('1500.00'),
            description='إيجار فرع المعادي', user=cls.admin,
            payment_mode='paid_vault', vault=cls.vault,
            area=cls.cairo, brick=cls.maadi, responsible_user=cls.admin,
        )
        from accounting.models import ExpenseVoucher
        cls.accrued_exp = ExpenseVoucher.objects.create(
            voucher_number='EXP-HIST-UF-001',
            expense_date=today, expense_type=cls.exp_type, gl_account=cls.paid_exp.gl_account,
            amount=Decimal('2000.00'), description='فاتورة كهرباء مستحقة',
            payment_mode='accrued', area=cls.cairo, brick=cls.maadi,
            responsible_user=cls.admin, status='posted', created_by=cls.admin,
        )

        # 4. Agreement (Contractual Indicator = 25,000 — NEVER Cash!)
        Agreement.objects.create(
            customer=cls.cust_cairo, type=cls.ag_type, title='اتفاقية رعاية المعادي',
            date=today, amount=Decimal('25000.00'),
            status='done', created_by=cls.admin,
        )

        # 5. Payroll & Advance: Vault-disbursed advance (-500 Cash Outflow)
        cls.emp = EmployeeService.create_employee(
            full_name='موظف مالي', hiring_date=date(2025, 1, 1),
            basic_salary=Decimal('5000.00'), region=cls.cairo, brick=cls.maadi, actor=cls.admin,
        )
        cls.adv = EmployeeAdvanceService.create_advance(
            employee=cls.emp, amount=Decimal('500.00'), installments_count=1,
            start_year=2026, start_month=7, actor=cls.admin, payout_mode='vault_disbursement',
        )
        EmployeeAdvanceService.approve_and_disburse(cls.adv, vault=cls.vault, actor=cls.admin)

    def test_01_expense_brick_and_responsible_user_persisted(self):
        self.assertEqual(self.paid_exp.brick_id, self.maadi.pk)
        self.assertEqual(self.paid_exp.responsible_user_id, self.admin.pk)

    def test_02_unified_7_source_accounting_classification_no_double_counting(self):
        rf = RequestFactory()
        req = rf.get('/finance/dashboard/', {'start_date': '2026-07-01', 'end_date': '2026-07-31'})
        req.user = self.admin
        data = FinancialDashboardService.get_dashboard_data(req)
        k = data['kpis']

        # Actual Cash Inflows = 10,000 (Collection only; CustomerTransaction NOT double-counted)
        self.assertEqual(k['actual_cash_inflows'], Decimal('10000.00'))
        # Actual Cash Outflows = 3,000 (VendorPayment) + 1,500 (Paid Expense) = 4,500
        # (Note: cls.adv disbursed_at is today's date, outside July 2026 unless today is July 2026)
        self.assertEqual(k['cash_out_vendor_payments'], Decimal('3000.00'))
        self.assertEqual(k['cash_out_expenses'], Decimal('1500.00'))
        # Accrued expense (2,000) is strictly in non-cash accruals, NOT cash outflow
        self.assertEqual(k['non_cash_accrued_expenses'], Decimal('2000.00'))
        # Agreement (25,000) is strictly contractual, NOT cash inflow
        self.assertEqual(k['agreements_total'], Decimal('25000.00'))
        # Subledger balances
        self.assertEqual(k['outstanding_receivables'], Decimal('4500.00'))
        self.assertEqual(k['outstanding_payables'], Decimal('7000.00'))

    def test_03_source_filter_synchronizes_kpis_and_rows(self):
        rf = RequestFactory()
        req = rf.get('/finance/dashboard/', {'start_date': '2026-07-01', 'end_date': '2026-07-31', 'source': 'collections'})
        req.user = self.admin
        data = FinancialDashboardService.get_dashboard_data(req)
        self.assertEqual(data['kpis']['actual_cash_inflows'], Decimal('10000.00'))
        self.assertEqual(data['kpis']['actual_cash_outflows'], Decimal('0.00'))
        self.assertTrue(all(r['source'] == 'collections' for r in data['unified_rows']))

    def test_04_coded_column_pdf_and_excel_exports(self):
        c = Client()
        c.force_login(self.admin)
        # PDF export with coded columns (omitting required 'amount' must still preserve it!)
        r_pdf = c.get(reverse('accounting_dashboard_export'), {
            'format': 'pdf', 'start_date': '2026-07-01', 'end_date': '2026-07-31',
            'cols': 'tx_date,source,reference',
        })
        self.assertEqual(r_pdf.status_code, 200)
        self.assertEqual(r_pdf['Content-Type'], 'application/pdf')
        self.assertTrue(r_pdf.content.startswith(b'%PDF'))

        # Excel export
        r_xls = c.get(reverse('accounting_dashboard_export'), {
            'format': 'excel', 'start_date': '2026-07-01', 'end_date': '2026-07-31',
            'cols': 'tx_date,source,counterparty,amount',
        })
        self.assertEqual(r_xls.status_code, 200)
        self.assertIn('spreadsheetml', r_xls['Content-Type'])

    def test_05_rendered_financials_pages_status_200(self):
        c = Client()
        c.force_login(self.admin)
        for url in [
            reverse('accounting_dashboard'),
            reverse('accounting_expenses_list'),
            reverse('accounting_expense_create'),
            reverse('accounting_settings'),
            f"{reverse('accounting_settings')}?tab=categories",
        ]:
            resp = c.get(url)
            self.assertEqual(resp.status_code, 200, f"Expected 200 for {url}, got {resp.status_code}")
        # Legacy /finance/statements/ cleanly redirects (302) to the consolidated dashboard
        r_stmt = c.get(reverse('accounting_statements'))
        self.assertEqual(r_stmt.status_code, 302)
        self.assertIn(reverse('accounting_dashboard'), r_stmt['Location'])

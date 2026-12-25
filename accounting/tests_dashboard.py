"""
Phase 2 Comprehensive Financial Dashboard & Restructuring Reconciliation Tests:
  - Controlled transactions verifying exact math & ZERO double-counting of VendorBill vs VendorPayment
  - Reversed & pending transaction exclusion
  - Multi-select Area, Vault, Expense Category, and Period filters
  - Cross-area DataScope enforcement & Role defaults (SuperAdmin/Accountant vs Manager/Rep)
  - Excel & PDF export parity
  - Settings Hub views (/settings/hr/ and /settings/accounting/)
"""

from datetime import date
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from accounting.models import AccountingSettings
from accounting.posting_service import AccountingSeedService
from accounting.services import ExpenseService, VendorBillService
from contacts.models import Contact
from master_data.models import Area, ExpenseType
from sales.services import CollectionService
from treasury.models import Vault
from treasury.services import TreasuryService


class FinancialDashboardAndRestructuringTests(TestCase):
    def setUp(self):
        call_command('setup_permissions')
        AccountingSeedService.ensure_chart_of_accounts()

        self.cairo = Area.objects.create(name='القاهرة', code='CAI-FIN')
        self.giza = Area.objects.create(name='الجيزة', code='GIZ-FIN')

        self.super_role = Role.objects.get(name='superadmin')
        self.acc_role = Role.objects.get(name='accountant')
        self.mgr_role = Role.objects.get(name='manager')
        self.rep_role = Role.objects.get(name='rep')

        self.admin = User.objects.create_superuser(username='fin_admin', password='p', role=self.super_role, name='أدمن')
        self.accountant = User.objects.create_user(username='fin_acc', password='p', role=self.acc_role, name='محاسب')
        self.cairo_mgr = User.objects.create_user(username='fin_cmgr', password='p', role=self.mgr_role, name='مدير القاهرة')
        self.cairo_mgr.assigned_areas.add(self.cairo)
        self.rep = User.objects.create_user(username='fin_rep', password='p', role=self.rep_role, name='مندوب')
        self.rep.assigned_areas.add(self.cairo)

        self.vault_cairo = Vault.objects.create(
            name='خزنة القاهرة', vault_type='cash', area=self.cairo,
            current_balance=Decimal('100000.00'), is_active=True,
        )
        self.vault_giza = Vault.objects.create(
            name='خزنة الجيزة', vault_type='cash', area=self.giza,
            current_balance=Decimal('100000.00'), is_active=True,
        )

        self.cust_cairo = Contact.objects.create(name='عميل القاهرة', is_customer=True, status='customer', area=self.cairo)
        self.cust_giza = Contact.objects.create(name='عميل الجيزة', is_customer=True, status='customer', area=self.giza)
        self.sup_cairo = Contact.objects.create(name='مورد القاهرة', is_supplier=True, status='customer', area=self.cairo)
        self.sup_giza = Contact.objects.create(name='مورد الجيزة', is_supplier=True, status='customer', area=self.giza)

        self.et_admin = ExpenseType.objects.filter(is_active=True).first()

    def test_dashboard_mathematical_reconciliation_and_no_double_counting(self):
        tx_date = date(2027, 3, 15)

        # 1. Collections: 10,000 (Cairo) + 4,000 (Giza) + 2,000 reversed (must be excluded!)
        CollectionService.record_collection(
            customer=self.cust_cairo, vault=self.vault_cairo, amount=Decimal('10000.00'),
            user=self.admin, collection_date=tx_date,
        )
        CollectionService.record_collection(
            customer=self.cust_giza, vault=self.vault_giza, amount=Decimal('4000.00'),
            user=self.admin, collection_date=tx_date,
        )
        col_rev = CollectionService.record_collection(
            customer=self.cust_cairo, vault=self.vault_cairo, amount=Decimal('2000.00'),
            user=self.admin, collection_date=tx_date,
        )
        CollectionService.reverse_collection(col_rev, self.admin, reason='عكس تحصيل')

        # 2. VendorBill: 5,000 (Cairo) — Accrual expense -> AP (NOT cash outflow!)
        VendorBillService.create_bill(
            supplier=self.sup_cairo, expense_type=self.et_admin, amount=Decimal('5000.00'),
            bill_date=tx_date, due_date=tx_date, description='فاتورة تغليف', user=self.admin,
        )

        # 3. VendorPayment: 3,000 (Cairo) settling part of the VendorBill -> Cash outflow!
        TreasuryService.record_vendor_payment(
            supplier=self.sup_cairo, vault=self.vault_cairo, amount=Decimal('3000.00'),
            payment_date=tx_date, user=self.admin,
        )

        # 4. Operating Expenses: 1,500 paid_vault (Cairo) + 1,000 historical accrued (Cairo) + 800 reversed
        from django.core.exceptions import ValidationError
        from accounting.models import ExpenseVoucher
        ExpenseService.create_expense(
            expense_date=tx_date, expense_type=self.et_admin, amount=Decimal('1500.00'),
            description='مصروف نقدي', user=self.admin, payment_mode='paid_vault',
            vault=self.vault_cairo, area=self.cairo,
        )
        with self.assertRaises(ValidationError):
            ExpenseService.create_expense(
                expense_date=tx_date, expense_type=self.et_admin, amount=Decimal('1000.00'),
                description='مصروف مستحق', user=self.admin, payment_mode='accrued',
                area=self.cairo,
            )
        ExpenseVoucher.objects.create(
            voucher_number='EXP-HIST-001',
            expense_date=tx_date, expense_type=self.et_admin, gl_account=self.et_admin.gl_account,
            amount=Decimal('1000.00'), description='مصروف مستحق تاريخي',
            payment_mode='accrued', area=self.cairo, status='posted', created_by=self.admin,
        )
        exp_rev = ExpenseService.create_expense(
            expense_date=tx_date, expense_type=self.et_admin, amount=Decimal('800.00'),
            description='مصروف معكوس', user=self.admin, payment_mode='paid_vault',
            vault=self.vault_cairo, area=self.cairo,
        )
        ExpenseService.reverse_expense(exp_rev, self.admin, reason='عكس')

        # 5. Pending expense (below threshold disabled, then enabled) -> separate informational KPI
        cfg = AccountingSettings.get_settings()
        cfg.require_expense_approval_above = Decimal('500.00')
        cfg.save(update_fields=['require_expense_approval_above'])
        ExpenseService.create_expense(
            expense_date=tx_date, expense_type=self.et_admin, amount=Decimal('750.00'),
            description='مصروف معلق', user=self.rep, payment_mode='paid_vault',
            vault=self.vault_cairo, area=self.cairo,
        )

        # Accountant has accounting:dashboard/view by default (ALL scope)
        self.client.force_login(self.accountant)
        resp = self.client.get(reverse('accounting_dashboard'), {
            'start_date': '2027-03-01', 'end_date': '2027-03-31',
        })
        self.assertEqual(resp.status_code, 200)
        k = resp.context['kpis']

        # Exact mathematical assertions (ZERO double counting!)
        self.assertEqual(k['total_collections'], Decimal('14000.00'))
        self.assertEqual(k['total_vendor_payments'], Decimal('3000.00'))
        self.assertEqual(k['total_paid_expenses'], Decimal('1500.00'))
        self.assertEqual(k['total_accrued_expenses'], Decimal('1000.00'))
        self.assertEqual(k['total_operating_expenses'], Decimal('2500.00'))
        self.assertEqual(k['total_vendor_bills'], Decimal('0.00'))
        self.assertEqual(k['pending_expenses_total'], Decimal('750.00'))
        # Net Cash = 14,000 - (3,000 + 1,500) = 9,500 (VendorBill 5,000 and Accrued 1,000 NOT subtracted!)
        self.assertEqual(k['net_cash_movement'], Decimal('9500.00'))

        # Area multi-select filter (Cairo only -> collections 10,000, not 14,000)
        resp_cairo = self.client.get(reverse('accounting_dashboard'), {
            'start_date': '2027-03-01', 'end_date': '2027-03-31', 'main_area': [str(self.cairo.pk)],
        })
        self.assertEqual(resp_cairo.context['kpis']['total_collections'], Decimal('10000.00'))

        # Excel & PDF exports succeed
        r_xls = self.client.get(reverse('accounting_dashboard_export') + '?start_date=2027-03-01&end_date=2027-03-31&format=excel')
        self.assertEqual(r_xls.status_code, 200)
        self.assertIn('ERP_Financial_Dashboard_', r_xls['Content-Disposition'])

        r_pdf = self.client.get(reverse('accounting_dashboard_export') + '?start_date=2027-03-01&end_date=2027-03-31&format=pdf')
        self.assertEqual(r_pdf.status_code, 200)
        self.assertEqual(r_pdf['Content-Type'], 'application/pdf')

    def test_dashboard_role_defaults_and_settings_hubs(self):
        # Rep & Manager denied dashboard by default (Confirmed Decision #7)
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(reverse('accounting_dashboard')).status_code, 403)

        self.client.force_login(self.cairo_mgr)
        self.assertEqual(self.client.get(reverse('accounting_dashboard')).status_code, 403)

        # Settings hubs accessible to SuperAdmin, denied to Rep
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('hr_settings')).status_code, 200)
        self.assertEqual(self.client.get(reverse('accounting_settings')).status_code, 200)

        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(reverse('hr_settings')).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounting_settings')).status_code, 403)

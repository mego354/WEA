from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from accounts.models import Role, User
from accounting.models import AccountingSettings, JournalEntry
from accounting.posting_service import AccountingSeedService
from accounting.reporting_service import FinancialReportingService
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from hr.services import EmployeeService, HRSeedService
from inventory.models import InventoryStock, Warehouse
from inventory.services import InventoryMemoService
from master_data.models import Area, PurchaseSettings, SalesSettings
from purchases.services import PurchaseOrderService, PurchaseReturnOrderService
from sales.services import CollectionService, SalesOrderService, SalesReturnOrderService
from treasury.models import Vault
from treasury.services import TreasuryService, VaultService


class IntegrationPhase3GLReconciliationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()
        cls.super_role = Role.objects.get(name='superadmin')
        cls.admin = User.objects.create_superuser('gl_admin', 'gl_admin@example.com', 'Pass1234!', role=cls.super_role)
        cls.gov = Area.objects.create(name='القاهرة GL', code='GL-CAI', area_type='governorate')
        cls.brick = Area.objects.create(name='المعادي GL', code='GL-MAADI', area_type='subarea', parent=cls.gov)
        cls.wh = Warehouse.objects.create(name='مخزن GL', code='WH-GL-1', area=cls.gov, is_active=True)
        cls.cat = ProductCategory.objects.create(name='مكملات GL', code='CAT-GL-1')
        cls.prod = Product.objects.create(
            name='دواء اختبار GL', sku_code='SKU-GL-1', category=cls.cat,
            retail_price=Decimal('100.00'), default_purchase_cost=Decimal('60.00'), is_active=True,
        )
        cls.customer = Contact.objects.create(
            name='صيدلية اختبار GL', is_customer=True, status='customer',
            area=cls.gov, brick=cls.brick, account_type='Pharmacy', created_by=cls.admin,
        )
        cls.supplier = Contact.objects.create(
            name='مورد اختبار GL', is_supplier=True, status='customer',
            area=cls.gov, brick=cls.brick, account_type='Distributor', created_by=cls.admin,
        )

    def _enable_gl(self, enabled=True):
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = enabled
        cfg.save(update_fields=['auto_post_operational_entries'])
        return cfg

    def test_auto_post_disabled_by_default_posts_zero_journals(self):
        self.assertFalse(AccountingSettings.get_settings().auto_post_operational_entries)
        vault = VaultService.create_vault({'name': 'خزنة بدون GL', 'vault_type': 'cash', 'initial_balance': '5000.00'}, self.admin)
        po = PurchaseOrderService.create_order(
            supplier=self.supplier, target_warehouse=self.wh, order_date=date(2026, 12, 10),
            items_data=[{'product': self.prod, 'quantity': Decimal('10'), 'unit_price': Decimal('60.00')}],
            user=self.admin,
        )
        TreasuryService.record_vendor_payment(self.supplier, vault, Decimal('200.00'), self.admin, purchase_order=po)
        self.assertEqual(JournalEntry.objects.count(), 0)

    def test_vendor_payment_edit_and_vendor_settlement_and_vault_opening_reconcile(self):
        self._enable_gl(True)
        cash_v = VaultService.create_vault({'name': 'خزنة نقدية GL', 'vault_type': 'cash', 'initial_balance': '10000.00'}, self.admin)
        bank_v = VaultService.create_vault({'name': 'حساب بنكي GL', 'vault_type': 'bank', 'initial_balance': '5000.00'}, self.admin)

        po = PurchaseOrderService.create_order(
            supplier=self.supplier, target_warehouse=self.wh, order_date=date(2026, 12, 10),
            items_data=[{'product': self.prod, 'quantity': Decimal('10'), 'unit_price': Decimal('60.00')}],
            user=self.admin,
        )
        vp = TreasuryService.record_vendor_payment(self.supplier, cash_v, Decimal('200.00'), self.admin, purchase_order=po)
        # Edit vendor payment: change amount 200 -> 350 AND switch vault cash -> bank
        TreasuryService.update_vendor_payment(
            vp, self.admin, amount=Decimal('350.00'), vault=bank_v, reason='تعديل اختبار GL'
        )
        # Non-cash vendor settlement
        TreasuryService.record_vendor_settlement(
            self.supplier, Decimal('50.00'), 'debit', self.admin, 'خصم تسوية مورد'
        )

        rec = FinancialReportingService.get_subledger_reconciliation()
        ap_row = next(r for r in rec if '2100' in r['label'])
        vault_row = next(r for r in rec if '1110+1120+1130' in r['label'])
        self.assertEqual(ap_row['variance'], Decimal('0.00'))
        self.assertEqual(vault_row['variance'], Decimal('0.00'))

    def test_order_edit_tax_delta_and_manual_memo_edit_delete_reconcile(self):
        self._enable_gl(True)
        # Manual inward memo + update
        memo = InventoryMemoService.create_memo(
            warehouse=self.wh, memo_type='inward', statement='إضافة يدوية',
            items_data=[{'product': self.prod, 'quantity': Decimal('20'), 'unit_cost': Decimal('60.00')}],
            user=self.admin,
        )
        InventoryMemoService.update_memo(
            memo, user=self.admin,
            items_data=[{'product': self.prod, 'quantity': Decimal('25'), 'unit_cost': Decimal('60.00')}],
            reason='تعديل كمية',
        )
        rec_mid = FinancialReportingService.get_subledger_reconciliation()
        inv_mid = next(r for r in rec_mid if '1300' in r['label'])
        self.assertEqual(inv_mid['variance'], Decimal('0.00'))

        # Sales order with tax edit
        so = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=self.wh, order_date=date(2026, 12, 10),
            items_data=[{'product': self.prod, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00'), 'tax_percentage': Decimal('0.00')}],
            user=self.admin,
        )
        SalesOrderService.update_order(
            so, customer=self.customer, source_warehouse=self.wh, order_date=date(2026, 12, 10),
            items_data=[{'product': self.prod, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00'), 'tax_percentage': Decimal('14.00')}],
            user=self.admin,
        )
        rec_after = FinancialReportingService.get_subledger_reconciliation()
        ar_row = next(r for r in rec_after if '1200' in r['label'])
        inv_row = next(r for r in rec_after if '1300' in r['label'])
        self.assertEqual(ar_row['variance'], Decimal('0.00'))
        self.assertEqual(inv_row['variance'], Decimal('0.00'))

        # Verify tax payable 2220 was credited for 70.00 (14% of 500)
        tb = FinancialReportingService.get_trial_balance(date(2026, 1, 1), date(2026, 12, 31))
        tax_row = next((r for r in tb['rows'] if r['account'].code == '2220'), None)
        self.assertIsNotNone(tax_row)
        self.assertEqual(tax_row['close_cr'] - tax_row['close_dr'], Decimal('70.00'))

    def test_submission_stock_only_rejection_reverses_cogs_journal_cleanly(self):
        self._enable_gl(True)
        InventoryMemoService.create_memo(
            warehouse=self.wh, memo_type='inward', statement='رصيد مخزني',
            items_data=[{'product': self.prod, 'quantity': Decimal('10'), 'unit_cost': Decimal('60.00')}],
            user=self.admin,
        )
        ss = SalesSettings.get_settings()
        ss.require_manager_approval = True
        ss.apply_stock_on_submission = True
        ss.apply_financial_on_submission = False
        ss.save()

        rep_role = Role.objects.get(name='rep')
        rep_user = User.objects.create_user('gl_rep', 'gl_rep@example.com', 'Pass1234!', role=rep_role)
        rep_wh = Warehouse.objects.filter(assigned_user=rep_user).first() or self.wh
        InventoryMemoService.create_memo(
            warehouse=rep_wh, memo_type='inward', statement='رصيد مخزني مندوب',
            items_data=[{'product': self.prod, 'quantity': Decimal('10'), 'unit_cost': Decimal('60.00')}],
            user=self.admin,
        )
        so = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=rep_wh, order_date=date(2026, 12, 10),
            items_data=[{'product': self.prod, 'quantity': Decimal('2'), 'unit_price': Decimal('100.00')}],
            user=rep_user,
        )
        self.assertTrue(so.stock_posted)
        self.assertFalse(so.financial_posted)
        self.assertEqual(JournalEntry.objects.filter(source_model='salesorder', source_id=so.pk, status='posted').count(), 1)

        SalesOrderService.reject_order(so, self.admin, reason='رفض اختباري')
        self.assertEqual(JournalEntry.objects.filter(source_model='salesorder', source_id=so.pk, status='posted').count(), 0)

    def test_payroll_draft_sync_preserves_manual_edits_and_opening_balance_guard(self):
        self._enable_gl(True)
        emp = EmployeeService.create_employee(
            actor=self.admin, full_name='موظف اختبار رواتب', region=self.gov,
            basic_salary=Decimal('5000.00'), hiring_date=date(2026, 12, 1),
        )
        run = PayrollService.generate_payroll_run(year=2026, month=12, actor=self.admin)
        entry = run.entries.get(employee=emp)
        PayrollService.update_payroll_entry(entry, actor=self.admin, incentives_bonuses=Decimal('750.00'), other_deductions=Decimal('120.00'))
        PayrollService.sync_draft_run(run, actor=self.admin)
        entry.refresh_from_db()
        self.assertEqual(entry.incentives_bonuses, Decimal('750.00'))
        self.assertEqual(entry.other_deductions, Decimal('120.00'))

        # Opening balance guard refuses apply when operational JEs already exist
        VaultService.create_vault({'name': 'خزنة اختبار قطع', 'vault_type': 'cash', 'initial_balance': '1000.00'}, self.admin)
        with self.assertRaises(CommandError):
            call_command(
                'accounting_init_opening_balances',
                cutoff_date='2027-01-01',
                apply=True,
                confirm='POST OPENING 2027-01-01',
                stdout=StringIO(),
            )

    def test_edited_sales_order_reversal_reverses_delta_journals_cleanly(self):
        """Regression: reversing stock/financials on an edited Sales Order must reverse delta JEs too."""
        self._enable_gl(True)
        InventoryMemoService.create_memo(
            warehouse=self.wh, memo_type='inward', statement='رصيد مخزني عكس تعديل',
            items_data=[{'product': self.prod, 'quantity': Decimal('20'), 'unit_cost': Decimal('60.00')}],
            user=self.admin,
        )
        so = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=self.wh, order_date=date(2026, 12, 10),
            items_data=[{'product': self.prod, 'quantity': Decimal('4'), 'unit_price': Decimal('100.00'), 'tax_percentage': Decimal('0.00')}],
            user=self.admin,
        )
        SalesOrderService.update_order(
            so, customer=self.customer, source_warehouse=self.wh, order_date=date(2026, 12, 10),
            items_data=[{'product': self.prod, 'quantity': Decimal('6'), 'unit_price': Decimal('120.00'), 'tax_percentage': Decimal('14.00')}],
            user=self.admin,
        )
        # Should have initial + delta JEs posted
        self.assertGreaterEqual(
            JournalEntry.objects.filter(source_model='salesorder', source_id=so.pk, status='posted').count(),
            3,
        )
        SalesOrderService._reverse_stock(so, self.admin, reason='عكس مخزون اختباري')
        SalesOrderService._reverse_financials(so, self.admin, reason='عكس مالي اختباري')
        self.assertEqual(
            JournalEntry.objects.filter(source_model='salesorder', source_id=so.pk, status='posted').count(),
            0,
        )
        rec = FinancialReportingService.get_subledger_reconciliation()
        for row in rec:
            self.assertEqual(row['variance'], Decimal('0.00'), f"Variance on {row['label']}: {row['variance']}")

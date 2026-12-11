from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Role, User
from accounting.models import Account, ExpenseVoucher, JournalEntry, VaultReconciliation
from accounting.posting_service import AccountingPostingService, AccountingSeedService, FiscalPeriodService
from accounting.reporting_service import FinancialReportingService
from accounting.services import ExpenseService, VaultReconciliationService
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area, ExpenseType
from purchases.services import PurchaseOrderService
from sales.services import CollectionService, CustomerAccountService, SalesOrderService
from treasury.models import Vault
from treasury.services import TreasuryService


class AccountingAuditRemediationTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        self.super_role = Role.objects.get(name='superadmin')
        self.rep_role = Role.objects.get(name='rep')
        self.admin = User.objects.create_user(
            username='aud_admin', password='Password123!', name='Audit Admin',
            role=self.super_role, is_superuser=True, is_staff=True,
        )
        self.rep = User.objects.create_user(
            username='aud_rep', password='Password123!', name='Audit Rep',
            role=self.rep_role,
        )
        self.area = Area.objects.create(name='القاهرة', code='CAI-AUD')
        self.wh = Warehouse.objects.create(name='المخزن الرئيسي', is_active=True, is_main=True)
        self.cat = ProductCategory.objects.create(name='أدوية', code='AUD-CAT')
        self.prod = Product.objects.create(
            name='منتج اختبار', sku_code='AUD-P1', category=self.cat,
            default_purchase_cost=Decimal('50.00'),
        )
        InventoryStock.objects.create(
            warehouse=self.wh, product=self.prod,
            qty_on_hand=Decimal('100.00'), product_cost=Decimal('50.00'),
        )
        self.vault = Vault.objects.create(
            serial_num=901, name='الخزنة الرئيسية', vault_type='cash',
            current_balance=Decimal('50000.00'), is_active=True,
        )
        self.customer = Contact.objects.create(
            name='صيدلية الأمل', is_customer=True, status='customer', area=self.area,
        )
        self.supplier = Contact.objects.create(
            name='مصنع الدواء', is_supplier=True, status='customer', area=self.area,
        )
        self.exp_type = ExpenseType.objects.filter(is_active=True).first()
        self.client = Client()

    def test_aud000_string_date_coercion_in_posting_and_collection(self):
        """AUD-000: String ISO dates from views must not crash FiscalPeriodService or ERPAccountingBridge."""
        period = FiscalPeriodService.get_period_for_date('2026-12-11')
        self.assertEqual((period.year, period.month), (2026, 12))

        col = CollectionService.record_collection(
            customer=self.customer,
            vault=self.vault,
            amount=Decimal('500.00'),
            user=self.admin,
            collection_date='2026-12-11',
            payment_method='cash',
        )
        self.assertTrue(
            JournalEntry.objects.filter(source_model='collection', source_id=col.pk, status='posted').exists()
        )

    def test_aud001_repost_after_reversal_creates_new_active_journal(self):
        """AUD-001: Reversing a journal must release its source_event_key so re-posting creates a new active JE."""
        po = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.wh,
            order_date=date(2026, 12, 11),
            items_data=[{'product': self.prod, 'quantity': Decimal('10'), 'unit_price': Decimal('50.00')}],
            user=self.admin,
        )
        if not po.financial_posted:
            PurchaseOrderService.post_vendor_invoice(po, self.admin)
        je1 = JournalEntry.objects.get(source_model='purchaseorder', source_id=po.pk, status='posted')

        PurchaseOrderService.undo_invoice(po, self.admin)
        je1.refresh_from_db()
        self.assertEqual(je1.status, 'reversed')

        # Re-post invoice -> must create a NEW active posted JournalEntry
        PurchaseOrderService.invoice_order(po, self.admin)
        active_jes = JournalEntry.objects.filter(source_model='purchaseorder', source_id=po.pk, status='posted')
        self.assertEqual(active_jes.count(), 1)
        self.assertNotEqual(active_jes.first().pk, je1.pk)

    def test_aud002_reverse_vault_tx_blocks_accounting_and_hr_refs(self):
        """AUD-002: TreasuryService.reverse_vault_transaction must reject isolated reversal of expense_voucher tx."""
        voucher = ExpenseService.create_expense(
            expense_date=date(2026, 12, 11),
            expense_type=self.exp_type,
            amount=Decimal('250.00'),
            description='مصروف إداري',
            user=self.admin,
            payment_mode='paid_vault',
            vault=self.vault,
        )
        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transaction(tx_id=voucher.vault_transaction_id, user=self.admin, reason='محاولة')

    def test_aud003_sales_order_stock_delta_and_manual_vault_and_settlements_gl(self):
        """AUD-003: SO edit stock delta, manual vault deposit/withdraw + reversal, and customer settlement + reversal all hit GL."""
        # 1. SalesOrder edit stock delta
        order = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2026, 12, 11),
            items_data=[{'product': self.prod, 'quantity': Decimal('10'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        if not order.stock_posted:
            SalesOrderService._post_order_stock_and_ledger(order, self.admin)
        # Edit qty from 10 -> 14 (+4 units * 50 WAC = +200 COGS delta)
        SalesOrderService.update_order(
            order,
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2026, 12, 11),
            items_data=[{'product': self.prod, 'quantity': Decimal('14'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        cogs_jes = JournalEntry.objects.filter(source_model='salesorder', source_id=order.pk, status='posted')
        self.assertGreaterEqual(cogs_jes.count(), 3)

        # 2. Manual deposit + reversal
        dep_tx = TreasuryService.deposit_funds(self.vault, Decimal('1000.00'), self.admin, 'إيداع نقدي')
        self.assertTrue(JournalEntry.objects.filter(source_model='vaulttransaction', source_id=dep_tx.pk, status='posted').exists())
        TreasuryService.reverse_vault_transaction(tx_id=dep_tx.pk, user=self.admin, reason='عكس إيداع')
        self.assertFalse(JournalEntry.objects.filter(source_model='vaulttransaction', source_id=dep_tx.pk, status='posted').exists())

        # 3. Customer settlement + reversal
        ctx, _ = CustomerAccountService.record_settlement(
            customer=self.customer, direction='credit', amount=Decimal('100.00'),
            reason_note='خصم تسوية', user=self.admin,
        )
        self.assertTrue(JournalEntry.objects.filter(source_model='customertransaction', source_id=ctx.pk, status='posted').exists())
        CustomerAccountService.reverse_settlement(ctx.pk, self.admin, reason_note='عكس تسوية')
        self.assertFalse(JournalEntry.objects.filter(source_model='customertransaction', source_id=ctx.pk, status='posted').exists())

    def test_aud005_manual_journal_reverse_view_blocks_system_journal(self):
        """AUD-005: /finance/journals/<pk>/reverse/ must refuse reversing non-manual (ERP-generated) journals."""
        col = CollectionService.record_collection(
            customer=self.customer, vault=self.vault, amount=Decimal('300.00'),
            user=self.admin, collection_date=date(2026, 12, 11),
        )
        je = JournalEntry.objects.get(source_model='collection', source_id=col.pk, status='posted')
        self.client.force_login(self.admin)
        resp = self.client.post(reverse('accounting_journal_reverse', args=[je.pk]), {'reason': 'محاولة'})
        self.assertEqual(resp.status_code, 302)
        je.refresh_from_db()
        self.assertEqual(je.status, 'posted')

    def test_aud010_custom_expense_account_reconciles_pnl_and_balance_sheet_and_cashflow_export(self):
        """AUD-010: Custom expense account appears in P&L matching Balance Sheet Net Income; cash_flow export returns xlsx."""
        custom_exp = Account.objects.create(
            code='6950', name='مصروف صيانة مخصص', account_type='expense',
            normal_balance='debit', allow_manual_posting=True,
        )
        AccountingPostingService.post_journal_entry(
            entry_date=date(2026, 12, 11),
            description='مصروف مخصص',
            lines_data=[
                {'account': custom_exp, 'debit': Decimal('450.00'), 'credit': Decimal('0.00')},
                {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('450.00')},
            ],
            user=self.admin,
            source_type='manual',
        )
        pnl = FinancialReportingService.get_monthly_pnl(2026)
        bs = FinancialReportingService.get_balance_sheet(date(2026, 12, 31))
        self.assertEqual(pnl['ytd']['other_expenses'], Decimal('450.00'))
        self.assertEqual(pnl['ytd']['net_profit'], bs['current_net_income'])
        self.assertTrue(bs['is_balanced'])

        self.client.force_login(self.admin)
        resp = self.client.get(reverse('accounting_statements_export') + '?tab=cash_flow&start_date=2026-01-01&end_date=2026-12-31')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('WEA_CashFlow_', resp['Content-Disposition'])

    def test_finance_routes_rbac_and_filtered_export(self):
        """Verify all GET /finance/* routes return 200 for superadmin and 403 for unauthorized rep."""
        get_urls = [
            reverse('accounting_accounts_list'),
            reverse('accounting_journals_list'),
            reverse('accounting_journal_create'),
            reverse('accounting_expenses_list'),
            reverse('accounting_expense_create'),
            reverse('accounting_expenses_export'),
            reverse('accounting_vendor_bills_list'),
            reverse('accounting_vendor_bill_create'),
            reverse('accounting_periods_list'),
            reverse('accounting_statements'),
            reverse('accounting_statements_export'),
        ]
        self.client.force_login(self.admin)
        for url in get_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Admin failed on {url}")

        self.client.force_login(self.rep)
        for url in get_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 403, f"Rep should be 403 on {url}")

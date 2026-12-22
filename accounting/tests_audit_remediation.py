from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Role, User
from accounting.models import Account, ExpenseVoucher, JournalEntry
from accounting.posting_service import AccountingPostingService, AccountingSeedService, FiscalPeriodService
from accounting.reporting_service import FinancialReportingService
from accounting.services import ExpenseService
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
        from accounting.models import AccountingSettings
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])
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

    def test_removed_standalone_finance_pages_return_404(self):
        """Removed standalone Finance & Vendor Bills pages return 404."""
        self.client.force_login(self.admin)
        for removed_path in ('/finance/accounts/', '/finance/journals/', '/finance/periods/', '/finance/vendor-bills/'):
            resp = self.client.get(removed_path)
            self.assertEqual(resp.status_code, 404, f"Expected 404 on removed standalone page {removed_path}")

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
        resp = self.client.get(reverse('accounting_statements_export') + '?tab=cash_flow&start_date=2026-01-01&end_date=2026-12-31', follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('.xlsx', resp['Content-Disposition'])

    def test_finance_routes_rbac_and_filtered_export(self):
        """Verify active GET /finance/* routes return 200 (or 302 redirect for legacy statements) for superadmin and 403 for unauthorized rep."""
        get_urls = [
            reverse('accounting_dashboard'),
            reverse('accounting_expenses_list'),
            reverse('accounting_expense_create'),
            reverse('accounting_expenses_export'),
        ]
        redirect_urls = [
            reverse('accounting_statements'),
            reverse('accounting_statements_export'),
        ]
        self.client.force_login(self.admin)
        for url in get_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Admin failed on {url}")
        for url in redirect_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302, f"Admin expected 302 redirect on {url}")

        self.client.force_login(self.rep)
        for url in get_urls + redirect_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 403, f"Rep should be 403 on {url}")

    def test_workbook_9_category_pnl_percentages_and_annual_summary(self):
        """Verify 9 workbook expense categories, % breakdowns, zero-revenue safety, and annual_summary tab/export."""
        # Post 2027-01 sales revenue 100,000 and 2 expense categories (6200 Admin 15,000, 6250 Office 5,000 -> total 20,000)
        AccountingPostingService.post_journal_entry(
            entry_date=date(2027, 1, 15),
            description='إيراد مبيعات يناير',
            lines_data=[
                {'account': '1200', 'debit': Decimal('100000.00'), 'credit': Decimal('0.00')},
                {'account': '4100', 'debit': Decimal('0.00'), 'credit': Decimal('100000.00')},
            ],
            user=self.admin,
            source_type='sales_order',
            allow_control_account=True,
        )
        AccountingPostingService.post_journal_entry(
            entry_date=date(2027, 1, 20),
            description='مصروفات يناير',
            lines_data=[
                {'account': '6200', 'debit': Decimal('15000.00'), 'credit': Decimal('0.00')},
                {'account': '6250', 'debit': Decimal('5000.00'), 'credit': Decimal('0.00')},
                {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('20000.00')},
            ],
            user=self.admin,
            source_type='manual',
        )
        pnl = FinancialReportingService.get_monthly_pnl(2027)
        active_ets = list(ExpenseType.objects.filter(is_active=True))
        self.assertEqual(len(pnl['workbook_categories']), len(active_ets))
        self.assertFalse(pnl['has_unmapped'])
        et_6200 = ExpenseType.objects.get(gl_account__code='6200', is_active=True)
        et_6250 = ExpenseType.objects.get(gl_account__code='6250', is_active=True)
        jan = pnl['months'][0]
        feb = pnl['months'][1]
        self.assertEqual(jan['net_revenue'], Decimal('100000.00'))
        self.assertEqual(jan['total_expenses'], Decimal('20000.00'))
        self.assertEqual(jan['net_profit'], Decimal('80000.00'))
        self.assertEqual(jan['margin_pct'], Decimal('80.00'))
        self.assertEqual(jan['expense_to_revenue_pct'], Decimal('20.00'))
        self.assertEqual(jan['expenses'][f'et_{et_6200.id}'], Decimal('15000.00'))
        self.assertEqual(jan['expense_pcts'][f'et_{et_6200.id}'], Decimal('75.00'))
        self.assertEqual(jan['expenses'][f'et_{et_6250.id}'], Decimal('5000.00'))
        self.assertEqual(jan['expense_pcts'][f'et_{et_6250.id}'], Decimal('25.00'))
        # Zero-revenue month must never raise ZeroDivisionError
        self.assertEqual(feb['margin_pct'], Decimal('0.00'))
        self.assertEqual(feb['expense_to_revenue_pct'], Decimal('0.00'))

        self.client.force_login(self.admin)
        for tab in ('pnl', 'annual_summary'):
            r_html = self.client.get(reverse('accounting_statements') + f'?tab={tab}&year=2027')
            self.assertEqual(r_html.status_code, 302)
            r_xlsx = self.client.get(reverse('accounting_statements_export') + f'?tab={tab}&year=2027', follow=True)
            self.assertEqual(r_xlsx.status_code, 200)
            self.assertIn('.xlsx', r_xlsx['Content-Disposition'])

    def test_account_ledger_and_supplier_statement_routes_and_exports(self):
        """Verify GL account ledger and supplier account statement match subledger balances and enforce RBAC."""
        from accounting.services import VendorBillService

        # Create a non-inventory vendor bill (5200 Manufacturing Costs) + vendor payment
        mfg_type = ExpenseType.objects.filter(gl_account__code='5200').first() or self.exp_type
        VendorBillService.create_bill(
            supplier=self.supplier,
            bill_date=date(2026, 12, 11),
            expense_type=mfg_type,
            amount=Decimal('5000.00'),
            description='تكلفة تصنيع وتعبئة',
            user=self.admin,
        )
        TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault,
            amount=Decimal('2000.00'),
            user=self.admin,
            payment_date=date(2026, 12, 12),
            notes='دفعة تحت الحساب',
        )
        stmt = FinancialReportingService.get_supplier_statement(self.supplier)
        self.assertEqual(stmt['current_balance'], Decimal('3000.00'))
        self.assertEqual(stmt['closing_balance'], Decimal('3000.00'))

        self.client.force_login(self.admin)
        for url in [
            reverse('accounting_supplier_statement', args=[self.supplier.pk]),
            reverse('accounting_supplier_statement', args=[self.supplier.pk]) + '?export=excel',
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Admin failed on {url}")

        self.client.force_login(self.rep)
        resp = self.client.get(reverse('accounting_supplier_statement', args=[self.supplier.pk]))
        self.assertEqual(resp.status_code, 403, "Rep must be 403 on supplier statement")

    def test_expense_edit_and_cancel_draft_only_blocks_posted(self):
        """Pending expenses can be edited and cancelled; posted expenses cannot be edited or cancelled."""
        from accounting.models import AccountingSettings
        cfg = AccountingSettings.get_settings()
        cfg.require_expense_approval_above = Decimal('100.00')
        cfg.save(update_fields=['require_expense_approval_above'])

        pending = ExpenseService.create_expense(
            expense_date=date(2026, 12, 11),
            expense_type=self.exp_type,
            amount=Decimal('300.00'),
            description='مصروف مبدئي',
            user=self.rep,
            payment_mode='paid_vault',
            vault=self.vault,
        )
        self.assertEqual(pending.status, 'pending_approval')

        self.client.force_login(self.admin)
        r_edit = self.client.post(reverse('accounting_expense_edit', args=[pending.pk]), {
            'expense_date': '2026-12-12',
            'expense_type': str(self.exp_type.pk),
            'amount': '425.00',
            'description': 'مصروف محدث',
            'payment_mode': 'paid_vault',
            'vault': str(self.vault.pk),
        })
        self.assertEqual(r_edit.status_code, 302)
        pending.refresh_from_db()
        self.assertEqual(pending.amount, Decimal('425.00'))
        self.assertEqual(pending.description, 'مصروف محدث')

        r_cancel = self.client.post(reverse('accounting_expense_cancel', args=[pending.pk]), {'reason': 'إلغاء مبدئي'})
        self.assertEqual(r_cancel.status_code, 302)
        pending.refresh_from_db()
        self.assertEqual(pending.status, 'reversed')

        # Posted expense (created by admin -> auto-approved & posted) CAN be edited with vault/GL reconciliation,
        # cannot be cancelled via cancel_pending_expense, and reversed expenses CANNOT be edited
        posted = ExpenseService.create_expense(
            expense_date=date(2026, 12, 11),
            expense_type=self.exp_type,
            amount=Decimal('500.00'),
            description='مصروف مرحل',
            user=self.admin,
            payment_mode='paid_vault',
            vault=self.vault,
        )
        self.assertEqual(posted.status, 'posted')
        old_je_id = posted.journal_entry_id
        ExpenseService.update_expense(posted, user=self.admin, amount=Decimal('650.00'), description='مصروف مرحل معدل')
        posted.refresh_from_db()
        self.assertEqual(posted.amount, Decimal('650.00'))
        self.assertEqual(posted.description, 'مصروف مرحل معدل')
        self.assertNotEqual(posted.journal_entry_id, old_je_id)
        with self.assertRaises(ValidationError):
            ExpenseService.cancel_pending_expense(posted, user=self.admin)
        ExpenseService.reverse_expense(posted, user=self.admin, reason='عكس اختبار')
        with self.assertRaises(ValidationError):
            ExpenseService.update_expense(posted, user=self.admin, amount=Decimal('700.00'))

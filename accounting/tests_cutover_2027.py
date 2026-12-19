import io
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role
from accounting.erp_integration import ERPAccountingBridge
from accounting.models import (
    Account,
    AccountingSettings,
    FiscalPeriod,
    JournalEntry,
    JournalEntryLine,
)
from accounting.posting_service import (
    DEFAULT_WEA_COA,
    AccountingPostingService,
    AccountingSeedService,
    FiscalPeriodService,
)
from accounting.reporting_service import FinancialReportingService
from accounting.services import ExpenseService, RevenueService
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from hr.models import Employee, EmployeeAdvance, PayrollEntry, PayrollRun
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area, ExpenseType, PurchaseSettings, SalesSettings
from purchases.models import PurchaseOrder
from purchases.services import PurchaseOrderService, PurchaseReturnOrderService
from sales.models import Collection, CustomerAccount, CustomerTransaction, SalesOrder
from sales.services import CollectionService, SalesOrderService, SalesReturnOrderService
from treasury.models import Vault, VendorAccount, VendorTransaction
from treasury.services import TreasuryService

User = get_user_model()


class AccountingCutover2027Tests(TestCase):
    """
    End-to-end verification of:
    - Safe defaults (`auto_post_operational_entries=False`, `cutover_date=2027-01-01`)
    - COA integrity & settings mappings
    - January 1, 2027 opening-balance cutover (dry-run, guardrails, vault GL classification, 0.00 variance)
    - Pre-cutover operational date guard (prevents double-counting 2026 history after 2027-01-01 cutover)
    - Full 2027 operational cycle (Purchases, Purchase Returns, Vendor Payments, Sales, Sales Returns,
      Collections, Manual Vault Tx, Vault Transfers, Revenue/Expense Vouchers, HR Advances & Payroll)
    - Strict GL P&L breakdown (Gross Sales, Sales Returns, Other Revenue, Net Revenue, COGS, Gross Profit,
      Operating Expenses, Net Profit) across service, HTML, PDF, and Excel exports
    - Idempotency, concurrency race recovery, atomic rollback on closed periods, and cross-period reversals
    """

    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts(force=True)
        FiscalPeriodService.ensure_fiscal_year(2026)
        FiscalPeriodService.ensure_fiscal_year(2027)

        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'Super Admin', 'is_super': True, 'is_active': True},
        )
        self.admin = User.objects.create_superuser(
            username='cutover_admin',
            email='cutover_admin@wea.local',
            password='Password123!',
            role=self.super_role,
        )
        self.custodian = User.objects.create_user(
            username='vault_custodian',
            email='custodian@wea.local',
            password='Password123!',
        )

        self.area = Area.objects.create(name='القاهرة', code='CAI-CUT')
        self.brick = Area.objects.create(name='مدينة نصر', code='NSR-CUT', parent=self.area)

        self.wh = Warehouse.objects.create(name='المخزن الرئيسي', is_active=True, is_main=True)
        self.cat = ProductCategory.objects.create(name='أدوية عامة', code='CUT-CAT')
        self.prod_a = Product.objects.create(
            name='WEA Med A',
            sku_code='MED-A',
            category=self.cat,
            default_purchase_cost=Decimal('50.00'),
            is_active=True,
        )
        self.prod_b = Product.objects.create(
            name='WEA Med B',
            sku_code='MED-B',
            category=self.cat,
            default_purchase_cost=Decimal('120.00'),
            is_active=True,
        )

        self.customer = Contact.objects.create(
            name='صيدلية الأمل',
            is_customer=True,
            status='customer',
            area=self.area,
            brick=self.brick,
            created_by=self.admin,
        )
        self.supplier = Contact.objects.create(
            name='شركة المورد الدوائي',
            is_supplier=True,
            status='customer',
            area=self.area,
            created_by=self.admin,
        )

        # Vault 1: Central Cash Vault WITH an assigned_user (must map to 1110, NOT 1130!)
        self.cash_vault = Vault.objects.create(
            name='الخزنة الرئيسية',
            vault_type='cash',
            is_rep_vault=False,
            assigned_user=self.custodian,
            current_balance=Decimal('50000.00'),
            is_active=True,
        )
        # Vault 2: Bank Vault -> 1120
        self.bank_vault = Vault.objects.create(
            name='حساب البنك الأهلي',
            vault_type='bank',
            is_rep_vault=False,
            current_balance=Decimal('30000.00'),
            is_active=True,
        )
        # Vault 3: Rep Custody Vault -> 1130
        self.rep_vault = Vault.objects.create(
            name='عهدة مندوب التحصيل',
            vault_type='cash',
            is_rep_vault=True,
            assigned_user=self.custodian,
            current_balance=Decimal('4000.00'),
            is_active=True,
        )

        self.emp = Employee.objects.create(
            employee_code='EMP-CUT-01',
            full_name='أحمد محمود',
            user=self.custodian,
            basic_salary=Decimal('6000.00'),
            default_allowances=Decimal('1000.00'),
            employment_status='active',
        )

        # Ensure approval is not required by default unless explicitly tested
        ss = SalesSettings.get_settings()
        ss.require_manager_approval = False
        ss.save()
        ps = PurchaseSettings.get_settings()
        ps.require_manager_approval = False
        ps.save()

    def _seed_pre_2027_subledgers(self):
        """Seeds realistic end-of-2026 subledger balances while auto_post_operational_entries=False."""
        cfg = AccountingPostingService.get_settings()
        cfg.auto_post_operational_entries = False
        cfg.save(update_fields=['auto_post_operational_entries'])

        # Inventory: 100 units of prod_a @ 50.00 = 5,000.00
        InventoryStock.objects.create(
            warehouse=self.wh,
            product=self.prod_a,
            qty_on_hand=Decimal('100.00'),
            qty_reserved=Decimal('0.00'),
            product_cost=Decimal('50.00'),
        )
        # Customer AR: 12,000.00 backed by CustomerTransaction (0.00 drift)
        c_acc = CustomerAccount.get_or_create_for_customer(self.customer)
        c_acc.current_balance = Decimal('12000.00')
        c_acc.save(update_fields=['current_balance'])
        CustomerTransaction.objects.create(
            account=c_acc,
            transaction_type='debit',
            reason='opening_balance',
            transaction_date=date(2026, 12, 31),
            debit=Decimal('12000.00'),
            credit=Decimal('0.00'),
            running_balance=Decimal('12000.00'),
            description='رصيد سابق نهاية 2026',
            created_by=self.admin,
        )
        # Vendor AP: 8,000.00 backed by VendorTransaction (0.00 drift)
        v_acc = VendorAccount.get_or_create_for_supplier(self.supplier)
        v_acc.current_balance = Decimal('8000.00')
        v_acc.save(update_fields=['current_balance'])
        VendorTransaction.objects.create(
            account=v_acc,
            transaction_type='credit',
            reason='opening_balance',
            transaction_date=date(2026, 12, 31),
            credit=Decimal('8000.00'),
            debit=Decimal('0.00'),
            running_balance=Decimal('8000.00'),
            description='رصيد مورد سابق نهاية 2026',
            created_by=self.admin,
        )
        # Disbursed Employee Advance: 2,000.00 remaining
        EmployeeAdvance.objects.create(
            advance_number='ADV-2026-0001',
            employee=self.emp,
            advance_date=date(2026, 12, 15),
            payout_mode='vault_disbursement',
            amount=Decimal('2000.00'),
            installments_count=2,
            monthly_installment=Decimal('1000.00'),
            start_year=2027,
            start_month=1,
            repaid_amount=Decimal('0.00'),
            remaining_amount=Decimal('2000.00'),
            status='disbursed',
            created_by=self.admin,
        )

    def test_default_auto_post_false_and_coa_integrity(self):
        cfg = AccountingSettings.get_settings()
        self.assertFalse(cfg.auto_post_operational_entries)
        self.assertEqual(str(cfg.cutover_date), '2027-01-01')

        for code, _, _, exp_type, exp_norm, _, exp_ctrl, _, exp_manual in DEFAULT_WEA_COA:
            acc = Account.objects.get(code=code)
            self.assertTrue(acc.is_active)
            self.assertEqual(acc.account_type, exp_type)
            self.assertEqual(acc.normal_balance, exp_norm)
            self.assertEqual(acc.is_control_account, exp_ctrl)
            self.assertEqual(acc.allow_manual_posting, exp_manual)

        self.assertEqual(cfg.sales_revenue_account.code, '4100')
        self.assertEqual(cfg.sales_returns_account.code, '4110')
        self.assertEqual(cfg.other_revenue_account.code, '4200')
        self.assertEqual(cfg.cogs_account.code, '5100')
        self.assertEqual(cfg.inventory_account.code, '1300')
        self.assertEqual(cfg.ar_account.code, '1200')
        self.assertEqual(cfg.ap_account.code, '2100')

    def test_jan_2027_opening_balance_cutover_and_vault_classification(self):
        self._seed_pre_2027_subledgers()

        # 1. Dry-run writes zero records and correctly separates central cash vault (with custodian) into 1110 vs rep vault into 1130
        out = io.StringIO()
        call_command('accounting_init_opening_balances', '--cutoff-date', '2027-01-01', stdout=out)
        preview = out.getvalue()
        self.assertEqual(JournalEntry.objects.count(), 0)
        self.assertIn('1110 Cash Vaults        :      50,000.00 EGP', preview)
        self.assertIn('1120 Bank & Wallets     :      30,000.00 EGP', preview)
        self.assertIn('1130 Rep Custody Vaults :       4,000.00 EGP', preview)
        self.assertIn('DRY-RUN COMPLETE', preview)

        # 2. --apply without exact confirmation is rejected
        with self.assertRaises(CommandError):
            call_command('accounting_init_opening_balances', '--cutoff-date', '2027-01-01', '--apply')

        # 3. --apply with exact confirmation posts balanced JE, keeps auto_post=False, and achieves 0.00 variance
        out_apply = io.StringIO()
        call_command(
            'accounting_init_opening_balances',
            '--cutoff-date', '2027-01-01',
            '--apply',
            '--confirm', 'POST OPENING 2027-01-01',
            '--actor', self.admin.username,
            stdout=out_apply,
        )
        apply_text = out_apply.getvalue()
        self.assertIn('[APPLIED]', apply_text)
        self.assertIn('All 6 control accounts reconciled with 0.00 variance.', apply_text)

        cfg = AccountingSettings.get_settings()
        self.assertFalse(cfg.auto_post_operational_entries)
        self.assertEqual(cfg.cutover_date, date(2027, 1, 1))

        je = JournalEntry.objects.get(source_event_key='opening_balance:2027-01-01')
        self.assertEqual(je.status, 'posted')
        self.assertEqual(je.total_debit, je.total_credit)

        # Verify exact GL account split for 1110 vs 1120 vs 1130
        line_by_code = {l.account.code: l.debit - l.credit for l in je.lines.select_related('account')}
        self.assertEqual(line_by_code['1110'], Decimal('50000.00'))
        self.assertEqual(line_by_code['1120'], Decimal('30000.00'))
        self.assertEqual(line_by_code['1130'], Decimal('4000.00'))
        self.assertEqual(line_by_code['1200'], Decimal('12000.00'))
        self.assertEqual(line_by_code['1300'], Decimal('5000.00'))
        self.assertEqual(line_by_code['1400'], Decimal('2000.00'))
        self.assertEqual(line_by_code['2100'], Decimal('-8000.00'))
        self.assertEqual(line_by_code['3300'], Decimal('-95000.00'))

        # Verify all 6 reconciliation rows have 0.00 variance
        rec = FinancialReportingService.get_subledger_reconciliation()
        for row in rec:
            self.assertTrue(row['is_matched'], f"Expected 0.00 variance on {row['label']}, got {row['variance']}")

        # 4. Re-running --apply is idempotent (no second JE created)
        call_command(
            'accounting_init_opening_balances',
            '--cutoff-date', '2027-01-01',
            '--apply',
            '--confirm', 'POST OPENING 2027-01-01',
            stdout=io.StringIO(),
        )
        self.assertEqual(JournalEntry.objects.filter(source_type='opening_balance').count(), 1)

    def test_cutover_blocks_on_ar_drift_without_override(self):
        self._seed_pre_2027_subledgers()
        # Introduce deliberate AR drift (current_balance differs from ledger sum)
        c_acc = CustomerAccount.objects.get(customer=self.customer)
        c_acc.current_balance = Decimal('15000.00')
        c_acc.save(update_fields=['current_balance'])

        out = io.StringIO()
        call_command('accounting_init_opening_balances', '--cutoff-date', '2027-01-01', stdout=out)
        self.assertIn('AR subledger drift detected', out.getvalue())

        with self.assertRaises(CommandError):
            call_command(
                'accounting_init_opening_balances',
                '--cutoff-date', '2027-01-01',
                '--apply',
                '--confirm', 'POST OPENING 2027-01-01',
                stdout=io.StringIO(),
            )
        self.assertEqual(JournalEntry.objects.count(), 0)

    def test_pre_cutover_date_guard_prevents_double_counting(self):
        self._seed_pre_2027_subledgers()
        call_command(
            'accounting_init_opening_balances',
            '--cutoff-date', '2027-01-01',
            '--apply',
            '--confirm', 'POST OPENING 2027-01-01',
            stdout=io.StringIO(),
        )
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])

        # Pre-cutover 2026-12-20 SalesOrder must NOT post a GL JE after 2027-01-01 cutover
        pre_so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2026, 12, 20),
            items_data=[{'product': self.prod_a, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        self.assertEqual(
            JournalEntry.objects.filter(source_model='salesorder', source_id=pre_so.pk).count(),
            0,
        )

        # Post-cutover 2027-01-10 SalesOrder MUST post both Revenue and COGS JEs
        post_so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2027, 1, 10),
            items_data=[{'product': self.prod_a, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        self.assertEqual(
            JournalEntry.objects.filter(source_model='salesorder', source_id=post_so.pk, status='posted').count(),
            2,
        )

    def test_full_2027_operational_cycle_pnl_bs_cf_and_zero_variance(self):
        self._seed_pre_2027_subledgers()
        call_command(
            'accounting_init_opening_balances',
            '--cutoff-date', '2027-01-01',
            '--apply',
            '--confirm', 'POST OPENING 2027-01-01',
            stdout=io.StringIO(),
        )
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])

        # 1. Pending/unapproved SalesOrder does NOT post to GL
        ss = SalesSettings.get_settings()
        ss.require_manager_approval = True
        ss.apply_stock_on_submission = False
        ss.apply_financial_on_submission = False
        ss.save()
        from django.contrib.auth.models import Permission
        from accounts.models import RoleModuleScope
        clerk_role, _ = Role.objects.get_or_create(
            name='sales_clerk_test',
            defaults={'display_name': 'Sales Clerk', 'is_super': False, 'is_active': True},
        )
        create_perm = Permission.objects.filter(codename='sales:orders/create').first()
        if create_perm:
            clerk_role.permissions.add(create_perm)
        RoleModuleScope.objects.update_or_create(
            role=clerk_role, module='inventory',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )
        RoleModuleScope.objects.update_or_create(
            role=clerk_role, module='sales',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )
        non_approver = User.objects.create_user(
            username='rep_no_app', password='Password123!', role=clerk_role
        )
        pending_so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2027, 1, 3),
            items_data=[{'product': self.prod_a, 'quantity': Decimal('2'), 'unit_price': Decimal('100.00')}],
            user=non_approver,
        )
        self.assertEqual(pending_so.status, 'pending')
        self.assertEqual(JournalEntry.objects.filter(source_model='salesorder', source_id=pending_so.pk).count(), 0)
        ss.require_manager_approval = False
        ss.save()

        # 2. Purchase Order with 10% item discount (10 * 100 - 10% = 900.00 -> landed cost = 90.00/unit)
        po = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.wh,
            order_date=date(2027, 1, 5),
            items_data=[{
                'product': self.prod_b,
                'quantity': Decimal('10'),
                'unit_price': Decimal('100.00'),
                'discount_percentage': Decimal('10.00'),
            }],
            user=self.admin,
        )
        self.assertEqual(po.grand_total, Decimal('900.00'))
        st_b = InventoryStock.objects.get(warehouse=self.wh, product=self.prod_b)
        self.assertEqual(st_b.product_cost, Decimal('90.00'))

        # Edit PO quantity 10 -> 12 (net +2 units @ 90 = +180.00 -> total 1080.00)
        PurchaseOrderService.update_order(
            po,
            supplier=self.supplier,
            target_warehouse=self.wh,
            order_date=date(2027, 1, 5),
            items_data=[{
                'product': self.prod_b,
                'quantity': Decimal('12'),
                'unit_price': Decimal('100.00'),
                'discount_percentage': Decimal('10.00'),
            }],
            user=self.admin,
        )
        po.refresh_from_db()
        self.assertEqual(po.grand_total, Decimal('1080.00'))

        # Purchase Return: return 2 units of prod_b (180.00)
        PurchaseReturnOrderService.create_return_order(
            supplier=self.supplier,
            warehouse=self.wh,
            purchase_order=po,
            order_date=date(2027, 1, 6),
            items_data=[{'product': self.prod_b, 'quantity': Decimal('2'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )

        # Vendor Payment: pay 500.00 from cash_vault (reduces AP, ZERO P&L expense!)
        vp = TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.cash_vault,
            amount=Decimal('500.00'),
            user=self.admin,
            purchase_order=po,
            payment_date=date(2027, 1, 7),
        )
        # Edit vendor payment: 500 -> 600 and switch to bank_vault
        TreasuryService.update_vendor_payment(
            vp,
            self.admin,
            amount=Decimal('600.00'),
            vault=self.bank_vault,
            payment_date=date(2027, 1, 7),
            reason='تصحيح المبلغ والخزنة',
        )

        # 3. Sales Order with custom discount & 14% tax
        # 10 units prod_a @ 100 = 1,000; custom discount 100 -> 900 net; 14% item tax = 140 -> grand_total = 1,040
        # COGS = 10 * 50 = 500
        so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2027, 1, 10),
            items_data=[{
                'product': self.prod_a,
                'quantity': Decimal('10'),
                'unit_price': Decimal('100.00'),
                'tax_percentage': Decimal('14.00'),
            }],
            user=self.admin,
            custom_discount_amount=Decimal('100.00'),
            custom_discount_mode='amount',
        )
        self.assertEqual(so.grand_total, Decimal('1040.00'))
        self.assertEqual(so.tax_amount, Decimal('140.00'))

        # Edit SO: qty 10 -> 12 (subtotal 1200, custom disc 100 -> 1100 net, tax 168 -> grand 1268; COGS = 12 * 50 = 600)
        SalesOrderService.update_order(
            so,
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2027, 1, 10),
            items_data=[{
                'product': self.prod_a,
                'quantity': Decimal('12'),
                'unit_price': Decimal('100.00'),
                'tax_percentage': Decimal('14.00'),
            }],
            user=self.admin,
            custom_discount_amount=Decimal('100.00'),
            custom_discount_mode='amount',
        )
        so.refresh_from_db()
        self.assertEqual(so.grand_total, Decimal('1268.00'))

        so_item = so.items.first()
        # Sales Return 1: 2 resalable units of prod_a @ 100 + 14% tax (grand=228, net=200, tax=28; COGS rev=100 -> 1300)
        SalesReturnOrderService.create_return_order(
            sales_order=so,
            target_warehouse=self.wh,
            order_date=date(2027, 1, 12),
            items_data=[{
                'original_item': so_item,
                'product': self.prod_a,
                'quantity': Decimal('2'),
                'unit_price': Decimal('100.00'),
                'tax_percentage': Decimal('14.00'),
                'condition': 'resalable',
            }],
            user=self.admin,
        )
        # Sales Return 2: 1 damaged unit of prod_a @ 100 + 14% tax (grand=114, net=100, tax=14; damaged COGS=50 -> 5300)
        SalesReturnOrderService.create_return_order(
            sales_order=so,
            target_warehouse=self.wh,
            order_date=date(2027, 1, 13),
            items_data=[{
                'original_item': so_item,
                'product': self.prod_a,
                'quantity': Decimal('1'),
                'unit_price': Decimal('100.00'),
                'tax_percentage': Decimal('14.00'),
                'condition': 'damaged',
            }],
            user=self.admin,
        )

        # 4. Customer Collection: 500.00 into cash_vault (reduces AR, ZERO revenue!)
        col = CollectionService.record_collection(
            customer=self.customer,
            vault=self.cash_vault,
            amount=Decimal('500.00'),
            user=self.admin,
            sales_order=so,
            collection_date=date(2027, 1, 15),
        )
        CollectionService.update_collection(
            col,
            self.admin,
            amount=Decimal('700.00'),
            collection_date=date(2027, 1, 15),
            reason='تحديث مبلغ التحصيل',
        )

        # 5. Manual Vault Deposit & Withdrawal + Vault Transfer -> ZERO fake P&L revenue or expense!
        TreasuryService.deposit_funds(
            self.cash_vault, Decimal('10000.00'), self.admin, 'تمويل شريك', transaction_date=date(2027, 1, 16)
        )
        TreasuryService.withdraw_funds(
            self.cash_vault, Decimal('2000.00'), self.admin, 'مسحوبات شريك', transaction_date=date(2027, 1, 16)
        )
        TreasuryService.transfer_funds(
            self.cash_vault, self.bank_vault, Decimal('5000.00'), self.admin, description='إيداع بنكي'
        )

        # 6. Genuine Other Revenue Voucher (4200): 250.00
        RevenueService.create_revenue(
            revenue_date=date(2027, 1, 18),
            amount=Decimal('250.00'),
            description='إيراد استشارات عرضية',
            vault=self.cash_vault,
            user=self.admin,
        )

        # 7. Operating Expense Voucher (paid_vault): create 300 -> edit to 350
        exp_type = ExpenseType.objects.filter(is_active=True, gl_account__code='6200').first()
        exp = ExpenseService.create_expense(
            expense_date=date(2027, 1, 20),
            expense_type=exp_type,
            amount=Decimal('300.00'),
            description='مصروف إداري يناير',
            vault=self.cash_vault,
            user=self.admin,
        )
        ExpenseService.update_expense(
            exp,
            user=self.admin,
            amount=Decimal('350.00'),
            expense_date=date(2027, 1, 20),
        )

        # 8. HR Advance cash repayment (500.00) + Payroll accrual & partial disbursement
        adv = EmployeeAdvance.objects.get(advance_number='ADV-2026-0001')
        EmployeeAdvanceService._build_installments(adv)
        EmployeeAdvanceService.record_cash_repayment(
            adv, vault=self.cash_vault, amount=Decimal('500.00'), actor=self.admin, payment_date=date(2027, 1, 22)
        )
        run = PayrollRun.objects.create(
            run_code='PR-2027-01',
            year=2027,
            month=1,
            period_start=date(2027, 1, 1),
            period_end=date(2027, 1, 31),
            status='draft',
            created_by=self.admin,
        )
        p_entry = PayrollEntry.objects.create(
            payroll_run=run,
            employee=self.emp,
            basic_salary=Decimal('6000.00'),
            allowances=Decimal('1000.00'),
            advance_deduction=Decimal('500.00'),
            insurance_deduction=Decimal('200.00'),
        )
        p_entry.recalculate_totals()
        PayrollService.approve_payroll_run(run, actor=self.admin)
        # Disbursement settles 2200 Salaries Payable -> ZERO duplicate salary expense!
        disb = PayrollService.disburse_entry(
            p_entry, vault=self.bank_vault, amount=Decimal('3000.00'), actor=self.admin, payment_date=date(2027, 1, 31)
        )
        # Reverse & re-disburse to test full lifecycle
        PayrollService.reverse_disbursement(disb, actor=self.admin, reason='تصحيح صرف', reversal_date=date(2027, 1, 31))
        PayrollService.disburse_entry(
            p_entry, vault=self.bank_vault, amount=Decimal('3000.00'), actor=self.admin, payment_date=date(2027, 1, 31)
        )

        # --- VERIFY OFFICIAL GL FINANCIAL STATEMENTS ---
        pnl = FinancialReportingService.get_monthly_pnl(2027)
        jan = pnl['months'][0]

        # Gross Sales Revenue (4100) = 1268 - 168 tax = 1,100.00 (NOT inflated by collections or manual vault deposit!)
        self.assertEqual(jan['sales_revenue'], Decimal('1100.00'))
        # Sales Returns (4110) = 3/12 of 1,100.00 (prorating parent order's 100.00 custom discount!) = 275.00
        self.assertEqual(jan['sales_returns'], Decimal('275.00'))
        # Other Revenue (4200) = 250.00 ONLY (manual 10,000 deposit went to 3400 Equity, NOT 4200!)
        self.assertEqual(jan['other_revenue'], Decimal('250.00'))
        # Net Revenue = 1100 - 275 + 250 = 1075.00
        self.assertEqual(jan['net_revenue'], Decimal('1075.00'))
        # COGS (5100) = 600 (12*50) - 100 (2*50 resalable) - 50 (1*50 damaged) = 450.00
        self.assertEqual(jan['cogs'], Decimal('450.00'))
        # Gross Profit = 1075 - 450 = 625.00
        self.assertEqual(jan['gross_profit'], Decimal('625.00'))
        # Expenses = 350 (admin expense) + 50 (5300 damaged shrinkage) + 7000 (6100 payroll accrual) = 7400.00
        # (Manual 2,000 withdrawal went to 3400 Equity; Vendor payment 600 hit 2100 AP; Payroll disb 3000 hit 2200!)
        self.assertEqual(jan['total_expenses'], Decimal('7400.00'))
        self.assertEqual(jan['net_profit'], Decimal('-6775.00'))
        self.assertEqual(pnl['ytd']['net_profit'], Decimal('-6775.00'))

        # Trial Balance MUST be balanced
        tb = FinancialReportingService.get_trial_balance(date(2027, 1, 1), date(2027, 1, 31))
        self.assertTrue(tb['is_balanced'])

        # Balance Sheet MUST be balanced AND match P&L Net Profit
        bs = FinancialReportingService.get_balance_sheet(date(2027, 1, 31))
        self.assertTrue(bs['is_balanced'])
        self.assertEqual(bs['current_net_income'], pnl['ytd']['net_profit'])

        # Cash Flow closing cash MUST match Balance Sheet total cash (1110 + 1120 + 1130)
        cf = FinancialReportingService.get_cash_flow(date(2027, 1, 1), date(2027, 1, 31))
        bs_cash = sum(
            (a['balance'] for a in bs['assets'] if a['code'] in ('1110', '1120', '1130')),
            Decimal('0.00'),
        )
        self.assertEqual(cf['closing_cash'], bs_cash)

        # ALL 6 Subledger Control Accounts MUST reconcile with 0.00 variance!
        rec = FinancialReportingService.get_subledger_reconciliation()
        for row in rec:
            self.assertTrue(
                row['is_matched'],
                f"Subledger mismatch on {row['label']}: GL={row['gl_balance']}, Sub={row['subledger_balance']}, Var={row['variance']}",
            )

        # Verify UI HTML, PDF, and Excel endpoints render full P&L breakdown cleanly
        self.client.force_login(self.admin)
        for tab_name in ('pnl', 'annual_summary'):
            html_resp = self.client.get(f"{reverse('accounting_statements')}?tab={tab_name}&year=2027")
            self.assertEqual(html_resp.status_code, 200)
            body = html_resp.content.decode('utf-8')
            self.assertIn('إيرادات المبيعات', body)
            self.assertIn('مرتجعات المبيعات', body)
            self.assertIn('إيرادات أخرى', body)
            self.assertIn('مجمل الربح', body)
            self.assertEqual(html_resp.context['pnl']['ytd']['sales_revenue'], Decimal('1100.00'))
            self.assertEqual(html_resp.context['pnl']['ytd']['gross_profit'], Decimal('625.00'))

            pdf_resp = self.client.get(f"{reverse('accounting_statements_export')}?tab={tab_name}&year=2027&format=pdf")
            self.assertEqual(pdf_resp.status_code, 200)
            self.assertEqual(pdf_resp['Content-Type'], 'application/pdf')

            xlsx_resp = self.client.get(f"{reverse('accounting_statements_export')}?tab={tab_name}&year=2027&format=excel")
            self.assertEqual(xlsx_resp.status_code, 200)
            self.assertIn('spreadsheetml', xlsx_resp['Content-Type'])

    def test_idempotency_concurrency_atomic_rollback_and_cross_period_reversal(self):
        self._seed_pre_2027_subledgers()
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])

        # 1. Idempotent repeated posting returns exact same JE
        so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2027, 1, 10),
            items_data=[{'product': self.prod_a, 'quantity': Decimal('4'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        je_1 = ERPAccountingBridge.on_sales_order_financial_posted(so, self.admin)
        je_2 = ERPAccountingBridge.on_sales_order_financial_posted(so, self.admin)
        self.assertEqual(je_1.pk, je_2.pk)
        self.assertEqual(
            JournalEntry.objects.filter(source_event_key=f"so:fin:post:{so.pk}", status='posted').count(),
            1,
        )

        # 2. Concurrency IntegrityError recovery returns existing active JE cleanly
        existing_je = AccountingPostingService.post_journal_entry(
            entry_date=date(2027, 1, 11),
            description='Concurrency idempotency test',
            lines_data=[
                {'account': '6200', 'debit': Decimal('100.00'), 'credit': Decimal('0.00')},
                {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('100.00')},
            ],
            user=self.admin,
            source_type='manual',
            source_event_key='race:test:key:1',
        )
        # Simulate race: initial lookup misses, create raises IntegrityError, recovery returns existing_je
        with patch.object(JournalEntry.objects, 'create', side_effect=IntegrityError('duplicate key')):
            orig_filter = JournalEntry.objects.filter
            calls = {'n': 0}

            def _sim_race_filter(*args, **kwargs):
                calls['n'] += 1
                if calls['n'] == 1 and kwargs.get('source_event_key') == 'race:test:key:1':
                    return JournalEntry.objects.none()
                return orig_filter(*args, **kwargs)

            with patch.object(JournalEntry.objects, 'filter', side_effect=_sim_race_filter):
                recovered = AccountingPostingService.post_journal_entry(
                    entry_date=date(2027, 1, 11),
                    description='Concurrency idempotency test',
                    lines_data=[
                        {'account': '6200', 'debit': Decimal('100.00'), 'credit': Decimal('0.00')},
                        {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('100.00')},
                    ],
                    user=self.admin,
                    source_type='manual',
                    source_event_key='race:test:key:1',
                )
        self.assertEqual(recovered.pk, existing_je.pk)

        # 3. Atomic rollback on closed fiscal period: zero partial stock/ledger/JE mutation
        feb_period = FiscalPeriod.objects.get(year=2027, month=2)
        FiscalPeriodService.close_period(feb_period, self.admin)
        stock_before = InventoryStock.objects.get(warehouse=self.wh, product=self.prod_a).qty_on_hand
        ar_before = CustomerAccount.objects.get(customer=self.customer).current_balance
        so_count_before = SalesOrder.objects.count()
        je_count_before = JournalEntry.objects.count()

        with self.assertRaises(ValidationError):
            SalesOrderService.create_order(
                customer=self.customer,
                source_warehouse=self.wh,
                order_date=date(2027, 2, 10),
                items_data=[{'product': self.prod_a, 'quantity': Decimal('3'), 'unit_price': Decimal('100.00')}],
                user=self.admin,
            )

        self.assertEqual(InventoryStock.objects.get(warehouse=self.wh, product=self.prod_a).qty_on_hand, stock_before)
        self.assertEqual(CustomerAccount.objects.get(customer=self.customer).current_balance, ar_before)
        self.assertEqual(SalesOrder.objects.count(), so_count_before)
        self.assertEqual(JournalEntry.objects.count(), je_count_before)

        # Reopen Feb 2027, close Jan 2027, and verify cross-period reversal preserves immutable Jan JE
        FiscalPeriodService.reopen_period(feb_period, self.admin, reason='اختبار عكس عابر للفترات')
        exp_type = ExpenseType.objects.filter(is_active=True, gl_account__code='6200').first()
        jan_exp = ExpenseService.create_expense(
            expense_date=date(2027, 1, 25),
            expense_type=exp_type,
            amount=Decimal('400.00'),
            description='مصروف يناير قبل الإغلاق',
            vault=self.cash_vault,
            user=self.admin,
        )
        orig_je_id = jan_exp.journal_entry_id

        jan_period = FiscalPeriod.objects.get(year=2027, month=1)
        FiscalPeriodService.close_period(jan_period, self.admin)

        # Reversing in closed Jan fails
        with self.assertRaises(ValidationError):
            ExpenseService.reverse_expense(jan_exp, self.admin, reason='محاولة في فترة مغلقة', reversal_date=date(2027, 1, 28))

        # Reversing in open Feb 2027 succeeds cleanly and preserves original Jan JE
        ExpenseService.reverse_expense(jan_exp, self.admin, reason='عكس عابر للفترات', reversal_date=date(2027, 2, 5))
        orig_je = JournalEntry.objects.get(pk=orig_je_id)
        self.assertEqual(orig_je.status, 'reversed')
        self.assertEqual(orig_je.entry_date, date(2027, 1, 25))
        rev_je = JournalEntry.objects.get(reversed_entry=orig_je)
        self.assertEqual(rev_je.entry_date, date(2027, 2, 5))
        self.assertEqual(rev_je.status, 'posted')

        # Cumulative 2027 P&L nets the reversed 400.00 expense to 0.00 and Trial Balance stays balanced
        pnl = FinancialReportingService.get_monthly_pnl(2027)
        self.assertEqual(pnl['months'][0]['total_expenses'] + pnl['months'][1]['total_expenses'], Decimal('100.00'))
        tb = FinancialReportingService.get_trial_balance(date(2027, 1, 1), date(2027, 2, 28))
        self.assertTrue(tb['is_balanced'])

    def test_pre_cutover_pnl_banner_and_export_parity(self):
        """
        Option A verification: when auto_post_operational_entries=True and cutover_date=2027-01-01,
        viewing a pre-cutover year (2026) with historical operational SalesOrders and 0 posted sales JEs:
        - Keeps P&L strictly GL-driven (sales_revenue=0.00, cogs=0.00, gross_profit=0.00)
        - Surfaces a clear Arabic pre_cutover_notice referencing 2027-01-01 on HTML, PDF, and Excel
        - Shows a quick link to jump to 2027
        - Clears the notice for 2027 once a 2027 SalesOrder posts revenue into the GL
        """
        # Seed stock and create a 2026 historical SalesOrder while auto_post is disabled
        self._seed_pre_2027_subledgers()
        so_2026 = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2026, 6, 15),
            items_data=[{'product': self.prod_a, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        self.assertEqual(so_2026.grand_total, Decimal('500.00'))
        self.assertEqual(JournalEntry.objects.filter(source_type='sales_order').count(), 0)

        # Enable auto_post with cutover_date=2027-01-01 (without backfilling 2026)
        cfg = AccountingPostingService.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.cutover_date = date(2027, 1, 1)
        cfg.save(update_fields=['auto_post_operational_entries', 'cutover_date', 'updated_at'])

        pnl_2026 = FinancialReportingService.get_monthly_pnl(2026)
        self.assertEqual(pnl_2026['ytd']['sales_revenue'], Decimal('0.00'))
        self.assertEqual(pnl_2026['ytd']['cogs'], Decimal('0.00'))
        self.assertEqual(pnl_2026['ytd']['gross_profit'], Decimal('0.00'))
        self.assertTrue(pnl_2026['is_pre_cutover_year'])
        self.assertEqual(pnl_2026['auto_post_notice'], '')
        self.assertIn('2027-01-01', pnl_2026['pre_cutover_notice'])
        self.assertEqual(pnl_2026['effective_notice'], pnl_2026['pre_cutover_notice'])

        self.client.force_login(self.admin)
        resp_html = self.client.get(reverse('accounting_statements'), {'tab': 'pnl', 'year': 2026})
        self.assertEqual(resp_html.status_code, 200)
        html = resp_html.content.decode('utf-8')
        self.assertIn('2027-01-01', html)
        self.assertIn('?tab=pnl&year=2027', html)

        resp_pdf = self.client.get(reverse('accounting_statements_export'), {'tab': 'pnl', 'year': 2026, 'format': 'pdf'})
        self.assertEqual(resp_pdf.status_code, 200)
        resp_xlsx = self.client.get(reverse('accounting_statements_export'), {'tab': 'pnl', 'year': 2026, 'format': 'excel'})
        self.assertEqual(resp_xlsx.status_code, 200)

        # Now post a 2027 sale and confirm 2027 P&L has real GL revenue and no pre-cutover notice
        SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2027, 1, 10),
            items_data=[{'product': self.prod_a, 'quantity': Decimal('4'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        pnl_2027 = FinancialReportingService.get_monthly_pnl(2027)
        self.assertEqual(pnl_2027['ytd']['sales_revenue'], Decimal('400.00'))
        self.assertEqual(pnl_2027['pre_cutover_notice'], '')
        self.assertEqual(pnl_2027['effective_notice'], '')
        resp_2027 = self.client.get(reverse('accounting_statements'), {'tab': 'pnl', 'year': 2027})
        self.assertEqual(resp_2027.status_code, 200)
        self.assertNotIn('سنة سابقة لتاريخ بدء الترحيل المحاسبي', resp_2027.content.decode('utf-8'))

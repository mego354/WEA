from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.test import TestCase
from django.utils import timezone

from accounts.models import Role, User
from accounting.models import JournalEntry, JournalEntryLine
from accounting.posting_service import AccountingSeedService, FiscalPeriodService
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryMemo, InventoryStock, Warehouse
from inventory.services import InventoryMemoService
from master_data.models import Area
from purchases.services import PurchaseOrderService, PurchaseReturnOrderService
from sales.models import CustomerAccount, SalesOrder
from sales.services import CollectionService, SalesOrderService, SalesReturnOrderService
from treasury.models import Vault, VendorAccount
from treasury.services import TreasuryService


class Phase5ERPToGLIntegrationAndRegressionTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        from accounting.models import AccountingSettings
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])
        self.sa_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_active': True},
        )
        self.user = User.objects.create_user(
            username='p5_admin', password='Password123!', name='P5 Admin',
            role=self.sa_role, is_superuser=True, is_staff=True,
        )
        self.area = Area.objects.create(name='القاهرة P5', code='P5-CAI', area_type='governorate')
        self.brick = Area.objects.create(name='المعادي P5', code='P5-MAD', area_type='subarea', parent=self.area)
        self.supplier = Contact.objects.create(
            name='مصنع اورجانيك P5', is_supplier=True, is_customer=False, status='customer',
            area=self.area, brick=self.brick, created_by=self.user,
        )
        self.customer = Contact.objects.create(
            name='صيدلية الشفاء P5', is_customer=True, is_supplier=False, status='customer',
            area=self.area, brick=self.brick, created_by=self.user,
        )
        self.cat = ProductCategory.objects.create(name='مكملات P5', code='CAT-P5')
        self.product = Product.objects.create(
            name='ستيس P5', sku_code='SKU-P5', category=self.cat,
            retail_price=Decimal('100.00'), default_purchase_cost=Decimal('40.00'),
        )
        self.warehouse = Warehouse.objects.create(name='مخزن P5', code='WH-P5', is_main=True, area=self.area)
        self.vault_main = Vault.objects.create(
            name='خزنة P5 الرئيسية', vault_type='cash', current_balance=Decimal('50000.00'), area=self.area,
        )
        self.vault_bank = Vault.objects.create(
            name='بنك ADIB P5', vault_type='bank', current_balance=Decimal('100000.00'), area=self.area,
        )

    def _assert_all_journals_balanced(self):
        for je in JournalEntry.objects.filter(status='posted'):
            agg = je.lines.aggregate(dr=Sum('debit'), cr=Sum('credit'))
            self.assertEqual(agg['dr'], agg['cr'], f"Unbalanced JE {je.entry_number}")
            self.assertEqual(agg['dr'], je.total_debit)

    def _gl_balance(self, account_code: str) -> Decimal:
        agg = JournalEntryLine.objects.filter(
            journal_entry__status__in=('posted', 'reversed'), account__code=account_code
        ).aggregate(dr=Sum('debit'), cr=Sum('credit'))
        dr = agg['dr'] or Decimal('0.00')
        cr = agg['cr'] or Decimal('0.00')
        return dr - cr

    def test_full_purchase_sale_return_collection_payment_lifecycle_gl_parity(self):
        today = timezone.localdate()

        # 1. Purchase Order: 10 units @ 40 EGP = 400 EGP -> DR 1300 Inv 400 / CR 2100 AP 400
        po = PurchaseOrderService.create_order(
            supplier=self.supplier, target_warehouse=self.warehouse, order_date=today,
            items_data=[{'product': self.product, 'quantity': 10, 'unit_price': Decimal('40.00')}],
            user=self.user,
        )
        self.assertEqual(self._gl_balance('1300'), Decimal('400.00'))
        self.assertEqual(self._gl_balance('2100'), Decimal('-400.00'))
        self.assertEqual(VendorAccount.objects.get(supplier=self.supplier).current_balance, Decimal('400.00'))

        # 2. Vendor Payment: 250 EGP from Bank -> DR 2100 AP 250 / CR 1120 Bank 250
        vp = TreasuryService.record_vendor_payment(
            supplier=self.supplier, vault=self.vault_bank, amount=Decimal('250.00'),
            user=self.user, purchase_order=po,
        )
        self.assertEqual(self._gl_balance('2100'), Decimal('-150.00'))
        self.assertEqual(VendorAccount.objects.get(supplier=self.supplier).current_balance, Decimal('150.00'))

        # 3. Sales Order: 4 units @ 100 EGP = 400 EGP -> DR 1200 AR 400 / CR 4100 Sales 400; DR 5100 COGS 160 / CR 1300 Inv 160
        so = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=self.warehouse, order_date=today,
            items_data=[{'product': self.product, 'quantity': 4, 'unit_price': Decimal('100.00')}],
            user=self.user,
        )
        self.assertEqual(self._gl_balance('1200'), Decimal('400.00'))
        self.assertEqual(self._gl_balance('4100'), Decimal('-400.00'))
        self.assertEqual(self._gl_balance('5100'), Decimal('160.00'))
        self.assertEqual(self._gl_balance('1300'), Decimal('240.00'))  # 400 - 160 = 6 units * 40 WAC!

        # 4. Collection: 300 EGP into Cash Vault -> DR 1110 Cash 300 / CR 1200 AR 300
        col = CollectionService.record_collection(
            customer=self.customer, vault=self.vault_main, amount=Decimal('300.00'),
            user=self.user, sales_order=so,
        )
        self.assertEqual(self._gl_balance('1200'), Decimal('100.00'))
        self.assertEqual(CustomerAccount.objects.get(customer=self.customer).current_balance, Decimal('100.00'))

        # 5. Collection Edit: 300 -> 350 EGP -> Net delta +50 DR 1110 / CR 1200
        CollectionService.update_collection(
            col, user=self.user, amount=Decimal('350.00'), vault=self.vault_main,
            collection_date=today, payment_method='cash', reason='تصحيح المبلغ'
        )
        self.assertEqual(self._gl_balance('1200'), Decimal('50.00'))
        self.assertEqual(CustomerAccount.objects.get(customer=self.customer).current_balance, Decimal('50.00'))

        # 6. Sales Return: 1 resalable unit + 1 damaged unit (200 EGP total, 40 resalable inv + 40 damaged shrinkage)
        orig_item = so.items.first()
        sret = SalesReturnOrderService.create_return_order(
            sales_order=so, target_warehouse=self.warehouse, order_date=today,
            items_data=[
                {'original_item': orig_item, 'product': self.product, 'quantity': 1, 'unit_price': Decimal('100.00'), 'condition': 'resalable'},
                {'original_item': orig_item, 'product': self.product, 'quantity': 1, 'unit_price': Decimal('100.00'), 'condition': 'damaged'},
            ],
            user=self.user,
        )
        self.assertEqual(self._gl_balance('4110'), Decimal('200.00'))  # Sales returns debit
        self.assertEqual(self._gl_balance('1300'), Decimal('280.00'))  # 240 + 40 resalable (damaged NOT added to inventory!)
        self.assertEqual(self._gl_balance('5300'), Decimal('40.00'))   # Damaged written off to shrinkage!
        self.assertEqual(self._gl_balance('5100'), Decimal('80.00'))   # 160 - 80 COGS reversed!

        # 7. Vault Transfer: 1000 EGP Cash -> Bank
        TreasuryService.transfer_funds(self.vault_main, self.vault_bank, Decimal('1000.00'), self.user)
        # 8. Manual Standalone Inventory Memo posts GL; system memos did NOT double-post
        memo = InventoryMemoService.create_memo(
            warehouse=self.warehouse, memo_type='inward', statement='زيادة جرد يدوية',
            items_data=[{'product': self.product, 'quantity': 2, 'unit_cost': Decimal('40.00')}],
            user=self.user,
        )
        self.assertEqual(self._gl_balance('1300'), Decimal('360.00'))  # 280 + 80
        InventoryMemoService.reverse_memo(memo, self.user, reason='تصحيح جرد')
        self.assertEqual(self._gl_balance('1300'), Decimal('280.00'))

        # Verify every single posted journal in DB is strictly balanced
        self._assert_all_journals_balanced()

    def test_closed_fiscal_period_blocks_sales_order_posting(self):
        period = FiscalPeriodService.get_period_for_date(date(2027, 3, 15))
        # Seed stock first in open period
        InventoryMemoService.create_memo(
            warehouse=self.warehouse, memo_type='inward', statement='رصيد افتتاحي',
            items_data=[{'product': self.product, 'quantity': 5, 'unit_cost': Decimal('40.00')}],
            user=self.user,
        )
        FiscalPeriodService.close_period(period, self.user)
        with self.assertRaises(ValidationError):
            SalesOrderService.create_order(
                customer=self.customer, source_warehouse=self.warehouse, order_date=date(2027, 3, 15),
                items_data=[{'product': self.product, 'quantity': 1, 'unit_price': Decimal('100.00')}],
                user=self.user,
            )

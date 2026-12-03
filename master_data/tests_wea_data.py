"""
Comprehensive isolated-DB test suite for master_data.wea_data:
- wea_reset (dry-run, confirmation, production/SQLite guard, PROTECT, consistency, Contact #6489,
  master preservation, stock/vault reset, rollback, snapshots, audit log, notification cleanup)
- wea_import (contacts, areas, statuses, GPS, #6489, visits, agreements, sales/returns/snapshots,
  customer accounting, purchases/returns, vendor accounting, non-empty refusal, dry-run, validate-only, reports)
- wea_reconcile (three-way comparison, debit/credit conventions, discrepancies, non-zero exit)
"""
import io
import json
import os
import tempfile
from decimal import Decimal
from unittest.mock import patch

import openpyxl
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Role, SecurityAuditLog, User
from activities.models import Agreement, AgreementType, ApprovalAuditLog, Visit
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactAddress
from inventory.models import InventoryLot, InventoryMemo, InventoryStock, Warehouse
from master_data.models import Area
from master_data.wea_data.reconciliation_service import WeaReconciliationService
from master_data.wea_data.reset_service import WeaResetService
from notifications.models import Notification, NotificationDevice, PushDeliveryAttempt
from purchases.models import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReturnOrder,
    PurchaseReturnOrderItem,
)
from sales.models import (
    Collection,
    CustomerAccount,
    CustomerTransaction,
    SalesOrder,
    SalesOrderItem,
    SalesReturnOrder,
    SalesReturnOrderItem,
)
from treasury.models import (
    Vault,
    VaultTransaction,
    VendorAccount,
    VendorPayment,
    VendorTransaction,
)


def _write_xlsx(path: str, headers: list, rows: list, sheet_name: str = 'Sheet1'):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(headers)
    for r in rows:
        ws.append(r)
    wb.save(path)


class WeaDataResetImportReconcileTests(TestCase):
    """Isolated test-DB suite verifying reset, import, and reconciliation end-to-end."""

    def setUp(self):
        self.role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True}
        )
        self.user = User.objects.create_user(
            username='admin_wea',
            email='admin@wea.test',
            password='pass',
            first_name='Dr. Wael',
            last_name='Atta',
            is_superuser=True,
            is_staff=True,
            role=self.role,
        )
        self.gov = Area.objects.create(name='محافظة الجيزة', code='03')
        self.brick = Area.objects.create(name='المنيب', code='0309', parent=self.gov)
        self.cat = ProductCategory.objects.create(name='WEA')
        self.prod = Product.objects.create(
            sku_code='ST1', name='Steps', category=self.cat,
            default_purchase_cost=Decimal('10.00'),
        )
        self.wh = Warehouse.objects.create(name='المخزن الرئيسي', code='WH-MAIN', is_active=True)
        self.vault = Vault.objects.create(
            serial_num=1001, name='الخزينة الرئيسية - المقر الرئيسي',
            vault_type='cash', is_active=True, current_balance=Decimal('5000.00'),
        )
        self.agr_type = AgreementType.objects.create(name='تعاقد سنوي')

        # Preserved Contact #6489 + its address
        self.preserved_contact = Contact.objects.create(
            serial_num=6489, name='شيماء البقشيشى', code='W0749',
            is_customer=True, status='customer', area=self.gov, brick=self.brick,
        )
        self.preserved_addr = ContactAddress.objects.create(
            contact=self.preserved_contact, title='العنوان الرئيسي',
            area=self.gov, brick=self.brick, is_main=True,
            latitude=Decimal('30.0100000'), longitude=Decimal('31.2100000'),
        )

        # Regular customer & supplier
        self.customer = Contact.objects.create(
            serial_num=10001, name='صيدلية الاختبار', code='W0047',
            is_customer=True, status='customer', area=self.gov, brick=self.brick,
        )
        self.supplier = Contact.objects.create(
            serial_num=16027, name='مصنع سعيد للمكملات الغذائية',
            is_customer=False, is_supplier=True, status='customer', area=self.gov,
        )

        # Sample transactional data
        self.so = SalesOrder.objects.create(
            serial_num=9001, order_number='#9001', customer=self.customer,
            source_warehouse=self.wh, status='invoiced',
            subtotal=Decimal('1400.00'), grand_total=Decimal('1400.00'),
            created_by=self.user,
        )
        SalesOrderItem.objects.create(
            order=self.so, product=self.prod, quantity=Decimal('10'),
            unit_price=Decimal('140.00'), subtotal=Decimal('1400.00'),
        )
        self.sro = SalesReturnOrder.objects.create(
            serial_num=301, order_number='#301', sales_order=self.so,
            customer=self.customer, target_warehouse=self.wh, status='settled',
            subtotal=Decimal('140.00'), grand_total=Decimal('140.00'),
            created_by=self.user,
        )
        SalesReturnOrderItem.objects.create(
            order=self.sro, product=self.prod, quantity=Decimal('1'),
            unit_price=Decimal('140.00'), subtotal=Decimal('140.00'), total=Decimal('140.00'),
        )
        self.col = Collection.objects.create(
            serial_num=15001, customer=self.customer, vault=self.vault,
            amount=Decimal('500.00'), payment_method='cash', created_by=self.user,
        )
        self.ca, _ = CustomerAccount.objects.get_or_create(customer=self.customer)
        self.ca.current_balance = Decimal('760.00')
        self.ca.save()
        CustomerTransaction.objects.create(
            serial=20001, account=self.ca, transaction_type='debit', reason='sales',
            debit=Decimal('1400.00'), credit=Decimal('0.00'), running_balance=Decimal('1400.00'),
            description='sales #9001',
        )
        CustomerTransaction.objects.create(
            serial=20002, account=self.ca, transaction_type='credit', reason='sales_return',
            debit=Decimal('0.00'), credit=Decimal('140.00'), running_balance=Decimal('1260.00'),
            description='return #301',
        )
        CustomerTransaction.objects.create(
            serial=20003, account=self.ca, transaction_type='credit', reason='collection',
            debit=Decimal('0.00'), credit=Decimal('500.00'), running_balance=Decimal('760.00'),
            description='col #15001',
        )

        self.po = PurchaseOrder.objects.create(
            serial_num=25, order_number='#25', supplier=self.supplier,
            target_warehouse=self.wh, status='settled',
            subtotal=Decimal('1000.00'), grand_total=Decimal('1000.00'),
            created_by=self.user,
        )
        PurchaseOrderItem.objects.create(
            order=self.po, item_order=1, product=self.prod, quantity=Decimal('100'),
            unit_price=Decimal('10.00'), subtotal=Decimal('1000.00'), total_price=Decimal('1000.00'),
        )
        self.pro = PurchaseReturnOrder.objects.create(
            serial_num=3, order_number='#3', purchase_order=self.po,
            supplier=self.supplier, warehouse=self.wh, status='settled',
            subtotal=Decimal('100.00'), grand_total=Decimal('100.00'),
        )
        PurchaseReturnOrderItem.objects.create(
            return_order=self.pro, product=self.prod, quantity=Decimal('10'),
            unit_price=Decimal('10.00'), total_price=Decimal('100.00'),
        )
        self.va, _ = VendorAccount.objects.get_or_create(supplier=self.supplier)
        self.va.current_balance = Decimal('900.00')
        self.va.save()
        VendorTransaction.objects.create(
            serial=50001, account=self.va, purchase_order=self.po,
            transaction_type='credit', reason='purchase',
            credit=Decimal('1000.00'), debit=Decimal('0.00'), running_balance=Decimal('1000.00'),
            description='po #25',
        )
        VendorTransaction.objects.create(
            serial=50002, account=self.va,
            transaction_type='debit', reason='purchase_returns',
            credit=Decimal('0.00'), debit=Decimal('100.00'), running_balance=Decimal('900.00'),
            description='pr #3',
        )
        self.vp = VendorPayment.objects.create(
            serial_num=10031, supplier=self.supplier, vault=self.vault,
            amount=Decimal('200.00'), status='pending',
        )

        # Stock, Memo, VaultTx, Visit, Agreement, Notification
        self.stock = InventoryStock.objects.create(
            warehouse=self.wh, product=self.prod,
            qty_on_hand=Decimal('50'), qty_reserved=Decimal('5'), product_cost=Decimal('10.00'),
        )
        InventoryLot.objects.create(stock=self.stock, batch_number='B1', quantity=Decimal('50'))
        InventoryMemo.objects.create(memo_number='MEMO-1', memo_type='adjustment', warehouse=self.wh, status='done')
        VaultTransaction.objects.create(
            vault=self.vault, transaction_type='inflow', amount=Decimal('5000.00'),
            running_balance=Decimal('5000.00'), reference_type='opening', description='opening',
        )
        self.visit = Visit.objects.create(
            serial_num=1, contact=self.customer, owner=self.user,
            date=timezone.localdate(), status='finished', approval_status='approved',
        )
        self.agr = Agreement.objects.create(
            serial_num=223, title='اتفاقية اختبار', type=self.agr_type,
            customer=self.customer, amount=Decimal('1000.00'), status='done',
        )
        ApprovalAuditLog.objects.create(
            record_type='visit', visit=self.visit, action='approved', actor=self.user,
        )
        notif = Notification.objects.create(
            recipient=self.user, event_code='sales.order_created', module='sales',
            title='test', body='test', target_model='salesorder', target_object_id=self.so.id,
        )
        dev = NotificationDevice.objects.create(user=self.user, device_token='tok-test-1', platform='android')
        PushDeliveryAttempt.objects.create(notification=notif, device=dev, recipient=self.user, status='sent')

    # ------------------------------------------------------------------
    # RESET TESTS
    # ------------------------------------------------------------------
    def test_reset_dry_run_makes_zero_mutations(self):
        out = io.StringIO()
        call_command('wea_reset', '--sections=all', stdout=out)
        self.assertIn('DRY-RUN', out.getvalue())
        self.assertEqual(SalesOrder.objects.count(), 1)
        self.assertEqual(Contact.objects.count(), 3)
        self.assertEqual(VaultTransaction.objects.count(), 1)

    def test_reset_requires_exact_typed_confirmation(self):
        with self.assertRaises(CommandError):
            call_command('wea_reset', '--sections=visits', '--apply')
        with self.assertRaises(CommandError):
            call_command('wea_reset', '--sections=visits', '--apply', '--confirm=WRONG')
        self.assertEqual(Visit.objects.count(), 1)

    @override_settings(DEBUG=False)
    def test_reset_blocks_production_non_test_db(self):
        with patch('master_data.wea_data.utils.connection') as mock_conn:
            mock_conn.settings_dict = {'NAME': 'C:/prod/db.sqlite3'}
            with self.assertRaises(CommandError) as ctx:
                call_command('wea_reset', '--sections=visits')
            self.assertIn('DEBUG=False', str(ctx.exception))

    def test_reset_blocks_non_sqlite_engine(self):
        with override_settings(DATABASES={'default': {'ENGINE': 'django.db.backends.postgresql', 'NAME': 'wea'}}):
            with self.assertRaises(CommandError) as ctx:
                call_command('wea_reset', '--sections=visits')
            self.assertIn('SQLite', str(ctx.exception))

    def test_reset_contacts_blocked_by_protect_fks_until_dependents_included(self):
        with self.assertRaises(CommandError) as ctx:
            call_command('wea_reset', '--sections=contacts', '--apply', '--confirm=RESET contacts')
        self.assertIn('PROTECT', str(ctx.exception))

    def test_reset_sales_without_customer_accounting_blocked_unless_acknowledged(self):
        with self.assertRaises(CommandError) as ctx:
            call_command('wea_reset', '--sections=sales', '--apply', '--confirm=RESET sales')
        self.assertIn('consistency warnings', str(ctx.exception))

    def test_reset_stock_and_vaults_clear_balances_and_keep_masters(self):
        call_command(
            'wea_reset', '--sections=stock,vaults', '--apply',
            '--confirm=RESET stock,vaults', '--allow-inconsistent',
            stdout=io.StringIO(),
        )
        self.assertEqual(InventoryStock.objects.count(), 0)
        self.assertEqual(InventoryLot.objects.count(), 0)
        self.assertEqual(InventoryMemo.objects.count(), 0)
        self.assertEqual(Warehouse.objects.count(), 1)
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(VaultTransaction.objects.count(), 0)
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('0.00'))
        self.assertEqual(Vault.objects.count(), 1)

    def test_reset_all_preserves_contact_6489_and_masters_and_audits(self):
        pre_audit_count = SecurityAuditLog.objects.count()
        with tempfile.TemporaryDirectory() as snap_dir:
            call_command(
                'wea_reset', '--sections=all', '--apply', '--confirm=RESET all',
                f'--snapshot-dir={snap_dir}', stdout=io.StringIO(),
            )
            snap_files = os.listdir(snap_dir)
            self.assertTrue(any(f.startswith('sales_return_items_snapshot_') for f in snap_files))
            self.assertTrue(any(f.startswith('visits_snapshot_') for f in snap_files))
            self.assertTrue(any(f.startswith('agreements_snapshot_') for f in snap_files))

        # All business sections cleared
        self.assertEqual(SalesOrder.objects.count(), 0)
        self.assertEqual(SalesReturnOrder.objects.count(), 0)
        self.assertEqual(Collection.objects.count(), 0)
        self.assertEqual(CustomerAccount.objects.count(), 0)
        self.assertEqual(CustomerTransaction.objects.count(), 0)
        self.assertEqual(PurchaseOrder.objects.count(), 0)
        self.assertEqual(PurchaseReturnOrder.objects.count(), 0)
        self.assertEqual(VendorAccount.objects.count(), 0)
        self.assertEqual(VendorTransaction.objects.count(), 0)
        self.assertEqual(VendorPayment.objects.count(), 0)
        self.assertEqual(Visit.objects.count(), 0)
        self.assertEqual(Agreement.objects.count(), 0)
        self.assertEqual(InventoryStock.objects.count(), 0)
        self.assertEqual(VaultTransaction.objects.count(), 0)

        # Contact #6489 and its address MUST remain preserved!
        self.assertEqual(Contact.objects.count(), 1)
        self.assertTrue(Contact.objects.filter(serial_num=6489).exists())
        self.assertTrue(ContactAddress.objects.filter(id=self.preserved_addr.id).exists())

        # Masters untouched
        self.assertEqual(User.objects.count(), 1)
        self.assertGreaterEqual(Role.objects.count(), 1)
        self.assertEqual(Area.objects.count(), 2)
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(Warehouse.objects.count(), 1)
        self.assertEqual(Vault.objects.count(), 1)

        # Dangling notifications cleaned & audit log written
        self.assertEqual(Notification.objects.count(), 0)
        self.assertEqual(SecurityAuditLog.objects.count(), pre_audit_count + 1)
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='WEA_DATA_RESET_APPLIED').exists())

    def test_reset_rolls_back_atomically_on_failure(self):
        svc = WeaResetService()
        with patch.object(svc, '_delete_section', side_effect=RuntimeError('injected failure')):
            with self.assertRaises(RuntimeError):
                svc.execute('visits,agreements', apply=True, confirm='RESET visits,agreements')
        self.assertEqual(Visit.objects.count(), 1)
        self.assertEqual(Agreement.objects.count(), 1)

    # ------------------------------------------------------------------
    # IMPORT & RECONCILIATION TESTS (ISOLATED FIXTURES)
    # ------------------------------------------------------------------
    def _build_fixture_dir(self, tmpdir: str):
        _write_xlsx(
            os.path.join(tmpdir, 'Contacts.xlsx'),
            [
                'المعرف', 'الاسم', 'مسلسل', 'الكود', 'حالة العميل - الاسم',
                'المنطقة - الكود', 'المنطقة - المنطقة الرئيسية - الكود',
                'العنوان الرئيسي - الاسم', 'العنوان الرئيسي - العنوان',
                'العنوان الرئيسي - الموقع - الإحداثيات', 'الموبايل',
                'تصنيف العميل', 'التخصص', 'نوع الاكونت', 'MedicalRep',
            ],
            [
                ['u1', 'صيدلية النور', '20001', 'C2001', 'Customer', '0309', '03', 'الفرع الرئيسي', 'شارع الهرم', '29.981962,31.197655', '01000000001', 'A', 'Pharmacist', 'Pharmacy', 'Dr. Wael Atta'],
                ['u2', 'عيادة بدون منطقة', '20002', '', 'Lead', 'UNKNOWN_CODE', '', 'عيادة', 'شارع 2', 'BAD_GPS', '', 'B', 'Pediatrics', 'Clinic', 'Unknown Rep'],
                ['u3', 'مورد المصنع', '16027', '', '<not set>', '0309', '03', 'المصنع', 'المنيب', '', '', '', '', '', ''],
                ['u4', 'محاولة تكرار 6489', '6489', 'FAKE', 'Inactive', '0309', '03', 'مزيف', 'مزيف', '', '', '', '', '', ''],
            ],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'agreements.xlsx'),
            ['مسلسل', 'العنوان', 'الوصف', 'النوع', 'المبلغ', 'الحالة', 'العميل - مسلسل', 'التاريخ', 'المنشء - الاسم'],
            [[300, 'اتفاقية سنوية', 'شروط التعاقد', 'تعاقد سنوي', '5000.00', 'done', '20001', '15/11/2026', 'Dr. Wael Atta']],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'visits1.xlsx'),
            ['المعرف', 'مسلسل', 'العميل - مسلسل', 'المندوب', 'التاريخ', 'الحالة', 'مخططة', 'الإحداثيات', 'ملاحظات'],
            [
                ['v-1', '501', '20001', 'Dr. Wael Atta', '15/11/2026', 'finished', 'نعم', '29.981962,31.197655', 'زيارة أولى'],
            ],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'visits2.xlsx'),
            ['المعرف', 'مسلسل', 'العميل - مسلسل', 'المندوب', 'التاريخ', 'الحالة', 'مخططة', 'الإحداثيات', 'ملاحظات'],
            [
                ['v-1', '501', '20001', 'Dr. Wael Atta', '15/11/2026', 'finished', 'نعم', '29.981962,31.197655', 'مكرر من ملف 1'],
                ['v-2', '502', '20001', 'Dr. Wael Atta', '16/11/2026', 'finished', 'لا', '', 'زيارة غير مخططة'],
            ],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'purchases orders.xlsx'),
            [
                'المعرف', 'تاريخ الإنشاء', 'المنشء - الاسم', 'مسلسل', 'الرقم',
                'العميل - مسلسل', 'العميل - الكود', 'العميل - الاسم',
                'الحالة - الكود', 'الإجمالي', 'الإجمالي النهائي',
                'العناصر - المنتج - الكود', 'العناصر - المنتج - الاسم',
                'العناصر - الكمية', 'العناصر - سعر القطعة', 'العناصر - الكلي', 'العناصر - خصم القطعة %',
            ],
            [['po-1', '10/11/2026 10:00 AM', 'Dr. Wael Atta', '25', '#25', '16027', '', 'مورد المصنع', 'PurchaseOrders:status:settled', '1000.00', '1000.00', 'ST1', 'Steps', '100', '10.00', '1000.00', '0']],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'purchses return.xlsx'),
            [
                'المعرف', 'تاريخ الإنشاء', 'المنشء - الاسم', 'مسلسل', 'الرقم',
                'العميل - مسلسل', 'العميل - الكود', 'العميل - الاسم',
                'الحالة - الكود', 'الإجمالي', 'الإجمالي النهائي',
                'العناصر - المنتج - الكود', 'العناصر - المنتج - الاسم',
                'العناصر - الكمية', 'العناصر - سعر القطعة', 'العناصر - الكلي',
            ],
            [['pr-1', '12/11/2026 10:00 AM', 'Dr. Wael Atta', '3', '#3', '16027', '', 'مورد المصنع', 'PurchaseReturnOrders:status:settled', '100.00', '100.00', 'ST1', 'Steps', '10', '10.00', '100.00']],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'vendors accounts.xlsx'),
            ['AccountID', 'Contact_SerialNum', 'Contact_Name', 'Account_AccountStats_OverdueAmount'],
            [['va-1', '16027', 'مورد المصنع', '900.00']],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'vendor transactions.xlsx'),
            ['المعرف', 'التاريخ', 'نفذ فى', 'السبب', 'السبب - الرقم', 'نوع الحركة', 'دائن', 'مدين', 'الحساب - الاسم', 'نفذ بواسطة - الاسم'],
            [
                ['vt-1', '10/11/2026', '10/11/2026 10:00 AM', 'purchase', '#25', 'credit', '1000.00', '0.00', '[#16027] مورد المصنع', 'Dr. Wael Atta'],
                ['vt-2', '12/11/2026', '12/11/2026 11:00 AM', 'purchase_returns', '#3', 'debit', '0.00', '100.00', '[#16027] مورد المصنع', 'Dr. Wael Atta'],
            ],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'vendor-payments.xlsx'),
            ['ID', 'رقم التسلسل', 'تاريخ الإنشاء', 'اسم المنشء', 'الكمية', 'طريقة الدفع', 'اسم حالة التحصيل', 'رقم تسلسل جهة الإتصال', 'اسم جهة الإتصال'],
            [['vp-1', '10000', '13/11/2026 09:00 AM', 'Dr. Wael Atta', '200.00', 'cash', 'Pending', '16027', 'مورد المصنع']],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'sales orders.xlsx'),
            [
                'المعرف', 'تاريخ الإنشاء', 'المنشء - الاسم', 'مسلسل', 'الرقم',
                'العميل - مسلسل', 'العميل - الكود', 'العميل - الاسم',
                'الحالة - الكود', 'الإجمالي', 'الإجمالي النهائي',
                'العناصر - المنتج - الكود', 'العناصر - المنتج - الاسم',
                'العناصر - الكمية', 'العناصر - سعر القطعة', 'العناصر - خصم القطعة %', 'العناصر - السعر بعد كل الخصومات',
            ],
            [['so-1', '15/11/2026 01:00 PM', 'Dr. Wael Atta', '9001', '#9001', '20001', 'C2001', 'صيدلية النور', 'PurchaseOrders:status:invoiced', '1400.00', '1400.00', 'ST1', 'Steps', '10', '140.00', '0', '1400.00']],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'sales return orders.xlsx'),
            [
                'المعرف', 'تاريخ الإنشاء', 'المنشء - الاسم', 'مسلسل', 'الرقم',
                'العميل - مسلسل', 'العميل - الكود', 'العميل - الاسم',
                'الحالة - الكود', 'عدد الأسطر', 'عدد القطع', 'الإجمالي', 'الإجمالي النهائي',
            ],
            [['sr-1', '16/11/2026 02:00 PM', 'Dr. Wael Atta', '301', '#301', '20001', 'C2001', 'صيدلية النور', 'ReturnOrders:status:settled', '1', '1', '140.00', '140.00']],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'customers accounts.xlsx'),
            ['AccountID', 'Contact_SerialNum', 'Contact_Code', 'Contact_Name', 'Account_AccountStats_OverdueAmount', 'Account_AccountStats_FutureOverdueAmountThisMonth'],
            [
                ['ca-1', '20001', 'C2001', 'صيدلية النور', '760.00', '100.00'],
                ['ca-1', '20001', 'C2001', 'صيدلية النور', '760.00', '100.00'],  # pagination duplicate
            ],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'customer transactions 1.xlsx'),
            ['المعرف', 'التاريخ', 'نفذ فى', 'السبب', 'السبب - الرقم', 'نوع الحركة', 'دائن', 'مدين', 'الحساب - الاسم', 'نفذ بواسطة - الاسم'],
            [
                ['ct-1', '15/11/2026', '15/11/2026 01:00 PM', 'sales', '#9001', 'debit', '0.00', '1400.00', '[C2001] صيدلية النور', 'Dr. Wael Atta'],
                ['ct-2', '16/11/2026', '16/11/2026 02:00 PM', 'returns', '#301', 'credit', '140.00', '0.00', '[C2001] صيدلية النور', 'Dr. Wael Atta'],
            ],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'customer transactions 2.xlsx'),
            ['المعرف', 'التاريخ', 'نفذ فى', 'السبب', 'السبب - الرقم', 'نوع الحركة', 'دائن', 'مدين', 'الحساب - الاسم', 'نفذ بواسطة - الاسم'],
            [
                ['ct-3', '17/11/2026', '17/11/2026 03:00 PM', 'payments', '#15001', 'credit', '500.00', '0.00', '[C2001] صيدلية النور', 'Dr. Wael Atta'],
            ],
        )
        _write_xlsx(
            os.path.join(tmpdir, 'collections.xlsx'),
            ['ID', 'رقم التسلسل', 'تاريخ الإنشاء', 'اسم المنشء', 'الكمية', 'طريقة الدفع', 'اسم حالة التحصيل', 'رقم تسلسل العميل', 'كود العميل', 'اسم العميل'],
            [['col-1', '15001', '17/11/2026 03:00 PM', 'Dr. Wael Atta', '500.00', 'cash', 'Pending', '20001', 'C2001', 'صيدلية النور']],
        )

    def test_import_refuses_non_empty_financial_target(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self._build_fixture_dir(tmpdir)
            with self.assertRaises(CommandError) as ctx:
                call_command('wea_import', '--sections=sales', f'--data-dir={tmpdir}', '--apply')
            self.assertIn('Non-Empty Target Protection', str(ctx.exception))
            self.assertIn('wea_reset --sections sales', str(ctx.exception))

    def test_full_reset_reimport_and_reconciliation_cycle(self):
        # 1. Reset all sections first (preserving #6489 + snapshotting return items)
        with tempfile.TemporaryDirectory() as tmpdir:
            snap_dir = os.path.join(tmpdir, 'snaps')
            report_dir = os.path.join(tmpdir, 'reports')
            call_command(
                'wea_reset', '--sections=all', '--apply', '--confirm=RESET all',
                f'--snapshot-dir={snap_dir}', stdout=io.StringIO(),
            )
            snap_file = [os.path.join(snap_dir, f) for f in os.listdir(snap_dir) if f.startswith('sales_return_items_snapshot_')][0]
            self._build_fixture_dir(tmpdir)

            # 2. Validate-only writes zero rows
            call_command(
                'wea_import', '--sections=all', f'--data-dir={tmpdir}',
                '--validate-only', f'--report-dir={report_dir}', stdout=io.StringIO(),
            )
            self.assertEqual(SalesOrder.objects.count(), 0)
            self.assertEqual(Contact.objects.count(), 1)  # only #6489

            # 3. Dry-run rolls back cleanly
            call_command(
                'wea_import', '--sections=all', f'--data-dir={tmpdir}',
                '--dry-run', f'--return-items-snapshot={snap_file}', stdout=io.StringIO(),
            )
            self.assertEqual(SalesOrder.objects.count(), 0)

            # 4. Apply full import
            call_command(
                'wea_import', '--sections=all', f'--data-dir={tmpdir}',
                '--apply', f'--return-items-snapshot={snap_file}',
                f'--report-dir={report_dir}', stdout=io.StringIO(),
            )

            # Verify Contact #6489 was NEVER overwritten or duplicated
            c6489 = Contact.objects.get(serial_num=6489)
            self.assertEqual(c6489.name, 'شيماء البقشيشى')
            self.assertEqual(c6489.code, 'W0749')

            # Verify Contacts imported without creating new Areas or Users
            self.assertEqual(Area.objects.count(), 2)
            self.assertEqual(User.objects.count(), 1)
            c20001 = Contact.objects.get(serial_num=20001)
            self.assertEqual(c20001.status, 'customer')
            self.assertEqual(c20001.main_address.latitude, Decimal('29.9819620'))
            self.assertEqual(c20001.assigned_team.count(), 1)
            c20002 = Contact.objects.get(serial_num=20002)
            self.assertIsNone(c20002.area)  # unmatched area NOT created

            # Visits deduplicated across visits1.xlsx & visits2.xlsx; zero notification spam
            self.assertEqual(Visit.objects.count(), 2)
            self.assertEqual(Agreement.objects.count(), 1)
            self.assertEqual(Notification.objects.count(), 0)

            # Sales, Returns & recovered Snapshot Items
            self.assertEqual(SalesOrder.objects.count(), 1)
            self.assertEqual(SalesOrderItem.objects.count(), 1)
            self.assertEqual(SalesReturnOrder.objects.count(), 1)
            self.assertEqual(SalesReturnOrderItem.objects.count(), 1)

            # Customer Accounting (debit-positive: 1400 - 140 - 500 = 760)
            ca = CustomerAccount.objects.get(customer=c20001)
            self.assertEqual(ca.current_balance, Decimal('760.00'))
            self.assertEqual(CustomerTransaction.objects.count(), 3)
            self.assertEqual(Collection.objects.count(), 1)
            self.assertIn('Status: Pending', Collection.objects.first().notes)

            # Purchases, Returns + Items, Vendor Accounting (credit-positive: 1000 - 100 = 900)
            self.assertEqual(PurchaseOrder.objects.count(), 1)
            self.assertEqual(PurchaseReturnOrder.objects.count(), 1)
            self.assertEqual(PurchaseReturnOrderItem.objects.count(), 1)
            va = VendorAccount.objects.get(supplier__serial_num=16027)
            self.assertEqual(va.current_balance, Decimal('900.00'))
            vp = VendorPayment.objects.get(serial_num=10000)
            self.assertEqual(vp.status, 'pending')  # Pending preserved, NOT forced to cleared
            self.assertIsNone(vp.debit_transaction)

            # Vault balance untouched by historical imports (still 0.00 after reset)
            self.vault.refresh_from_db()
            self.assertEqual(self.vault.current_balance, Decimal('0.00'))
            self.assertEqual(VaultTransaction.objects.count(), 0)

            # 5. Reconcile passes cleanly when DB matches Excel!
            svc = WeaReconciliationService(data_dir=tmpdir)
            rec = svc.run(side='all', report_dir=report_dir)
            self.assertTrue(rec['passed'])
            self.assertEqual(rec['details']['customers']['db']['net_balance'], Decimal('760.00'))
            self.assertEqual(rec['details']['vendors']['db']['net_payable'], Decimal('900.00'))

            # 6. Inject unexplained discrepancy -> wea_reconcile exits non-zero!
            ca.current_balance = Decimal('999.00')
            ca.save()
            with self.assertRaises(SystemExit) as cm:
                call_command('wea_reconcile', '--side=all', f'--data-dir={tmpdir}', stdout=io.StringIO())
            self.assertNotEqual(cm.exception.code, 0)

    def test_import_visits_and_agreements_fail_clearly_when_files_missing(self):
        call_command('wea_reset', '--sections=visits,agreements', '--apply', '--confirm=RESET visits,agreements', stdout=io.StringIO())
        with tempfile.TemporaryDirectory() as empty_dir:
            with self.assertRaises(CommandError) as ctx1:
                call_command('wea_import', '--sections=visits', f'--data-dir={empty_dir}', '--validate-only')
            self.assertIn('MISSING SOURCE DATA', str(ctx1.exception))
            with self.assertRaises(CommandError) as ctx2:
                call_command('wea_import', '--sections=agreements', f'--data-dir={empty_dir}', '--validate-only')
            self.assertIn('MISSING SOURCE DATA', str(ctx2.exception))


    def test_contacts_import_merges_missing_addresses_for_existing_and_duplicate_rows_and_skips_6489(self):
        """
        Verify WeaImportService._import_contacts:
        - Merges missing addresses + missing GPS under BOTH --on-existing=skip and --on-existing=update
        - Preserves scalar fields under --on-existing=skip
        - Collects and merges multiple addresses when a serial appears multiple times in the same Excel file
        - Keeps Contact #6489 completely frozen (no new address, no GPS enrichment)
        - Is 100% idempotent on repeated imports
        """
        existing = Contact.objects.get(serial_num=10001)
        a_orig = ContactAddress.objects.create(
            contact=existing, title='الفرع الرئيسي', area=self.gov, brick=self.brick,
            street_address='شارع الهرم', is_main=True,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_xlsx(
                os.path.join(tmpdir, 'contacts.xlsx'),
                [
                    'المعرف', 'الاسم', 'مسلسل', 'الكود', 'حالة العميل - الاسم',
                    'المنطقة - الكود', 'المنطقة - المنطقة الرئيسية - الكود',
                    'العنوان الرئيسي - الاسم', 'العنوان الرئيسي - العنوان',
                    'العنوان الرئيسي - الموقع - الإحداثيات', 'الموبايل',
                    'تصنيف العميل', 'التخصص', 'نوع الاكونت', 'MedicalRep',
                ],
                [
                    # Existing contact 10001: same address with NEW GPS, plus a 2nd duplicate row with a NEW branch address
                    ['u1', 'اسم جديد لا يجب أن يُحفظ في وضع skip', '10001', 'W0047', 'Customer', '0309', '03', 'الفرع الرئيسي', '  شارع   الهرم ', '29.981962,31.197655', '010999', 'A', 'Pediatrics', 'Clinic', ''],
                    ['u1b', 'اسم جديد لا يجب أن يُحفظ في وضع skip', '10001', 'W0047', 'Customer', '0309', '03', 'فرع المنيب الثاني', 'شارع البحر الأعظم', '29.990000,31.200000', '', 'A', 'Pediatrics', 'Clinic', ''],
                    # Contact #6489: must stay completely frozen
                    ['u6489', 'تغيير محظور', '6489', 'XXXX', 'Inactive', '0309', '03', 'عنوان جديد محظور', 'شارع محظور', '30.500000,31.500000', '', '', '', '', ''],
                ],
            )
            # Run with --on-existing=skip
            call_command('wea_import', '--sections=contacts', f'--data-dir={tmpdir}', '--on-existing=skip', '--apply', stdout=io.StringIO())
            existing.refresh_from_db()
            self.assertEqual(existing.name, 'صيدلية الاختبار')  # scalar untouched in skip mode
            self.assertEqual(existing.addresses.count(), 2)
            a_orig.refresh_from_db()
            self.assertEqual(a_orig.latitude, Decimal('29.9819620'))  # GPS enriched in place!
            self.assertTrue(existing.addresses.filter(street_address='شارع البحر الأعظم', is_main=False).exists())

            # Contact #6489 untouched
            c6489 = Contact.objects.get(serial_num=6489)
            self.assertEqual(c6489.name, 'شيماء البقشيشى')
            self.assertEqual(c6489.addresses.count(), 1)
            self.assertEqual(c6489.addresses.first().id, self.preserved_addr.id)

            # Repeat import -> 0 new addresses, 0 GPS overwrites
            call_command('wea_import', '--sections=contacts', f'--data-dir={tmpdir}', '--on-existing=update', '--apply', stdout=io.StringIO())
            existing.refresh_from_db()
            self.assertEqual(existing.name, 'اسم جديد لا يجب أن يُحفظ في وضع skip')  # updated in update mode
            self.assertEqual(existing.addresses.count(), 2)  # still 2 (no duplicates!)


    def test_chunked_helper_and_large_import_exceeding_sqlite_param_limit(self):
        """
        Verify chunked() edge cases and that importing >1,200 contacts and >1,200 visits
        with detailed_products M2M succeeds without SQLite 'too many SQL variables'.
        """
        from master_data.wea_data.utils import chunked

        self.assertEqual(list(chunked([], size=500)), [])
        self.assertEqual(list(chunked([1, 2, 3], size=2)), [[1, 2], [3]])
        self.assertEqual(list(chunked({10, 20}, size=2)), [[10, 20]])
        with self.assertRaises(ValueError):
            list(chunked([1], size=0))

        # Reset visits so visits table is empty before importing >1,200 visits
        call_command('wea_reset', '--sections=visits', '--apply', '--confirm=RESET visits', stdout=io.StringIO())

        total_rows = 1250
        with tempfile.TemporaryDirectory() as tmpdir:
            contact_rows = [
                [f'u-{i}', f'عميل {i}', str(30000 + i), '', 'Customer', '0309', '03', f'عنوان {i}', f'شارع {i}', '', '', '', '', '', 'Dr. Wael Atta']
                for i in range(total_rows)
            ]
            _write_xlsx(
                os.path.join(tmpdir, 'contacts.xlsx'),
                [
                    'المعرف', 'الاسم', 'مسلسل', 'الكود', 'حالة العميل - الاسم',
                    'المنطقة - الكود', 'المنطقة - المنطقة الرئيسية - الكود',
                    'العنوان الرئيسي - الاسم', 'العنوان الرئيسي - العنوان',
                    'العنوان الرئيسي - الموقع - الإحداثيات', 'الموبايل',
                    'تصنيف العميل', 'التخصص', 'نوع الاكونت', 'MedicalRep',
                ],
                contact_rows,
            )
            visit_rows = [
                [f'v-{i}', str(50000 + i), str(30000 + i), 'Dr. Wael Atta', '15/11/2026', 'انتهت', 'نعم', '', 'Steps', '00:05:00']
                for i in range(total_rows)
            ]
            _write_xlsx(
                os.path.join(tmpdir, 'visits1.xlsx'),
                ['المعرف', 'مسلسل', 'جهة الاتصال - مسلسل', 'المسؤول - الاسم', 'التاريخ', 'الحالة', 'مخططة', 'الإحداثيات', 'المنتجات المشروحة', 'المدة'],
                visit_rows,
            )

            call_command('wea_import', '--sections=contacts,visits', f'--data-dir={tmpdir}', '--apply', stdout=io.StringIO())

            self.assertEqual(Contact.objects.filter(serial_num__gte=30000).count(), total_rows)
            self.assertEqual(Visit.objects.count(), total_rows)
            self.assertEqual(Visit.detailed_products.through.objects.count(), total_rows)

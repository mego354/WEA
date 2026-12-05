"""
Phase 0 Emergency Security & Financial Integrity Regression Tests.
Covers: SEC-01, SEC-02, SEC-03, SEC-04, SEC-05, SEC-06.
"""
from decimal import Decimal
import json

from django.core.exceptions import ValidationError
from django.template import Context, Template
from django.test import TestCase
from django.utils import timezone

from accounts.models import Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area
from purchases.models import PurchaseOrder, PurchaseOrderItem
from purchases.services import PurchaseOrderService
from sales.models import CustomerAccount, SalesOrder, SalesOrderItem
from sales.services import CollectionService, SalesOrderService
from treasury.models import Vault, VaultTransaction, VendorAccount, VendorInstallment, VendorTransaction
from treasury.services import TreasuryService


class Phase0FinancialIntegrityTests(TestCase):
    def setUp(self):
        self.area = Area.objects.create(name="Cairo P0")
        self.role, _ = Role.objects.get_or_create(name="superadmin", defaults={"is_super": True})
        self.user = User.objects.create_user(
            username="p0_admin",
            password="StrongPassword!123",
            role=self.role,
            is_superuser=True,
            is_staff=True,
        )
        self.warehouse = Warehouse.objects.create(
            name="Main WH P0",
            code="WH-P0",
            is_main=True,
            is_active=True,
            area=self.area,
        )
        self.vault = Vault.objects.create(
            name="Main Vault P0",
            vault_type="cash",
            current_balance=Decimal("50000.00"),
            is_active=True,
            area=self.area,
        )
        self.category = ProductCategory.objects.create(name="Cat P0")
        self.product = Product.objects.create(
            name="Prod P0",
            sku_code="SKU-P0-1",
            category=self.category,
            retail_price=Decimal("100.00"),
            default_purchase_cost=Decimal("50.00"),
        )
        self.supplier = Contact.objects.create(
            name="Supplier P0",
            is_supplier=True,
            is_customer=False,
            status="customer",
            area=self.area,
        )
        self.customer = Contact.objects.create(
            name="Customer P0",
            is_customer=True,
            is_supplier=False,
            status="customer",
            area=self.area,
        )

    def _create_stocked_invoiced_po(self, qty=Decimal("10.00"), unit_price=Decimal("50.00")):
        po = PurchaseOrder.objects.create(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            status="approved",
            created_by=self.user,
            updated_by=self.user,
        )
        PurchaseOrderItem.objects.create(
            order=po,
            item_order=1,
            product=self.product,
            quantity=qty,
            unit_price=unit_price,
        )
        po.recalculate_totals()
        PurchaseOrderService.stock_order(po, self.user)
        PurchaseOrderService.invoice_order(po, self.user)
        po.refresh_from_db()
        return po

    def test_sec01_undo_invoice_marks_tx_reversed_closes_installment_and_prevents_double_deduct_on_delete(self):
        po = self._create_stocked_invoiced_po(qty=Decimal("10.00"), unit_price=Decimal("50.00"))
        account = VendorAccount.objects.get(supplier=self.supplier)
        self.assertEqual(account.current_balance, Decimal("500.00"))

        # Undo invoice
        PurchaseOrderService.undo_invoice(po, self.user)
        po.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(po.status, "picked")
        self.assertEqual(account.current_balance, Decimal("0.00"))
        self.assertFalse(po.is_invoice_posted)

        orig_tx = VendorTransaction.objects.get(purchase_order=po, transaction_type="credit")
        self.assertTrue(orig_tx.is_reversed)
        self.assertIsNotNone(orig_tx.reversal_transaction)
        self.assertFalse(VendorInstallment.objects.filter(transaction=orig_tx, is_settled=False).exists())

        # Second undo_invoice must fail cleanly (idempotent / race-safe)
        with self.assertRaises(ValidationError):
            PurchaseOrderService.undo_invoice(po, self.user)
        account.refresh_from_db()
        self.assertEqual(account.current_balance, Decimal("0.00"))

        # Deleting order after undo_invoice must NOT double-subtract grand_total
        PurchaseOrderService.delete_order(po, self.user)
        account.refresh_from_db()
        self.assertEqual(account.current_balance, Decimal("0.00"))

    def test_sec01_undo_invoice_blocked_when_active_vendor_payment_linked(self):
        po = self._create_stocked_invoiced_po(qty=Decimal("10.00"), unit_price=Decimal("50.00"))
        TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault,
            amount=Decimal("200.00"),
            payment_method="cash",
            user=self.user,
            purchase_order=po,
        )
        with self.assertRaises(ValidationError):
            PurchaseOrderService.undo_invoice(po, self.user)

    def test_sec02_reverse_vault_transaction_blocks_collection_and_vendor_payment_reversals(self):
        # 1. Vendor payment -> reverse -> attempt isolated reversal of vendor_payment_reversal VaultTransaction
        po = self._create_stocked_invoiced_po(qty=Decimal("10.00"), unit_price=Decimal("50.00"))
        vp = TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault,
            amount=Decimal("100.00"),
            payment_method="cash",
            user=self.user,
            purchase_order=po,
        )
        TreasuryService.reverse_vendor_payment(vp, self.user, reason="Test reversal")
        vp_rev_vtx = VaultTransaction.objects.filter(reference_type="vendor_payment_reversal").latest("id")
        bal_before = Vault.objects.get(pk=self.vault.pk).current_balance

        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transaction(vp_rev_vtx.id, self.user, reason="Should fail")
        self.assertEqual(Vault.objects.get(pk=self.vault.pk).current_balance, bal_before)

        # 2. Customer collection -> reverse -> attempt isolated reversal of collection_reversal VaultTransaction
        CustomerAccount.get_or_create_for_customer(self.customer)
        coll = CollectionService.record_collection(
            customer=self.customer,
            vault=self.vault,
            amount=Decimal("150.00"),
            payment_method="cash",
            user=self.user,
        )
        CollectionService.reverse_collection(coll, self.user, reason="Test coll reversal")
        coll_rev_vtx = VaultTransaction.objects.filter(reference_type="collection_reversal").latest("id")
        bal_before = Vault.objects.get(pk=self.vault.pk).current_balance

        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transaction(coll_rev_vtx.id, self.user, reason="Should fail")
        self.assertEqual(Vault.objects.get(pk=self.vault.pk).current_balance, bal_before)

    def test_sec05_split_order_blocks_picked_order(self):
        po = PurchaseOrder.objects.create(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            status="approved",
            created_by=self.user,
            updated_by=self.user,
        )
        item = PurchaseOrderItem.objects.create(
            order=po,
            item_order=1,
            product=self.product,
            quantity=Decimal("10.00"),
            unit_price=Decimal("50.00"),
        )
        po.recalculate_totals()
        PurchaseOrderService.stock_order(po, self.user)
        po.refresh_from_db()
        self.assertEqual(po.status, "picked")

        with self.assertRaises(ValidationError):
            PurchaseOrderService.split_order(po, {item.id: Decimal("5.00")}, self.user)

    def test_sec06_cancel_order_rejects_stale_in_memory_status(self):
        # PurchaseOrder stale cancel after picked
        po = PurchaseOrder.objects.create(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            status="approved",
            created_by=self.user,
            updated_by=self.user,
        )
        PurchaseOrderItem.objects.create(
            order=po,
            item_order=1,
            product=self.product,
            quantity=Decimal("4.00"),
            unit_price=Decimal("50.00"),
        )
        po.recalculate_totals()
        stale_po = PurchaseOrder.objects.get(pk=po.pk)
        PurchaseOrderService.stock_order(po, self.user)
        with self.assertRaises(ValidationError):
            PurchaseOrderService.cancel_order(stale_po, self.user)

        # SalesOrder stale cancel after already cancelled
        InventoryStock.objects.update_or_create(
            warehouse=self.warehouse,
            product=self.product,
            defaults={"qty_on_hand": Decimal("20.00"), "qty_reserved": Decimal("5.00")},
        )
        so = SalesOrder.objects.create(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            status="preparing",
            created_by=self.user,
        )
        SalesOrderItem.objects.create(
            order=so,
            product=self.product,
            quantity=Decimal("5.00"),
            unit_price=Decimal("100.00"),
        )
        stale_so = SalesOrder.objects.get(pk=so.pk)
        SalesOrderService.cancel_order(so, self.user)
        stock = InventoryStock.objects.get(warehouse=self.warehouse, product=self.product)
        self.assertEqual(stock.qty_reserved, Decimal("0.00"))

        with self.assertRaises(ValidationError):
            SalesOrderService.cancel_order(stale_so, self.user)


class Phase0XssSerializationTests(TestCase):
    def test_sec03_sec04_safe_json_script_and_to_json_escape_script_and_quotes(self):
        payload = [
            {
                "title": 'عميل </script><img src=x onerror="alert(1)"> "مقتبس"',
                "full_text": "شارع النيل & <script>alert('xss')</script>",
            }
        ]
        tpl_script = Template('{{ raw_json|safe_json_script:"xss-test-id" }}')
        rendered_script = tpl_script.render(Context({"raw_json": json.dumps(payload, ensure_ascii=False)}))
        self.assertNotIn("</script><img", rendered_script)
        self.assertNotIn("<script>alert", rendered_script)
        self.assertIn("\\u003C/script\\u003E", rendered_script)
        # Extract JSON inside <script> tag and verify Arabic & English round-trip losslessly
        inner_json = rendered_script.split('type="application/json">', 1)[1].rsplit("</script>", 1)[0]
        decoded = json.loads(inner_json)
        self.assertEqual(decoded[0]["title"], payload[0]["title"])
        self.assertEqual(decoded[0]["full_text"], payload[0]["full_text"])

        tpl_attr = Template('<button data-options="{{ opts|to_json }}"></button>')
        rendered_attr = tpl_attr.render(Context({"opts": payload}))
        self.assertNotIn('onerror="alert(1)"', rendered_attr)
        self.assertIn("&quot;", rendered_attr)
        self.assertIn("عميل", rendered_attr)

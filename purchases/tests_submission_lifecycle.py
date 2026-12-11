from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from accounts.models import Permission, Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryLot, InventoryMemo, InventoryStock, Warehouse
from master_data.models import Area, PurchaseSettings
from purchases.models import PurchaseOrder, PurchaseReturnOrder
from purchases.services import PurchaseOrderService, PurchaseReturnOrderService
from treasury.models import VendorAccount, VendorInstallment, VendorTransaction


class PurchaseSubmissionLifecycleMatrixTests(TestCase):
    def setUp(self):
        self.area = Area.objects.create(name="Cairo-PL", code="CAI-PL")
        self.brick = Area.objects.create(name="Nasr-PL", code="NASR-PL", parent=self.area)

        self.buyer_role = Role.objects.create(
            name="buyer_pl_test",
            is_super=False,
            is_active=True,
        )
        self.buyer_role.permissions.set(
            Permission.objects.filter(
                codename__in=["purchases:orders/create", "purchases:returns/create", "purchases:orders/view"]
            )
        )
        self.mgr_role = Role.objects.create(
            name="mgr_pl_test",
            is_super=False,
            is_active=True,
        )
        self.mgr_role.permissions.set(
            Permission.objects.filter(
                codename__in=[
                    "purchases:orders/create",
                    "purchases:orders/approve",
                    "purchases:returns/create",
                    "purchases:returns/approve",
                    "purchases:orders/view",
                ]
            )
        )

        self.buyer = User.objects.create_user(
            username="buyer_pl", password="Password123!", role=self.buyer_role
        )
        self.buyer.assigned_areas.add(self.brick)

        self.manager = User.objects.create_user(
            username="mgr_pl", password="Password123!", role=self.mgr_role, is_superuser=True
        )
        self.manager.assigned_areas.add(self.area)

        self.supplier = Contact.objects.create(
            name="Supplier PL",
            is_supplier=True,
            status="customer",
            account_type="Distributor",
            area=self.brick,
            created_by=self.buyer,
        )
        self.warehouse = Warehouse.objects.create(
            name="WH-PL", assigned_user=self.manager, is_active=True
        )
        self.cat = ProductCategory.objects.create(name="Cat-PL")
        self.product = Product.objects.create(
            name="Prod-PL",
            sku_code="SKU-PL-1",
            category=self.cat,
            retail_price=Decimal("100.00"),
            is_active=True,
        )
        self.stock = InventoryStock.objects.create(
            warehouse=self.warehouse,
            product=self.product,
            qty_on_hand=Decimal("10.00"),
            qty_reserved=Decimal("0.00"),
            product_cost=Decimal("50.00"),
        )
        self._set_flags(False, False, req_approval=True)

    def _set_flags(self, stock_on_sub: bool, fin_on_sub: bool, req_approval: bool = True):
        s = PurchaseSettings.get_settings()
        s.require_manager_approval = req_approval
        s.apply_stock_on_submission = stock_on_sub
        s.apply_financial_on_submission = fin_on_sub
        s.save()

    def _create_po(self, user=None, qty=Decimal("10"), unit_price=Decimal("70.00"), batch="B-PL-1"):
        return PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{
                "product": self.product,
                "quantity": qty,
                "unit_price": unit_price,
                "batch_number": batch,
            }],
            user=user or self.buyer,
        )

    def test_purchase_order_four_combinations_submit_and_approve_no_double_post(self):
        for stock_flag, fin_flag in [(False, False), (True, False), (False, True), (True, True)]:
            with self.subTest(stock_on_sub=stock_flag, fin_on_sub=fin_flag):
                self.stock.refresh_from_db()
                start_qty = self.stock.qty_on_hand
                acct = VendorAccount.get_or_create_for_supplier(self.supplier)
                acct.refresh_from_db()
                start_bal = acct.current_balance

                self._set_flags(stock_flag, fin_flag, req_approval=True)
                po = self._create_po(qty=Decimal("10"), unit_price=Decimal("70.00"))
                self.assertEqual(po.status, "pending")
                self.assertEqual(po.stock_posted, stock_flag)
                self.assertEqual(po.financial_posted, fin_flag)
                self.assertEqual(po.posting_policy_snapshot["apply_stock_on_submission"], stock_flag)
                self.assertEqual(po.posting_policy_snapshot["apply_financial_on_submission"], fin_flag)

                self.stock.refresh_from_db()
                acct.refresh_from_db()
                self.assertEqual(
                    self.stock.qty_on_hand,
                    start_qty + (Decimal("10") if stock_flag else Decimal("0")),
                )
                self.assertEqual(
                    acct.current_balance,
                    start_bal + (Decimal("700.00") if fin_flag else Decimal("0.00")),
                )

                # Flip settings mid-flight; approval must rely on actual posting flags
                self._set_flags(not stock_flag, not fin_flag, req_approval=True)
                PurchaseOrderService.approve_order(po, self.manager)
                po.refresh_from_db()
                self.assertEqual(po.status, "settled")
                self.assertTrue(po.stock_posted)
                self.assertTrue(po.financial_posted)

                self.stock.refresh_from_db()
                acct.refresh_from_db()
                self.assertEqual(self.stock.qty_on_hand, start_qty + Decimal("10"))
                self.assertEqual(acct.current_balance, start_bal + Decimal("700.00"))
                self.assertEqual(
                    VendorTransaction.objects.filter(
                        purchase_order=po, reason="purchase", is_reversed=False
                    ).count(),
                    1,
                )

                with self.assertRaises(ValidationError):
                    PurchaseOrderService.approve_order(po, self.manager)

    def test_purchase_order_reject_insufficient_stock_guard_and_resubmit_and_cancel(self):
        self._set_flags(True, True, req_approval=True)
        po = self._create_po(qty=Decimal("10"), unit_price=Decimal("70.00"), batch="LOT-99")
        self.stock.refresh_from_db()
        acct = VendorAccount.get_or_create_for_supplier(self.supplier)
        self.assertEqual(self.stock.qty_on_hand, Decimal("20.00"))
        # WAC: (10*50 + 10*70) / 20 = 60.00
        self.assertEqual(self.stock.product_cost, Decimal("60.00"))
        self.assertEqual(acct.current_balance, Decimal("700.00"))
        lot = InventoryLot.objects.get(stock=self.stock, batch_number="LOT-99")
        self.assertEqual(lot.quantity, Decimal("10.00"))

        # Consume stock so reversing 10 would go negative -> must raise ValidationError
        self.stock.qty_on_hand = Decimal("5.00")
        self.stock.save(update_fields=["qty_on_hand"])
        with self.assertRaises(ValidationError):
            PurchaseOrderService.reject_order(po, self.manager, reason="Stock consumed")

        # Restore stock and reject cleanly
        self.stock.qty_on_hand = Decimal("20.00")
        self.stock.save(update_fields=["qty_on_hand"])
        PurchaseOrderService.reject_order(po, self.manager, reason="Price error")
        po.refresh_from_db()
        self.stock.refresh_from_db()
        acct.refresh_from_db()
        lot.refresh_from_db()
        self.assertEqual(po.status, "rejected")
        self.assertFalse(po.stock_posted)
        self.assertFalse(po.financial_posted)
        self.assertEqual(self.stock.qty_on_hand, Decimal("10.00"))
        self.assertEqual(lot.quantity, Decimal("0.00"))
        self.assertEqual(acct.current_balance, Decimal("0.00"))
        # Open installments on reversed tx must be closed
        self.assertFalse(
            VendorInstallment.objects.filter(transaction__purchase_order=po, is_settled=False).exists()
        )

        # Resubmit with financial-only enabled, then cancel
        self._set_flags(False, True, req_approval=True)
        PurchaseOrderService.resubmit_order(po, self.buyer)
        po.refresh_from_db()
        acct.refresh_from_db()
        self.assertEqual(po.status, "pending")
        self.assertFalse(po.stock_posted)
        self.assertTrue(po.financial_posted)
        self.assertEqual(acct.current_balance, Decimal("700.00"))

        PurchaseOrderService.cancel_order(po, self.manager)
        po.refresh_from_db()
        acct.refresh_from_db()
        self.assertEqual(po.status, "cancelled")
        self.assertFalse(po.financial_posted)
        self.assertEqual(acct.current_balance, Decimal("0.00"))

    def test_purchase_order_partial_failure_rolls_back_atomically(self):
        self._set_flags(True, True, req_approval=True)
        with patch.object(PurchaseOrderService, "_post_financials", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self._create_po(qty=Decimal("5"))
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.qty_on_hand, Decimal("10.00"))
        self.assertEqual(PurchaseOrder.objects.count(), 0)
        self.assertEqual(InventoryMemo.objects.count(), 0)

    def test_purchase_return_respects_approval_four_combinations_and_reversal(self):
        # Create an auto-approved parent PO with 20 units
        self._set_flags(False, False, req_approval=True)
        parent = self._create_po(user=self.manager, qty=Decimal("20"), unit_price=Decimal("50.00"))
        self.assertEqual(parent.status, "settled")
        orig_item = parent.items.first()

        for stock_flag, fin_flag in [(False, False), (True, False), (False, True), (True, True)]:
            with self.subTest(pr_stock=stock_flag, pr_fin=fin_flag):
                self.stock.refresh_from_db()
                start_qty = self.stock.qty_on_hand
                acct = VendorAccount.get_or_create_for_supplier(self.supplier)
                acct.refresh_from_db()
                start_bal = acct.current_balance

                self._set_flags(stock_flag, fin_flag, req_approval=True)
                ret = PurchaseReturnOrderService.create_return_order(
                    supplier=self.supplier,
                    warehouse=self.warehouse,
                    order_date=timezone.localdate(),
                    items_data=[{
                        "product": self.product,
                        "original_item": orig_item,
                        "quantity": Decimal("2"),
                        "unit_price": Decimal("50.00"),
                    }],
                    user=self.buyer,
                    purchase_order=parent,
                )
                self.assertEqual(ret.status, "pending")
                self.assertEqual(ret.stock_posted, stock_flag)
                self.assertEqual(ret.financial_posted, fin_flag)

                self.stock.refresh_from_db()
                acct.refresh_from_db()
                self.assertEqual(
                    self.stock.qty_on_hand,
                    start_qty - (Decimal("2") if stock_flag else Decimal("0")),
                )
                self.assertEqual(
                    acct.current_balance,
                    start_bal - (Decimal("100.00") if fin_flag else Decimal("0.00")),
                )

                PurchaseReturnOrderService.approve_return_order(ret, self.manager)
                ret.refresh_from_db()
                self.assertEqual(ret.status, "settled")
                self.assertTrue(ret.stock_posted)
                self.assertTrue(ret.financial_posted)

                self.stock.refresh_from_db()
                acct.refresh_from_db()
                self.assertEqual(self.stock.qty_on_hand, start_qty - Decimal("2"))
                self.assertEqual(acct.current_balance, start_bal - Decimal("100.00"))
                self.assertEqual(
                    VendorTransaction.objects.filter(
                        purchase_return_order=ret, is_reversed=False
                    ).count(),
                    1,
                )

        # Reject a submission-posted purchase return and verify stock, balance & installment restore
        self._set_flags(True, True, req_approval=True)
        self.stock.refresh_from_db()
        qty_before = self.stock.qty_on_hand
        acct = VendorAccount.get_or_create_for_supplier(self.supplier)
        bal_before = acct.current_balance
        inst = VendorInstallment.objects.get(transaction__purchase_order=parent)
        inst_open_before = inst.open_amount

        ret_rej = PurchaseReturnOrderService.create_return_order(
            supplier=self.supplier,
            warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{
                "product": self.product,
                "original_item": orig_item,
                "quantity": Decimal("3"),
                "unit_price": Decimal("50.00"),
            }],
            user=self.buyer,
            purchase_order=parent,
        )
        PurchaseReturnOrderService.reject_return_order(ret_rej, self.manager, rejection_reason="Wrong batch")
        ret_rej.refresh_from_db()
        self.stock.refresh_from_db()
        acct.refresh_from_db()
        inst.refresh_from_db()
        self.assertEqual(ret_rej.status, "rejected")
        self.assertFalse(ret_rej.stock_posted)
        self.assertFalse(ret_rej.financial_posted)
        self.assertEqual(self.stock.qty_on_hand, qty_before)
        self.assertEqual(acct.current_balance, bal_before)
        self.assertEqual(inst.open_amount, inst_open_before)

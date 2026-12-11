from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from accounts.models import Permission, Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryMemo, InventoryStock, Warehouse
from master_data.models import Area, SalesSettings
from sales.models import (
    CustomerAccount,
    CustomerTransaction,
    SalesOrder,
    SalesReturnOrder,
)
from sales.services import SalesOrderService, SalesReturnOrderService


class SalesSubmissionLifecycleMatrixTests(TestCase):
    def setUp(self):
        self.area = Area.objects.create(name="Cairo-SL", code="CAI-SL")
        self.brick = Area.objects.create(name="Nasr-SL", code="NASR-SL", parent=self.area)

        self.rep_role = Role.objects.create(
            name="rep_sl_test",
            is_super=False,
            is_active=True,
        )
        self.rep_role.permissions.set(
            Permission.objects.filter(codename__in=["sales:orders/create", "sales:returns/create", "sales:orders/view"])
        )
        self.mgr_role = Role.objects.create(
            name="mgr_sl_test",
            is_super=False,
            is_active=True,
        )
        self.mgr_role.permissions.set(
            Permission.objects.filter(
                codename__in=[
                    "sales:orders/create",
                    "sales:orders/approve",
                    "sales:returns/create",
                    "sales:returns/approve",
                    "sales:orders/view",
                ]
            )
        )

        self.rep = User.objects.create_user(
            username="rep_sl", password="Password123!", role=self.rep_role
        )
        self.rep.assigned_areas.add(self.brick)

        self.manager = User.objects.create_user(
            username="mgr_sl", password="Password123!", role=self.mgr_role, is_superuser=True
        )
        self.manager.assigned_areas.add(self.area)

        self.customer = Contact.objects.create(
            name="Customer SL",
            is_customer=True,
            status="customer",
            account_type="Clinic",
            area=self.brick,
            created_by=self.rep,
        )
        self.warehouse = (
            Warehouse.objects.filter(assigned_user=self.rep).first()
            or Warehouse.objects.create(name="WH-SL", assigned_user=self.rep, is_active=True)
        )
        self.cat = ProductCategory.objects.create(name="Cat-SL")
        self.product = Product.objects.create(
            name="Prod-SL",
            sku_code="SKU-SL-1",
            category=self.cat,
            retail_price=Decimal("100.00"),
            is_active=True,
        )
        self.stock = InventoryStock.objects.create(
            warehouse=self.warehouse,
            product=self.product,
            qty_on_hand=Decimal("50.00"),
            qty_reserved=Decimal("0.00"),
            product_cost=Decimal("60.00"),
        )
        self.settings = SalesSettings.get_settings()
        self.settings.require_manager_approval = True
        self.settings.apply_stock_on_submission = False
        self.settings.apply_financial_on_submission = False
        self.settings.save()

    def _set_flags(self, stock_on_sub: bool, fin_on_sub: bool, req_approval: bool = True):
        s = SalesSettings.get_settings()
        s.require_manager_approval = req_approval
        s.apply_stock_on_submission = stock_on_sub
        s.apply_financial_on_submission = fin_on_sub
        s.save()

    def _create_so(self, user=None, qty=Decimal("5")):
        return SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{"product": self.product, "quantity": qty, "unit_price": Decimal("100.00")}],
            user=user or self.rep,
        )

    def test_sales_order_four_combinations_submit_and_approve_no_double_post(self):
        for stock_flag, fin_flag in [(False, False), (True, False), (False, True), (True, True)]:
            with self.subTest(stock_on_sub=stock_flag, fin_on_sub=fin_flag):
                self.stock.refresh_from_db()
                start_qty = self.stock.qty_on_hand
                acct = CustomerAccount.get_or_create_for_customer(self.customer)
                acct.refresh_from_db()
                start_bal = acct.current_balance

                self._set_flags(stock_flag, fin_flag, req_approval=True)
                order = self._create_so(qty=Decimal("5"))
                self.assertEqual(order.status, "pending")
                self.assertEqual(order.stock_posted, stock_flag)
                self.assertEqual(order.financial_posted, fin_flag)
                self.assertEqual(order.posting_policy_snapshot["apply_stock_on_submission"], stock_flag)
                self.assertEqual(order.posting_policy_snapshot["apply_financial_on_submission"], fin_flag)

                self.stock.refresh_from_db()
                acct.refresh_from_db()
                expected_mid_qty = start_qty - (Decimal("5") if stock_flag else Decimal("0"))
                expected_mid_bal = start_bal + (Decimal("500.00") if fin_flag else Decimal("0.00"))
                self.assertEqual(self.stock.qty_on_hand, expected_mid_qty)
                self.assertEqual(acct.current_balance, expected_mid_bal)

                # Mutate global settings mid-flight to verify approval uses actual posting state, not current settings
                self._set_flags(not stock_flag, not fin_flag, req_approval=True)

                SalesOrderService.approve_order(order, self.manager)
                order.refresh_from_db()
                self.assertEqual(order.status, "invoiced")
                self.assertTrue(order.stock_posted)
                self.assertTrue(order.financial_posted)

                self.stock.refresh_from_db()
                acct.refresh_from_db()
                self.assertEqual(self.stock.qty_on_hand, start_qty - Decimal("5"))
                self.assertEqual(acct.current_balance, start_bal + Decimal("500.00"))
                self.assertEqual(
                    CustomerTransaction.objects.filter(
                        sales_order=order, reason="sales", is_reversed=False
                    ).count(),
                    1,
                )

                # Double-approval must be rejected cleanly without double posting
                with self.assertRaises(ValidationError):
                    SalesOrderService.approve_order(order, self.manager)

    def test_sales_order_reject_cancel_resubmit_and_edit_pending(self):
        self._set_flags(True, True, req_approval=True)
        order = self._create_so(qty=Decimal("4"))
        self.stock.refresh_from_db()
        acct = CustomerAccount.get_or_create_for_customer(self.customer)
        self.assertEqual(self.stock.qty_on_hand, Decimal("46.00"))
        self.assertEqual(acct.current_balance, Decimal("400.00"))

        # Edit pending order (net-delta must adjust both stock and financials)
        SalesOrderService.update_order(
            order=order,
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{"product": self.product, "quantity": Decimal("6"), "unit_price": Decimal("100.00")}],
            user=self.rep,
        )
        self.stock.refresh_from_db()
        acct.refresh_from_db()
        self.assertEqual(self.stock.qty_on_hand, Decimal("44.00"))
        self.assertEqual(acct.current_balance, Decimal("600.00"))

        # Reject must reverse both stock and financials cleanly
        SalesOrderService.reject_order(order, self.manager, reason="Need adjustment")
        order.refresh_from_db()
        self.stock.refresh_from_db()
        acct.refresh_from_db()
        self.assertEqual(order.status, "rejected")
        self.assertFalse(order.stock_posted)
        self.assertFalse(order.financial_posted)
        self.assertIsNone(order.memo_id)
        self.assertEqual(self.stock.qty_on_hand, Decimal("50.00"))
        self.assertEqual(acct.current_balance, Decimal("0.00"))

        # Resubmit with stock-only enabled
        self._set_flags(True, False, req_approval=True)
        SalesOrderService.resubmit_order(order, self.rep)
        order.refresh_from_db()
        self.stock.refresh_from_db()
        acct.refresh_from_db()
        self.assertEqual(order.status, "pending")
        self.assertTrue(order.stock_posted)
        self.assertFalse(order.financial_posted)
        self.assertEqual(self.stock.qty_on_hand, Decimal("44.00"))
        self.assertEqual(acct.current_balance, Decimal("0.00"))

        # Cancel must reverse stock cleanly
        SalesOrderService.cancel_order(order, self.manager)
        order.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertFalse(order.stock_posted)
        self.assertEqual(self.stock.qty_on_hand, Decimal("50.00"))

    def test_sales_order_partial_failure_rolls_back_atomically(self):
        self._set_flags(True, True, req_approval=True)
        with patch.object(SalesOrderService, "_post_financials", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self._create_so(qty=Decimal("5"))
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.qty_on_hand, Decimal("50.00"))
        self.assertEqual(SalesOrder.objects.count(), 0)
        self.assertEqual(InventoryMemo.objects.count(), 0)

    def test_sales_return_respects_approval_and_four_combinations_and_reversal_stock_guard(self):
        # Create an approved/invoiced parent order first (auto-approved by manager)
        self._set_flags(False, False, req_approval=True)
        parent = self._create_so(user=self.manager, qty=Decimal("20"))
        self.assertEqual(parent.status, "invoiced")
        orig_item = parent.items.first()

        for stock_flag, fin_flag in [(False, False), (True, False), (False, True), (True, True)]:
            with self.subTest(return_stock=stock_flag, return_fin=fin_flag):
                self.stock.refresh_from_db()
                start_qty = self.stock.qty_on_hand
                acct = CustomerAccount.get_or_create_for_customer(self.customer)
                acct.refresh_from_db()
                start_bal = acct.current_balance

                self._set_flags(stock_flag, fin_flag, req_approval=True)
                ret = SalesReturnOrderService.create_return_order(
                    customer=self.customer,
                    target_warehouse=self.warehouse,
                    order_date=timezone.localdate(),
                    items_data=[{
                        "product": self.product,
                        "original_item": orig_item,
                        "quantity": Decimal("2"),
                        "unit_price": Decimal("100.00"),
                        "condition": "resalable",
                    }],
                    user=self.rep,
                    sales_order=parent,
                )
                self.assertEqual(ret.status, "pending")
                self.assertEqual(ret.stock_posted, stock_flag)
                self.assertEqual(ret.financial_posted, fin_flag)

                self.stock.refresh_from_db()
                acct.refresh_from_db()
                self.assertEqual(
                    self.stock.qty_on_hand,
                    start_qty + (Decimal("2") if stock_flag else Decimal("0")),
                )
                self.assertEqual(
                    acct.current_balance,
                    start_bal - (Decimal("200.00") if fin_flag else Decimal("0.00")),
                )

                # Approve return: posts only missing side
                SalesReturnOrderService.approve_return_order(ret, self.manager)
                ret.refresh_from_db()
                self.assertEqual(ret.status, "settled")
                self.assertTrue(ret.stock_posted)
                self.assertTrue(ret.financial_posted)

                self.stock.refresh_from_db()
                acct.refresh_from_db()
                self.assertEqual(self.stock.qty_on_hand, start_qty + Decimal("2"))
                self.assertEqual(acct.current_balance, start_bal - Decimal("200.00"))
                self.assertEqual(
                    CustomerTransaction.objects.filter(
                        sales_return_order=ret, is_reversed=False
                    ).count(),
                    1,
                )

        # Test rejection reversal stock guard on SalesReturnOrder (cannot create negative stock)
        self._set_flags(True, True, req_approval=True)
        ret2 = SalesReturnOrderService.create_return_order(
            customer=self.customer,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{
                "product": self.product,
                "original_item": orig_item,
                "quantity": Decimal("5"),
                "unit_price": Decimal("100.00"),
                "condition": "resalable",
            }],
            user=self.rep,
            sales_order=parent,
        )
        # Consume warehouse stock down to 2 so reversing 5 would go negative
        self.stock.qty_on_hand = Decimal("2.00")
        self.stock.save(update_fields=["qty_on_hand"])
        with self.assertRaises(ValidationError):
            SalesReturnOrderService.reject_return_order(ret2, self.manager, reason="Cannot reverse")

        # Restore enough stock and reject cleanly
        self.stock.qty_on_hand = Decimal("10.00")
        self.stock.save(update_fields=["qty_on_hand"])
        SalesReturnOrderService.reject_return_order(ret2, self.manager, reason="Rejected cleanly")
        ret2.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(ret2.status, "rejected")
        self.assertFalse(ret2.stock_posted)
        self.assertFalse(ret2.financial_posted)
        self.assertEqual(self.stock.qty_on_hand, Decimal("5.00"))

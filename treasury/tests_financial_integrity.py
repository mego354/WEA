from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, SecurityAuditLog, User
from catalog.models import ProductCategory, Product
from contacts.models import Contact
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area, PurchaseSettings, SalesSettings
from purchases.models import PurchaseOrder, PurchaseOrderItem, PurchaseReturnOrder
from purchases.services import PurchaseOrderService, PurchaseReturnOrderService
from reports.section_registry import _handle_account_balance
from sales.models import (
    Collection,
    CustomerAccount,
    CustomerTransaction,
    SalesOrder,
    SalesOrderItem,
    SalesReturnOrder,
)
from sales.services import CollectionService, CustomerAccountService, SalesOrderService, SalesReturnOrderService
from treasury.models import (
    Settlement,
    Vault,
    VaultTransaction,
    VendorAccount,
    VendorInstallment,
    VendorPayment,
    VendorTransaction,
)
from treasury.services import TreasuryService


class FinancialIntegrityReturnsAndPaymentsTests(TestCase):
    """
    Comprehensive regression & financial integrity tests for:
    1. Authoritative customer/vendor overdue debt & due-this-month calculations across returns,
       collections, mixed orders, legacy balances (Decision 3 Option C), and cross-page parity.
    2. Sales & Purchase Return lifecycles (pending financial_posted, discounted valuation, running_balance).
    3. Collections: removal of cancellation workflow, retaining حذف (sales:collections/delete) only.
    4. Vendor Payments: full editing (including linked PO changes & vault transfers), live smart PO
       search API (`include_order_id`, `edit_payment_id`), atomic rollback, RBAC & DataScope.
    """

    def setUp(self):
        self.area = Area.objects.create(name="القاهرة الكبرى", code="FIN_CAI")
        self.brick = Area.objects.create(name="مدينة نصر", code="FIN_NASR", parent=self.area)
        self.other_area = Area.objects.create(name="الإسكندرية", code="FIN_ALEX")
        self.other_brick = Area.objects.create(name="سموحة", code="FIN_SMOUHA", parent=self.other_area)

        self.super_role = Role.objects.get(name='superadmin')
        self.rep_role = Role.objects.get(name='rep')

        self.admin = User.objects.create_superuser(
            username='fin_admin',
            email='fin_admin@example.com',
            password='Password123!',
            role=self.super_role,
        )
        self.rep = User.objects.create_user(
            username='fin_rep',
            email='fin_rep@example.com',
            password='Password123!',
            role=self.rep_role,
        )
        self.rep.assigned_areas.add(self.other_area, self.other_brick)

        self.warehouse = Warehouse.objects.create(
            name="المخزن الرئيسي",
            area=self.area,
            is_active=True,
        )
        self.vault_a = Vault.objects.create(
            name="الخزنة الرئيسية",
            vault_type='cash',
            area=self.area,
            current_balance=Decimal('10000.00'),
            is_active=True,
        )
        self.vault_b = Vault.objects.create(
            name="خزنة البنك",
            vault_type='bank',
            area=self.area,
            current_balance=Decimal('5000.00'),
            is_active=True,
        )
        self.cat = ProductCategory.objects.create(name="أدوية", code="MED")
        self.prod = Product.objects.create(
            name="باراسيتامول 500",
            sku_code="PARA-500",
            category=self.cat,
            default_purchase_cost=Decimal('50.00'),
        )
        InventoryStock.objects.create(
            warehouse=self.warehouse,
            product=self.prod,
            qty_on_hand=Decimal('500.00'),
            qty_reserved=Decimal('0.00'),
        )
        self.customer = Contact.objects.create(
            name="صيدلية الشفاء",
            is_customer=True,
            status='customer',
            area=self.area,
            brick=self.brick,
            created_by=self.admin,
        )
        self.supplier = Contact.objects.create(
            name="شركة الدواء المتحدة",
            is_supplier=True,
            is_customer=False,
            status='customer',
            area=self.area,
            brick=self.brick,
            created_by=self.admin,
        )
        self.other_supplier = Contact.objects.create(
            name="مورد آخر",
            is_supplier=True,
            is_customer=False,
            status='customer',
            area=self.other_area,
            brick=self.other_brick,
            created_by=self.admin,
        )

        # Ensure auto-post settings for clean baseline
        s_cfg = SalesSettings.get_settings()
        s_cfg.require_manager_approval = False
        s_cfg.save()
        p_cfg = PurchaseSettings.get_settings()
        p_cfg.require_manager_approval = False
        p_cfg.save()

        self.client = Client()
        self.client.force_login(self.admin)

    def _create_sales_order(self, qty=Decimal('10'), price=Decimal('100.00'), due_date=None, custom_disc_pct=Decimal('0.00')):
        return SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=timezone.localdate() - timedelta(days=10),
            due_date=due_date,
            items_data=[{
                'product': self.prod,
                'quantity': qty,
                'unit_price': price,
                'discount_percentage': Decimal('0.00'),
                'tax_percentage': Decimal('0.00'),
            }],
            user=self.admin,
            custom_discount_percentage=custom_disc_pct,
        )

    def _create_purchase_order(self, supplier=None, qty=Decimal('10'), price=Decimal('50.00'), due_date=None,
                               item_disc_pct=Decimal('0.00'), custom_disc_pct=Decimal('0.00')):
        return PurchaseOrderService.create_order(
            supplier=supplier or self.supplier,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate() - timedelta(days=10),
            due_date=due_date,
            items_data=[{
                'product': self.prod,
                'quantity': qty,
                'unit_price': price,
                'discount_percentage': item_disc_pct,
                'tax_percentage': Decimal('0.00'),
            }],
            user=self.admin,
            custom_discount_percentage=custom_disc_pct,
        )

    # ------------------------------------------------------------------
    # 1. OVERDUE DEBT & SALES RETURNS + CROSS-PAGE PARITY
    # ------------------------------------------------------------------
    def test_overdue_debt_adjusted_after_partial_and_multiple_sales_returns_with_mixed_orders(self):
        today = timezone.localdate()
        # Order A: overdue (1,000 EGP), Order B: future due (5,000 EGP)
        order_a = self._create_sales_order(qty=Decimal('10'), price=Decimal('100.00'), due_date=today - timedelta(days=5))
        order_b = self._create_sales_order(qty=Decimal('50'), price=Decimal('100.00'), due_date=today + timedelta(days=45))

        acc = CustomerAccount.objects.get(customer=self.customer)
        self.assertEqual(acc.current_balance, Decimal('6000.00'))
        self.assertEqual(acc.overdue_balance, Decimal('1000.00'))

        # Partial return #1 on overdue Order A: 4 units = 400 EGP
        orig_item_a = order_a.items.first()
        ret1 = SalesReturnOrderService.create_return_order(
            sales_order=order_a,
            target_warehouse=self.warehouse,
            items_data=[{'original_item': orig_item_a, 'quantity': Decimal('4'), 'condition': 'resalable'}],
            user=self.admin,
        )
        acc.refresh_from_db()
        self.assertEqual(acc.current_balance, Decimal('5600.00'))
        # Proves naive clamping bug is fixed: 5600 > 1000, yet overdue MUST drop to 600!
        self.assertEqual(acc.overdue_balance, Decimal('600.00'))

        # Partial return #2 on overdue Order A: 2 units = 200 EGP
        ret2 = SalesReturnOrderService.create_return_order(
            sales_order=order_a,
            target_warehouse=self.warehouse,
            items_data=[{'original_item': orig_item_a, 'quantity': Decimal('2'), 'condition': 'resalable'}],
            user=self.admin,
        )
        acc.refresh_from_db()
        self.assertEqual(acc.overdue_balance, Decimal('400.00'))

        # Return on FUTURE Order B: 10 units = 1,000 EGP -> MUST NOT reduce Order A's overdue (still 400!)
        orig_item_b = order_b.items.first()
        SalesReturnOrderService.create_return_order(
            sales_order=order_b,
            target_warehouse=self.warehouse,
            items_data=[{'original_item': orig_item_b, 'quantity': Decimal('10'), 'condition': 'resalable'}],
            user=self.admin,
        )
        acc.refresh_from_db()
        self.assertEqual(acc.current_balance, Decimal('4400.00'))
        self.assertEqual(acc.overdue_balance, Decimal('400.00'))

        # Cross-page parity: customer accounts list KPI + table + balance API + report section
        resp = self.client.get(reverse('accounting_customers_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['stats']['total_overdue'], Decimal('400.00'))
        self.assertEqual(resp.context['accounts'][0].overdue_balance, Decimal('400.00'))

        api_resp = self.client.get(reverse('sales_customer_balance_api', args=[self.customer.id]))
        self.assertEqual(api_resp.status_code, 200)
        self.assertEqual(api_resp.json()['overdue_balance'], '400.00')

        rep_section = _handle_account_balance(self.admin, {}, {})
        self.assertEqual(rep_section['cards'][1]['value'], 400.0)

        # Delete ret2 -> overdue must restore from 400 back to 600
        SalesReturnOrderService.delete_return_order(ret2, self.admin)
        acc.refresh_from_db()
        self.assertEqual(acc.overdue_balance, Decimal('600.00'))

    def test_discounted_sales_order_return_prorates_order_level_discount(self):
        today = timezone.localdate()
        # 10 * 100 = 1000, 10% custom discount -> grand_total = 900.00
        order = self._create_sales_order(
            qty=Decimal('10'),
            price=Decimal('100.00'),
            due_date=today - timedelta(days=2),
            custom_disc_pct=Decimal('10.00'),
        )
        self.assertEqual(order.grand_total, Decimal('900.00'))
        ret = SalesReturnOrderService.create_return_order(
            sales_order=order,
            target_warehouse=self.warehouse,
            items_data=[{'original_item': order.items.first(), 'quantity': Decimal('10'), 'condition': 'resalable'}],
            user=self.admin,
        )
        self.assertEqual(ret.grand_total, Decimal('900.00'))
        acc = CustomerAccount.objects.get(customer=self.customer)
        self.assertEqual(acc.current_balance, Decimal('0.00'))
        self.assertEqual(acc.overdue_balance, Decimal('0.00'))

    def test_legacy_imported_overdue_balance_preserved_and_adjusted_option_c(self):
        acc = CustomerAccount.get_or_create_for_customer(self.customer)
        CustomerTransaction.objects.create(
            account=acc,
            transaction_type='debit',
            reason='opening',
            transaction_date=timezone.localdate() - timedelta(days=90),
            debit=Decimal('1500.00'),
            credit=Decimal('0.00'),
            running_balance=Decimal('1500.00'),
            description="رصيد افتتاحي مستورد",
            created_by=self.admin,
        )
        acc.current_balance = Decimal('1500.00')
        acc.overdue_balance = Decimal('1000.00')
        acc.due_this_month_balance = Decimal('300.00')
        acc.save()

        # On read (no dated orders), legacy overdue is preserved
        metrics = CustomerAccountService.compute_accounts_due_metrics([acc])[acc.id]
        self.assertEqual(metrics['overdue_balance'], Decimal('1000.00'))
        self.assertEqual(metrics['due_this_month_balance'], Decimal('300.00'))

        # Free collection of 400 reduces legacy overdue directly from 1000 -> 600
        CollectionService.record_collection(
            customer=self.customer,
            vault=self.vault_a,
            amount=Decimal('400.00'),
            user=self.admin,
        )
        acc.refresh_from_db()
        self.assertEqual(acc.overdue_balance, Decimal('600.00'))

    def test_pending_sales_return_with_financial_posted_included_and_reversed_on_delete(self):
        today = timezone.localdate()
        order = self._create_sales_order(qty=Decimal('10'), price=Decimal('100.00'), due_date=today - timedelta(days=3))

        # Enable approval + financial on submission
        s_cfg = SalesSettings.get_settings()
        s_cfg.require_manager_approval = True
        s_cfg.apply_financial_on_submission = True
        s_cfg.apply_stock_on_submission = False
        s_cfg.save()

        ret = SalesReturnOrderService.create_return_order(
            sales_order=order,
            target_warehouse=self.warehouse,
            items_data=[{'original_item': order.items.first(), 'quantity': Decimal('4'), 'condition': 'resalable'}],
            user=self.rep,
        )
        self.assertEqual(ret.status, 'pending')
        self.assertTrue(ret.financial_posted)

        # Must count toward order remaining immediately
        annotated = SalesOrder.with_payment_totals(SalesOrder.objects.filter(pk=order.pk)).first()
        self.assertEqual(annotated.outstanding_balance, Decimal('600.00'))

        acc = CustomerAccount.objects.get(customer=self.customer)
        self.assertEqual(acc.overdue_balance, Decimal('600.00'))

        # Deleting the pending financially-posted return must reverse customer balance & overdue
        SalesReturnOrderService.delete_return_order(ret, self.admin)
        acc.refresh_from_db()
        self.assertEqual(acc.current_balance, Decimal('1000.00'))
        self.assertEqual(acc.overdue_balance, Decimal('1000.00'))

    # ------------------------------------------------------------------
    # 2. COLLECTIONS: CANCELLATION REMOVED, حذف ONLY
    # ------------------------------------------------------------------
    def test_collection_reverse_removed_and_delete_only_reverses_atomically(self):
        today = timezone.localdate()
        order = self._create_sales_order(qty=Decimal('10'), price=Decimal('100.00'), due_date=today - timedelta(days=4))
        col = CollectionService.record_collection(
            customer=self.customer,
            vault=self.vault_a,
            amount=Decimal('400.00'),
            user=self.admin,
            sales_order=order,
        )
        acc = CustomerAccount.objects.get(customer=self.customer)
        self.assertEqual(acc.overdue_balance, Decimal('600.00'))

        # Old /reverse/ URL is completely removed (404)
        rev_resp = self.client.post(f"/sales/collections/{col.id}/reverse/", {'reason': 'test'})
        self.assertEqual(rev_resp.status_code, 404)

        # Collections list UI shows حذف and does NOT show عكس / إلغاء السند
        list_resp = self.client.get(reverse('collections_list'))
        self.assertEqual(list_resp.status_code, 200)
        html = list_resp.content.decode('utf-8')
        self.assertNotIn('عكس / إلغاء السند', html)
        self.assertIn('openDeleteCollectionModal', html)

        # Delete via POST /sales/collections/<pk>/delete/
        del_resp = self.client.post(reverse('collection_delete', args=[col.id]), {'reason': 'خطأ إدخال'})
        self.assertEqual(del_resp.status_code, 302)

        col.refresh_from_db()
        self.vault_a.refresh_from_db()
        acc.refresh_from_db()
        self.assertTrue(col.is_reversed)
        self.assertEqual(self.vault_a.current_balance, Decimal('10000.00'))
        self.assertEqual(acc.current_balance, Decimal('1000.00'))
        self.assertEqual(acc.overdue_balance, Decimal('1000.00'))
        self.assertEqual(order.outstanding_balance, Decimal('1000.00'))
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='COLLECTION_DELETED', record_id=col.id).exists()
        )

        # Double delete is rejected
        with self.assertRaises(ValidationError):
            CollectionService.reverse_collection(col, self.admin, reason='again', action_label='delete')

    # ------------------------------------------------------------------
    # 3. PURCHASE RETURNS & VENDOR OVERDUE DEBT
    # ------------------------------------------------------------------
    def test_purchase_return_updates_vendor_overdue_discounts_and_running_balance(self):
        today = timezone.localdate()
        # 10 * 50 = 500, 10% item disc -> 450, 10% custom disc -> 405.00
        po = self._create_purchase_order(
            qty=Decimal('10'),
            price=Decimal('50.00'),
            due_date=today - timedelta(days=5),
            item_disc_pct=Decimal('10.00'),
            custom_disc_pct=Decimal('10.00'),
        )
        self.assertEqual(po.grand_total, Decimal('405.00'))
        vacc = VendorAccount.objects.get(supplier=self.supplier)
        self.assertEqual(vacc.current_balance, Decimal('405.00'))
        self.assertEqual(vacc.overdue_balance, Decimal('405.00'))

        # Return 5 units (half) -> 202.50
        pret = PurchaseReturnOrderService.create_return_order(
            supplier=self.supplier,
            warehouse=self.warehouse,
            purchase_order=po,
            items_data=[{'original_item': po.items.first(), 'product': self.prod, 'quantity': Decimal('5'), 'unit_price': Decimal('50.00')}],
            user=self.admin,
        )
        self.assertEqual(pret.grand_total, Decimal('202.50'))
        vacc.refresh_from_db()
        self.assertEqual(vacc.current_balance, Decimal('202.50'))
        self.assertEqual(vacc.overdue_balance, Decimal('202.50'))

        # Cross-page parity on vendor accounts list & API
        v_resp = self.client.get(reverse('accounting_vendors_list'))
        self.assertEqual(v_resp.status_code, 200)
        self.assertEqual(v_resp.context['stats']['total_overdue'], Decimal('202.50'))

        v_api = self.client.get(reverse('treasury_vendor_balance_api', args=[self.supplier.id]))
        self.assertEqual(v_api.status_code, 200)
        self.assertEqual(v_api.json()['overdue_balance'], '202.50')

        # Edit return downward to 2 units (81.00) -> balance & overdue update to 324.00 and running_balance stays continuous
        PurchaseReturnOrderService.update_return_order(
            pret,
            items_data=[{'original_item': po.items.first(), 'product': self.prod, 'quantity': Decimal('2'), 'unit_price': Decimal('50.00')}],
            user=self.admin,
        )
        vacc.refresh_from_db()
        self.assertEqual(vacc.current_balance, Decimal('324.00'))
        self.assertEqual(vacc.overdue_balance, Decimal('324.00'))
        last_tx = VendorTransaction.objects.filter(account=vacc).order_by('serial', 'id').last()
        self.assertEqual(last_tx.running_balance, Decimal('324.00'))

    # ------------------------------------------------------------------
    # 4. VENDOR PAYMENT FULL EDITING & SMART PO SEARCH API
    # ------------------------------------------------------------------
    def test_vendor_payment_full_edit_order_move_vault_swap_and_smart_api(self):
        today = timezone.localdate()
        po_a = self._create_purchase_order(qty=Decimal('10'), price=Decimal('50.00'), due_date=today - timedelta(days=5))
        po_b = self._create_purchase_order(qty=Decimal('20'), price=Decimal('50.00'), due_date=today - timedelta(days=2))
        other_po = self._create_purchase_order(supplier=self.other_supplier, qty=Decimal('5'), price=Decimal('50.00'))

        # Create payment of 500 on PO A (fully pays PO A)
        vp = TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault_a,
            amount=Decimal('500.00'),
            user=self.admin,
            purchase_order=po_a,
            payment_method='cash',
            reference_number='REF-1',
            notes='initial',
        )
        self.assertEqual(po_a.outstanding_balance, Decimal('0.00'))

        # Smart PO search API with edit_payment_id & include_order_id MUST include fully-paid PO A with effective_remaining=500.00
        search_resp = self.client.get(
            reverse('purchases_orders_search_api'),
            {
                'supplier': self.supplier.id,
                'unsettled': '1',
                'edit_payment_id': vp.id,
                'include_order_id': po_a.id,
            },
        )
        self.assertEqual(search_resp.status_code, 200)
        results_by_id = {r['id']: r for r in search_resp.json()['results']}
        self.assertIn(po_a.id, results_by_id)
        self.assertEqual(results_by_id[po_a.id]['effective_remaining'], '500.00')
        self.assertIn(po_b.id, results_by_id)
        self.assertNotIn(other_po.id, results_by_id)

        # Edit via HTTP POST: move PO A -> PO B, swap vault_a -> vault_b, increase amount 500 -> 700
        edit_url = reverse('vendor_payment_edit', args=[vp.id])
        post_resp = self.client.post(edit_url, {
            'purchase_order': po_b.id,
            'vault': self.vault_b.id,
            'amount': '700.00',
            'payment_date': today.isoformat(),
            'payment_method': 'bank_transfer',
            'reference_number': 'REF-2',
            'notes': 'moved to po_b',
            'reason': 'تعديل الربط',
        })
        self.assertEqual(post_resp.status_code, 302)

        vp.refresh_from_db()
        self.vault_a.refresh_from_db()
        self.vault_b.refresh_from_db()
        vacc = VendorAccount.objects.get(supplier=self.supplier)

        self.assertEqual(vp.purchase_order_id, po_b.id)
        self.assertEqual(vp.vault_id, self.vault_b.id)
        self.assertEqual(vp.amount, Decimal('700.00'))
        self.assertEqual(vp.payment_method, 'bank_transfer')
        self.assertEqual(vp.reference_number, 'REF-2')
        self.assertEqual(vp.updated_by_id, self.admin.id)

        # Vault A restored to 10,000; Vault B reduced to 4,300
        self.assertEqual(self.vault_a.current_balance, Decimal('10000.00'))
        self.assertEqual(self.vault_b.current_balance, Decimal('4300.00'))

        # PO A fully reopened (500 remaining); PO B reduced to 300 remaining
        self.assertEqual(po_a.outstanding_balance, Decimal('500.00'))
        self.assertEqual(po_b.outstanding_balance, Decimal('300.00'))
        self.assertEqual(vacc.current_balance, Decimal('800.00'))
        self.assertEqual(vacc.overdue_balance, Decimal('800.00'))

        # Settlements moved cleanly from PO A installment to PO B installment
        inst_a = VendorInstallment.objects.get(transaction__purchase_order=po_a)
        inst_b = VendorInstallment.objects.get(transaction__purchase_order=po_b)
        self.assertEqual(inst_a.closed_amount, Decimal('0.00'))
        self.assertEqual(inst_b.closed_amount, Decimal('700.00'))

        # Audit log recorded with old/new values
        audit = SecurityAuditLog.objects.filter(action_type='VENDOR_PAYMENT_UPDATED', record_id=vp.serial_num).last()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.previous_values['amount'], '500.00')
        self.assertEqual(audit.new_values['amount'], '700.00')

        # Edit PO B -> Free payment (purchase_order=None)
        TreasuryService.update_vendor_payment(vp, self.admin, purchase_order=None, amount=Decimal('300.00'))
        vp.refresh_from_db()
        self.assertIsNone(vp.purchase_order_id)
        self.assertEqual(po_b.outstanding_balance, Decimal('1000.00'))

        # Reject wrong-supplier PO
        with self.assertRaises(ValidationError):
            TreasuryService.update_vendor_payment(vp, self.admin, purchase_order=other_po)

        # Reject unauthorized user (rep lacks treasury:payments/edit)
        self.client.force_login(self.rep)
        unauth_resp = self.client.get(edit_url)
        self.assertEqual(unauth_resp.status_code, 403)

    def test_vendor_payment_edit_atomic_rollback_on_failure(self):
        po = self._create_purchase_order(qty=Decimal('10'), price=Decimal('50.00'))
        vp = TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault_a,
            amount=Decimal('200.00'),
            user=self.admin,
            purchase_order=po,
        )
        self.vault_a.refresh_from_db()
        self.vault_b.refresh_from_db()
        orig_vault_a = self.vault_a.current_balance
        orig_vault_b = self.vault_b.current_balance

        with patch('treasury.services.AuditLogService.log', side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                TreasuryService.update_vendor_payment(
                    vp, self.admin, vault=self.vault_b, amount=Decimal('400.00'), purchase_order=po
                )

        vp.refresh_from_db()
        self.vault_a.refresh_from_db()
        self.vault_b.refresh_from_db()
        self.assertEqual(vp.amount, Decimal('200.00'))
        self.assertEqual(vp.vault_id, self.vault_a.id)
        self.assertEqual(self.vault_a.current_balance, orig_vault_a)
        self.assertEqual(self.vault_b.current_balance, orig_vault_b)

    def test_vault_admin_protects_current_balance_readonly(self):
        from django.contrib import admin as dj_admin
        vault_admin = dj_admin.site._registry[Vault]
        self.assertIn('current_balance', vault_admin.readonly_fields)


class VendorPaymentLinksScopeAndReconciliationTests(TestCase):
    """
    Phase 2 Regression Suite:
    - Corporate-supplier DataScope parity on vendorpayment vs vendortransaction (BRICK/AREA; OWN unchanged)
    - Searching, displaying, suggesting, and exporting linked VendorTransaction.serial (e.g. 50069 -> 10037)
    - Double-debit prevention when editing/reversing unlinked historical VendorPayments
    - Safe dry-run & apply reconciliation command (`reconcile_vendor_payment_links`)
    - Collections regression protection (create / edit / delete)
    """

    def setUp(self):
        self.area_cai = Area.objects.create(name='القاهرة_VP', code='VP_CAI', area_type='governorate')
        self.brick_nasr = Area.objects.create(name='مدينة نصر_VP', code='VP_NASR', parent=self.area_cai, area_type='subarea')
        self.area_alex = Area.objects.create(name='الإسكندرية_VP', code='VP_ALEX', area_type='governorate')
        self.company_area = Area.objects.create(name='موردين مركزي_VP', code='VP_CORP', area_type='governorate', is_company_area=True)

        self.super_role = Role.objects.get(name='superadmin')
        self.manager_role = Role.objects.get(name='manager')
        self.rep_role = Role.objects.get(name='rep')

        self.admin = User.objects.create_superuser(
            username='vp_admin', email='vp_admin@example.com', password='Password123!', role=self.super_role
        )
        self.manager = User.objects.create_user(
            username='vp_manager', email='vp_manager@example.com', password='Password123!', role=self.manager_role
        )
        self.manager.assigned_areas.add(self.area_cai)

        self.rep = User.objects.create_user(
            username='vp_rep', email='vp_rep@example.com', password='Password123!', role=self.rep_role
        )
        self.rep.assigned_areas.add(self.area_cai, self.brick_nasr)

        self.vault = Vault.objects.create(
            name='خزنة اختبار المدفوعات', vault_type='cash', area=self.area_cai,
            current_balance=Decimal('50000.00'), is_active=True
        )
        self.corp_supplier = Contact.objects.create(
            name='مصنع ايفاكو المركزي', is_supplier=True, is_customer=False,
            status='customer', area=self.company_area, created_by=self.admin
        )
        self.other_supplier = Contact.objects.create(
            name='مورد الإسكندرية', is_supplier=True, is_customer=False,
            status='customer', area=self.area_alex, created_by=self.admin
        )
        self.customer = Contact.objects.create(
            name='صيدلية اختبار التحصيلات', is_customer=True, is_supplier=False,
            status='customer', area=self.area_cai, brick=self.brick_nasr, created_by=self.admin
        )

    def test_vendorpayment_corporate_supplier_datascope_parity(self):
        from accounts.scope_service import ScopeResolutionService

        vp_corp = VendorPayment.objects.create(
            serial_num=10037, supplier=self.corp_supplier, vault=self.vault,
            amount=Decimal('12500.00'), payment_date=timezone.localdate(),
            status='pending', created_by=None,
        )
        vp_alex = VendorPayment.objects.create(
            serial_num=10099, supplier=self.other_supplier, vault=self.vault,
            amount=Decimal('3000.00'), payment_date=timezone.localdate(),
            status='pending', created_by=None,
        )

        # AREA-scoped manager sees corporate-supplier payment, NOT Alex supplier payment
        mgr_qs = ScopeResolutionService.get_scoped_queryset(VendorPayment.objects.all(), self.manager, 'vendorpayment')
        self.assertIn(vp_corp, mgr_qs)
        self.assertNotIn(vp_alex, mgr_qs)

        # OWN-scoped rep still sees ONLY own created_by records (unchanged)
        rep_qs = ScopeResolutionService.get_scoped_queryset(VendorPayment.objects.all(), self.rep, 'vendorpayment')
        self.assertNotIn(vp_corp, rep_qs)
        self.assertNotIn(vp_alex, rep_qs)

    def test_search_display_api_and_export_by_linked_transaction_serial(self):
        import io
        import openpyxl

        acc = VendorAccount.get_or_create_for_supplier(self.corp_supplier)
        acc.current_balance = Decimal('0.00')
        acc.save(update_fields=['current_balance'])
        vt = VendorTransaction.objects.create(
            serial=50069, account=acc, transaction_type='debit', reason='purchase_payments',
            transaction_date=timezone.localdate(), debit=Decimal('12500.00'), credit=Decimal('0.00'),
            running_balance=Decimal('0.00'), description='purchase_payments #10037', created_by=self.admin,
        )
        vp = VendorPayment.objects.create(
            serial_num=10037, supplier=self.corp_supplier, vault=self.vault,
            amount=Decimal('12500.00'), payment_date=timezone.localdate(),
            status='pending', debit_transaction=vt, created_by=self.admin,
        )

        c = Client()
        c.force_login(self.admin)

        # 1. Search by linked ledger serial '50069' and '#50069'
        for q in ('50069', '#50069'):
            resp = c.get(reverse('vendor_payments_list'), {'search': q})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual([p.id for p in resp.context['payments']], [vp.id])
            self.assertContains(resp, 'قيد #50069')

        # 2. Smart search API finds payment by '50069'
        api_resp = c.get(reverse('list_suggestions_api'), {'module': 'vendor_payments', 'q': '50069'})
        self.assertEqual(api_resp.status_code, 200)
        items = api_resp.json().get('results', [])
        self.assertTrue(any('50069' in it['label'] and '10037' in it['label'] for it in items))

        # 3. Vendor transactions list shows cross-link to payment #10037
        vt_resp = c.get(reverse('vendor_transactions_list'), {'search': '50069'})
        self.assertEqual(vt_resp.status_code, 200)
        self.assertContains(vt_resp, 'سند #10037')

        # 4. Vendor payments Excel export includes linked transaction serial and respects search
        xl_resp = c.get(reverse('vendor_payments_export'), {'search': '50069'})
        self.assertEqual(xl_resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(xl_resp.content))
        ws = wb.active
        self.assertIsNone(ws.freeze_panes)
        all_vals = [str(cell.value or '') for row in ws.iter_rows() for cell in row]
        self.assertIn('#10037', all_vals)
        self.assertIn('#50069', all_vals)

    def test_edit_unlinked_imported_payment_prevents_double_debit(self):
        acc = VendorAccount.get_or_create_for_supplier(self.corp_supplier)
        acc.current_balance = Decimal('17500.00')
        acc.save(update_fields=['current_balance'])
        # Credit invoice of 30,000 + unlinked imported payment debit of 12,500 => net balance 17,500
        VendorTransaction.objects.create(
            serial=50001, account=acc, transaction_type='credit', reason='purchase',
            transaction_date=timezone.localdate() - timedelta(days=5),
            credit=Decimal('30000.00'), debit=Decimal('0.00'), running_balance=Decimal('30000.00'),
            description='purchase #1', created_by=self.admin,
        )
        vt = VendorTransaction.objects.create(
            serial=50069, account=acc, transaction_type='debit', reason='purchase_payments',
            transaction_date=timezone.localdate(), debit=Decimal('12500.00'), credit=Decimal('0.00'),
            running_balance=Decimal('17500.00'), description='purchase_payments #10037', created_by=self.admin,
        )
        vp = VendorPayment.objects.create(
            serial_num=10037, supplier=self.corp_supplier, vault=self.vault,
            amount=Decimal('12500.00'), payment_date=timezone.localdate(),
            status='pending', debit_transaction=None, created_by=self.admin,
        )

        # Edit notes/date without changing amount -> must link existing VT 50069, NOT create a second VT!
        TreasuryService.update_vendor_payment(
            vp, self.admin, notes='مراجعة تاريخية', payment_date=timezone.localdate()
        )
        vp.refresh_from_db()
        acc.refresh_from_db()
        self.assertEqual(vp.debit_transaction_id, vt.id)
        self.assertEqual(VendorTransaction.objects.filter(account=acc, reason='purchase_payments').count(), 1)
        self.assertEqual(acc.current_balance, Decimal('17500.00'))
        self.assertEqual(vp.status, 'pending')
        self.assertEqual(VaultTransaction.objects.count(), 0)

    def test_edit_unlinked_payment_rejects_ambiguous_candidates(self):
        acc = VendorAccount.get_or_create_for_supplier(self.corp_supplier)
        acc.current_balance = Decimal('0.00')
        acc.save(update_fields=['current_balance'])
        for ser in (50101, 50102):
            VendorTransaction.objects.create(
                serial=ser, account=acc, transaction_type='debit', reason='purchase_payments',
                transaction_date=timezone.localdate(), debit=Decimal('5000.00'), credit=Decimal('0.00'),
                running_balance=Decimal('0.00'), description='purchase_payments #10055', created_by=self.admin,
            )
        vp = VendorPayment.objects.create(
            serial_num=10055, supplier=self.corp_supplier, vault=self.vault,
            amount=Decimal('5000.00'), payment_date=timezone.localdate(),
            status='pending', debit_transaction=None, created_by=self.admin,
        )
        with self.assertRaises(ValidationError):
            TreasuryService.update_vendor_payment(vp, self.admin, notes='محاولة تعديل غامض')
        vp.refresh_from_db()
        self.assertIsNone(vp.debit_transaction_id)

    def test_reconcile_vendor_payment_links_dry_run_apply_idempotency_and_invariants(self):
        import io
        from django.core.management import call_command

        acc_corp = VendorAccount.get_or_create_for_supplier(self.corp_supplier)
        acc_corp.current_balance = Decimal('20000.00')
        acc_corp.save(update_fields=['current_balance'])
        acc_other = VendorAccount.get_or_create_for_supplier(self.other_supplier)
        acc_other.current_balance = Decimal('9000.00')
        acc_other.save(update_fields=['current_balance'])

        # 1. Valid deterministic pair (#10037 <-> #50069)
        vt_match = VendorTransaction.objects.create(
            serial=50069, account=acc_corp, transaction_type='debit', reason='purchase_payments',
            transaction_date=timezone.localdate(), debit=Decimal('12500.00'), credit=Decimal('0.00'),
            running_balance=Decimal('20000.00'), description='purchase_payments #10037', created_by=self.admin,
        )
        vp_match = VendorPayment.objects.create(
            serial_num=10037, supplier=self.corp_supplier, vault=self.vault,
            amount=Decimal('12500.00'), payment_date=timezone.localdate(),
            status='pending', debit_transaction=None, created_by=self.admin,
        )

        # 2. Orphan #10000 (no VT at all)
        vp_orphan = VendorPayment.objects.create(
            serial_num=10000, supplier=self.other_supplier, vault=self.vault,
            amount=Decimal('6500.00'), payment_date=timezone.localdate(),
            status='pending', debit_transaction=None, created_by=self.admin,
        )

        # 3. Wrong amount candidate (should be rejected)
        VendorTransaction.objects.create(
            serial=50070, account=acc_corp, transaction_type='debit', reason='purchase_payments',
            transaction_date=timezone.localdate(), debit=Decimal('999.00'), credit=Decimal('0.00'),
            running_balance=Decimal('20000.00'), description='purchase_payments #10088', created_by=self.admin,
        )
        vp_wrong_amt = VendorPayment.objects.create(
            serial_num=10088, supplier=self.corp_supplier, vault=self.vault,
            amount=Decimal('1000.00'), payment_date=timezone.localdate(),
            status='pending', debit_transaction=None, created_by=self.admin,
        )

        # 4. Wrong supplier candidate (should be rejected)
        VendorTransaction.objects.create(
            serial=50071, account=acc_other, transaction_type='debit', reason='purchase_payments',
            transaction_date=timezone.localdate(), debit=Decimal('4000.00'), credit=Decimal('0.00'),
            running_balance=Decimal('9000.00'), description='purchase_payments #10089', created_by=self.admin,
        )
        vp_wrong_sup = VendorPayment.objects.create(
            serial_num=10089, supplier=self.corp_supplier, vault=self.vault,
            amount=Decimal('4000.00'), payment_date=timezone.localdate(),
            status='pending', debit_transaction=None, created_by=self.admin,
        )

        # DRY-RUN: zero DB modifications, zero audit logs
        out_dry = io.StringIO()
        call_command('reconcile_vendor_payment_links', stdout=out_dry)
        dry_text = out_dry.getvalue()
        self.assertIn('DRY-RUN', dry_text)
        self.assertIn('#10037', dry_text)
        self.assertIn('#50069', dry_text)
        self.assertIn('#10000', dry_text)
        self.assertIn('amount mismatch', dry_text)
        self.assertIn('supplier mismatch', dry_text)
        vp_match.refresh_from_db()
        self.assertIsNone(vp_match.debit_transaction_id)
        self.assertFalse(SecurityAuditLog.objects.filter(action_type='VENDOR_PAYMENT_LINKS_RECONCILED').exists())

        # APPLY: links ONLY vp_match -> vt_match; balances, statuses, vault txs, orphan untouched
        out_apply = io.StringIO()
        call_command('reconcile_vendor_payment_links', '--apply', stdout=out_apply)
        vp_match.refresh_from_db()
        vp_orphan.refresh_from_db()
        vp_wrong_amt.refresh_from_db()
        vp_wrong_sup.refresh_from_db()
        acc_corp.refresh_from_db()
        acc_other.refresh_from_db()
        self.vault.refresh_from_db()

        self.assertEqual(vp_match.debit_transaction_id, vt_match.id)
        self.assertEqual(vp_match.status, 'pending')
        self.assertIsNone(vp_orphan.debit_transaction_id)
        self.assertEqual(vp_orphan.status, 'pending')
        self.assertIsNone(vp_wrong_amt.debit_transaction_id)
        self.assertIsNone(vp_wrong_sup.debit_transaction_id)
        self.assertEqual(acc_corp.current_balance, Decimal('20000.00'))
        self.assertEqual(acc_other.current_balance, Decimal('9000.00'))
        self.assertEqual(self.vault.current_balance, Decimal('50000.00'))
        self.assertEqual(VaultTransaction.objects.count(), 0)
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VENDOR_PAYMENT_LINKS_RECONCILED').exists())

        # IDEMPOTENCY: second --apply links 0 records
        out_second = io.StringIO()
        call_command('reconcile_vendor_payment_links', '--apply', stdout=out_second)
        self.assertIn('linked 0 VendorPayment', out_second.getvalue())

    def test_collections_lifecycle_regression_unaffected(self):
        # Create -> Edit -> Delete (reversal)
        col = CollectionService.record_collection(
            customer=self.customer, vault=self.vault, amount=Decimal('500.00'),
            user=self.admin, payment_method='cash', notes='اختبار تحصيل'
        )
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('50500.00'))
        self.assertTrue(VaultTransaction.objects.filter(reference_type='customer_collection', reference_id=col.serial_num).exists())

        CollectionService.update_collection(col, self.admin, amount=Decimal('650.00'), reason='تصحيح مبلغ')
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('50650.00'))

        CollectionService.reverse_collection(col, self.admin, reason='حذف اختباري', action_label='delete')
        col.refresh_from_db()
        self.vault.refresh_from_db()
        self.assertTrue(col.is_reversed)
        self.assertEqual(self.vault.current_balance, Decimal('50000.00'))

    def test_deduplicate_vendor_payment_debits_dry_run_apply_and_idempotency(self):
        import io
        from django.core.management import call_command

        acc = VendorAccount.get_or_create_for_supplier(self.corp_supplier)
        acc.current_balance = Decimal('-12500.00')
        acc.save(update_fields=['current_balance'])

        po = PurchaseOrder.objects.create(
            supplier=self.corp_supplier,
            target_warehouse=Warehouse.objects.create(name='مخزن ديبلكيت', area=self.area_cai, is_active=True),
            order_date=timezone.localdate(),
            subtotal=Decimal('12500.00'),
            grand_total=Decimal('12500.00'),
            status='settled',
            created_by=self.admin,
        )
        # Credit invoice +12,500
        VendorTransaction.objects.create(
            serial=50068, account=acc, purchase_order=po, transaction_type='credit', reason='purchase',
            transaction_date=timezone.localdate(), credit=Decimal('12500.00'), debit=Decimal('0.00'),
            running_balance=Decimal('12500.00'), description='purchase #22', created_by=self.admin,
        )
        # Original imported unlinked debit -12,500
        orig_vt = VendorTransaction.objects.create(
            serial=50069, account=acc, purchase_order=None, transaction_type='debit', reason='purchase_payments',
            transaction_date=timezone.localdate(), credit=Decimal('0.00'), debit=Decimal('12500.00'),
            running_balance=Decimal('0.00'), description='purchase_payments #10037', created_by=self.admin,
        )
        # Ensure created_at strictly older than duplicate
        VendorTransaction.objects.filter(pk=orig_vt.pk).update(created_at=timezone.now() - timedelta(days=10))

        # Erroneous duplicate debit created by pre-fix edit
        dup_vt = VendorTransaction.objects.create(
            serial=50087, account=acc, purchase_order=po, transaction_type='debit', reason='purchase_payments',
            transaction_date=timezone.localdate(), credit=Decimal('0.00'), debit=Decimal('12500.00'),
            running_balance=Decimal('-12500.00'), description='سداد مورد لأمر شراء', created_by=self.admin,
        )
        vp = VendorPayment.objects.create(
            serial_num=10037, supplier=self.corp_supplier, vault=self.vault, purchase_order=po,
            amount=Decimal('12500.00'), payment_date=timezone.localdate(),
            status='pending', debit_transaction=dup_vt, created_by=self.admin,
        )

        # 1. Dry-run modifies nothing
        out_dry = io.StringIO()
        call_command('deduplicate_vendor_payment_debits', stdout=out_dry)
        self.assertIn('#50087', out_dry.getvalue())
        self.assertIn('#50069', out_dry.getvalue())
        vp.refresh_from_db()
        self.assertEqual(vp.debit_transaction_id, dup_vt.pk)
        self.assertTrue(VendorTransaction.objects.filter(pk=dup_vt.pk).exists())

        # 2. Apply consolidates onto #50069, preserves PO, deletes #50087, restores balance to 0.00
        out_apply = io.StringIO()
        call_command('deduplicate_vendor_payment_debits', '--apply', stdout=out_apply)
        vp.refresh_from_db()
        orig_vt.refresh_from_db()
        acc.refresh_from_db()
        self.vault.refresh_from_db()

        self.assertEqual(vp.debit_transaction_id, orig_vt.pk)
        self.assertEqual(orig_vt.purchase_order_id, po.pk)
        self.assertFalse(VendorTransaction.objects.filter(pk=dup_vt.pk).exists())
        self.assertEqual(acc.current_balance, Decimal('0.00'))
        self.assertEqual(self.vault.current_balance, Decimal('50000.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VENDOR_PAYMENT_DUPLICATE_DEBIT_FIXED').exists())

        # 3. Idempotent second run
        out_again = io.StringIO()
        call_command('deduplicate_vendor_payment_debits', '--apply', stdout=out_again)
        self.assertIn('deduplicated 0', out_again.getvalue())

    def test_repair_orphan_vendor_payment_po_pairs_dry_run_apply_and_idempotency(self):
        import io
        from django.core.management import call_command

        acc = VendorAccount.get_or_create_for_supplier(self.other_supplier)
        acc.current_balance = Decimal('0.00')
        acc.save(update_fields=['current_balance'])

        po = PurchaseOrder.objects.create(
            supplier=self.other_supplier,
            target_warehouse=Warehouse.objects.create(name='مخزن البطل', area=self.area_alex, is_active=True),
            order_date=timezone.localdate(),
            subtotal=Decimal('6500.00'),
            grand_total=Decimal('6500.00'),
            status='settled',
            financial_posted=False,
            created_by=self.admin,
        )
        vp = VendorPayment.objects.create(
            serial_num=10000, supplier=self.other_supplier, vault=self.vault, purchase_order=None,
            amount=Decimal('6500.00'), payment_date=timezone.localdate(),
            status='pending', debit_transaction=None, created_by=self.admin,
        )

        # Dry-run writes nothing
        out_dry = io.StringIO()
        call_command('repair_orphan_vendor_payment_po_pairs', stdout=out_dry)
        self.assertIn('#10000', out_dry.getvalue())
        vp.refresh_from_db()
        self.assertIsNone(vp.purchase_order_id)
        self.assertIsNone(vp.debit_transaction_id)

        # Apply creates balanced credit + debit VTs, links VP -> PO & debit_vt, keeps balances 0.00 & vault unchanged
        out_apply = io.StringIO()
        call_command('repair_orphan_vendor_payment_po_pairs', '--apply', stdout=out_apply)
        vp.refresh_from_db()
        po.refresh_from_db()
        acc.refresh_from_db()
        self.vault.refresh_from_db()

        self.assertEqual(vp.purchase_order_id, po.pk)
        self.assertIsNotNone(vp.debit_transaction_id)
        self.assertEqual(vp.status, 'pending')
        self.assertTrue(po.financial_posted)
        self.assertEqual(VendorTransaction.objects.filter(account=acc).count(), 2)
        self.assertEqual(acc.current_balance, Decimal('0.00'))
        self.assertEqual(self.vault.current_balance, Decimal('50000.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VENDOR_ORPHAN_PAYMENT_PO_REPAIRED').exists())

        # Idempotent second run
        out_again = io.StringIO()
        call_command('repair_orphan_vendor_payment_po_pairs', '--apply', stdout=out_again)
        self.assertIn('repaired 0', out_again.getvalue())

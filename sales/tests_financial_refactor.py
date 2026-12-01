from decimal import Decimal
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone
from django.core.exceptions import ValidationError

from accounts.models import User, Role
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import Warehouse, InventoryStock
from master_data.models import Area
from purchases.models import PurchaseOrder
from sales.models import (
    CustomerAccount,
    CustomerTransaction,
    SalesOrder,
    SalesReturnOrder,
    Collection,
)
from sales.services import CustomerAccountService, CollectionService
from treasury.models import (
    Vault,
    VaultTransaction,
    VendorAccount,
    VendorTransaction,
    VendorPayment,
)
from treasury.services import TreasuryService


class FinancialRefactorTestSuite(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name='medical_rep', defaults={'display_name': 'Medical Rep', 'is_super': False}
        )
        self.admin = User.objects.create_superuser(
            username='fin_admin', password='Password123!', email='fin_admin@test.local', role=self.super_role
        )
        self.rep = User.objects.create_user(
            username='fin_rep', password='Password123!', email='fin_rep@test.local', role=self.rep_role
        )
        self.area = Area.objects.create(name='القاهرة')
        self.customer = Contact.objects.create(
            name='صيدلية الاختبار المالي',
            is_customer=True,
            status='customer',
            area=self.area,
        )
        self.supplier = Contact.objects.create(
            name='مورد الاختبار المالي',
            is_supplier=True,
            is_customer=False,
            status='customer',
            area=self.area,
        )
        self.warehouse = Warehouse.objects.create(name='مخزن الاختبار', code='WH-FIN-01', is_active=True)
        self.cat = ProductCategory.objects.create(name='أدوية', code='CAT-FIN-01')
        self.product = Product.objects.create(
            name='صنف مالي',
            sku_code='FIN-001',
            category=self.cat,
            retail_price=Decimal('100.00'),
            default_purchase_cost=Decimal('60.00'),
        )
        InventoryStock.objects.create(
            warehouse=self.warehouse,
            product=self.product,
            qty_on_hand=Decimal('100.00'),
            qty_reserved=Decimal('0.00'),
            product_cost=Decimal('60.00'),
        )
        self.cash_vault = Vault.objects.create(
            name='خزنة الاختبار النقدية',
            vault_type='cash',
            is_active=True,
            current_balance=Decimal('0.00'),
        )
        self.client = Client()
        self.client.force_login(self.admin)

    def test_1000_opening_400_sale_300_collection_1100_settlement_scenario(self):
        """
        Verifies the exact Phase 1/2 business example:
        - Opening balance = 1,000 EGP
        - Sales Order = 400 EGP (account = 1,400 EGP, payment_status = 'credit')
        - Cash Collection = 300 EGP (account = 1,100 EGP, vault = 300 EGP)
        - Non-cash Settlement = 1,100 EGP credit
        Expected:
        - CustomerAccount.current_balance == 0.00
        - Contact.total_outstanding_balance == 0.00
        - Vault.current_balance == 300.00 (STRICTLY ZERO vault impact from settlement)
        - VaultTransaction count == 1 (only the 300 EGP collection)
        - Collection record == 300.00 untouched
        - SalesOrder.payment_status remains 'credit' (100% manual)
        """
        account = CustomerAccount.get_or_create_for_customer(self.customer)
        account.current_balance = Decimal('1000.00')
        account.overdue_balance = Decimal('1000.00')
        account.due_this_month_balance = Decimal('250.00')
        account.save()

        so = SalesOrder.objects.create(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            status='invoiced',
            payment_status='credit',
            subtotal=Decimal('400.00'),
            grand_total=Decimal('400.00'),
            created_by=self.admin,
        )
        account.current_balance += Decimal('400.00')
        account.save()

        col = CollectionService.record_collection(
            customer=self.customer,
            vault=self.cash_vault,
            amount=Decimal('300.00'),
            user=self.admin,
            payment_method='cash',
            sales_order=so,
        )
        self.cash_vault.refresh_from_db()
        account.refresh_from_db()
        so.refresh_from_db()
        self.assertEqual(account.current_balance, Decimal('1100.00'))
        self.assertEqual(self.cash_vault.current_balance, Decimal('300.00'))
        self.assertEqual(so.payment_status, 'credit')

        # Non-cash settlement of remaining 1,100 EGP
        tx, prev_bal = CustomerAccountService.record_settlement(
            customer=self.customer,
            amount=Decimal('1100.00'),
            direction='credit',
            user=self.admin,
            reason_note='تسوية رصيد افتتاحي ومستحقات معتمدة',
            reference='SET-001',
        )
        self.cash_vault.refresh_from_db()
        account.refresh_from_db()
        so.refresh_from_db()
        col.refresh_from_db()

        self.assertEqual(prev_bal, Decimal('1100.00'))
        self.assertEqual(tx.reason, 'settlement')
        self.assertEqual(tx.credit, Decimal('1100.00'))
        self.assertEqual(account.current_balance, Decimal('0.00'))
        self.assertEqual(account.overdue_balance, Decimal('0.00'))
        self.assertEqual(account.due_this_month_balance, Decimal('0.00'))
        self.assertEqual(self.customer.total_outstanding_balance, Decimal('0.00'))
        self.assertEqual(self.cash_vault.current_balance, Decimal('300.00'))
        self.assertEqual(VaultTransaction.objects.filter(vault=self.cash_vault).count(), 1)
        self.assertEqual(col.amount, Decimal('300.00'))
        self.assertEqual(so.payment_status, 'credit')

    def test_customer_and_vendor_settlement_reversal_and_double_reversal_guard(self):
        c_acc = CustomerAccount.get_or_create_for_customer(self.customer)
        c_acc.current_balance = Decimal('500.00')
        c_acc.save()

        c_tx, _ = CustomerAccountService.record_settlement(
            customer=self.customer,
            amount=Decimal('200.00'),
            direction='credit',
            user=self.admin,
            reason_note='خصم تسوية جزئية',
        )
        c_acc.refresh_from_db()
        self.assertEqual(c_acc.current_balance, Decimal('300.00'))
        self.assertEqual(VaultTransaction.objects.count(), 0)

        rev = CustomerAccountService.reverse_settlement(c_tx.pk, self.admin, reason_note='خطأ إدخال')
        c_acc.refresh_from_db()
        c_tx.refresh_from_db()
        self.assertTrue(c_tx.is_reversed)
        self.assertEqual(c_tx.reversal_transaction_id, rev.id)
        self.assertEqual(c_acc.current_balance, Decimal('500.00'))
        self.assertEqual(VaultTransaction.objects.count(), 0)

        with self.assertRaises(ValidationError):
            CustomerAccountService.reverse_settlement(c_tx.pk, self.admin)

        # Vendor settlement + reversal
        v_acc = VendorAccount.get_or_create_for_supplier(self.supplier)
        v_acc.current_balance = Decimal('800.00')
        v_acc.save()

        v_tx, _ = TreasuryService.record_vendor_settlement(
            supplier=self.supplier,
            amount=Decimal('300.00'),
            direction='debit',
            user=self.admin,
            reason_note='تسوية مورد غير نقدية',
        )
        v_acc.refresh_from_db()
        self.assertEqual(v_acc.current_balance, Decimal('500.00'))
        self.assertEqual(VaultTransaction.objects.count(), 0)

        v_rev = TreasuryService.reverse_vendor_settlement(v_tx.pk, self.admin, reason_note='عكس تسوية')
        v_acc.refresh_from_db()
        v_tx.refresh_from_db()
        self.assertTrue(v_tx.is_reversed)
        self.assertEqual(v_tx.reversal_transaction_id, v_rev.id)
        self.assertEqual(v_acc.current_balance, Decimal('800.00'))
        self.assertEqual(VaultTransaction.objects.count(), 0)

        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vendor_settlement(v_tx.pk, self.admin)

    def test_collection_any_vault_any_method_and_order_linked_cap(self):
        c_acc = CustomerAccount.get_or_create_for_customer(self.customer)
        c_acc.current_balance = Decimal('1500.00')
        c_acc.save()
        so = SalesOrder.objects.create(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            status='invoiced',
            payment_status='credit',
            subtotal=Decimal('400.00'),
            grand_total=Decimal('400.00'),
            created_by=self.admin,
        )
        # Order-linked collection exceeding remaining balance (700 > 400) must be blocked
        with self.assertRaises(ValidationError):
            CollectionService.record_collection(
                customer=self.customer,
                vault=self.cash_vault,
                amount=Decimal('700.00'),
                user=self.admin,
                payment_method='bank_transfer',
                sales_order=so,
            )
        # Collect 400 EGP via bank_transfer into a regular cash vault against linked SO
        col = CollectionService.record_collection(
            customer=self.customer,
            vault=self.cash_vault,
            amount=Decimal('400.00'),
            user=self.admin,
            payment_method='bank_transfer',
            sales_order=so,
        )
        # Collect remaining 300 EGP as an unlinked (free) collection into any vault
        col_free = CollectionService.record_collection(
            customer=self.customer,
            vault=self.cash_vault,
            amount=Decimal('300.00'),
            user=self.admin,
            payment_method='bank_transfer',
            sales_order=None,
        )
        self.assertEqual(col.payment_method, 'bank_transfer')
        self.assertEqual(col_free.amount, Decimal('300.00'))
        self.cash_vault.refresh_from_db()
        c_acc.refresh_from_db()
        so.refresh_from_db()
        self.assertEqual(self.cash_vault.current_balance, Decimal('700.00'))
        self.assertEqual(c_acc.current_balance, Decimal('800.00'))
        self.assertEqual(so.payment_status, 'credit')

    def test_purchase_orders_and_vendor_payments_templates_handle_null_created_by(self):
        """Regression test for VariableDoesNotExist when created_by is None."""
        PurchaseOrder.objects.create(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            status='settled',
            grand_total=Decimal('500.00'),
            created_by=None,
        )
        VendorPayment.objects.create(
            supplier=self.supplier,
            vault=self.cash_vault,
            payment_date=timezone.localdate(),
            amount=Decimal('200.00'),
            created_by=None,
        )
        resp_po = self.client.get(reverse('purchase_orders_list'))
        self.assertEqual(resp_po.status_code, 200)
        resp_vp = self.client.get(reverse('vendor_payments_list'))
        self.assertEqual(resp_vp.status_code, 200)

    def test_dashboard_kpis_invoiced_delivered_returns_and_due_this_month(self):
        today = timezone.localdate()
        SalesOrder.objects.create(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=today,
            delivery_date=today,
            status='invoiced',
            grand_total=Decimal('1000.00'),
            created_by=self.admin,
        )
        SalesOrder.objects.create(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=today,
            status='preparing',
            grand_total=Decimal('300.00'),
            created_by=self.admin,
        )
        SalesReturnOrder.objects.create(
            customer=self.customer,
            order_date=today,
            status='settled',
            settled_at=timezone.now(),
            grand_total=Decimal('150.00'),
            created_by=self.admin,
        )
        c_acc = CustomerAccount.get_or_create_for_customer(self.customer)
        c_acc.current_balance = Decimal('850.00')
        c_acc.due_this_month_balance = Decimal('120.00')
        c_acc.save()

        resp = self.client.get(reverse('home'))
        self.assertEqual(resp.status_code, 200)
        cards_by_id = {c['id']: c for c in resp.context['kpi_cards']}

        self.assertIn('pos_delivered_stats', cards_by_id)
        self.assertIn('1 طلب', cards_by_id['pos_delivered_stats']['subtitle'])
        self.assertIn('1 طلب', cards_by_id['pos_pipeline_stats']['subtitle'])
        self.assertIn('ros_created_stats', cards_by_id)
        self.assertIn('ros_picked_stats', cards_by_id)
        self.assertIn('acc_stats_due_this_month', cards_by_id)
        self.assertNotIn('collections_waiting_collection_stats', cards_by_id)

    def test_settlement_http_endpoints_rbac(self):
        c_acc = CustomerAccount.get_or_create_for_customer(self.customer)
        c_acc.current_balance = Decimal('500.00')
        c_acc.save()

        resp = self.client.post(
            reverse('accounting_customer_settle', args=[c_acc.pk]),
            {'amount': '100.00', 'direction': 'credit', 'reason': 'تسوية HTTP'},
        )
        self.assertEqual(resp.status_code, 302)
        c_acc.refresh_from_db()
        self.assertEqual(c_acc.current_balance, Decimal('400.00'))

        # Rep without permission gets 403
        self.client.force_login(self.rep)
        resp_forb = self.client.post(
            reverse('accounting_customer_settle', args=[c_acc.pk]),
            {'amount': '50.00', 'direction': 'credit', 'reason': 'محاولة غير مصرح بها'},
        )
        self.assertEqual(resp_forb.status_code, 403)

    def test_sales_order_remaining_balance_returns_and_derived_filters(self):
        """SO outstanding_balance ignores manual payment_status, subtracts returns & active collections, and matches list filters."""
        so = SalesOrder.objects.create(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            status='invoiced',
            payment_status='paid',  # manual label must NOT zero out remaining
            subtotal=Decimal('1000.00'),
            grand_total=Decimal('1000.00'),
            created_by=self.admin,
        )
        self.assertEqual(so.outstanding_balance, Decimal('1000.00'))
        self.assertEqual(so.derived_payment_status, 'unpaid')

        # Partial collection 300 + settled return 200 -> remaining = 500
        CollectionService.record_collection(
            customer=self.customer,
            vault=self.cash_vault,
            amount=Decimal('300.00'),
            user=self.admin,
            sales_order=so,
        )
        SalesReturnOrder.objects.create(
            serial_num=99101,
            order_number='SRET-FIN-1',
            sales_order=so,
            customer=self.customer,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            status='settled',
            grand_total=Decimal('200.00'),
            created_by=self.admin,
        )
        so_ann = SalesOrder.with_payment_totals(SalesOrder.objects.filter(pk=so.pk)).first()
        self.assertEqual(so_ann.total_paid, Decimal('300.00'))
        self.assertEqual(so_ann.total_returned, Decimal('200.00'))
        self.assertEqual(so_ann.outstanding_balance, Decimal('500.00'))
        self.assertEqual(so_ann.derived_payment_status, 'partial')

        # List filters: financial_status=partial & has_returns=yes & remaining_min/max=500
        resp = self.client.get(reverse('sales_orders_list') + '?financial_status=partial&has_returns=yes&remaining_min=450&remaining_max=550')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, so.order_number)
        self.assertEqual(resp.context['stats']['total_remaining'], Decimal('500.00'))


class CollectionsCreatorFilterScopeTests(TestCase):
    """Verify creator filter on /sales/collections/ & export strictly follows sales DataScope."""

    def setUp(self):
        from accounts.models import Role, RoleModuleScope, Permission

        self.cairo = Area.objects.create(name='Cairo Gov', code='CG-COL')
        self.cairo_brick = Area.objects.create(name='Nasr City', code='NC-COL', parent=self.cairo)
        self.giza = Area.objects.create(name='Giza Gov', code='GG-COL')
        self.giza_brick = Area.objects.create(name='Dokki', code='DK-COL', parent=self.giza)

        perm_list = Permission.objects.get(codename='sales:collections/list')
        perm_export = Permission.objects.get(codename='sales:collections/export')

        self.role_mgr = Role.objects.get(name='manager')
        self.role_mgr.permissions.add(perm_list, perm_export)
        RoleModuleScope.objects.update_or_create(role=self.role_mgr, module='sales', defaults={'view_scope': 'area', 'manage_scope': 'area'})

        self.role_rep = Role.objects.get(name='rep')
        self.role_rep.permissions.add(perm_list, perm_export)
        RoleModuleScope.objects.update_or_create(role=self.role_rep, module='sales', defaults={'view_scope': 'own', 'manage_scope': 'own'})

        self.admin = User.objects.create_superuser('col_admin@test.com', 'col_admin@test.com', 'pass1234', first_name='Super Admin')

        self.mgr_cairo = User.objects.create_user('col_mgr@test.com', 'col_mgr@test.com', 'pass1234', first_name='Cairo Manager', role=self.role_mgr)
        self.mgr_cairo.assigned_areas.add(self.cairo)

        self.rep_cairo = User.objects.create_user('col_rep_c@test.com', 'col_rep_c@test.com', 'pass1234', first_name='Cairo Rep', role=self.role_rep)
        self.rep_cairo.assigned_areas.add(self.cairo_brick)

        self.rep_giza = User.objects.create_user('col_rep_g@test.com', 'col_rep_g@test.com', 'pass1234', first_name='Giza Rep', role=self.role_rep)
        self.rep_giza.assigned_areas.add(self.giza_brick)

        self.cust_cairo = Contact.objects.create(name='Cairo Pharmacy', code='CP-1', is_customer=True, status='customer', area=self.cairo, brick=self.cairo_brick)
        self.cust_giza = Contact.objects.create(name='Giza Pharmacy', code='GP-1', is_customer=True, status='customer', area=self.giza, brick=self.giza_brick)

        self.vault_cairo = Vault.objects.create(name='Cairo Vault', vault_type='cash', area=self.cairo, is_active=True)
        self.vault_giza = Vault.objects.create(name='Giza Vault', vault_type='cash', area=self.giza, is_active=True)

        self.col_cairo_rep = CollectionService.record_collection(
            customer=self.cust_cairo, vault=self.vault_cairo, amount=Decimal('100.00'), user=self.rep_cairo
        )
        self.col_cairo_mgr = CollectionService.record_collection(
            customer=self.cust_cairo, vault=self.vault_cairo, amount=Decimal('200.00'), user=self.mgr_cairo
        )
        self.col_giza_rep = CollectionService.record_collection(
            customer=self.cust_giza, vault=self.vault_giza, amount=Decimal('300.00'), user=self.rep_giza
        )

    def test_creator_filter_enforces_sales_datascope(self):
        # 1. SuperAdmin (ALL scope): sees all active creators and can filter by any creator
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('collections_list') + f'?created_by={self.rep_cairo.id}')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context['can_filter_creator'])
        option_ids = {o['value'] for o in resp.context['creator_options']}
        self.assertIn(str(self.rep_cairo.id), option_ids)
        self.assertIn(str(self.rep_giza.id), option_ids)
        self.assertEqual(resp.context['total_count'], 1)
        self.assertEqual(resp.context['collections'][0].id, self.col_cairo_rep.id)

        # Export also honors created_by filter
        exp_resp = self.client.get(reverse('collections_export') + f'?created_by={self.rep_cairo.id}')
        self.assertEqual(exp_resp.status_code, 200)

        # 2. Cairo Manager (AREA scope): sees Cairo team only, blocks cross-area creator IDOR
        self.client.force_login(self.mgr_cairo)
        resp_mgr = self.client.get(reverse('collections_list') + f'?created_by={self.rep_cairo.id}')
        self.assertEqual(resp_mgr.status_code, 200)
        self.assertTrue(resp_mgr.context['can_filter_creator'])
        mgr_option_ids = {o['value'] for o in resp_mgr.context['creator_options']}
        self.assertIn(str(self.mgr_cairo.id), mgr_option_ids)
        self.assertIn(str(self.rep_cairo.id), mgr_option_ids)
        self.assertNotIn(str(self.rep_giza.id), mgr_option_ids)
        self.assertEqual(resp_mgr.context['total_count'], 1)
        self.assertEqual(resp_mgr.context['collections'][0].id, self.col_cairo_rep.id)

        # Cross-area creator IDOR fails closed (0 results)
        resp_mgr_idor = self.client.get(reverse('collections_list') + f'?created_by={self.rep_giza.id}')
        self.assertEqual(resp_mgr_idor.status_code, 200)
        self.assertEqual(resp_mgr_idor.context['total_count'], 0)

        # 3. Cairo Rep (OWN scope): cannot filter by other users; IDOR fails closed
        self.client.force_login(self.rep_cairo)
        resp_rep = self.client.get(reverse('collections_list'))
        self.assertEqual(resp_rep.status_code, 200)
        self.assertFalse(resp_rep.context['can_filter_creator'])
        self.assertEqual({o['value'] for o in resp_rep.context['creator_options']}, {str(self.rep_cairo.id)})

        resp_rep_idor = self.client.get(reverse('collections_list') + f'?created_by={self.mgr_cairo.id}')
        self.assertEqual(resp_rep_idor.status_code, 200)
        self.assertEqual(resp_rep_idor.context['total_count'], 0)



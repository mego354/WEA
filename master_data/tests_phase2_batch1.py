"""
Phase 2 — Batch 1 Verification Suite:
- SYS-02: warehouse_keeper & hr_specialist canonical roles (least-privilege, DataScope, notifications)
- SYS-03 & SYS-09: Payroll draft totals hydration & zero spreadsheet letters (D)..(P)
- SYS-10 & SYS-11: Centralized Arabic locale formatting (dot decimal, comma thousands, dd/mm/yyyy, no raw PK commas)
- SYS-13: PO / PurchaseReturn / SalesReturn authoritative piece counts
- SYS-14: Collection order selector Remaining-first, authoritative unpaid_only filter, CustomerTransaction.sales_order FK
- BONUS-06 & BONUS-07: Payslip print classes, FEFO return lot reconciliation, Employee/CompanyBranch/Vendor Brick DataScope,
  Customer Statement SRET-/adjustments PDF, Inventory Transfer notifications, HR dynamic export prefix audit names.
"""

import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.template import Context, Template
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, SecurityAuditLog
from accounts.permissions import get_scoped_queryset
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from hr.models import Administration, CompanyBranch, Department, Employee, PayrollEntry, PayrollRun
from inventory.models import InventoryLot, InventoryStock, Warehouse
from inventory.services import ProductTransferService
from master_data.models import Area, CompanyProfile
from master_data.pdf_service import generate_account_statement_pdf
from notifications.models import Notification, RoleNotificationRule
from purchases.models import PurchaseOrder, PurchaseOrderItem, PurchaseReturnOrder, PurchaseReturnOrderItem
from purchases.services import PurchaseReturnOrderService
from sales.models import (
    Collection,
    CustomerAccount,
    CustomerTransaction,
    SalesOrder,
    SalesOrderItem,
    SalesReturnOrder,
    SalesReturnOrderItem,
)
from sales.services import CollectionService, SalesOrderService, SalesReturnOrderService
from treasury.models import Vault, VendorAccount, VendorPayment, VendorTransaction

User = get_user_model()


class Batch1RolesAndPayrollTests(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'is_super': True})
        self.admin = User.objects.create_user(
            username='b1_admin', email='b1_admin@example.com', password='Password123!',
            role=self.super_role, is_superuser=True, is_staff=True,
        )

    def test_warehouse_keeper_and_hr_specialist_roles_are_least_privilege(self):
        wh_role = Role.objects.get(name='warehouse_keeper')
        hr_role = Role.objects.get(name='hr_specialist')

        wh_perms = set(wh_role.permissions.values_list('codename', flat=True))
        self.assertIn('module:inventory', wh_perms)
        self.assertIn('inventory:stocks/view', wh_perms)
        self.assertIn('inventory:transfers/create', wh_perms)
        self.assertNotIn('module:treasury', wh_perms)
        self.assertNotIn('module:accounting', wh_perms)
        self.assertNotIn('hr:payroll/view', wh_perms)
        self.assertNotIn('sales:collections/create', wh_perms)

        hr_perms = set(hr_role.permissions.values_list('codename', flat=True))
        self.assertIn('module:hr', hr_perms)
        self.assertIn('module:settings', hr_perms)
        self.assertIn('settings:hr/manage', hr_perms)
        self.assertIn('hr:employees/list', hr_perms)
        self.assertIn('hr:payroll/prepare', hr_perms)
        self.assertNotIn('hr:payroll/approve', hr_perms)
        self.assertNotIn('hr:payroll/pay', hr_perms)
        self.assertNotIn('module:sales', hr_perms)
        self.assertNotIn('module:treasury', hr_perms)
        self.assertNotIn('module:accounting', hr_perms)
        self.assertNotIn('module:inventory', hr_perms)

        wh_inv_scope = RoleModuleScope.objects.get(role=wh_role, module='inventory')
        self.assertEqual((wh_inv_scope.view_scope, wh_inv_scope.manage_scope), ('all', 'all'))
        hr_hr_scope = RoleModuleScope.objects.get(role=hr_role, module='hr')
        self.assertEqual((hr_hr_scope.view_scope, hr_hr_scope.manage_scope), ('all', 'all'))

    def test_hr_specialist_and_warehouse_keeper_http_and_report_boundaries(self):
        """REV-P2-01: Live HTTP verification of HR Settings access & Sales Margin/Vendor report isolation."""
        hr_role = Role.objects.get(name='hr_specialist')
        wh_role = Role.objects.get(name='warehouse_keeper')
        hr_user = User.objects.create_user(username='b1_hr_http', email='b1_hr_http@example.com', password='Password123!', role=hr_role)
        wh_user = User.objects.create_user(username='b1_wh_http', email='b1_wh_http@example.com', password='Password123!', role=wh_role)

        # HR Specialist: allowed HR settings, employees, payroll; denied sales, financial statements, treasury
        self.client.force_login(hr_user)
        self.assertEqual(self.client.get(reverse('hr_settings')).status_code, 200)
        self.assertEqual(self.client.get(reverse('hr_employees_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('hr_payroll_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('sales_orders_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounting_statements')).status_code, 403)
        self.assertEqual(self.client.get(reverse('vaults_list')).status_code, 403)

        # Warehouse Keeper: allowed warehouses, transfers, inventory report; denied statements, treasury, sales margin & vendor summary
        self.client.force_login(wh_user)
        self.assertEqual(self.client.get(reverse('warehouses_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('product_transfer_create')).status_code, 200)
        self.assertEqual(self.client.get(reverse('report_detail', args=['inventory-valuation-lots'])).status_code, 200)
        self.assertEqual(self.client.get(reverse('accounting_statements')).status_code, 403)
        self.assertEqual(self.client.get(reverse('vaults_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('report_detail', args=['sales-margin-analysis'])).status_code, 403)
        self.assertEqual(self.client.get(reverse('report_export', args=['sales-margin-analysis']) + '?format=excel').status_code, 403)
        self.assertEqual(self.client.get(reverse('report_detail', args=['purchases-vendor-summary'])).status_code, 403)

    def test_migration_0030_preserves_existing_custom_scopes_permissions_and_notifications(self):
        """REV-P2-02: Re-running migration 0030 on an existing role with custom OWN/OWN scopes never overwrites them."""
        from types import SimpleNamespace
        from django.apps import apps as django_apps
        from django.db import connection
        from importlib import import_module

        mig = import_module('accounts.migrations.0030_seed_warehouse_and_hr_roles')
        wh_role = Role.objects.get(name='warehouse_keeper')

        # Simulate a customer who intentionally restricted warehouse_keeper to OWN/OWN + custom perm + custom notif rule
        RoleModuleScope.objects.filter(role=wh_role).delete()
        RoleModuleScope.objects.create(role=wh_role, module='inventory', view_scope='own', manage_scope='own')
        RoleModuleScope.objects.create(role=wh_role, module='purchases', view_scope='own', manage_scope='own')
        custom_perm = Permission.objects.filter(codename='module:inventory').order_by('id').first()
        wh_role.permissions.set([custom_perm])
        RoleNotificationRule.objects.update_or_create(
            role=wh_role,
            event_code='inventory.transfer_executed',
            defaults={'is_enabled': False, 'delivery_mode': 'own_only', 'same_area_only': True, 'include_actor': False},
        )

        mig.seed_warehouse_and_hr_roles(django_apps, SimpleNamespace(connection=connection))

        # Verify custom OWN/OWN scopes, custom permission set, and custom notification rule were NOT overwritten
        inv_scope = RoleModuleScope.objects.get(role=wh_role, module='inventory')
        self.assertEqual((inv_scope.view_scope, inv_scope.manage_scope), ('own', 'own'))
        pur_scope = RoleModuleScope.objects.get(role=wh_role, module='purchases')
        self.assertEqual((pur_scope.view_scope, pur_scope.manage_scope), ('own', 'own'))
        self.assertEqual(list(wh_role.permissions.values_list('codename', flat=True)), ['module:inventory'])
        rule = RoleNotificationRule.objects.get(role=wh_role, event_code='inventory.transfer_executed')
        self.assertFalse(rule.is_enabled)
        self.assertEqual(rule.delivery_mode, 'own_only')

    def test_payroll_draft_totals_hydrated_and_zero_spreadsheet_letters(self):
        adm = Administration.objects.create(code='ADM-B1', name='الإدارة')
        dept = Department.objects.create(code='DEP-B1', name='المبيعات', administration=adm)
        emp = Employee.objects.create(
            employee_code='EMP-B1-01', full_name='أحمد اختبار', department=dept,
            basic_salary=Decimal('6000.00'), default_allowances=Decimal('1000.00'),
        )
        # Deliberately leave PayrollRun cached totals at 0.00 to verify live hydration
        prun = PayrollRun.objects.create(
            run_code='PAY-B1-2026-10', year=2026, month=10,
            period_start=date(2026, 10, 1), period_end=date(2026, 10, 31),
            status='draft', created_by=self.admin,
        )
        entry = PayrollEntry.objects.create(
            payroll_run=prun, employee=emp,
            basic_salary=Decimal('6000.00'), allowances=Decimal('1000.00'),
            fixed_allowances_amount=Decimal('1000.00'),
            gross_earnings=Decimal('7000.00'),
            insurance_deduction=Decimal('500.00'),
            total_deductions=Decimal('500.00'),
            net_salary=Decimal('6500.00'),
        )

        self.client.force_login(self.admin)
        res_list = self.client.get(reverse('hr_payroll_list'))
        self.assertEqual(res_list.status_code, 200)
        self.assertContains(res_list, '6500.00')

        res_det = self.client.get(reverse('hr_payroll_detail', args=[prun.pk]))
        self.assertEqual(res_det.status_code, 200)
        self.assertContains(res_det, '7000.00')
        self.assertContains(res_det, '500.00')
        self.assertContains(res_det, '6500.00')
        det_html = res_det.content.decode('utf-8')
        self.assertIsNone(re.search(r'\([D-P]\)', det_html), "Spreadsheet column letters leaked in payroll_detail.html")

        res_slip = self.client.get(reverse('hr_payroll_entry_payslip', args=[entry.pk]))
        self.assertEqual(res_slip.status_code, 200)
        slip_html = res_slip.content.decode('utf-8')
        self.assertIsNone(re.search(r'\([D-P]\)', slip_html), "Spreadsheet column letters leaked in payroll_payslip.html")

        # Verify PayrollEntry model verbose_names have zero spreadsheet letters
        for field in PayrollEntry._meta.fields:
            self.assertIsNone(re.search(r'\([D-P]\)', str(field.verbose_name)))


class Batch1FormattingTests(TestCase):
    def test_arabic_locale_dot_decimal_comma_thousands_and_date_format(self):
        tpl = Template(
            "{% load humanize %}"
            "F={{ val|floatformat:2|intcomma }}|"
            "N={{ val|num }}|"
            "D={{ dt|erp_date }}|"
            "DT={{ dt|erp_datetime }}|"
            "PK={{ pk }}"
        )
        out = tpl.render(Context({
            'val': Decimal('12345.67'),
            'dt': datetime(2026, 3, 5, 14, 30),
            'pk': 12345,
        }))
        self.assertIn('F=12,345.67', out)
        self.assertIn('N=12,345.67', out)
        self.assertIn('D=05/03/2026', out)
        self.assertIn('DT=05/03/2026 14:30', out)
        # Raw PK must NOT gain thousand separators (USE_THOUSAND_SEPARATOR=False)
        self.assertIn('PK=12345', out)


class Batch1CommercialWorkflowAndDataScopeTests(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'is_super': True})
        self.admin = User.objects.create_user(
            username='b1_comm_admin', email='b1_comm@example.com', password='Password123!',
            role=self.super_role, is_superuser=True, is_staff=True,
        )
        self.gov_a = Area.objects.create(name='القاهرة', code='B1-CAI')
        self.brick_a = Area.objects.create(name='المعادي', code='B1-MAD', parent=self.gov_a)
        self.gov_b = Area.objects.create(name='الإسكندرية', code='B1-ALX')
        self.corp_area = Area.objects.create(name='عام الشركة', code='B1-CORP', is_company_area=True)

        self.customer = Contact.objects.create(
            name='عميل B1', is_customer=True, status='customer', area=self.gov_a, brick=self.brick_a
        )
        self.supplier = Contact.objects.create(
            name='مورد شركة B1', is_supplier=True, status='customer', area=self.corp_area
        )
        self.cat = ProductCategory.objects.create(name='عام', code='B1-CAT')
        self.prod = Product.objects.create(
            name='منتج B1', sku_code='B1-SKU-1', category=self.cat,
            retail_price=Decimal('100.00'), default_purchase_cost=Decimal('60.00'),
        )
        self.wh1 = Warehouse.objects.create(name='مخزن B1 رئيسي', code='WH-B1-1', is_main=True, is_active=True, area=self.gov_a)
        self.wh2 = Warehouse.objects.create(name='مخزن B1 فرعي', code='WH-B1-2', is_active=True, area=self.gov_a)
        self.vault = Vault.objects.create(name='خزنة B1', vault_type='cash', current_balance=Decimal('10000.00'), is_active=True)

    def test_po_piece_counts_fallback_and_detail_rendering(self):
        po = PurchaseOrder.objects.create(
            supplier=self.supplier, target_warehouse=self.wh1,
            order_date=timezone.localdate(), status='pending',
            items_quantity=Decimal('0.00'),
            created_by=self.admin,
        )
        PurchaseOrderItem.objects.create(order=po, product=self.prod, quantity=Decimal('12.00'), unit_price=Decimal('60.00'))
        self.assertEqual(po.effective_items_quantity, Decimal('12.00'))
        self.client.force_login(self.admin)
        res = self.client.get(reverse('purchase_order_detail', args=[po.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, '12')

    def test_collection_selector_remaining_first_and_unpaid_only_ignores_manual_status(self):
        stock = InventoryStock.objects.create(warehouse=self.wh1, product=self.prod, qty_on_hand=Decimal('50.00'), product_cost=Decimal('60.00'))
        so = SalesOrder.objects.create(
            customer=self.customer, source_warehouse=self.wh1,
            order_date=timezone.localdate(), status='invoiced',
            payment_status='paid',  # Deliberately manual 'paid' even though 0 collected!
            subtotal=Decimal('500.00'), grand_total=Decimal('500.00'),
            created_by=self.admin,
        )
        SalesOrderItem.objects.create(order=so, product=self.prod, quantity=Decimal('5.00'), unit_price=Decimal('100.00'))

        self.client.force_login(self.admin)
        # API unpaid_only=1 MUST include this order because real outstanding_balance == 500 > 0
        res_api = self.client.get(reverse('sales_orders_search_api'), {'customer': self.customer.id, 'unpaid_only': '1'})
        self.assertEqual(res_api.status_code, 200)
        payload = res_api.json()
        matched = [r for r in payload['results'] if r['id'] == so.id]
        self.assertEqual(len(matched), 1)
        self.assertIn('المتبقي: 500.00', matched[0]['text'])
        self.assertTrue(matched[0]['text'].index('المتبقي:') < matched[0]['text'].index('الإجمالي:'))

        # SSR collection_create includes data-outstanding
        res_form = self.client.get(reverse('collection_create') + f'?customer_id={self.customer.id}&order_id={so.id}')
        self.assertEqual(res_form.status_code, 200)
        self.assertContains(res_form, 'data-outstanding="500.00"')

        # CollectionService populates CustomerTransaction.sales_order FK
        CollectionService.record_collection(
            customer=self.customer, vault=self.vault, amount=Decimal('200.00'),
            sales_order=so, payment_method='cash', user=self.admin,
        )
        tx = CustomerTransaction.objects.filter(reason='collection', sales_order=so).first()
        self.assertIsNotNone(tx)
        self.assertEqual(tx.credit, Decimal('200.00'))

    def test_fefo_lot_reconciliation_on_sales_return_delete_and_purchase_return(self):
        stock = InventoryStock.objects.create(warehouse=self.wh1, product=self.prod, qty_on_hand=Decimal('20.00'), product_cost=Decimal('60.00'))
        lot_early = InventoryLot.objects.create(stock=stock, batch_number='LOT-EARLY', expiry_date=timezone.localdate() + timedelta(days=30), quantity=Decimal('5.00'))
        lot_late = InventoryLot.objects.create(stock=stock, batch_number='LOT-LATE', expiry_date=timezone.localdate() + timedelta(days=180), quantity=Decimal('15.00'))

        # 1. Sales order allocates 4 from LOT-EARLY -> remaining LOT-EARLY = 1
        so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh1,
            order_date=timezone.localdate(),
            items_data=[{'product': self.prod, 'quantity': Decimal('4.00'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        SalesOrderService.deliver_order(so, self.admin)
        lot_early.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('1.00'))

        # 2. Sales return (without explicit batch_number) restores 3 to LOT-EARLY -> LOT-EARLY = 4
        orig_item = so.items.first()
        sr = SalesReturnOrderService.create_return_order(
            sales_order=so,
            customer=self.customer,
            target_warehouse=self.wh1,
            items_data=[{'original_item': orig_item, 'product': self.prod, 'quantity': Decimal('3.00'), 'condition': 'resalable'}],
            user=self.admin,
        )
        lot_early.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('4.00'))

        # 3. Deleting the sales return reverses those 3 back out of LOT-EARLY -> LOT-EARLY = 1
        SalesReturnOrderService.delete_return_order(sr, self.admin)
        lot_early.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('1.00'))

        # 4. Purchase return without explicit batch_number allocates FEFO (1 from LOT-EARLY, 2 from LOT-LATE)
        pr = PurchaseReturnOrder.objects.create(
            supplier=self.supplier, warehouse=self.wh1, order_date=timezone.localdate(),
            status='pending', created_by=self.admin,
        )
        PurchaseReturnOrderItem.objects.create(
            return_order=pr, product=self.prod, quantity=Decimal('3.00'), unit_price=Decimal('60.00'),
        )
        pr.recalculate_totals()
        PurchaseReturnOrderService._post_stock(pr, self.admin)
        lot_early.refresh_from_db()
        lot_late.refresh_from_db()
        stock.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('0.00'))
        self.assertEqual(lot_late.quantity, Decimal('13.00'))
        self.assertEqual(lot_early.quantity + lot_late.quantity, stock.qty_on_hand)

        # 5. REV-P1-02: Reversing purchase return restores EXACT original FEFO slices (LOT-EARLY=1, LOT-LATE=15)
        PurchaseReturnOrderService._reverse_stock(pr, self.admin)
        lot_early.refresh_from_db()
        lot_late.refresh_from_db()
        stock.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('1.00'))
        self.assertEqual(lot_late.quantity, Decimal('15.00'))
        self.assertEqual(lot_early.quantity + lot_late.quantity, stock.qty_on_hand)

    def test_purchase_return_fefo_edit_cancel_delete_and_sales_return_mixed_batched_unbatched(self):
        """REV-P1-02: End-to-end FEFO lot reconciliation on PR edit/cancel/delete & mixed SR edit/delete."""
        from django.core.exceptions import ValidationError

        stock = InventoryStock.objects.create(warehouse=self.wh1, product=self.prod, qty_on_hand=Decimal('20.00'), product_cost=Decimal('60.00'))
        lot_a = InventoryLot.objects.create(stock=stock, batch_number='LOT-A', expiry_date=timezone.localdate() + timedelta(days=20), quantity=Decimal('5.00'))
        lot_b = InventoryLot.objects.create(stock=stock, batch_number='LOT-B', expiry_date=timezone.localdate() + timedelta(days=120), quantity=Decimal('15.00'))

        # A. Create posted Purchase Return with blank batch (qty 7 -> consumes 5 from LOT-A + 2 from LOT-B)
        pr = PurchaseReturnOrderService.create_return_order(
            supplier=self.supplier,
            warehouse=self.wh1,
            order_date=timezone.localdate(),
            items_data=[{'product': self.prod, 'quantity': Decimal('7.00'), 'unit_price': Decimal('60.00')}],
            user=self.admin,
        )
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('0.00'), Decimal('13.00'), Decimal('13.00')))

        # B. Edit PR quantity UP to 9 -> restores (5, 2) then allocates (5, 4) -> LOT-A=0, LOT-B=11, stock=11
        PurchaseReturnOrderService.update_return_order(
            pr,
            items_data=[{'product': self.prod, 'quantity': Decimal('9.00'), 'unit_price': Decimal('60.00')}],
            user=self.admin,
        )
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('0.00'), Decimal('11.00'), Decimal('11.00')))

        # C. Edit PR quantity DOWN to 3 -> restores (5, 4) then allocates (3, 0) -> LOT-A=2, LOT-B=15, stock=17
        PurchaseReturnOrderService.update_return_order(
            pr,
            items_data=[{'product': self.prod, 'quantity': Decimal('3.00'), 'unit_price': Decimal('60.00')}],
            user=self.admin,
        )
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('2.00'), Decimal('15.00'), Decimal('17.00')))

        # D. Failed edit (insufficient stock) rolls back atomically with zero lot divergence
        with self.assertRaises(ValidationError):
            PurchaseReturnOrderService.update_return_order(
                pr,
                items_data=[{'product': self.prod, 'quantity': Decimal('50.00'), 'unit_price': Decimal('60.00')}],
                user=self.admin,
            )
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('2.00'), Decimal('15.00'), Decimal('17.00')))

        # E. Delete PR restores remaining 3 to LOT-A -> LOT-A=5, LOT-B=15, stock=20
        PurchaseReturnOrderService.delete_return_order(pr, self.admin)
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('5.00'), Decimal('15.00'), Decimal('20.00')))

        # F. Cancel pending submission-stocked PR also restores FEFO slices cleanly
        from master_data.models import PurchaseSettings
        pcfg = PurchaseSettings.get_settings()
        pcfg.require_manager_approval = True
        pcfg.apply_stock_on_submission = True
        pcfg.apply_financial_on_submission = False
        pcfg.save()
        sub_role = Role.objects.create(name='b1_pr_sub_no_approve', is_super=False)
        RoleModuleScope.objects.create(role=sub_role, module='purchases', view_scope='all', manage_scope='all')
        sub_user = User.objects.create_user(username='b1_pr_sub', email='b1_pr_sub@example.com', password='Password123!', role=sub_role)
        pr2 = PurchaseReturnOrderService.create_return_order(
            supplier=self.supplier,
            warehouse=self.wh1,
            order_date=timezone.localdate(),
            items_data=[{'product': self.prod, 'quantity': Decimal('6.00'), 'unit_price': Decimal('60.00')}],
            user=sub_user,
        )
        self.assertEqual(pr2.status, 'pending')
        self.assertTrue(pr2.stock_posted)
        PurchaseReturnOrderService.cancel_return_order(pr2, self.admin)
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('5.00'), Decimal('15.00'), Decimal('20.00')))

        # G. Mixed Sales Return: ONE explicit-batch line (LOT-B) + ONE blank-batch FEFO line for the SAME product
        so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh1,
            order_date=timezone.localdate(),
            items_data=[{'product': self.prod, 'quantity': Decimal('8.00'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        SalesOrderService.deliver_order(so, self.admin)
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        # Delivered 8 -> took 5 from LOT-A (0) and 3 from LOT-B (12)
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('0.00'), Decimal('12.00'), Decimal('12.00')))

        orig_item = so.items.first()
        sr = SalesReturnOrderService.create_return_order(
            sales_order=so,
            customer=self.customer,
            target_warehouse=self.wh1,
            items_data=[
                {'original_item': orig_item, 'product': self.prod, 'quantity': Decimal('2.00'), 'condition': 'resalable', 'batch_number': 'LOT-B', 'expiry_date': lot_b.expiry_date},
                {'original_item': orig_item, 'product': self.prod, 'quantity': Decimal('3.00'), 'condition': 'resalable'},
            ],
            user=self.admin,
        )
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        # Explicit +2 to LOT-B (14), FEFO +3 to LOT-A (3), total stock = 17
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('3.00'), Decimal('14.00'), Decimal('17.00')))

        # Edit mixed SR: change explicit LOT-B from 2 -> 1 and blank-batch FEFO from 3 -> 2
        SalesReturnOrderService.update_return_order(
            sr,
            items_data=[
                {'original_item': orig_item, 'product': self.prod, 'quantity': Decimal('1.00'), 'condition': 'resalable', 'batch_number': 'LOT-B', 'expiry_date': lot_b.expiry_date},
                {'original_item': orig_item, 'product': self.prod, 'quantity': Decimal('2.00'), 'condition': 'resalable'},
            ],
            user=self.admin,
        )
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('2.00'), Decimal('13.00'), Decimal('15.00')))

        # Delete mixed SR: BOTH explicit LOT-B (-1) AND FEFO LOT-A (-2) must reverse back to (0, 12, 12)
        SalesReturnOrderService.delete_return_order(sr, self.admin)
        lot_a.refresh_from_db(); lot_b.refresh_from_db(); stock.refresh_from_db()
        self.assertEqual((lot_a.quantity, lot_b.quantity, stock.qty_on_hand), (Decimal('0.00'), Decimal('12.00'), Decimal('12.00')))

    def test_employee_branch_datascope_and_corporate_vendor_brick_guard(self):
        adm = Administration.objects.create(code='ADM-DS', name='الإدارة')
        dept = Department.objects.create(code='DEP-DS', name='فريق', administration=adm)
        br_a = CompanyBranch.objects.create(code='BR-DS-A', name='فرع القاهرة', area=self.gov_a, latitude=Decimal('30.044400'), longitude=Decimal('31.235700'))
        br_b = CompanyBranch.objects.create(code='BR-DS-B', name='فرع الإسكندرية', area=self.gov_b, latitude=Decimal('31.200100'), longitude=Decimal('29.918700'))

        # Employee assigned to Cairo branch (no explicit Employee.region set!)
        emp_a = Employee.objects.create(employee_code='EMP-DS-A', full_name='موظف فرع القاهرة', department=dept, assigned_branch=br_a)
        emp_b = Employee.objects.create(employee_code='EMP-DS-B', full_name='موظف فرع الإسكندرية', department=dept, assigned_branch=br_b)

        mgr_role = Role.objects.create(name='b1_area_mgr', is_super=False)
        RoleModuleScope.objects.create(role=mgr_role, module='hr', view_scope='area', manage_scope='area')
        mgr = User.objects.create_user(username='b1_mgr_a', email='b1_mgra@example.com', password='Password123!', role=mgr_role)
        mgr.assigned_areas.add(self.gov_a)

        scoped_emps = get_scoped_queryset(Employee.objects.all(), mgr, 'employee', 'view')
        self.assertIn(emp_a, scoped_emps)
        self.assertNotIn(emp_b, scoped_emps)

        scoped_branches = get_scoped_queryset(CompanyBranch.objects.all(), mgr, 'companybranch', 'view')
        self.assertIn(br_a, scoped_branches)
        self.assertNotIn(br_b, scoped_branches)

        # Brick-scope user with ZERO assigned bricks must NOT see corporate vendor payment/transaction
        brick_role = Role.objects.create(name='b1_empty_brick_role', is_super=False)
        RoleModuleScope.objects.create(role=brick_role, module='treasury', view_scope='brick', manage_scope='own')
        empty_brick_user = User.objects.create_user(username='b1_empty_brick', email='b1_eb@example.com', password='Password123!', role=brick_role)
        vp = VendorPayment.objects.create(
            supplier=self.supplier, vault=self.vault, amount=Decimal('100.00'),
            payment_date=timezone.localdate(), payment_method='cash', status='cleared', created_by=self.admin,
        )
        va = VendorAccount.get_or_create_for_supplier(self.supplier)
        vt = VendorTransaction.objects.create(
            account=va, transaction_type='debit', reason='payment',
            debit=Decimal('100.00'), running_balance=Decimal('0.00'),
            transaction_date=timezone.localdate(), description='دفعة شركة', created_by=self.admin,
        )
        self.assertNotIn(vp, get_scoped_queryset(VendorPayment.objects.all(), empty_brick_user, 'vendorpayment', 'view'))
        self.assertNotIn(vt, get_scoped_queryset(VendorTransaction.objects.all(), empty_brick_user, 'vendortransaction', 'view'))

    def test_transfer_notification_and_statement_pdf_and_print_classes(self):
        # 1. Print classes in base.html
        base_html = (Path(settings.BASE_DIR) / 'templates' / 'layouts' / 'base.html').read_text(encoding='utf-8')
        self.assertIn('id="sidebar"', base_html)
        self.assertIn('print:hidden', base_html)
        self.assertIn('print:mr-0', base_html)

        # 2. Inventory transfer emits inventory.transfer_executed (and NOT transfer_approved)
        wh_role = Role.objects.get(name='warehouse_keeper')
        wh_user = User.objects.create_user(username='b1_wh_u', email='b1_whu@example.com', password='Password123!', role=wh_role)
        RoleNotificationRule.objects.update_or_create(
            role=wh_role, event_code='inventory.transfer_executed',
            defaults={'is_enabled': True, 'delivery_mode': 'all_in_scope', 'same_area_only': False, 'include_actor': False},
        )
        InventoryStock.objects.create(warehouse=self.wh1, product=self.prod, qty_on_hand=Decimal('25.00'), product_cost=Decimal('60.00'))
        with self.captureOnCommitCallbacks(execute=True):
            ProductTransferService.create_request(
                requesting_user=self.admin,
                destination_warehouse=self.wh2,
                source_warehouse=self.wh1,
                items_data=[{'product': self.prod, 'quantity': Decimal('5.00')}],
            )
        self.assertTrue(Notification.objects.filter(recipient=wh_user, event_code='inventory.transfer_executed').exists())
        self.assertFalse(Notification.objects.filter(event_code='inventory.transfer_approved').exists())

        # 3. Customer statement PDF handles adjustments category & SRET- line details cleanly
        ca = CustomerAccount.get_or_create_for_customer(self.customer)
        CustomerTransaction.objects.create(
            account=ca, transaction_type='credit', reason='settlement',
            credit=Decimal('75.00'), running_balance=Decimal('-75.00'),
            transaction_date=timezone.localdate(), description='تسوية رصيد عميل', created_by=self.admin,
        )
        pdf_bytes, fname = generate_account_statement_pdf(
            'customer', self.customer, timezone.localdate() - timedelta(days=5), timezone.localdate(),
            category='adjustments', include_line_details=True, user=self.admin,
        )
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))
        self.assertIn('statement_customer_', fname)

        # 4. HR views have zero hardcoded 'WEA_Employees'/'WEA_Leaves'/'WEA_Attendance' strings
        hr_views_src = (Path(settings.BASE_DIR) / 'hr' / 'views.py').read_text(encoding='utf-8')
        self.assertNotIn("'WEA_Employees'", hr_views_src)
        self.assertNotIn("'WEA_Leaves'", hr_views_src)
        self.assertNotIn("'WEA_Attendance'", hr_views_src)

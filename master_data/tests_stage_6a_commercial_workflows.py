"""
Automated Verification Suite — Stage 6A
(P1-07 Commercial ERP Reports & Sales Reconciliation +
P1-08 Sales FEFO Lot Lifecycle, Credit Limit Enforcement, Contact UDF,
Contact Timeline Visit Rejections, HR Absence leaving_date, Excel Importers,
Breadcrumbs Integrity, Wallet Vaults + Bank/GL Fields, and Dead Settings Cleanup).

Runs strictly against isolated in-memory SQLite (zero production/wea_local access).
"""

from __future__ import annotations

import datetime
import io
from decimal import Decimal

import openpyxl
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts.models import Role
from accounts.permission_registry import get_all_registered_permissions
from accounting.models import Account
from accounting.posting_service import AccountingSeedService
from activities.models import ApprovalAuditLog, Visit
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from contacts.timeline_service import build_contact_timeline
from hr.attendance_service import AttendanceService
from hr.models import (
    AttendanceRecord,
    CompanyBranch,
    Department,
    Employee,
    HRSettings,
    LeaveRequest,
    LeaveType,
    PayrollEntry,
    PayrollRun,
    WorkSchedule,
)
from hr.services import HRSeedService
from inventory.models import InventoryLot, InventoryStock, Warehouse
from master_data.breadcrumbs import BREADCRUMB_ROUTES
from master_data.excel_importers import (
    CategoriesExcelImporter,
    CollectionsExcelImporter,
    ProductsExcelImporter,
    WarehousesExcelImporter,
)
from master_data.models import (
    Area,
    CompanyProfile,
    ContactFieldSetting,
    ModuleEntitlement,
    SalesSettings,
)
from master_data.module_registry import clear_module_entitlement_cache, get_package_modules
from master_data.services import SettingsService
from purchases.models import PurchaseOrder, PurchaseOrderItem
from reports.models import ReportDefinition
from reports.section_registry import (
    build_financial_per_rep_breakdown,
    execute_section,
)
from reports.services import calculate_expected_working_days, get_performance_overview_data
from reports.visit_analytics import resolve_performance_filters
from sales.models import Collection, CustomerAccount, SalesOrder, SalesReturnOrder
from sales.services import SalesOrderService, SalesReturnOrderService
from treasury.models import Vault, VendorAccount, VendorPayment

User = get_user_model()


class CommercialReportsAndSalesReconciliationTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=io.StringIO())
        clear_module_entitlement_cache()
        self.sa_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.rep_role = Role.objects.get(name=Role.ROLE_REP)
        self.admin = User.objects.create_superuser(
            username='s6a_rep_admin',
            email='s6a_rep_admin@example.test',
            password='Password123!',
            role=self.sa_role,
        )
        self.gov = Area.objects.create(name='محافظة 6A', code='G6A', area_type='governorate')
        self.brick = Area.objects.create(name='بريك 6A', code='B6A', parent=self.gov, area_type='subarea')
        self.rep1 = User.objects.create_user(
            username='s6a_rep1', email='s6a_rep1@example.test', password='Password123!',
            name='مندوب أول', role=self.rep_role,
        )
        self.rep2 = User.objects.create_user(
            username='s6a_rep2', email='s6a_rep2@example.test', password='Password123!',
            name='مندوب ثاني', role=self.rep_role,
        )
        self.rep1.assigned_areas.add(self.brick)
        self.rep2.assigned_areas.add(self.brick)

        self.customer = Contact.objects.create(
            name='عميل تقارير 6A', is_customer=True, is_supplier=True, status='customer',
            area=self.gov, brick=self.brick, created_by=self.admin,
        )
        self.wh = Warehouse.objects.create(name='مخزن تقارير 6A', code='WH-R6A', area=self.gov)
        self.vault = Vault.objects.create(name='خزنة تقارير 6A', vault_type='cash', current_balance=Decimal('50000.00'))
        self.cat = ProductCategory.objects.create(name='تصنيف تقارير 6A', code='CAT-R6A')
        self.prod = Product.objects.create(
            name='منتج تقارير 6A', sku_code='SKU-R6A', category=self.cat,
            retail_price=Decimal('100.00'), default_purchase_cost=Decimal('60.00'),
        )
        self.stock = InventoryStock.objects.create(
            warehouse=self.wh, product=self.prod,
            qty_on_hand=Decimal('50.00'), product_cost=Decimal('60.00'),
        )

    def tearDown(self):
        clear_module_entitlement_cache()
        SettingsService.clear_cache()

    def test_sales_reconciliation_across_overview_financial_per_rep_and_sales_returns(self):
        today = timezone.localdate()
        # Realized delivered/invoiced sales: 1000 + 600 = 1600
        SalesOrder.objects.create(
            customer=self.customer, source_warehouse=self.wh, order_date=today,
            status='invoiced', subtotal=Decimal('1000.00'), grand_total=Decimal('1000.00'),
            created_by=self.rep1,
        )
        SalesOrder.objects.create(
            customer=self.customer, source_warehouse=self.wh, order_date=today,
            status='delivered', subtotal=Decimal('600.00'), grand_total=Decimal('600.00'),
            created_by=self.rep2,
        )
        # Eligible return: 200 -> authoritative Net Sales = 1400.00
        SalesReturnOrder.objects.create(
            customer=self.customer, target_warehouse=self.wh, order_date=today,
            status='settled', subtotal=Decimal('200.00'), grand_total=Decimal('200.00'),
            created_by=self.rep1,
        )
        # Pending order: 999 (MUST NOT inflate Net Sales; surfaced separately)
        SalesOrder.objects.create(
            customer=self.customer, source_warehouse=self.wh, order_date=today,
            status='pending', subtotal=Decimal('999.00'), grand_total=Decimal('999.00'),
            created_by=self.rep1,
        )

        # 1. Performance Overview
        ov = get_performance_overview_data(self.admin, today, today, today, today)
        self.assertEqual(ov['current']['sales_total'], Decimal('1400.00'))
        self.assertEqual(ov['current']['pending_sales_count'], 1)
        self.assertEqual(ov['current']['pending_sales_total'], Decimal('999.00'))

        # 2. Financial Per-Rep Breakdown & 3. sales_and_returns section
        from django.test import RequestFactory
        req = RequestFactory().get(f'/reports/?period=custom&start_date={today.isoformat()}&end_date={today.isoformat()}')
        req.user = self.admin
        rf = resolve_performance_filters(req)

        fin_rep = build_financial_per_rep_breakdown(self.admin, rf)
        self.assertIsNotNone(fin_rep)
        self.assertEqual(Decimal(str(fin_rep['summary_row']['orders_total'])), Decimal('1400.00'))
        self.assertEqual(Decimal(str(fin_rep['summary_row']['pending_orders_total'])), Decimal('999.00'))

        sr_sec = execute_section('sales_and_returns', self.admin, rf, {})
        self.assertEqual(Decimal(str(sr_sec['summary_row']['amount'])), Decimal('1400.00'))
        self.assertEqual(sr_sec['pending_orders_count'], 1)
        self.assertEqual(Decimal(str(sr_sec['pending_orders_total'])), Decimal('999.00'))

    def test_dynamic_weekend_days_from_hr_settings(self):
        # Mon 2026-06-01 .. Sun 2026-06-07 (7 days -> 5 working days with 2 weekend days)
        # Mon 2026-06-01 .. Fri 2026-06-05 (5 days):
        # With default Fri/Sat [4, 5] -> 4 working days (Mon..Thu)
        # With Sat/Sun [5, 6] -> 5 working days (Mon..Fri)
        d1 = datetime.date(2026, 6, 1)
        d2 = datetime.date(2026, 6, 5)
        hr_cfg = HRSettings.get_settings()
        hr_cfg.weekend_days = [4, 5]
        hr_cfg.save()
        self.assertEqual(calculate_expected_working_days(d1, d2), 4)

        hr_cfg.weekend_days = [5, 6]
        hr_cfg.save()
        self.assertEqual(calculate_expected_working_days(d1, d2), 5)

        # When HR module is disabled, falls back safely to default (4, 5)
        ent = ModuleEntitlement.get_settings()
        ent.apply_module_set(get_package_modules('commercial_trading'), package_key='commercial_trading')
        clear_module_entitlement_cache()
        self.assertEqual(calculate_expected_working_days(d1, d2), 4)

    def test_all_five_commercial_reports_html_pdf_excel_parity_and_module_gating(self):
        today = timezone.localdate()
        # Seed Lots (valid + near expiry + expired)
        InventoryLot.objects.create(
            stock=self.stock, batch_number='B-VALID', expiry_date=today + datetime.timedelta(days=200), quantity=Decimal('30.00')
        )
        InventoryLot.objects.create(
            stock=self.stock, batch_number='B-EXP', expiry_date=today - datetime.timedelta(days=5), quantity=Decimal('5.00')
        )

        # Seed realized SalesOrder (through service so memo unit_cost exists)
        SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=today,
            items_data=[{'product': self.prod, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )

        # Seed PurchaseOrder + VendorPayment + VendorAccount
        va = VendorAccount.get_or_create_for_supplier(self.customer)
        va.current_balance = Decimal('1200.00')
        va.last_transaction_date = today - datetime.timedelta(days=45)
        va.save()
        po = PurchaseOrder.objects.create(
            order_number='PO-S6A-1', supplier=self.customer, target_warehouse=self.wh,
            order_date=today, status='settled', subtotal=Decimal('2000.00'), grand_total=Decimal('2000.00'),
            created_by=self.admin,
        )
        PurchaseOrderItem.objects.create(
            order=po, product=self.prod, quantity=Decimal('10'), unit_price=Decimal('60.00'),
        )
        VendorPayment.objects.create(
            supplier=self.customer, vault=self.vault, purchase_order=po,
            amount=Decimal('800.00'), payment_date=today, status='cleared', created_by=self.admin,
        )

        # Seed HR data (Department, Branch, Employee, Attendance, Leave, Payroll)
        HRSeedService.ensure_defaults()
        from hr.models import Administration
        admin_org = Administration.objects.first() or Administration.objects.create(name='إدارة عامة', code='ADM-S6A')
        dept = Department.objects.create(name='المبيعات 6A', code='D-S6A', administration=admin_org)
        branch = CompanyBranch.objects.create(name='فرع 6A', code='BR-S6A', latitude=Decimal('30.04'), longitude=Decimal('31.23'))
        emp = Employee.objects.create(
            employee_code='EMP-S6A-1', full_name='موظف تقارير 6A',
            department=dept, assigned_branch=branch, hiring_date=today - datetime.timedelta(days=60),
            employment_status='active', basic_salary=Decimal('9000.00'),
        )
        AttendanceRecord.objects.create(employee=emp, work_date=today, status='present')
        lt = LeaveType.objects.get(code='annual')
        LeaveRequest.objects.create(
            employee=emp, leave_type=lt, start_date=today, end_date=today, days_count=Decimal('1.0'), status='approved',
        )
        prun = PayrollRun.objects.create(
            run_code='PR-S6A-1', year=today.year, month=today.month,
            period_start=today.replace(day=1), period_end=today, status='approved',
        )
        PayrollEntry.objects.create(
            payroll_run=prun, employee=emp, basic_salary=Decimal('9000.00'),
            gross_earnings=Decimal('9500.00'), net_salary=Decimal('8800.00'),
        )

        self.client.force_login(self.admin)
        commercial_slugs = [
            'inventory-valuation-lots',
            'sales-margin-analysis',
            'ar-ap-aging',
            'purchases-vendor-summary',
            'hr-attendance-payroll',
        ]
        for slug in commercial_slugs:
            self.assertTrue(ReportDefinition.objects.filter(slug=slug, is_builtin=True).exists(), f"Missing seeded report {slug}")
            res_html = self.client.get(reverse('report_detail', kwargs={'slug': slug}))
            self.assertEqual(res_html.status_code, 200, f"HTML failed for {slug}")

            res_pdf = self.client.get(reverse('report_export', kwargs={'slug': slug}) + '?export_format=pdf')
            self.assertEqual(res_pdf.status_code, 200, f"PDF failed for {slug}")
            self.assertTrue(res_pdf.content.startswith(b'%PDF-'), f"Invalid PDF for {slug}")

            res_xl = self.client.get(reverse('report_export', kwargs={'slug': slug}) + '?export_format=excel')
            self.assertEqual(res_xl.status_code, 200, f"Excel failed for {slug}")
            wb = openpyxl.load_workbook(io.BytesIO(res_xl.content))
            self.assertGreaterEqual(len(wb.sheetnames), 1, f"Empty workbook for {slug}")

        # Module gating: switch to crm_field_force (disables inventory, sales, purchases, hr)
        ent = ModuleEntitlement.get_settings()
        ent.apply_module_set(get_package_modules('crm_field_force'), package_key='crm_field_force')
        clear_module_entitlement_cache()
        hub_res = self.client.get(reverse('reports_hub'))
        self.assertEqual(hub_res.status_code, 200)
        visible_slugs = {r.slug for r in hub_res.context['builtin_reports']}
        for slug in commercial_slugs:
            self.assertNotIn(slug, visible_slugs)


class SalesFEFOCreditLimitAndWorkflowTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=io.StringIO())
        clear_module_entitlement_cache()
        self.sa_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.admin = User.objects.create_superuser(
            username='s6a_wf_admin', email='s6a_wf_admin@example.test',
            password='Password123!', role=self.sa_role,
        )
        self.gov = Area.objects.create(name='محافظة WF', code='GWF', area_type='governorate')
        self.brick = Area.objects.create(name='بريك WF', code='BWF', parent=self.gov, area_type='subarea')
        self.customer = Contact.objects.create(
            name='عميل WF', is_customer=True, status='customer',
            area=self.gov, brick=self.brick, credit_limit=Decimal('1000.00'), created_by=self.admin,
        )
        self.wh = Warehouse.objects.create(name='مخزن WF', code='WH-WF', area=self.gov)
        self.cat = ProductCategory.objects.create(name='تصنيف WF', code='CAT-WF')
        self.prod = Product.objects.create(
            name='منتج FEFO', sku_code='SKU-FEFO', category=self.cat,
            retail_price=Decimal('100.00'), default_purchase_cost=Decimal('50.00'),
        )

    def tearDown(self):
        clear_module_entitlement_cache()
        SettingsService.clear_cache()

    def test_fefo_sales_lifecycle_skips_expired_preserves_wac_and_restores_on_edit_return_cancel(self):
        today = timezone.localdate()
        stock = InventoryStock.objects.create(
            warehouse=self.wh, product=self.prod,
            qty_on_hand=Decimal('35.00'), product_cost=Decimal('50.00'),
        )
        lot_exp = InventoryLot.objects.create(
            stock=stock, batch_number='LOT-EXP', expiry_date=today - datetime.timedelta(days=1), quantity=Decimal('10.00')
        )
        lot_early = InventoryLot.objects.create(
            stock=stock, batch_number='LOT-EARLY', expiry_date=today + datetime.timedelta(days=30), quantity=Decimal('10.00')
        )
        lot_late = InventoryLot.objects.create(
            stock=stock, batch_number='LOT-LATE', expiry_date=today + datetime.timedelta(days=180), quantity=Decimal('15.00')
        )

        # 1. Create order qty=14 -> skips LOT-EXP, empties LOT-EARLY (10), takes 4 from LOT-LATE (leaves 11)
        order = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=self.wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': Decimal('14'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        lot_exp.refresh_from_db()
        lot_early.refresh_from_db()
        lot_late.refresh_from_db()
        stock.refresh_from_db()
        self.assertEqual(lot_exp.quantity, Decimal('10.00'))
        self.assertEqual(lot_early.quantity, Decimal('0.00'))
        self.assertEqual(lot_late.quantity, Decimal('11.00'))
        self.assertEqual(stock.qty_on_hand, Decimal('21.00'))
        self.assertEqual(stock.product_cost, Decimal('50.00'))
        memo_slices = list(order.memo.items.order_by('expiry_date').values_list('batch_number', 'quantity'))
        self.assertEqual(memo_slices, [('LOT-EARLY', Decimal('10.00')), ('LOT-LATE', Decimal('4.00'))])

        # 2. Net-delta edit qty down to 8 -> restores all 14 then FEFO allocates 8 from LOT-EARLY (leaves 2) & LOT-LATE back to 15
        SalesOrderService.update_order(
            order=order, customer=self.customer, source_warehouse=self.wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': Decimal('8'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        lot_early.refresh_from_db()
        lot_late.refresh_from_db()
        stock.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('2.00'))
        self.assertEqual(lot_late.quantity, Decimal('15.00'))
        self.assertEqual(stock.qty_on_hand, Decimal('27.00'))
        self.assertEqual(stock.product_cost, Decimal('50.00'))

        # 3. Partial resalable SalesReturnOrder for qty=3 (no explicit batch) restores 3 back to LOT-EARLY (2 -> 5)
        orig_item = order.items.first()
        SalesReturnOrderService.create_return_order(
            sales_order=order, target_warehouse=self.wh, order_date=today,
            items_data=[{'original_item_id': orig_item.id, 'quantity': Decimal('3'), 'condition': 'resalable'}],
            user=self.admin,
        )
        lot_early.refresh_from_db()
        stock.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('5.00'))
        self.assertEqual(stock.qty_on_hand, Decimal('30.00'))
        self.assertEqual(stock.product_cost, Decimal('50.00'))

        # 4. Mandatory batch policy blocks when non-expired lots (5 + 15 = 20) < requested qty (25)
        profile = CompanyProfile.get_settings()
        profile.is_batch_mandatory = True
        profile.save()
        SettingsService.clear_cache()
        with self.assertRaises(ValidationError):
            SalesOrderService.create_order(
                customer=self.customer, source_warehouse=self.wh, order_date=today,
                items_data=[{'product': self.prod, 'quantity': Decimal('25'), 'unit_price': Decimal('100.00')}],
                user=self.admin,
            )
        # Verify atomic rollback left lots untouched
        lot_early.refresh_from_db()
        lot_late.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('5.00'))
        self.assertEqual(lot_late.quantity, Decimal('15.00'))

        # 5. Reversal on order stock reverse restores exact lots
        order2 = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=self.wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': Decimal('6'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        lot_early.refresh_from_db()
        lot_late.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('0.00'))
        self.assertEqual(lot_late.quantity, Decimal('14.00'))
        SalesOrderService.delete_order(order2, self.admin)
        lot_early.refresh_from_db()
        lot_late.refresh_from_db()
        self.assertEqual(lot_early.quantity, Decimal('5.00'))
        self.assertEqual(lot_late.quantity, Decimal('15.00'))

        # 6. Stock Lots & Expiry UI renders active lots and expired badge
        self.client.force_login(self.admin)
        res_lots = self.client.get(reverse('inventory_stock_list') + '?tab=lots')
        self.assertEqual(res_lots.status_code, 200)
        self.assertContains(res_lots, 'LOT-EXP')
        self.assertContains(res_lots, 'LOT-EARLY')
        self.assertContains(res_lots, 'منتهية الصلاحية')

    def test_customer_credit_limit_off_warn_block_on_create_and_update(self):
        today = timezone.localdate()
        InventoryStock.objects.create(
            warehouse=self.wh, product=self.prod, qty_on_hand=Decimal('100.00'), product_cost=Decimal('50.00')
        )
        acc = CustomerAccount.get_or_create_for_customer(self.customer)
        acc.credit_limit = Decimal('1000.00')
        acc.current_balance = Decimal('600.00')
        acc.save()

        cfg = SalesSettings.get_settings()
        # Mode: off -> 500 succeeds with no warning
        cfg.enforce_customer_credit_limit = 'off'
        cfg.save()
        SettingsService.clear_cache()
        o_off = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=self.wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        self.assertFalse(hasattr(o_off, '_credit_limit_warning'))

        # Reset balance to 600 for clean warn/block tests
        acc.refresh_from_db()
        acc.current_balance = Decimal('600.00')
        acc.save()

        # Mode: warn -> 500 succeeds and attaches non-blocking warning
        cfg.enforce_customer_credit_limit = 'warn'
        cfg.save()
        SettingsService.clear_cache()
        o_warn = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=self.wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        self.assertIn('تجاوز الحد الائتماني', getattr(o_warn, '_credit_limit_warning', ''))

        # Reset balance to 600 for block tests
        acc.refresh_from_db()
        acc.current_balance = Decimal('600.00')
        acc.save()

        # Mode: block -> 500 blocked on create
        cfg.enforce_customer_credit_limit = 'block'
        cfg.save()
        SettingsService.clear_cache()
        with self.assertRaises(ValidationError):
            SalesOrderService.create_order(
                customer=self.customer, source_warehouse=self.wh, order_date=today,
                items_data=[{'product': self.prod, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
                user=self.admin,
            )

        # 300 fits within limit (600 + 300 = 900 <= 1000), then edit raising to 500 (900 + 200 = 1100 > 1000) is blocked!
        o_ok = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=self.wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': Decimal('3'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
        )
        with self.assertRaises(ValidationError):
            SalesOrderService.update_order(
                order=o_ok, customer=self.customer, source_warehouse=self.wh, order_date=today,
                items_data=[{'product': self.prod, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
                user=self.admin,
            )

    def test_contact_udf_create_edit_roundtrip_and_timeline_rejections(self):
        ContactFieldSetting.objects.create(
            field_key='license_no', display_name='رقم الترخيص', section='basic',
            field_type='text', is_builtin=False, is_active=True, order=1,
        )
        ContactFieldSetting.objects.create(
            field_key='vip_flag', display_name='عميل مميز', section='basic',
            field_type='boolean', is_builtin=False, is_active=True, order=2,
        )
        self.client.force_login(self.admin)

        res_get = self.client.get(reverse('contact_create'))
        self.assertEqual(res_get.status_code, 200)
        self.assertContains(res_get, 'custom_license_no')

        res_create = self.client.post(reverse('contact_create'), {
            'name': 'عميل حقول مخصصة',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'area_id': str(self.gov.id),
            'brick_id': str(self.brick.id),
            'custom_license_no': 'LIC-7788',
            'custom_vip_flag': '1',
        })
        self.assertEqual(res_create.status_code, 302)
        created_c = Contact.objects.get(name='عميل حقول مخصصة')
        self.assertEqual(created_c.custom_values.get('license_no'), 'LIC-7788')
        self.assertTrue(created_c.custom_values.get('vip_flag'))

        res_edit_get = self.client.get(reverse('contact_edit', args=[created_c.pk]))
        self.assertEqual(res_edit_get.status_code, 200)
        self.assertContains(res_edit_get, 'LIC-7788')

        res_edit_post = self.client.post(reverse('contact_edit', args=[created_c.pk]), {
            'name': 'عميل حقول مخصصة',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'area_id': str(self.gov.id),
            'brick_id': str(self.brick.id),
            'custom_license_no': 'LIC-9900',
        })
        self.assertEqual(res_edit_post.status_code, 302)
        created_c.refresh_from_db()
        self.assertEqual(created_c.custom_values.get('license_no'), 'LIC-9900')
        self.assertFalse(created_c.custom_values.get('vip_flag'))

        # Contact Timeline shows rejected visits (stored action='rejected')
        visit = Visit.objects.create(
            contact=created_c, owner=self.admin, created_by=self.admin,
            date=timezone.localdate(), status='finished', approval_status='disapproved',
        )
        ApprovalAuditLog.objects.create(
            record_type='visit', visit=visit, action='rejected', actor=self.admin,
            status_before='pending', status_after='disapproved', reason='بيانات الزيارة غير مكتملة',
        )
        tl = build_contact_timeline(self.admin, created_c, activity_type='visit')
        rejection_events = [e for e in tl['events'] if e['event_key'].startswith('visit_approval:')]
        self.assertEqual(len(rejection_events), 1)
        self.assertIn('بيانات الزيارة غير مكتملة', rejection_events[0]['notes'])

    def test_detect_absences_for_date_skips_past_leaving_date_and_inactive(self):
        HRSeedService.ensure_defaults()
        hr_cfg = HRSettings.get_settings()
        hr_cfg.weekend_days = [4, 5]
        hr_cfg.save()
        sched = WorkSchedule.objects.first()
        # Use a Monday in the past (guaranteed working day & shift elapsed)
        target_monday = datetime.date(2026, 6, 1)

        emp_active = Employee.objects.create(
            employee_code='EMP-ABS-1', full_name='موظف نشط',
            hiring_date=datetime.date(2026, 1, 1), employment_status='active', work_schedule=sched,
        )
        emp_left = Employee.objects.create(
            employee_code='EMP-ABS-2', full_name='موظف منتهي الخدمة',
            hiring_date=datetime.date(2026, 1, 1), leaving_date=datetime.date(2026, 5, 31),
            employment_status='active', work_schedule=sched,
        )
        emp_resigned = Employee.objects.create(
            employee_code='EMP-ABS-3', full_name='موظف مستقيل',
            hiring_date=datetime.date(2026, 1, 1), employment_status='resigned', work_schedule=sched,
        )

        res = AttendanceService.detect_absences_for_date(target_date=target_monday, actor=self.admin, force=True)
        self.assertEqual(res['created_count'], 1)
        self.assertTrue(AttendanceRecord.objects.filter(employee=emp_active, work_date=target_monday, status='absent').exists())
        self.assertFalse(AttendanceRecord.objects.filter(employee=emp_left, work_date=target_monday).exists())
        self.assertFalse(AttendanceRecord.objects.filter(employee=emp_resigned, work_date=target_monday).exists())
        self.assertEqual(res['skipped_reasons'].get('terminated'), 1)

    def test_excel_importers_cheque_mapping_and_required_field_validation(self):
        vault = Vault.objects.create(name='خزنة استيراد', vault_type='cash')
        col_imp = CollectionsExcelImporter(self.admin)
        col_imp.prepare_context()
        cleaned, action, errs = col_imp.validate_row(2, {
            'customer': self.customer.name,
            'vault': vault.name,
            'amount': '250',
            'payment_method': 'شيك',
        }, {})
        self.assertEqual(errs, [])
        self.assertEqual(action, 'create')
        self.assertEqual(cleaned['payment_method'], 'cheque')

        # Products importer rejects blank category & sku_code on new product instead of crashing with IntegrityError
        p_imp = ProductsExcelImporter(self.admin)
        p_imp.prepare_context()
        _, p_act, p_errs = p_imp.validate_row(2, {'name': 'منتج ناقص', 'retail_price': '50'}, {})
        self.assertEqual(p_act, 'error')
        self.assertTrue(any('SKU' in e for e in p_errs))
        self.assertTrue(any('التصنيف' in e for e in p_errs))

        # Categories importer rejects blank code on new category
        c_imp = CategoriesExcelImporter(self.admin)
        c_imp.prepare_context()
        _, c_act, c_errs = c_imp.validate_row(2, {'name': 'تصنيف بلا كود'}, {})
        self.assertEqual(c_act, 'error')
        self.assertTrue(any('كود' in e for e in c_errs))

        # Warehouses importer rejects blank code on new warehouse
        w_imp = WarehousesExcelImporter(self.admin)
        w_imp.prepare_context()
        _, w_act, w_errs = w_imp.validate_row(2, {'name': 'مخزن بلا كود'}, {})
        self.assertEqual(w_act, 'error')
        self.assertTrue(any('كود' in e for e in w_errs))

    def test_all_breadcrumbs_resolve_reverse_and_use_registered_permissions(self):
        registered = {p['codename'] for p in get_all_registered_permissions()}
        sample_kwargs_candidates = (
            {},
            {'pk': 1},
            {'slug': 'user-performance'},
            {'entity': 'contacts'},
            {'entity': 'branches', 'pk': 1},
            {'category': 'branches'},
            {'category': 'branches', 'pk': 1},
            {'entry_id': 1},
            {'supplier_id': 1},
        )
        for route_name, crumbs in BREADCRUMB_ROUTES.items():
            # Route key itself must reverse cleanly
            resolved_key = False
            for kw in sample_kwargs_candidates:
                try:
                    reverse(route_name, kwargs=kw)
                    resolved_key = True
                    break
                except NoReverseMatch:
                    continue
            self.assertTrue(resolved_key, f"Breadcrumb route key '{route_name}' does not reverse")

            for label, target_url, req_perm in crumbs:
                if req_perm:
                    self.assertIn(req_perm, registered, f"Unregistered breadcrumb permission '{req_perm}' on '{route_name}'")
                if target_url:
                    resolved_target = False
                    for kw in ({}, {'pk': 1}, {'slug': 'user-performance'}):
                        try:
                            reverse(target_url, kwargs=kw)
                            resolved_target = True
                            break
                        except NoReverseMatch:
                            continue
                    self.assertTrue(resolved_target, f"Breadcrumb parent URL '{target_url}' on '{route_name}' does not reverse")

    def test_wallet_vault_crud_bank_gl_fields_and_dead_settings_cleanup(self):
        AccountingSeedService.ensure_chart_of_accounts()
        bank_acc = Account.objects.get(code='1120')
        self.client.force_login(self.admin)

        # Create wallet vault with bank/provider, account number, IBAN, and GL account
        res_create = self.client.post(reverse('vault_create'), {
            'name': 'محفظة إنستاباي الشركة',
            'vault_type': 'wallet',
            'bank_name': 'InstaPay / CIB',
            'account_number': '01001234567',
            'iban': 'EG12000100020003000400050006',
            'gl_account': str(bank_acc.pk),
            'initial_balance': '1500.00',
            'is_active': 'on',
        })
        self.assertEqual(res_create.status_code, 302)
        v = Vault.objects.get(name='محفظة إنستاباي الشركة')
        self.assertEqual(v.vault_type, 'wallet')
        self.assertEqual(v.bank_name, 'InstaPay / CIB')
        self.assertEqual(v.account_number, '01001234567')
        self.assertEqual(v.iban, 'EG12000100020003000400050006')
        self.assertEqual(v.gl_account_id, bank_acc.pk)

        # Filter list by wallet type & check Admin badge
        res_list = self.client.get(reverse('vaults_list') + '?vault_type=wallet')
        self.assertEqual(res_list.status_code, 200)
        self.assertContains(res_list, 'محفظة إنستاباي الشركة')
        vault_admin = admin.site._registry[Vault]
        self.assertIn('محفظة إلكترونية', str(vault_admin.vault_type_badge(v)))

        # Edit wallet vault metadata
        res_edit = self.client.post(reverse('vault_edit', args=[v.pk]), {
            'name': 'محفظة إنستاباي الشركة',
            'vault_type': 'wallet',
            'bank_name': 'Vodafone Cash',
            'account_number': '01009998887',
            'iban': '',
            'gl_account': str(bank_acc.pk),
            'is_active': 'on',
        })
        self.assertEqual(res_edit.status_code, 302)
        v.refresh_from_db()
        self.assertEqual(v.bank_name, 'Vodafone Cash')
        self.assertEqual(v.account_number, '01009998887')

        # Dead settings toggles must NOT appear in Settings UI pages; active FEFO & credit limit MUST appear
        dead_field_names = [
            'verify_sales_orders', 'use_receipt_books', 'auto_invoice_on_dispatch',
            'print_template', 'allow_visit_attendance_sync', 'collect_payment_on_invoicing',
            'auto_close_cash_payment', 'require_verification_manager',
        ]
        for url_name in ('sales_settings', 'purchase_settings', 'location_settings', 'inventory_settings'):
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)
            for dead in dead_field_names:
                self.assertNotContains(resp, f'name="{dead}"', msg_prefix=f"Dead toggle {dead} found on {url_name}")

        sales_page = self.client.get(reverse('sales_settings'))
        self.assertContains(sales_page, 'name="enforce_customer_credit_limit"')
        inv_page = self.client.get(reverse('inventory_settings'))
        self.assertContains(inv_page, 'name="use_batch_number"')
        self.assertContains(inv_page, 'name="use_expiry_date"')

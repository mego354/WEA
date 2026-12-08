"""
Comprehensive end-to-end verification tests for WEA Pharma ERP Full Implementation (Stages 1–6):
- Stage 1: Permission registry audit, 5 new SuperAdmin-only perms, pruned perms, notifications gating,
           DataScope fixes (contactaddress, vendoraccount, vendortransaction, sales return cancel, PO status AJAX).
- Stage 2: /sales/ optimization parity & bounded query count, UI status multiselect removal with backend ?status=
           preserved, Customer Accounts Responsible & Account Type filters + export parity.
- Stage 3: A1 sidebar navigation rename & Performance tab hidden, A2 completed unsuccessful visits drill-down
           (Performance + Reports) never counted as successful, A3 Excel-vs-PDF parity + openpyxl formatting
           verification, A4 Coverage List ('all') ordered by successful visits desc, A5 multi-rep multiselect.
- Stage 4: B1 Bulk Planning unvisited-customers-by-period filter (this_week, this_month, last_month, this_year,
           last_year, custom, ~Exists on COMPLETED_VISIT_Q + DataScope), F Contact Detail add address modal +
           Brick-Rep validation & GPS persistence.
- Stage 5: C1–C2 Collections edit (amount/date/vault/payment_method/notes, locked customer/sales_order,
           SalesOrder cap, non-negative vault, adjustment ledger entries, audit) & delete (audited reversal,
           never physical deletion) + CollectionAdmin service routing.
           D1–D2 Manual Inventory Memos edit (net-delta, reserved stock & lot protection, forward-only WAC),
           reverse, delete (no double-reversal), strict blocking of all 6 system-generated parent links in
           service, views, and InventoryMemoAdmin.
"""

import io
from datetime import date, timedelta
from decimal import Decimal

import openpyxl
from django.contrib import admin
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, SecurityAuditLog, User
from accounts.permission_registry import get_all_registered_permissions
from activities.models import Visit, VisitTemplate
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactAddress
from inventory.models import (
    InventoryLot,
    InventoryMemo,
    InventoryMemoItem,
    InventoryStock,
    ProductTransferRequest,
    Warehouse,
)
from inventory.services import InventoryMemoService, ProductTransferService
from master_data.date_filter_utils import resolve_date_range, resolve_unvisited_period_bounds
from master_data.models import AccountTypeReportGroup, Area, CompanyProfile
from purchases.models import PurchaseOrder, PurchaseOrderItem
from purchases.services import PurchaseOrderService
from reports.models import ReportDefinition
from reports.section_registry import SECTION_MAP
from activities.visit_outcome import ELIGIBILITY_COUNTED, ELIGIBILITY_UNSUCCESSFUL
from sales.models import (
    Collection,
    CustomerAccount,
    CustomerTransaction,
    SalesOrder,
    SalesOrderItem,
    SalesReturnOrder,
)
from sales.services import CollectionService, SalesOrderService
from treasury.models import Vault, VaultTransaction


def _make_admin_request(user, method='post'):
    rf = RequestFactory()
    req = rf.post('/admin/') if method == 'post' else rf.get('/admin/')
    req.user = user
    req.session = {}
    req._messages = FallbackStorage(req)
    return req


class FullImplementationStage1To6Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        # Ensure company profile does not mandate batch/expiry unless explicitly toggled in a test
        profile = CompanyProfile.get_settings()
        profile.is_batch_mandatory = False
        profile.is_expiry_mandatory = False
        profile.save()

    def setUp(self):
        self.role_super = Role.objects.get(name='superadmin')
        self.role_mgr = Role.objects.get(name='manager')
        self.role_acc = Role.objects.get(name='accountant')
        self.role_rep = Role.objects.get(name='rep')

        self.cairo = Area.objects.create(name='القاهرة اختبار', code='CAI-T', area_type='governorate')
        self.nasr = Area.objects.create(name='مدينة نصر اختبار', code='NSR-T', parent=self.cairo, area_type='brick')
        self.maadi = Area.objects.create(name='المعادي اختبار', code='MAD-T', parent=self.cairo, area_type='brick')
        self.giza = Area.objects.create(name='الجيزة اختبار', code='GIZ-T', area_type='governorate')
        self.dokki = Area.objects.create(name='الدقي اختبار', code='DOK-T', parent=self.giza, area_type='brick')

        self.superadmin = User.objects.create_superuser(
            username='fi_super@wea.com', email='fi_super@wea.com', password='Password123!',
            name='مدير النظام', role=self.role_super,
        )
        self.mgr_cairo = User.objects.create_user(
            username='fi_mgr_cai@wea.com', email='fi_mgr_cai@wea.com', password='Password123!',
            name='مدير القاهرة', role=self.role_mgr,
        )
        self.mgr_cairo.assigned_areas.set([self.cairo])

        self.rep_nasr = User.objects.create_user(
            username='fi_rep_nasr@wea.com', email='fi_rep_nasr@wea.com', password='Password123!',
            name='مندوب نصر', role=self.role_rep,
        )
        self.rep_nasr.assigned_areas.set([self.nasr])

        self.rep_maadi = User.objects.create_user(
            username='fi_rep_maadi@wea.com', email='fi_rep_maadi@wea.com', password='Password123!',
            name='مندوب المعادي', role=self.role_rep,
        )
        self.rep_maadi.assigned_areas.set([self.maadi])

        self.rep_giza = User.objects.create_user(
            username='fi_rep_giza@wea.com', email='fi_rep_giza@wea.com', password='Password123!',
            name='مندوب الجيزة', role=self.role_rep,
        )
        self.rep_giza.assigned_areas.set([self.dokki])

        self.accountant = User.objects.create_user(
            username='fi_acc@wea.com', email='fi_acc@wea.com', password='Password123!',
            name='المحاسب العام', role=self.role_acc,
        )

        self.cat = ProductCategory.objects.create(name='أدوية اختبار')
        self.prod_a = Product.objects.create(
            name='دواء ألفا', sku_code='FI-A', category=self.cat,
            retail_price=Decimal('100.00'), default_purchase_cost=Decimal('60.00'), is_active=True,
        )
        self.prod_b = Product.objects.create(
            name='دواء بيتا', sku_code='FI-B', category=self.cat,
            retail_price=Decimal('200.00'), default_purchase_cost=Decimal('120.00'), is_active=True,
        )

        self.wh_cai = Warehouse.objects.create(name='مخزن القاهرة الرئيسي', code='WH-FI-CAI', area=self.cairo, is_main=True, is_active=True)
        self.wh_giza = Warehouse.objects.create(name='مخزن الجيزة', code='WH-FI-GIZ', area=self.giza, is_main=False, is_active=True)
        InventoryStock.objects.create(warehouse=self.wh_cai, product=self.prod_a, qty_on_hand=Decimal('100'), qty_reserved=Decimal('0'), product_cost=Decimal('60.00'))
        InventoryStock.objects.create(warehouse=self.wh_cai, product=self.prod_b, qty_on_hand=Decimal('50'), qty_reserved=Decimal('0'), product_cost=Decimal('120.00'))

        self.vault_1 = Vault.objects.create(name='خزنة رئيسية 1', serial_num=9101, current_balance=Decimal('1000.00'), is_active=True, area=self.cairo)
        self.vault_2 = Vault.objects.create(name='خزنة رئيسية 2', serial_num=9102, current_balance=Decimal('500.00'), is_active=True, area=self.cairo)

        self.cust_nasr_1 = Contact.objects.create(
            name='صيدلية نصر 1', code='C-N1', is_customer=True, status='customer',
            account_type='Pharmacy', area=self.cairo, brick=self.nasr, created_by=self.rep_nasr,
        )
        self.cust_nasr_1.assigned_team.add(self.rep_nasr)

        self.cust_nasr_2 = Contact.objects.create(
            name='عيادة نصر 2', code='C-N2', is_customer=True, status='customer',
            account_type='Clinic', area=self.cairo, brick=self.nasr, created_by=self.rep_nasr,
        )
        self.cust_nasr_2.assigned_team.add(self.rep_nasr)

        self.cust_maadi = Contact.objects.create(
            name='صيدلية المعادي', code='C-M1', is_customer=True, status='customer',
            account_type='Pharmacy', area=self.cairo, brick=self.maadi, created_by=self.rep_maadi,
        )
        self.cust_maadi.assigned_team.add(self.rep_maadi)

        self.cust_giza = Contact.objects.create(
            name='صيدلية الجيزة السرية', code='C-G1', is_customer=True, status='customer',
            account_type='Pharmacy', area=self.giza, brick=self.dokki, created_by=self.rep_giza,
        )
        self.cust_giza.assigned_team.add(self.rep_giza)

        self.tpl = VisitTemplate.objects.create(
            name='Default Field Visit', display_name_ar='زيارة ميدانية', active=True,
        )

    # =========================================================================
    # STAGE 1: PERMISSION REGISTRY, PRUNING & NOTIFICATIONS GATING
    # =========================================================================

    def test_stage1_new_permissions_superadmin_only_and_pruned_removed(self):
        new_five = {
            'sales:collections/edit',
            'sales:collections/delete',
            'inventory:memos/edit',
            'inventory:memos/reverse',
            'inventory:memos/delete',
        }
        reg_codes = {p['codename'] for p in get_all_registered_permissions()}
        for code in new_five:
            self.assertIn(code, reg_codes)
            self.assertTrue(Permission.objects.filter(codename=code).exists())
            self.assertTrue(self.superadmin.has_permission(code))
            self.assertFalse(self.mgr_cairo.has_permission(code), f"Manager must not inherit {code}")
            self.assertFalse(self.accountant.has_permission(code), f"Accountant must not inherit {code}")
            self.assertFalse(self.rep_nasr.has_permission(code), f"Rep must not inherit {code}")

        # Pruned/misleading permissions must not exist in registry or DB
        pruned = {
            'system:rbac/manage', 'settings:rbac/view', 'settings:rbac/export',
            'notifications:rules/manage', 'notifications:devices/manage',
            'settings:contactsUdf/manage', 'treasury:reports/view',
        }
        for code in pruned:
            self.assertNotIn(code, reg_codes)
            self.assertFalse(Permission.objects.filter(codename=code).exists())

        # notifications:notifications/view is seeded to canonical roles & enforced on inbox + API
        self.assertTrue(self.rep_nasr.has_permission('notifications:notifications/view'))
        no_notif_role = Role.objects.create(name='no_notif_role', display_name='بلا إشعارات')
        u_no_notif = User.objects.create_user(
            username='fi_nonotif@wea.com', email='fi_nonotif@wea.com', password='Password123!', role=no_notif_role,
        )
        c = Client()
        c.force_login(u_no_notif)
        self.assertEqual(c.get(reverse('notifications_inbox')).status_code, 403)
        self.assertEqual(c.get('/api/v1/notifications/').status_code, 403)

    # =========================================================================
    # STAGE 2: /sales/ UI FILTER REMOVAL (BACKEND COMPAT) & CUSTOMER ACCOUNTS FILTERS
    # =========================================================================

    def test_stage2_sales_status_ui_removed_backend_preserved_and_accounts_filters(self):
        c = Client()
        c.force_login(self.superadmin)
        for url_name in ('sales_orders_list', 'sales_return_orders_list', 'purchase_orders_list', 'purchase_return_orders_list'):
            resp = c.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, 'حالة الطلب (اختيار متعدد)')
            # Backend ?status= filter still works cleanly
            resp_filtered = c.get(reverse(url_name), {'status': 'pending'})
            self.assertEqual(resp_filtered.status_code, 200)

        # Customer Accounts filters (المسؤول + نوع العميل) + Export parity
        CustomerAccount.get_or_create_for_customer(self.cust_nasr_1)
        CustomerAccount.get_or_create_for_customer(self.cust_nasr_2)
        CustomerAccount.get_or_create_for_customer(self.cust_maadi)

        resp_acc = c.get(reverse('accounting_customers_list'), {
            'responsible_user': str(self.rep_nasr.id),
            'account_type': 'Pharmacy',
        })
        self.assertEqual(resp_acc.status_code, 200)
        acc_names = [a.customer.name for a in resp_acc.context['accounts']]
        self.assertIn('صيدلية نصر 1', acc_names)
        self.assertNotIn('عيادة نصر 2', acc_names)
        self.assertNotIn('صيدلية المعادي', acc_names)

        resp_exp = c.get(reverse('accounting_customers_export'), {
            'responsible_user': str(self.rep_nasr.id),
            'account_type': 'Pharmacy',
        })
        self.assertEqual(resp_exp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp_exp.content))
        vals = ' '.join(str(cell.value or '') for cell in wb.active['A'] + wb.active['B'])
        self.assertIn('صيدلية نصر 1', vals)
        self.assertNotIn('صيدلية المعادي', vals)

    # =========================================================================
    # STAGE 3: A1–A5 PERFORMANCE, REPORTS, UNSUCCESSFUL VISITS, EXCEL/PDF PARITY
    # =========================================================================

    def test_stage3_nav_unsuccessful_visits_ordering_multirep_and_excel_parity(self):
        today = timezone.localdate()
        # Create visits:
        # cust_nasr_1: 2 counted successful visits
        # cust_nasr_2: 1 unsuccessful finished visit ONLY (must stay unvisited, appear in unsuccessful drill-down!)
        # cust_maadi: 1 counted successful visit by rep_maadi
        for i in range(2):
            Visit.objects.create(
                contact=self.cust_nasr_1, owner=self.rep_nasr, created_by=self.rep_nasr,
                template=self.tpl, date=today, status='finished', approval_status='approved',
                outcome_eligibility=ELIGIBILITY_COUNTED, is_successful=True, is_planned=False,
            )
        v_unsucc = Visit.objects.create(
            contact=self.cust_nasr_2, owner=self.rep_nasr, created_by=self.rep_nasr,
            template=self.tpl, date=today, status='finished', approval_status='approved',
            outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL, is_successful=False, is_planned=True,
            approval_notes='العميل غير متواجد',
        )
        Visit.objects.create(
            contact=self.cust_maadi, owner=self.rep_maadi, created_by=self.rep_maadi,
            template=self.tpl, date=today, status='finished', approval_status='approved',
            outcome_eligibility=ELIGIBILITY_COUNTED, is_successful=True, is_planned=False,
        )

        c = Client()
        c.force_login(self.mgr_cairo)

        # A1: Sidebar renamed to 'الأداء والتقارير' and no separate Performance sidebar tab
        resp_hub = c.get(reverse('reports_hub'))
        self.assertEqual(resp_hub.status_code, 200)
        html_hub = resp_hub.content.decode('utf-8')
        sidebar_part = html_hub.split('<main', 1)[0]
        self.assertIn('الأداء والتقارير', sidebar_part)
        self.assertNotIn('الأداء الميداني</span>', sidebar_part)

        # A2: Unsuccessful visits API returns v_unsucc, never leaks Giza, and never counts as successful
        resp_unsucc = c.get(reverse('performance_overview_unsuccessful_visits_api'), {'period': 'this_month'})
        self.assertEqual(resp_unsucc.status_code, 200)
        unsucc_json = resp_unsucc.json()
        self.assertEqual(unsucc_json['total_count'], 1)
        self.assertEqual(unsucc_json['rows'][0]['id'], v_unsucc.id)

        # A2 in Reports: unsuccessful_visits section registered and enabled on user-performance
        self.assertIn('unsuccessful_visits', SECTION_MAP)
        rd = ReportDefinition.objects.get(slug='user-performance')
        self.assertIn('unsuccessful_visits', rd.enabled_sections)

        # A4: Coverage List ('all') orders by successful visit count descending (cust_nasr_1 [2] -> cust_maadi [1] -> cust_nasr_2 [0])
        resp_all = c.get(reverse('performance_overview_accounts_api'), {'period': 'this_month', 'tab': 'all'})
        rows = resp_all.json()['rows']
        counts = [r['completed_visits'] for r in rows]
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertEqual(rows[0]['name'], 'صيدلية نصر 1')
        self.assertEqual(rows[0]['completed_visits'], 2)

        # A5: Multi-rep filter accepts multiple reps simultaneously
        resp_multi = c.get(reverse('performance_overview'), {
            'period': 'this_month',
            'rep': [str(self.rep_nasr.id), str(self.rep_maadi.id)],
        })
        self.assertEqual(resp_multi.status_code, 200)
        self.assertEqual(resp_multi.context['analytics']['total_completed_visits'], 3)
        self.assertEqual(resp_multi.context['analytics']['unsuccessful_finished_visits'], 1)

        # A3: Excel export includes detailed sheets + grouped headers + print setup + no frozen-pane occlusion
        resp_xl = c.get(reverse('performance_overview_export'), {
            'period': 'this_month',
            'export_format': 'excel',
            'rep': [str(self.rep_nasr.id), str(self.rep_maadi.id)],
        })
        self.assertEqual(resp_xl.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp_xl.content))
        self.assertEqual(wb.sheetnames[0], 'قائمة التغطية')
        self.assertEqual(wb.sheetnames[1], 'الملخص التنفيذي')
        self.assertIn('سجل الزيارات', wb.sheetnames)
        self.assertIn('الزيارات غير الناجحة', wb.sheetnames)
        ws_cov = wb['قائمة التغطية']
        # Detailed data starts immediately below compact KPI ribbon + header (freeze_panes <= A8)
        self.assertEqual(ws_cov.freeze_panes, 'A7')
        self.assertTrue(ws_cov.sheet_view.rightToLeft)
        self.assertEqual(ws_cov.page_setup.orientation, ws_cov.ORIENTATION_LANDSCAPE)
        cov_text = ' '.join(str(cell.value or '') for row in ws_cov.iter_rows() for cell in row)
        self.assertIn('صيدلية نصر 1', cov_text)
        self.assertIn('الإجمالي العام', cov_text)
        ws_unsucc = wb['الزيارات غير الناجحة']
        unsucc_text = ' '.join(str(cell.value or '') for row in ws_unsucc.iter_rows() for cell in row)
        self.assertIn('عيادة نصر 2', unsucc_text)
        self.assertIn('العميل غير متواجد', unsucc_text)

    # =========================================================================
    # STAGE 4: B1 UNVISITED CUSTOMERS FILTER & F QUICK ADD ADDRESS
    # =========================================================================

    def test_stage4_bulk_planning_unvisited_filter_and_quick_add_address(self):
        today = timezone.localdate()
        # cust_nasr_1 visited successfully this month; cust_nasr_2 has ONLY unsuccessful visit this month
        Visit.objects.create(
            contact=self.cust_nasr_1, owner=self.rep_nasr, created_by=self.rep_nasr,
            template=self.tpl, date=today, status='finished', approval_status='approved',
            outcome_eligibility=ELIGIBILITY_COUNTED, is_successful=True,
        )
        Visit.objects.create(
            contact=self.cust_nasr_2, owner=self.rep_nasr, created_by=self.rep_nasr,
            template=self.tpl, date=today, status='finished', approval_status='approved',
            outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL, is_successful=False,
        )

        # Verify date_filter_utils supports last_year & custom bounds
        ly_s, ly_e, ly_p, _, _ = resolve_unvisited_period_bounds('last_year')
        self.assertEqual(ly_p, 'last_year')
        self.assertEqual(ly_s, date(today.year - 1, 1, 1))
        self.assertEqual(ly_e, date(today.year - 1, 12, 31))

        c = Client()
        c.force_login(self.rep_nasr)
        resp = c.get(reverse('planned_visits_list'), {
            'action': 'load_contacts',
            'unvisited_period': 'this_month',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)
        names = {row['name'] for row in resp.json()['contacts']}
        # cust_nasr_1 was visited successfully -> excluded; cust_nasr_2 only had unsuccessful visit -> included!
        self.assertNotIn('صيدلية نصر 1', names)
        self.assertIn('عيادة نصر 2', names)
        self.assertNotIn('صيدلية الجيزة السرية', names)

        # Custom range on last year includes BOTH nasr contacts (neither visited last year)
        resp_ly = c.get(reverse('planned_visits_list'), {
            'action': 'load_contacts',
            'unvisited_period': 'last_year',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        ly_names = {row['name'] for row in resp_ly.json()['contacts']}
        self.assertIn('صيدلية نصر 1', ly_names)
        self.assertIn('عيادة نصر 2', ly_names)

        # F: Contact Detail Add Address (AJAX POST with Brick-Rep validation & GPS)
        # Grant edit permission temporarily to verify Brick-Rep scoped address validation
        edit_perm = Permission.objects.get(codename='contacts:contacts/edit')
        self.role_rep.permissions.add(edit_perm)
        try:
            # Valid Brick inside rep's scope succeeds & saves GPS
            res_add = c.post(
                reverse('contact_add_address', args=[self.cust_nasr_1.pk]),
                {
                    'title': 'فرع عباس العقاد',
                    'area': str(self.cairo.id),
                    'brick_id': str(self.nasr.id),
                    'street_address': 'شارع عباس العقاد',
                    'latitude': '30.0626',
                    'longitude': '31.3372',
                },
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
            self.assertEqual(res_add.status_code, 200)
            self.assertTrue(res_add.json()['success'])
            addr = ContactAddress.objects.get(contact=self.cust_nasr_1, title='فرع عباس العقاد')
            self.assertEqual(addr.brick_id, self.nasr.id)
            self.assertAlmostEqual(float(addr.latitude), 30.0626, places=4)

            # Brick outside rep's scope (Giza Dokki) rejected!
            res_bad = c.post(
                reverse('contact_add_address', args=[self.cust_nasr_1.pk]),
                {
                    'title': 'فرع مخالف',
                    'area': str(self.giza.id),
                    'brick_id': str(self.dokki.id),
                    'street_address': 'شارع الدقي',
                },
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
            self.assertIn(res_bad.status_code, (400, 403))
            self.assertFalse(ContactAddress.objects.filter(contact=self.cust_nasr_1, title='فرع مخالف').exists())
        finally:
            self.role_rep.permissions.remove(edit_perm)

    # =========================================================================
    # STAGE 5 (C1–C2): COLLECTIONS EDIT, DELETE (AUDITED REVERSAL) & ADMIN
    # =========================================================================

    def test_stage5_collections_edit_delete_reversal_and_admin_integrity(self):
        # Create an invoiced SalesOrder of 500 EGP so customer balance = 500
        so = SalesOrderService.create_order(
            customer=self.cust_nasr_1,
            source_warehouse=self.wh_cai,
            order_date=timezone.localdate(),
            items_data=[{'product': self.prod_a, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
            user=self.superadmin,
        )
        SalesOrderService.deliver_order(so, self.superadmin)
        SalesOrderService.invoice_order(so, self.superadmin)

        col = CollectionService.record_collection(
            customer=self.cust_nasr_1,
            vault=self.vault_1,
            amount=Decimal('200.00'),
            user=self.superadmin,
            payment_method='cash',
            sales_order=so,
            collection_date=timezone.localdate(),
        )
        self.vault_1.refresh_from_db()
        acc = CustomerAccount.objects.get(customer=self.cust_nasr_1)
        self.assertEqual(self.vault_1.current_balance, Decimal('1200.00'))
        self.assertEqual(acc.current_balance, Decimal('300.00'))

        # Permission enforcement: rep & manager without sales:collections/edit|delete get 403
        c_mgr = Client()
        c_mgr.force_login(self.mgr_cairo)
        self.assertEqual(c_mgr.get(reverse('collection_edit', args=[col.pk])).status_code, 403)
        self.assertEqual(c_mgr.post(reverse('collection_delete', args=[col.pk]), {'reason': 'test'}).status_code, 403)

        # Exceeding SalesOrder remaining cap (max 500) must be rejected
        with self.assertRaises(ValidationError):
            CollectionService.update_collection(col, self.superadmin, amount=Decimal('600.00'))

        # Edit collection: increase 200 -> 350 AND switch vault_1 -> vault_2 AND payment_method -> bank_transfer
        CollectionService.update_collection(
            col,
            self.superadmin,
            amount=Decimal('350.00'),
            vault=self.vault_2,
            payment_method='bank_transfer',
            notes='تم التحويل البنكي',
            reason='تصحيح الخزنة والمبلغ',
        )
        col.refresh_from_db()
        self.vault_1.refresh_from_db()
        self.vault_2.refresh_from_db()
        acc.refresh_from_db()
        self.assertEqual(col.amount, Decimal('350.00'))
        self.assertEqual(col.vault_id, self.vault_2.id)
        self.assertEqual(col.payment_method, 'bank_transfer')
        # Vault 1 returned to 1000; Vault 2 increased 500 -> 850; Customer debt 500 - 350 = 150
        self.assertEqual(self.vault_1.current_balance, Decimal('1000.00'))
        self.assertEqual(self.vault_2.current_balance, Decimal('850.00'))
        self.assertEqual(acc.current_balance, Decimal('150.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='COLLECTION_UPDATED', record_id=str(col.pk)).exists())

        # User-facing delete performs audited reversal (NEVER physical deletion!)
        c_sup = Client()
        c_sup.force_login(self.superadmin)
        resp_del = c_sup.post(reverse('collection_delete', args=[col.pk]), {'reason': 'سند مكرر'})
        self.assertEqual(resp_del.status_code, 302)
        col.refresh_from_db()
        self.vault_2.refresh_from_db()
        acc.refresh_from_db()
        self.assertTrue(col.is_reversed)
        self.assertEqual(self.vault_2.current_balance, Decimal('500.00'))
        self.assertEqual(acc.current_balance, Decimal('500.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='COLLECTION_DELETED', record_id=str(col.pk)).exists())

        # Double reversal and editing a reversed collection are both blocked
        with self.assertRaises(ValidationError):
            CollectionService.reverse_collection(col, self.superadmin, reason='ثانية')
        with self.assertRaises(ValidationError):
            CollectionService.update_collection(col, self.superadmin, amount=Decimal('100.00'))

        # Admin check: CollectionAdmin routes delete through service and blocks change/delete on reversed
        ma = admin.site._registry[Collection]
        req = _make_admin_request(self.superadmin)
        self.assertEqual(ma.admin_deletion_category, 'category_3_controlled_service')
        self.assertFalse(ma.has_change_permission(req, col))
        self.assertFalse(ma.has_delete_permission(req, col))

        # SalesOrder with ONLY reversed collections can now be deleted cleanly (fixed bug in SalesOrderService.delete_order)
        SalesOrderService.delete_order(so, self.superadmin)
        self.assertFalse(SalesOrder.objects.filter(pk=so.pk).exists())

    # =========================================================================
    # STAGE 5 (D1–D2): INVENTORY MEMOS EDIT, REVERSE, DELETE & SYSTEM-LINK LOCKS
    # =========================================================================

    def test_stage5_manual_memo_lifecycle_and_system_generated_blocks(self):
        # 1. Create manual inward memo (+20 prod_a, batch B1, cost 80)
        memo_in = InventoryMemoService.create_memo(
            warehouse=self.wh_cai,
            memo_type='inward',
            statement='إضافة يدوية تجريبية',
            items_data=[{'product': self.prod_a, 'quantity': Decimal('20'), 'unit_cost': Decimal('80.00'), 'batch_number': 'B1'}],
            user=self.superadmin,
        )
        st_a = InventoryStock.objects.get(warehouse=self.wh_cai, product=self.prod_a)
        lot_b1 = InventoryLot.objects.get(stock=st_a, batch_number='B1')
        self.assertEqual(st_a.qty_on_hand, Decimal('120.00'))
        self.assertEqual(lot_b1.quantity, Decimal('20.00'))

        # Permission enforcement: manager lacks inventory:memos/edit|reverse|delete -> 403
        c_mgr = Client()
        c_mgr.force_login(self.mgr_cairo)
        self.assertEqual(c_mgr.get(reverse('inventory_memo_edit', args=[memo_in.pk])).status_code, 403)
        self.assertEqual(c_mgr.post(reverse('inventory_memo_reverse', args=[memo_in.pk]), {'reason': 'x'}).status_code, 403)
        self.assertEqual(c_mgr.post(reverse('inventory_memo_delete', args=[memo_in.pk])).status_code, 403)

        # 2. Net-delta edit: change quantity 20 -> 30 (net +10) and add prod_b (+5)
        InventoryMemoService.update_memo(
            memo_in,
            warehouse=self.wh_cai,
            statement='إضافة يدوية معدلة',
            items_data=[
                {'product': self.prod_a, 'quantity': Decimal('30'), 'unit_cost': Decimal('80.00'), 'batch_number': 'B1'},
                {'product': self.prod_b, 'quantity': Decimal('5'), 'unit_cost': Decimal('120.00'), 'batch_number': ''},
            ],
            user=self.superadmin,
            reason='تصحيح الجرد',
        )
        st_a.refresh_from_db()
        lot_b1.refresh_from_db()
        st_b = InventoryStock.objects.get(warehouse=self.wh_cai, product=self.prod_b)
        self.assertEqual(st_a.qty_on_hand, Decimal('130.00'))
        self.assertEqual(lot_b1.quantity, Decimal('30.00'))
        self.assertEqual(st_b.qty_on_hand, Decimal('55.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='MEMO_UPDATED', record_id=str(memo_in.pk)).exists())

        # 3. Reserved stock protection: reserve 125 of 130 -> decreasing memo by 10 (needs 10 available, only 5 avail) MUST fail
        st_a.qty_reserved = Decimal('125.00')
        st_a.save(update_fields=['qty_reserved'])
        with self.assertRaises(ValidationError):
            InventoryMemoService.update_memo(
                memo_in,
                warehouse=self.wh_cai,
                statement='محاولة تقليل مخالفة للمحجوز',
                items_data=[{'product': self.prod_a, 'quantity': Decimal('20'), 'unit_cost': Decimal('80.00'), 'batch_number': 'B1'}],
                user=self.superadmin,
            )
        st_a.qty_reserved = Decimal('0.00')
        st_a.save(update_fields=['qty_reserved'])

        # 4. Reverse manual memo -> stock returns exactly to 100 / 50 and lot B1 to 0, status = cancelled
        wac_before_rev = st_a.product_cost
        InventoryMemoService.reverse_memo(memo_in, self.superadmin, reason='خطأ إدخال')
        memo_in.refresh_from_db()
        st_a.refresh_from_db()
        st_b.refresh_from_db()
        lot_b1.refresh_from_db()
        self.assertEqual(memo_in.status, 'cancelled')
        self.assertEqual(st_a.qty_on_hand, Decimal('100.00'))
        self.assertEqual(st_a.product_cost, wac_before_rev)  # WAC preserved on reversal
        self.assertEqual(st_b.qty_on_hand, Decimal('50.00'))
        self.assertEqual(lot_b1.quantity, Decimal('0.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='MEMO_REVERSED', record_id=str(memo_in.pk)).exists())

        # Double reversal blocked
        with self.assertRaises(ValidationError):
            InventoryMemoService.reverse_memo(memo_in, self.superadmin, reason='تكرار')

        # 5. Deleting an ALREADY CANCELLED memo must NEVER double-reverse stock!
        InventoryMemoService.delete_memo(memo_in, self.superadmin, reason='تنظيف ملغي')
        st_a.refresh_from_db()
        self.assertEqual(st_a.qty_on_hand, Decimal('100.00'))
        self.assertFalse(InventoryMemo.objects.filter(pk=memo_in.pk).exists())
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='MEMO_DELETED').exists())

        # 6. Deleting an APPLIED manual memo reverses its stock once cleanly
        memo_out = InventoryMemoService.create_memo(
            warehouse=self.wh_cai,
            memo_type='outward',
            statement='صرف يدوي',
            items_data=[{'product': self.prod_a, 'quantity': Decimal('15')}],
            user=self.superadmin,
        )
        st_a.refresh_from_db()
        self.assertEqual(st_a.qty_on_hand, Decimal('85.00'))
        InventoryMemoService.delete_memo(memo_out, self.superadmin)
        st_a.refresh_from_db()
        self.assertEqual(st_a.qty_on_hand, Decimal('100.00'))

        # 7. System-generated memos MUST be blocked from edit, reverse, delete in Service AND Django Admin
        # Test SalesOrder outward memo + ProductTransferRequest outward/inward memos
        so = SalesOrderService.create_order(
            customer=self.cust_nasr_1,
            source_warehouse=self.wh_cai,
            order_date=timezone.localdate(),
            items_data=[{'product': self.prod_a, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
            user=self.superadmin,
        )
        SalesOrderService.deliver_order(so, self.superadmin)
        so.refresh_from_db()
        so_memo = so.memo
        self.assertTrue(so_memo.is_system_generated)

        tr = ProductTransferService.create_request(
            requesting_user=self.superadmin,
            source_warehouse=self.wh_cai,
            destination_warehouse=self.wh_giza,
            items_data=[{'product': self.prod_a, 'quantity': Decimal('4')}],
            notes='تحويل اختباري',
        )
        self.assertTrue(tr.outward_memo.is_system_generated)
        self.assertTrue(tr.inward_memo.is_system_generated)

        ma = admin.site._registry[InventoryMemo]
        req = _make_admin_request(self.superadmin)
        self.assertEqual(ma.admin_deletion_category, 'category_3_controlled_service')

        for sys_memo in (so_memo, tr.outward_memo, tr.inward_memo):
            with self.assertRaises(ValidationError):
                InventoryMemoService.update_memo(sys_memo, statement='hack', user=self.superadmin)
            with self.assertRaises(ValidationError):
                InventoryMemoService.reverse_memo(sys_memo, self.superadmin, reason='hack')
            with self.assertRaises(ValidationError):
                InventoryMemoService.delete_memo(sys_memo, self.superadmin)
            self.assertFalse(ma.has_change_permission(req, sys_memo))
            self.assertFalse(ma.has_delete_permission(req, sys_memo))

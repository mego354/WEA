"""
Comprehensive tests for Phase 4 & Phase 5 Global Multi-Select Filters,
`url_remove_param`, `تصنيف العميل` multi-select (Contacts + Planned Visits/Plan Edit/Copy),
all 7 audit-identified export-parity fixes, Accounts Geo APIs, DataScope fail-closed
enforcement, HR multi-select pages, and Notifications tab filter preservation.
"""
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from openpyxl import load_workbook

from accounts.models import Permission, Role, RoleModuleScope, User
from activities.models import Agreement, AgreementType, PlannedVisitDay, PlannedVisitItem, VisitPlan, VisitTemplate
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from hr.models import Administration, CompanyBranch, Department, Employee, EmployeeAdvance, HRSettings, LeaveRequest, LeaveType
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area
from master_data.templatetags.erp_tags import make_choice_options, url_remove_param
from notifications.models import Notification
from purchases.models import PurchaseOrder
from treasury.models import Vault, VendorPayment


def _read_excel_text(response) -> str:
    wb = load_workbook(BytesIO(response.content), data_only=True)
    ws = wb.active
    lines = []
    for row in ws.iter_rows(values_only=True):
        lines.append(" | ".join("" if v is None else str(v) for v in row))
    return "\n".join(lines)


class GlobalMultiselectFiltersTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.cairo = Area.objects.create(name='القاهرة', code='CAI')
        self.nasr = Area.objects.create(name='مدينة نصر', code='NSR', parent=self.cairo)
        self.giza = Area.objects.create(name='الجيزة', code='GIZ')
        self.dokki = Area.objects.create(name='الدقي', code='DOK', parent=self.giza)

        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام', 'is_super': True},
        )
        self.super_user = User.objects.create_user(
            username='ms_super', password='p', name='Super Admin', role=self.super_role, is_superuser=True
        )
        self.client = Client()
        self.client.force_login(self.super_user)

        # Regional manager scoped to Giza only (cannot see Cairo)
        self.giza_role = Role.objects.create(name='ms_giza_mgr', display_name='مدير الجيزة', is_super=False)
        for perm in Permission.objects.filter(
            codename__in=[
                'module:contacts', 'contacts:contacts/list', 'contacts:contacts/export',
                'module:sales', 'sales:orders/list', 'sales:collections/list',
                'module:purchases', 'purchases:orders/list', 'purchases:orders/export',
                'module:treasury', 'treasury:payments/list', 'treasury:payments/export',
                'treasury:vaults/view', 'treasury:vaults/export',
                'module:inventory', 'inventory:stock/list', 'inventory:stock/export',
                'inventory:warehouses/list', 'inventory:warehouses/export',
                'module:activities', 'activities:agreements/list', 'activities:agreements/export',
                'activities:planned/list',
                'module:accounts', 'users:users/list',
            ]
        ):
            self.giza_role.permissions.add(perm)
        for mod in ('contacts', 'sales', 'purchases', 'treasury', 'inventory', 'activities', 'accounts'):
            RoleModuleScope.objects.update_or_create(
                role=self.giza_role, module=mod, defaults={'view_scope': 'area', 'manage_scope': 'area'}
            )
        self.giza_mgr = User.objects.create_user(
            username='ms_giza_mgr', password='p', name='Giza Manager', role=self.giza_role
        )
        self.giza_mgr.assigned_areas.add(self.giza, self.dokki)

        # Contacts with distinct categories, specialties, statuses
        self.c_hh = Contact.objects.create(
            name='صيدلية الأمل HH', is_customer=True, status='customer',
            customer_category='HH', specialty='باطنة', area=self.cairo, brick=self.nasr,
            account_type='صيدلية',
        )
        self.c_hm = Contact.objects.create(
            name='عيادة النور HM', is_customer=True, status='customer',
            customer_category='HM', specialty='أطفال', area=self.cairo, brick=self.nasr,
            account_type='عيادة',
        )
        self.c_lm = Contact.objects.create(
            name='مخزن الشفاء LM', is_customer=True, status='lead',
            customer_category='LM', specialty='جلدية', area=self.giza, brick=self.dokki,
            account_type='صيدلية',
        )
        self.sup_cairo = Contact.objects.create(
            name='مورد القاهرة الرئيسي', is_supplier=True, is_customer=False, status='customer',
            area=self.cairo, brick=self.nasr,
        )
        self.sup_giza = Contact.objects.create(
            name='مورد الجيزة الرئيسي', is_supplier=True, is_customer=False, status='customer',
            area=self.giza, brick=self.dokki,
        )

    def test_url_remove_param_and_make_choice_options(self):
        # Comma-separated, repeated, and bracketed removal of single token
        req = self.rf.get('/contacts/?category=HH,HM&specialty=باطنة&specialty=أطفال&preset=this_month&date_from=2026-01-01&date_to=2026-01-31')
        out1 = url_remove_param({'request': req}, 'category', 'HH')
        self.assertIn('category=HM', out1)
        self.assertNotIn('HH', out1)

        out2 = url_remove_param({'request': req}, 'specialty', 'باطنة')
        self.assertIn('specialty=', out2)
        self.assertNotIn('%D8%A8%D8%A7%D8%B7%D9%86%D8%A9', out2)

        # Removing date_from clears companion preset too
        out3 = url_remove_param({'request': req}, 'date_from')
        self.assertNotIn('date_from', out3)
        self.assertNotIn('preset', out3)

        # String spec in make_choice_options
        res = make_choice_options('a:ألف,b:باء,c:جيم', ['a', 'c'])
        self.assertEqual(len(res['options']), 3)
        self.assertEqual([x['value'] for x in res['selected_items']], ['a', 'c'])
        self.assertEqual(res['selected_items'][0]['label'], 'ألف')

    def test_contacts_and_export_customer_category_multiselect_all_formats(self):
        # Repeated params
        r1 = self.client.get(reverse('contacts_list') + '?category=HH&category=HM')
        self.assertEqual(r1.status_code, 200)
        self.assertContains(r1, 'صيدلية الأمل HH')
        self.assertContains(r1, 'عيادة النور HM')
        self.assertNotContains(r1, 'مخزن الشفاء LM')

        # Comma-separated
        r2 = self.client.get(reverse('contacts_list') + '?category=HH,LM')
        self.assertContains(r2, 'صيدلية الأمل HH')
        self.assertContains(r2, 'مخزن الشفاء LM')
        self.assertNotContains(r2, 'عيادة النور HM')

        # Bracketed []
        r3 = self.client.get(reverse('contacts_list') + '?category[]=HM&category[]=LM')
        self.assertContains(r3, 'عيادة النور HM')
        self.assertContains(r3, 'مخزن الشفاء LM')
        self.assertNotContains(r3, 'صيدلية الأمل HH')

        # Export parity
        rx = self.client.get(reverse('contacts_export') + '?category=HH&category=HM')
        self.assertEqual(rx.status_code, 200)
        txt = _read_excel_text(rx)
        self.assertIn('صيدلية الأمل HH', txt)
        self.assertIn('عيادة النور HM', txt)
        self.assertNotIn('مخزن الشفاء LM', txt)

    def test_planned_visits_customer_category_multiselect_and_legacy_snapshot(self):
        # AJAX load_contacts with multi customer_category
        r_ajax = self.client.get(
            reverse('planned_visits_list') + '?action=load_contacts&format=json&customer_category=HH&customer_category=HM'
        )
        self.assertEqual(r_ajax.status_code, 200)
        names = {c['name'] for c in r_ajax.json()['contacts']}
        self.assertIn('صيدلية الأمل HH', names)
        self.assertIn('عيادة النور HM', names)
        self.assertNotIn('مخزن الشفاء LM', names)

        # AJAX select_all_ids parity
        r_ids = self.client.get(
            reverse('planned_visits_list') + '?action=select_all_ids&format=json&customer_category=HH,LM'
        )
        self.assertEqual(r_ids.status_code, 200)
        ids = {c['id'] for c in r_ids.json()['contacts']}
        self.assertIn(self.c_hh.id, ids)
        self.assertIn(self.c_lm.id, ids)
        self.assertNotIn(self.c_hm.id, ids)

        # Legacy string filter_snapshot on VisitPlan (backward compatibility on Plan Copy)
        vp = VisitPlan.objects.create(
            plan_id='PL-LEGACY-MS',
            assignee=self.super_user,
            date=date.today(),
            created_by=self.super_user,
            filter_snapshot={'customer_category': 'HH'},
        )
        pday = PlannedVisitDay.objects.create(assignee=self.super_user, date=date.today())
        tpl = VisitTemplate.objects.create(name='ms_tpl', display_name_ar='قالب اختبار', active=True)
        PlannedVisitItem.objects.create(plan=vp, plan_day=pday, contact=self.c_hh, template=tpl)
        r_copy = self.client.get(reverse('plan_copy_page', args=[vp.pk]))
        self.assertEqual(r_copy.status_code, 200)
        self.assertContains(r_copy, 'صيدلية الأمل HH')

    def test_all_seven_export_parity_regressions(self):
        # 1. products_export (multi category)
        cat1 = ProductCategory.objects.create(name='مسكنات', code='CAT-1')
        cat2 = ProductCategory.objects.create(name='فيتامينات', code='CAT-2')
        cat3 = ProductCategory.objects.create(name='مضادات', code='CAT-3')
        p1 = Product.objects.create(name='دواء أ', sku_code='SKU-A', category=cat1, retail_price=Decimal('10.00'))
        p2 = Product.objects.create(name='دواء ب', sku_code='SKU-B', category=cat2, retail_price=Decimal('20.00'))
        p3 = Product.objects.create(name='دواء ج', sku_code='SKU-C', category=cat3, retail_price=Decimal('30.00'))
        rp = self.client.get(reverse('products_export') + f'?category={cat1.id}&category={cat2.id}')
        self.assertEqual(rp.status_code, 200)
        txt_p = _read_excel_text(rp)
        self.assertIn('دواء أ', txt_p)
        self.assertIn('دواء ب', txt_p)
        self.assertNotIn('دواء ج', txt_p)

        # 2. agreements_export (multi customer + search)
        ag_type = AgreementType.objects.create(name='bonus_ms', display_name_ar='بونص')
        Agreement.objects.create(
            serial_num=9901, customer=self.c_hh, title='اتفاقية أمل', type=ag_type, amount=Decimal('500.00'), created_by=self.super_user
        )
        Agreement.objects.create(
            serial_num=9902, customer=self.c_hm, title='اتفاقية نور', type=ag_type, amount=Decimal('300.00'), created_by=self.super_user
        )
        Agreement.objects.create(
            serial_num=9903, customer=self.c_lm, title='اتفاقية شفاء', type=ag_type, amount=Decimal('200.00'), created_by=self.super_user
        )
        ra = self.client.get(reverse('agreements_export') + f'?customer={self.c_hh.id}&customer={self.c_hm.id}')
        self.assertEqual(ra.status_code, 200)
        txt_a = _read_excel_text(ra)
        self.assertIn('اتفاقية أمل', txt_a)
        self.assertIn('اتفاقية نور', txt_a)
        self.assertNotIn('اتفاقية شفاء', txt_a)

        # 3. warehouses_export & 4. inventory_stock_export
        wh1 = Warehouse.objects.create(name='مخزن القاهرة 1', code='WH-C1', area=self.cairo, is_main=True)
        wh2 = Warehouse.objects.create(name='مخزن الجيزة 1', code='WH-G1', area=self.giza)
        InventoryStock.objects.create(warehouse=wh1, product=p1, qty_on_hand=Decimal('50.00'))
        InventoryStock.objects.create(warehouse=wh2, product=p3, qty_on_hand=Decimal('0.00'))

        rw = self.client.get(reverse('warehouses_export') + f'?main_area={self.cairo.id}')
        self.assertEqual(rw.status_code, 200)
        txt_w = _read_excel_text(rw)
        self.assertIn('مخزن القاهرة 1', txt_w)
        self.assertNotIn('مخزن الجيزة 1', txt_w)

        rs = self.client.get(reverse('inventory_stock_export') + f'?warehouse={wh1.id}&stock_status=in_stock')
        self.assertEqual(rs.status_code, 200)
        txt_s = _read_excel_text(rs)
        self.assertIn('دواء أ', txt_s)
        self.assertNotIn('دواء ج', txt_s)

        # 5. purchase_orders_export
        PurchaseOrder.objects.create(
            serial_num=8801, order_number='PO-MS-1', supplier=self.sup_cairo, target_warehouse=wh1,
            order_date=date.today(), grand_total=Decimal('1000.00'), status='approved', payment_status='credit',
            created_by=self.super_user,
        )
        PurchaseOrder.objects.create(
            serial_num=8802, order_number='PO-MS-2', supplier=self.sup_giza, target_warehouse=wh2,
            order_date=date.today(), grand_total=Decimal('2000.00'), status='approved', payment_status='paid',
            created_by=self.super_user,
        )
        rpo = self.client.get(reverse('purchase_orders_export') + f'?supplier={self.sup_cairo.id}&payment_status=credit')
        self.assertEqual(rpo.status_code, 200)
        txt_po = _read_excel_text(rpo)
        self.assertIn('PO-MS-1', txt_po)
        self.assertNotIn('PO-MS-2', txt_po)

        # 6. vaults_export & 7. vendor_payments_export
        v1 = Vault.objects.create(serial_num=7701, name='خزنة القاهرة', area=self.cairo, current_balance=Decimal('5000.00'))
        v2 = Vault.objects.create(serial_num=7702, name='خزنة الجيزة', area=self.giza, current_balance=Decimal('1000.00'))
        rv = self.client.get(reverse('vaults_export') + f'?main_area={self.cairo.id}')
        self.assertEqual(rv.status_code, 200)
        txt_v = _read_excel_text(rv)
        self.assertIn('خزنة القاهرة', txt_v)
        self.assertNotIn('خزنة الجيزة', txt_v)

        VendorPayment.objects.create(
            serial_num=6601, supplier=self.sup_cairo, vault=v1, amount=Decimal('400.00'), payment_method='cash',
            payment_date=date.today(), created_by=self.super_user,
        )
        VendorPayment.objects.create(
            serial_num=6602, supplier=self.sup_giza, vault=v2, amount=Decimal('900.00'), payment_method='bank_transfer',
            payment_date=date.today(), created_by=self.super_user,
        )
        rvp = self.client.get(reverse('vendor_payments_export') + f'?supplier={self.sup_cairo.id}&payment_method=cash')
        self.assertEqual(rvp.status_code, 200)
        txt_vp = _read_excel_text(rvp)
        self.assertIn('مورد القاهرة الرئيسي', txt_vp)
        self.assertNotIn('مورد الجيزة الرئيسي', txt_vp)

    def test_accounts_geo_apis_without_contacts_permission_and_datascope_fail_closed(self):
        # User with ONLY users:users/list (no contacts:contacts/list) can query accounts geo APIs
        u_role = Role.objects.create(name='users_only_role', display_name='مدير مستخدمين', is_super=False)
        for p in Permission.objects.filter(codename__in=['module:accounts', 'users:users/list']):
            u_role.permissions.add(p)
        RoleModuleScope.objects.update_or_create(role=u_role, module='accounts', defaults={'view_scope': 'area', 'manage_scope': 'area'})
        u_only = User.objects.create_user(username='users_only', password='p', name='Users Only', role=u_role)
        u_only.assigned_areas.add(self.giza, self.dokki)

        c_u = Client()
        c_u.force_login(u_only)
        r_areas = c_u.get(reverse('accounts_search_areas_api'))
        self.assertEqual(r_areas.status_code, 200)
        area_ids = {a['id'] for a in r_areas.json()['results']}
        self.assertEqual(area_ids, {self.giza.id})

        r_bricks = c_u.get(reverse('accounts_search_bricks_api') + f'?main_area={self.cairo.id}')
        self.assertEqual(r_bricks.status_code, 200)
        # Fail-closed: Cairo is outside Giza manager's scope
        self.assertEqual(r_bricks.json()['results'], [])

        # Giza manager requesting Cairo supplier on purchase_orders_list gets 0 rows (fail-closed)
        c_gm = Client()
        c_gm.force_login(self.giza_mgr)
        r_gm = c_gm.get(reverse('purchase_orders_list') + f'?supplier={self.sup_cairo.id}')
        self.assertEqual(r_gm.status_code, 200)
        self.assertEqual(r_gm.context['total_count'], 0)

    def test_hr_and_notifications_multiselect_filters(self):
        HRSettings.get_settings()
        adm = Administration.objects.create(name='الإدارة التجارية', code='COM')
        d1 = Department.objects.create(administration=adm, name='المبيعات', code='SAL')
        d2 = Department.objects.create(administration=adm, name='التسويق', code='MKT')
        d3 = Department.objects.create(administration=adm, name='المالية', code='FIN')
        br = CompanyBranch.objects.create(name='فرع اختبار', code='BR-MS', latitude=Decimal('30.05'), longitude=Decimal('31.23'))
        e1 = Employee.objects.create(
            employee_code='EMP-MS-1', full_name='أحمد مبيعات', department=d1, assigned_branch=br,
            employment_status='active', basic_salary=Decimal('5000.00'),
        )
        e2 = Employee.objects.create(
            employee_code='EMP-MS-2', full_name='سارة تسويق', department=d2, assigned_branch=br,
            employment_status='on_leave', basic_salary=Decimal('5000.00'),
        )
        Employee.objects.create(
            employee_code='EMP-MS-3', full_name='خالد مالية', department=d3, assigned_branch=br,
            employment_status='active', basic_salary=Decimal('5000.00'),
        )

        # Employees multi-dept + multi-status
        r_emp = self.client.get(reverse('hr_employees_list') + f'?department={d1.id}&department={d2.id}&status=active&status=on_leave')
        self.assertEqual(r_emp.status_code, 200)
        self.assertContains(r_emp, 'أحمد مبيعات')
        self.assertContains(r_emp, 'سارة تسويق')
        self.assertNotContains(r_emp, 'خالد مالية')

        # Employees export matches multi-select
        r_emp_exp = self.client.get(reverse('hr_employees_export') + f'?department={d1.id},{d2.id}&status=active,on_leave')
        self.assertEqual(r_emp_exp.status_code, 200)
        txt_e = _read_excel_text(r_emp_exp)
        self.assertIn('أحمد مبيعات', txt_e)
        self.assertIn('سارة تسويق', txt_e)
        self.assertNotIn('خالد مالية', txt_e)

        # Notifications multi-module + multi-severity + tab link preservation
        Notification.objects.create(
            recipient=self.super_user, module='hr', event_code='hr.payroll_deleted',
            title='إشعار رواتب', body='test', severity='warning', is_read=False,
        )
        Notification.objects.create(
            recipient=self.super_user, module='sales', event_code='sales.order_created',
            title='إشعار مبيعات', body='test', severity='info', is_read=False,
        )
        Notification.objects.create(
            recipient=self.super_user, module='inventory', event_code='inventory.transfer_created',
            title='إشعار مخازن', body='test', severity='danger', is_read=False,
        )
        r_n = self.client.get(reverse('notifications_inbox') + '?module=hr&module=sales&severity=warning&severity=info')
        self.assertEqual(r_n.status_code, 200)
        self.assertContains(r_n, 'إشعار رواتب')
        self.assertContains(r_n, 'إشعار مبيعات')
        self.assertNotContains(r_n, 'إشعار مخازن')
        # Unread tab preserves both module selections
        self.assertContains(r_n, 'read=unread')
        self.assertContains(r_n, 'module=hr')
        self.assertContains(r_n, 'module=sales')

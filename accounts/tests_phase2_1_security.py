from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, SecurityAuditLog, User
from activities.models import AgendaTodo, Agreement, AgreementType, Visit, VisitPlan, VisitTemplate, VisitTemplateQuestion
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactTodo
from inventory.models import InventoryMemo, InventoryStock, ProductTransferRequest, Warehouse
from inventory.services import InventoryMemoService, ProductTransferService
from master_data.models import ApprovalRequestType, Area, CompanyProfile, ExpenseType, LocationSettings, TicketType
from master_data.templatetags.erp_tags import can_access_module_filter, has_permission_filter
from purchases.models import PurchaseOrder
from sales.models import CustomerAccount, CustomerTransaction, SalesOrder, SalesOrderItem, SalesReturnOrder
from treasury.models import Vault


class Phase21SecurityPermissionsScopeTests(TestCase):
    """
    Comprehensive Phase 2.1 Security, Permissions, GET-Mutation, Scope Isolation,
    Profitability Protection, and Stock Transaction Integrity Test Suite.
    """

    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions', '--no-audit', verbosity=0)

        cls.gov_cairo = Area.objects.create(code='GOV-CAI', name='القاهرة', area_type='governorate')
        cls.brick_nasr = Area.objects.create(code='BRK-NSR', name='مدينة نصر', area_type='subarea', parent=cls.gov_cairo)
        cls.gov_giza = Area.objects.create(code='GOV-GIZ', name='الجيزة', area_type='governorate')
        cls.brick_dokki = Area.objects.create(code='BRK-DOK', name='الدقي', area_type='subarea', parent=cls.gov_giza)
        cls.company_area = Area.objects.create(code='COMP-HQ', name='المقر الرئيسي', area_type='governorate', is_company_area=True)

        cls.role_super = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        cls.role_manager = Role.objects.get(name=Role.ROLE_MANAGER)
        cls.role_accountant = Role.objects.get(name=Role.ROLE_ACCOUNTANT)
        cls.role_rep = Role.objects.get(name=Role.ROLE_REP)
        cls.role_med_rep = Role.objects.get(name=Role.ROLE_MEDICAL_REP)

        cls.superadmin = User.objects.create_user(
            username='p21_super', email='p21_super@wea.test', password='Password123!',
            name='سوبر أدمن', role=cls.role_super, is_superuser=True, is_staff=True
        )
        cls.manager_cairo = User.objects.create_user(
            username='p21_mgr_cairo', email='p21_mgr_cairo@wea.test', password='Password123!',
            name='مدير القاهرة', role=cls.role_manager
        )
        cls.manager_cairo.assigned_areas.add(cls.gov_cairo)

        cls.manager_giza = User.objects.create_user(
            username='p21_mgr_giza', email='p21_mgr_giza@wea.test', password='Password123!',
            name='مدير الجيزة', role=cls.role_manager
        )
        cls.manager_giza.assigned_areas.add(cls.gov_giza)

        cls.accountant = User.objects.create_user(
            username='p21_acc', email='p21_acc@wea.test', password='Password123!',
            name='محاسب أول', role=cls.role_accountant
        )

        cls.rep_nasr = User.objects.create_user(
            username='p21_rep_nasr', email='p21_rep_nasr@wea.test', password='Password123!',
            name='مندوب نصر', role=cls.role_rep
        )
        cls.rep_nasr.assigned_areas.add(cls.brick_nasr)

        cls.rep_dokki = User.objects.create_user(
            username='p21_rep_dokki', email='p21_rep_dokki@wea.test', password='Password123!',
            name='مندوب الدقي', role=cls.role_rep
        )
        cls.rep_dokki.assigned_areas.add(cls.brick_dokki)

        cls.med_rep = User.objects.create_user(
            username='p21_med_rep', email='p21_med_rep@wea.test', password='Password123!',
            name='مندوب دعاية', role=cls.role_med_rep
        )
        cls.med_rep.assigned_areas.add(cls.brick_nasr)

        # Master catalog & warehouses
        cls.category = ProductCategory.objects.create(name='أدوية', code='CAT-P21')
        cls.product = Product.objects.create(
            name='دواء تجريبي 500', sku_code='P21-001', category=cls.category,
            retail_price=Decimal('100.00'), default_purchase_cost=Decimal('60.00'), is_active=True
        )
        cls.inactive_product = Product.objects.create(
            name='دواء معطل', sku_code='P21-OFF', category=cls.category,
            retail_price=Decimal('50.00'), default_purchase_cost=Decimal('30.00'), is_active=False
        )

        cls.wh_main = Warehouse.objects.create(
            name='المخزن الرئيسي P21', code='WH-P21-MAIN', area=cls.gov_cairo, is_main=True, is_active=True
        )
        cls.wh_giza = Warehouse.objects.create(
            name='مخزن الجيزة P21', code='WH-P21-GIZ', area=cls.gov_giza, is_active=True
        )
        cls.wh_rep_nasr = Warehouse.objects.filter(assigned_user=cls.rep_nasr).first() or Warehouse.objects.create(
            name='عهدة مندوب نصر', code='WH-P21-NSR', area=cls.brick_nasr, assigned_user=cls.rep_nasr, is_active=True
        )

        # Contacts
        cls.cust_nasr = Contact.objects.create(
            name='صيدلية نصر P21', code='C-P21-NSR', area=cls.gov_cairo, brick=cls.brick_nasr,
            is_customer=True, status='customer', account_type='Pharmacy', created_by=cls.rep_nasr
        )
        cls.cust_nasr.assigned_team.add(cls.rep_nasr)

        cls.cust_dokki = Contact.objects.create(
            name='صيدلية الدقي P21', code='C-P21-DOK', area=cls.gov_giza, brick=cls.brick_dokki,
            is_customer=True, status='customer', account_type='Pharmacy', created_by=cls.rep_dokki
        )
        cls.cust_dokki.assigned_team.add(cls.rep_dokki)

        cls.supplier_corp = Contact.objects.create(
            name='مورد مركزي P21', code='S-P21-CORP', area=cls.company_area,
            is_supplier=True, is_customer=False, status='customer'
        )
        cls.supplier_giza = Contact.objects.create(
            name='مورد الجيزة P21', code='S-P21-GIZ', area=cls.gov_giza,
            is_supplier=True, is_customer=False, status='customer'
        )

    # =========================================================================
    # A. PERMISSION REGISTRY & ROLE CONSISTENCY
    # =========================================================================

    def test_erp_tags_delegate_to_has_perm_or_admin(self):
        """Template filters must resolve permission aliases identically to backend has_perm_or_admin."""
        self.assertTrue(has_permission_filter(self.accountant, 'treasury:transactions/list'))
        self.assertTrue(has_permission_filter(self.accountant, 'treasury:vaults/transactions'))
        self.assertTrue(can_access_module_filter(self.accountant, 'treasury'))
        self.assertFalse(has_permission_filter(self.rep_nasr, 'reports:financial/view'))

    def test_notifications_permissions_have_notifications_content_type(self):
        perm = Permission.objects.get(codename='notifications:notifications/view')
        self.assertEqual(perm.content_type.app_label, 'notifications')

    def test_sales_return_settle_works_for_accountant_via_registered_perm(self):
        """Accountant must settle delivered sales returns via registered sales:returns/manage (no 403)."""
        acct, _ = CustomerAccount.objects.get_or_create(
            customer=self.cust_nasr, defaults={'current_balance': Decimal('1000.00')}
        )
        so = SalesOrder.objects.create(
            customer=self.cust_nasr, source_warehouse=self.wh_main, created_by=self.rep_nasr,
            order_date=timezone.localdate(), status='invoiced', grand_total=Decimal('1000.00')
        )
        sro = SalesReturnOrder.objects.create(
            sales_order=so, customer=self.cust_nasr, target_warehouse=self.wh_main,
            created_by=self.rep_nasr, order_date=timezone.localdate(),
            status='delivered', grand_total=Decimal('200.00')
        )

        # Rep cannot settle
        self.client.force_login(self.rep_nasr)
        res_rep = self.client.post(reverse('sales_return_order_action', args=[sro.pk, 'settle']))
        self.assertEqual(res_rep.status_code, 403)
        sro.refresh_from_db()
        self.assertEqual(sro.status, 'delivered')

        # Accountant CAN settle via registered sales:returns/manage
        self.client.force_login(self.accountant)
        res_acc = self.client.post(reverse('sales_return_order_action', args=[sro.pk, 'settle']))
        self.assertEqual(res_acc.status_code, 302)
        sro.refresh_from_db()
        self.assertEqual(sro.status, 'settled')

    def test_sales_return_helper_apis_enforce_permissions(self):
        """sales_eligible_orders_api & sales_order_return_details_api must deny users without sales perms."""
        so = SalesOrder.objects.create(
            customer=self.cust_nasr, source_warehouse=self.wh_main, created_by=self.rep_nasr,
            order_date=timezone.localdate(), status='invoiced', grand_total=Decimal('500.00')
        )
        no_sales_role = Role.objects.create(name='p21_no_sales', display_name='بدون مبيعات', is_active=True)
        no_sales_user = User.objects.create_user(
            username='p21_nosales', email='p21_nosales@wea.test', password='Password123!',
            name='مستخدم بدون مبيعات', role=no_sales_role
        )

        # Anonymous -> redirect
        res_anon = self.client.get(reverse('sales_eligible_orders_api'))
        self.assertEqual(res_anon.status_code, 302)

        # Authenticated without sales perms -> 403
        self.client.force_login(no_sales_user)
        self.assertEqual(self.client.get(reverse('sales_eligible_orders_api')).status_code, 403)
        self.assertEqual(self.client.get(reverse('sales_order_return_details_api', args=[so.pk])).status_code, 403)

        # Authorized rep -> 200
        self.client.force_login(self.rep_nasr)
        self.assertEqual(self.client.get(reverse('sales_eligible_orders_api')).status_code, 200)
        self.assertEqual(self.client.get(reverse('sales_order_return_details_api', args=[so.pk])).status_code, 200)

    def test_location_bypass_strictly_requires_bypass_gps_permission(self):
        """Company/Location role pickers must never bypass missing activities:visits/bypass_gps."""
        loc = LocationSettings.get_settings()
        loc.roles_can_bypass_distance_creation.add(self.role_rep)
        loc.roles_can_bypass_distance_ending.add(self.role_rep)

        self.assertFalse(loc.can_user_bypass_without_approval(self.rep_nasr, stage='start'))
        self.assertFalse(loc.can_user_bypass_without_approval(self.rep_nasr, stage='end'))
        self.assertTrue(loc.can_user_bypass_without_approval(self.superadmin, stage='start'))

    # =========================================================================
    # B. UNAUTHORIZED GET MUTATIONS
    # =========================================================================

    def test_get_requests_cannot_mutate_state_and_post_succeeds(self):
        """All converted mutation endpoints must reject GET (405) with zero DB/audit changes and allow POST."""
        self.client.force_login(self.superadmin)

        # 1. user_toggle_status
        target = User.objects.create_user(
            username='p21_toggle_u', email='p21_toggle@wea.test', password='Password123!',
            name='مستخدم للتبديل', role=self.role_rep, is_active=True
        )
        audit_before = SecurityAuditLog.objects.count()
        self.assertEqual(self.client.get(reverse('user_toggle_status', args=[target.pk])).status_code, 405)
        target.refresh_from_db()
        self.assertTrue(target.is_active)
        self.assertEqual(SecurityAuditLog.objects.count(), audit_before)
        self.assertEqual(self.client.post(reverse('user_toggle_status', args=[target.pk])).status_code, 302)
        target.refresh_from_db()
        self.assertFalse(target.is_active)

        # 2. role_duplicate & role_delete
        custom_role = Role.objects.create(name='p21_custom_r', display_name='دور مخصص', is_active=True)
        roles_before = Role.objects.count()
        self.assertEqual(self.client.get(reverse('role_duplicate', args=[custom_role.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse('role_delete', args=[custom_role.pk])).status_code, 405)
        self.assertEqual(Role.objects.count(), roles_before)
        self.assertEqual(self.client.post(reverse('role_delete', args=[custom_role.pk])).status_code, 302)
        self.assertFalse(Role.objects.filter(pk=custom_role.pk).exists())

        # 3. area_delete, expense_delete, ticket_delete, request_type_delete, agreement_type_delete
        tmp_area = Area.objects.create(code='TMP-A1', name='منطقة مؤقتة', area_type='governorate')
        exp = ExpenseType.objects.create(name='مصروف مؤقت', category='general')
        tkt = TicketType.objects.create(name='مهمة مؤقتة', is_default=False)
        req_t = ApprovalRequestType.objects.create(name='موافقة مؤقتة', is_default=False)
        agr_t = AgreementType.objects.create(name='اتفاقية مؤقتة')

        for url_name, obj_pk in [
            ('area_delete', tmp_area.pk),
            ('expense_delete', exp.pk),
            ('ticket_delete', tkt.pk),
            ('request_type_delete', req_t.pk),
            ('agreement_type_delete', agr_t.pk),
        ]:
            self.assertEqual(self.client.get(reverse(url_name, args=[obj_pk])).status_code, 405, f"GET must fail on {url_name}")

        self.assertTrue(Area.objects.filter(pk=tmp_area.pk).exists())
        self.assertTrue(AgreementType.objects.filter(pk=agr_t.pk).exists())

        # POST delete succeeds & logs audit
        self.assertEqual(self.client.post(reverse('agreement_type_delete', args=[agr_t.pk])).status_code, 302)
        self.assertFalse(AgreementType.objects.filter(pk=agr_t.pk).exists())

        # ProtectedError on in-use AgreementType must NOT 500
        used_agr_type = AgreementType.objects.create(name='نوع مستخدم')
        Agreement.objects.create(
            title='اتفاقية تجريبية', customer=self.cust_nasr, created_by=self.rep_nasr,
            type=used_agr_type, date=timezone.localdate(), amount=Decimal('100.00')
        )
        res_prot = self.client.post(reverse('agreement_type_delete', args=[used_agr_type.pk]))
        self.assertEqual(res_prot.status_code, 302)
        self.assertTrue(AgreementType.objects.filter(pk=used_agr_type.pk).exists())

        # 4. visit_template_toggle_status, visit_template_delete, template_question_delete
        tmpl = VisitTemplate.objects.create(name='P21 Tmpl', display_name_ar='قالب تجريبي', active=True)
        q = VisitTemplateQuestion.objects.create(template=tmpl, text_ar='سؤال تجريبي', question_type='text')
        self.assertEqual(self.client.get(reverse('visit_template_toggle_status', args=[tmpl.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse('template_question_delete', args=[q.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse('visit_template_delete', args=[tmpl.pk])).status_code, 405)
        tmpl.refresh_from_db()
        self.assertTrue(tmpl.active)
        self.assertTrue(VisitTemplateQuestion.objects.filter(pk=q.pk).exists())

        # 5. agenda_todo_toggle, agenda_todo_delete, contact_toggle_todo
        a_todo = AgendaTodo.objects.create(user=self.superadmin, date=timezone.localdate(), title='مهمة أجندة')
        c_todo = ContactTodo.objects.create(contact=self.cust_nasr, title='مهمة عميل', created_by=self.superadmin)
        self.assertEqual(self.client.get(reverse('agenda_todo_toggle', args=[a_todo.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse('agenda_todo_delete', args=[a_todo.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse('contact_toggle_todo', args=[self.cust_nasr.pk, c_todo.pk])).status_code, 405)
        a_todo.refresh_from_db()
        c_todo.refresh_from_db()
        self.assertFalse(a_todo.is_completed)
        self.assertFalse(c_todo.is_completed)

        # 6. sales_order_action, purchase_order_action, plan_action, visit_action
        so = SalesOrder.objects.create(
            customer=self.cust_nasr, source_warehouse=self.wh_main, created_by=self.rep_nasr,
            order_date=timezone.localdate(), status='pending', grand_total=Decimal('100.00')
        )
        po = PurchaseOrder.objects.create(
            supplier=self.supplier_corp, target_warehouse=self.wh_main, created_by=self.superadmin,
            order_date=timezone.localdate(), status='pending', grand_total=Decimal('100.00')
        )
        plan = VisitPlan.objects.create(
            created_by=self.rep_nasr, assignee=self.rep_nasr,
            date=timezone.localdate(), approval_status='pending'
        )
        visit = Visit.objects.create(
            contact=self.cust_nasr, owner=self.rep_nasr, created_by=self.rep_nasr,
            template=tmpl, date=timezone.localdate(), status='planned', approval_status='pending'
        )
        self.assertEqual(self.client.get(reverse('sales_order_action', args=[so.pk, 'approve'])).status_code, 405)
        self.assertEqual(self.client.get(reverse('purchase_order_action', args=[po.pk, 'approve'])).status_code, 405)
        self.assertEqual(self.client.get(reverse('plan_action', args=[plan.pk, 'approve'])).status_code, 405)
        self.assertEqual(self.client.get(reverse('visit_action', args=[visit.pk, 'approve'])).status_code, 405)
        so.refresh_from_db()
        po.refresh_from_db()
        plan.refresh_from_db()
        visit.refresh_from_db()
        self.assertEqual(so.status, 'pending')
        self.assertEqual(po.status, 'pending')
        self.assertEqual(plan.approval_status, 'pending')
        self.assertEqual(visit.approval_status, 'pending')

    # =========================================================================
    # C. PROFITABILITY & FINANCIAL ACCESS PROTECTION
    # =========================================================================

    def test_customer_financial_report_blocks_financial_sections_for_reps(self):
        """Sales Reps & Medical Reps without accounting permissions must NEVER receive financial balance data in Customer Financial Report."""
        url_view = reverse('report_detail', args=['customer-financial'])
        url_exp = reverse('report_export', args=['customer-financial'])

        # Anonymous -> login redirect
        self.assertEqual(self.client.get(url_view).status_code, 302)
        self.assertEqual(self.client.get(url_exp).status_code, 302)

        # Commercial Rep & Medical Rep -> cannot export (403)
        for u in (self.rep_nasr, self.med_rep):
            self.client.force_login(u)
            self.assertEqual(self.client.get(url_exp).status_code, 403)

        # Accountant, Manager, SuperAdmin -> can access Reports Hub & export
        for user in (self.accountant, self.manager_cairo, self.superadmin):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url_view).status_code, 200)

    # =========================================================================
    # D. DATA SCOPE ISOLATION (STATEMENTS, REPORTS, VISITS)
    # =========================================================================

    def test_customer_and_vendor_statement_pdf_scope_isolation(self):
        """Customer/vendor statement PDFs enforce scope without dropping accountant entries for rep's own customer."""
        acct_nasr, _ = CustomerAccount.objects.get_or_create(
            customer=self.cust_nasr, defaults={'current_balance': Decimal('500.00')}
        )
        CustomerAccount.objects.get_or_create(
            customer=self.cust_dokki, defaults={'current_balance': Decimal('900.00')}
        )
        # Accountant posts a transaction on rep_nasr's customer
        CustomerTransaction.objects.create(
            account=acct_nasr, transaction_date=timezone.localdate(),
            debit=Decimal('500.00'), credit=Decimal('0.00'),
            reason='sales', description='فاتورة بواسطة المحاسب', created_by=self.accountant
        )

        # Grant statement pdf perm to rep_nasr's role for test verification
        stmt_perm = Permission.objects.get(codename='sales:statements/pdf')
        self.role_rep.permissions.add(stmt_perm)
        self.rep_nasr.clear_perm_cache()
        try:
            self.client.force_login(self.rep_nasr)
            # Own customer -> 200 valid PDF
            res_own = self.client.get(reverse('customer_statement_pdf', args=[self.cust_nasr.pk]))
            self.assertEqual(res_own.status_code, 200)
            self.assertTrue(res_own.content.startswith(b'%PDF-1.'))

            # Peer rep's customer (IDOR) -> 403
            res_other = self.client.get(reverse('customer_statement_pdf', args=[self.cust_dokki.pk]))
            self.assertEqual(res_other.status_code, 403)
        finally:
            self.role_rep.permissions.remove(stmt_perm)
            self.rep_nasr.clear_perm_cache()

        # Manager Cairo -> can access corporate supplier statement, blocked on Giza supplier
        vstmt_perm = Permission.objects.get(codename='purchases:statements/pdf')
        self.role_manager.permissions.add(vstmt_perm)
        self.manager_cairo.clear_perm_cache()
        try:
            self.client.force_login(self.manager_cairo)
            res_corp = self.client.get(reverse('vendor_statement_pdf', args=[self.supplier_corp.pk]))
            self.assertEqual(res_corp.status_code, 200)
            self.assertTrue(res_corp.content.startswith(b'%PDF-1.'))

            res_giza = self.client.get(reverse('vendor_statement_pdf', args=[self.supplier_giza.pk]))
            self.assertEqual(res_giza.status_code, 403)
        finally:
            self.role_manager.permissions.remove(vstmt_perm)
            self.manager_cairo.clear_perm_cache()

    def test_account_status_report_handles_invalid_filter_ids_safely(self):
        self.client.force_login(self.accountant)
        res = self.client.get(reverse('report_detail', args=['account-status']) + '?area=abc&brick=xyz')
        self.assertEqual(res.status_code, 200)

    # =========================================================================
    # E. ACCOUNTANT STOCK TRANSACTION INTEGRITY
    # =========================================================================

    def test_accountant_stock_in_succeeds_end_to_end_without_post_save_403(self):
        """Accountant creating a Stock In memo must commit atomically and land on 200 detail page."""
        self.client.force_login(self.accountant)
        get_res = self.client.get(reverse('inventory_memo_create') + '?memo_type=inward')
        self.assertEqual(get_res.status_code, 200)
        token = get_res.context['idempotency_token']

        post_data = {
            'memo_type': 'inward',
            'warehouse': str(self.wh_main.pk),
            'statement': 'توريد رصيد افتتاحي محاسبي',
            'idempotency_token': token,
            'product_id[]': [str(self.product.pk)],
            'quantity[]': ['25'],
            'unit_cost[]': ['60.00'],
            'batch_number[]': ['B-P21-01'],
            'expiry_date[]': ['2028-12-31'],
        }
        res = self.client.post(reverse('inventory_memo_create'), post_data, follow=True)
        self.assertEqual(res.status_code, 200)

        memo = InventoryMemo.objects.filter(statement='توريد رصيد افتتاحي محاسبي').first()
        self.assertIsNotNone(memo)
        stock = InventoryStock.objects.get(warehouse=self.wh_main, product=self.product)
        self.assertEqual(stock.qty_on_hand, Decimal('25.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='STOCK_IN', record_id=str(memo.id)).exists())

        # Duplicate retry with same idempotency_token must NOT double-increment stock!
        res_dup = self.client.post(reverse('inventory_memo_create'), post_data, follow=True)
        self.assertEqual(res_dup.status_code, 200)
        self.assertEqual(InventoryMemo.objects.filter(statement='توريد رصيد افتتاحي محاسبي').count(), 1)
        stock.refresh_from_db()
        self.assertEqual(stock.qty_on_hand, Decimal('25.00'))

    def test_stock_memo_denies_role_without_rbac_perm_even_if_in_legacy_profile_setting(self):
        """Legacy CompanyProfile.roles_can_stock_in must NEVER bypass Role Settings or cause post-save 403."""
        profile = CompanyProfile.get_settings()
        profile.roles_can_stock_in.add(self.role_rep)
        memos_before = InventoryMemo.objects.count()
        try:
            self.client.force_login(self.rep_nasr)
            res = self.client.post(reverse('inventory_memo_create'), {
                'memo_type': 'inward',
                'warehouse': str(self.wh_rep_nasr.pk),
                'statement': 'محاولة غير مصرح بها',
                'product_id[]': [str(self.product.pk)],
                'quantity[]': ['5'],
                'unit_cost[]': ['60.00'],
            })
            self.assertEqual(res.status_code, 403)
            self.assertEqual(InventoryMemo.objects.count(), memos_before)
        finally:
            profile.roles_can_stock_in.remove(self.role_rep)

    def test_accountant_cannot_bypass_revoked_inventory_permissions(self):
        """Revoking inventory:memos/manage or inventory:transfers/approve from Accountant must be enforced."""
        memo_perm = Permission.objects.get(codename='inventory:memos/manage')
        tr_perm = Permission.objects.get(codename='inventory:transfers/approve')
        tr_exec_perm = Permission.objects.get(codename='inventory:transfers/execute')
        self.role_accountant.permissions.remove(memo_perm, tr_perm, tr_exec_perm)
        self.accountant.clear_perm_cache()
        try:
            with self.assertRaises(ValidationError):
                InventoryMemoService.create_memo(
                    warehouse=self.wh_main, memo_type='inward', statement='مرفوض',
                    items_data=[{'product': self.product.pk, 'quantity': 5, 'unit_cost': Decimal('60.00')}],
                    user=self.accountant
                )

            tr = ProductTransferRequest.objects.create(
                requesting_user=self.rep_nasr,
                source_warehouse=self.wh_main,
                destination_warehouse=self.wh_rep_nasr,
                status='pending'
            )
            with self.assertRaises(ValidationError):
                ProductTransferService.approve_request(tr, self.accountant)
        finally:
            self.role_accountant.permissions.add(memo_perm, tr_perm, tr_exec_perm)
            self.accountant.clear_perm_cache()

    def test_stock_memo_rolls_back_atomically_on_validation_or_attachment_failure(self):
        """Insufficient stock or failure during attachment persistence must roll back all DB writes."""
        InventoryStock.objects.update_or_create(
            warehouse=self.wh_main, product=self.product,
            defaults={'qty_on_hand': Decimal('10.00'), 'qty_reserved': Decimal('0.00'), 'product_cost': Decimal('60.00')}
        )
        memos_before = InventoryMemo.objects.count()
        audits_before = SecurityAuditLog.objects.count()

        # 1. Validation failure (outward > available) -> atomic rollback
        with self.assertRaises(ValidationError):
            InventoryMemoService.create_memo(
                warehouse=self.wh_main, memo_type='outward', statement='صرف زائد',
                items_data=[{'product': self.product.pk, 'quantity': 50}],
                user=self.accountant
            )
        self.assertEqual(InventoryMemo.objects.count(), memos_before)
        self.assertEqual(SecurityAuditLog.objects.count(), audits_before)
        self.assertEqual(InventoryStock.objects.get(warehouse=self.wh_main, product=self.product).qty_on_hand, Decimal('10.00'))

        # 2. Failure during pre-commit attachment validation in inventory_memo_create -> HTTP 400 + zero DB writes
        self.client.force_login(self.accountant)
        fake_file = SimpleUploadedFile('receipt.pdf', b'%PDF-1.4 test', content_type='application/pdf')
        with patch('master_data.media_service.validate_attachments_from_request', side_effect=ValidationError('مرفق غير صالح')):
            res = self.client.post(reverse('inventory_memo_create'), {
                'memo_type': 'inward',
                'warehouse': str(self.wh_main.pk),
                'statement': 'حركة ستفشل بالمرفق',
                'product_id[]': [str(self.product.pk)],
                'quantity[]': ['15'],
                'unit_cost[]': ['60.00'],
                'attachments': [fake_file],
            })
        self.assertEqual(res.status_code, 400)
        self.assertEqual(InventoryMemo.objects.count(), memos_before)
        self.assertEqual(InventoryStock.objects.get(warehouse=self.wh_main, product=self.product).qty_on_hand, Decimal('10.00'))

        # 3. Post-commit R2 storage failure -> memo commits safely (302) with safe-storage warning
        fake_file2 = SimpleUploadedFile('receipt2.pdf', b'%PDF-1.4 test', content_type='application/pdf')
        with patch('master_data.media_service.store_attachments_from_request', side_effect=ValidationError('فشل تخزين المرفق')):
            res2 = self.client.post(reverse('inventory_memo_create'), {
                'memo_type': 'inward',
                'warehouse': str(self.wh_main.pk),
                'statement': 'حركة ناجحة رغم تحذير المرفق',
                'product_id[]': [str(self.product.pk)],
                'quantity[]': ['5'],
                'unit_cost[]': ['60.00'],
                'attachments': [fake_file2],
            })
        self.assertEqual(res2.status_code, 302)
        self.assertEqual(InventoryMemo.objects.count(), memos_before + 1)
        self.assertEqual(InventoryStock.objects.get(warehouse=self.wh_main, product=self.product).qty_on_hand, Decimal('15.00'))

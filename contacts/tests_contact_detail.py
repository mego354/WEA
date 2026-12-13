from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope
from activities.models import (
    Agreement,
    AgreementType,
    ApprovalAuditLog,
    PlannedVisitDay,
    PlannedVisitItem,
    Visit,
    VisitTemplate,
    VisitTemplateQuestion,
)
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactActivity, ContactTodo
from inventory.models import Warehouse
from master_data.models import Area, ContactFieldSetting
from purchases.models import PurchaseOrder, PurchaseReturnOrder
from sales.models import Collection, CustomerAccount, SalesOrder, SalesOrderItem, SalesReturnOrder
from treasury.models import Vault, VendorAccount, VendorPayment

User = get_user_model()


class ContactDetailComprehensiveTests(TestCase):
    """Comprehensive tests for Contact Detail Overview, Branches DataScope, Visits Tab & API,
    Sales/Purchases/Agreements/Todos, Unified Timeline, Security, and Query Performance."""

    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=StringIO())

        self.cairo = Area.objects.create(code='CD-CAI', name='القاهرة تفصيل', area_type='governorate')
        self.nasr = Area.objects.create(code='CD-NSR', name='مدينة نصر تفصيل', parent=self.cairo, area_type='subarea')
        self.giza = Area.objects.create(code='CD-GIZ', name='الجيزة تفصيل', area_type='governorate')
        self.dokki = Area.objects.create(code='CD-DOK', name='الدقي تفصيل', parent=self.giza, area_type='subarea')

        self.superadmin = User.objects.create_superuser(
            username='sa_cd@wea.com', email='sa_cd@wea.com', password='Password123!'
        )

        # View-only role (contacts:contacts/view only, area scope; NO sales/visits/edit)
        self.view_only_role = Role.objects.create(name='cd_view_only', display_name='عرض فقط', is_active=True)
        self.view_only_role.permissions.set(Permission.objects.filter(codename__in=[
            'module:contacts', 'contacts:contacts/list', 'contacts:contacts/view',
        ]))
        RoleModuleScope.objects.create(role=self.view_only_role, module='contacts', view_scope='area', manage_scope='own')

        self.viewer_cairo = User.objects.create_user(
            username='viewer_cd@wea.com', email='viewer_cd@wea.com', password='Password123!',
            role=self.view_only_role, name='مستخدم عرض فقط',
        )
        self.viewer_cairo.assigned_areas.add(self.cairo)

        # Sales-list-only role (has sales:orders/list, NO sales:orders/view, NO sales:customers/accounting)
        self.sales_list_role = Role.objects.create(name='cd_sales_list', display_name='قائمة مبيعات فقط', is_active=True)
        self.sales_list_role.permissions.set(Permission.objects.filter(codename__in=[
            'module:contacts', 'contacts:contacts/view',
            'module:sales', 'sales:orders/list',
        ]))
        RoleModuleScope.objects.create(role=self.sales_list_role, module='contacts', view_scope='area', manage_scope='own')
        RoleModuleScope.objects.create(role=self.sales_list_role, module='sales', view_scope='area', manage_scope='own')

        self.sales_list_user = User.objects.create_user(
            username='sales_list_cd@wea.com', email='sales_list_cd@wea.com', password='Password123!',
            role=self.sales_list_role, name='مستخدم مبيعات قائمة',
        )
        self.sales_list_user.assigned_areas.add(self.cairo)

        # Rep role (OWN scope on visits)
        self.rep_role = Role.objects.get(name=Role.ROLE_REP)
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='contacts', defaults={'view_scope': 'brick', 'manage_scope': 'own'}
        )
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='activities', defaults={'view_scope': 'own', 'manage_scope': 'own'}
        )
        self.rep_a = User.objects.create_user(
            username='rep_a_cd@wea.com', email='rep_a_cd@wea.com', password='Password123!',
            role=self.rep_role, name='مندوب أ',
        )
        self.rep_a.assigned_areas.add(self.nasr)

        self.rep_b = User.objects.create_user(
            username='rep_b_cd@wea.com', email='rep_b_cd@wea.com', password='Password123!',
            role=self.rep_role, name='مندوب ب',
        )
        self.rep_b.assigned_areas.add(self.nasr)

        # UDF setting
        self.udf_field = ContactFieldSetting.objects.create(
            field_key='chain_tier',
            display_name='فئة السلسلة',
            field_type='text',
            is_active=True,
            order=1,
        )

        # Main contact (both customer & supplier)
        self.contact = Contact.objects.create(
            name='مجموعة صيدليات الشفاء',
            is_customer=True,
            is_supplier=True,
            status='customer',
            area=self.cairo,
            brick=self.nasr,
            contact_person='د. أحمد محمود',
            tax_card='TC-9988',
            commercial_registry='CR-4455',
            credit_limit=Decimal('10000.00'),
            credit_period_days=30,
            custom_values={'chain_tier': 'VIP-A'},
            created_by=self.superadmin,
        )
        # In-scope Cairo branch & Out-of-scope Giza branch
        self.branch_cairo = Contact.objects.create(
            name='فرع مدينة نصر', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, parent_org=self.contact, created_by=self.superadmin,
        )
        self.branch_giza = Contact.objects.create(
            name='فرع الدقي السري', is_customer=True, status='customer',
            area=self.giza, brick=self.dokki, parent_org=self.contact, created_by=self.superadmin,
        )

        self.cust_acc, _ = CustomerAccount.objects.get_or_create(
            customer=self.contact,
            defaults={'current_balance': Decimal('4250.00'), 'due_this_month_balance': Decimal('1500.00')},
        )
        self.cust_acc.current_balance = Decimal('4250.00')
        self.cust_acc.due_this_month_balance = Decimal('1500.00')
        self.cust_acc.save()

        self.vend_acc, _ = VendorAccount.objects.get_or_create(
            supplier=self.contact,
            defaults={'current_balance': Decimal('3100.00')},
        )
        self.vend_acc.current_balance = Decimal('3100.00')
        self.vend_acc.save()

        self.tpl = VisitTemplate.objects.create(name='CD Tpl', display_name_ar='قالب تفصيل', active=True)
        self.q_outcome = VisitTemplateQuestion.objects.create(
            template=self.tpl,
            text_ar='نتيجة الزيارة',
            question_type='single_choice',
            options=[
                {'value': 'successful', 'text_ar': 'زيارة ناجحة'},
                {'value': 'unsuccessful', 'text_ar': 'زيارة غير ناجحة'},
            ],
            system_key='visit_outcome',
            order=1,
        )
        self.q_note = VisitTemplateQuestion.objects.create(
            template=self.tpl,
            text_ar='ملاحظات المندوب',
            question_type='textarea',
            order=2,
        )

    def test_overview_completeness_udf_updated_at_no_partners_and_security_isolation(self):
        # 1. SuperAdmin sees complete profile, UDF, both branches, financial balance, accurate updated_at, no Partners placeholder
        self.client.force_login(self.superadmin)
        resp = self.client.get(reverse('contact_detail', args=[self.contact.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'د. أحمد محمود')
        self.assertContains(resp, 'TC-9988')
        self.assertContains(resp, 'CR-4455')
        self.assertContains(resp, 'فئة السلسلة')
        self.assertContains(resp, 'VIP-A')
        self.assertContains(resp, 'آخر تحديث')
        self.assertNotContains(resp, 'تم التعديل بواسطة')
        self.assertNotContains(resp, 'id="sec-partners"')
        self.assertContains(resp, 'فرع مدينة نصر')
        self.assertContains(resp, 'فرع الدقي السري')
        self.assertContains(resp, 'المديونية الحالية')
        self.assertEqual(resp.context['kpis']['customer_balance']['current_balance'], Decimal('4250.00'))

        # 2. View-only Cairo user: NO Giza branch, NO financial balance, NO edit/comment/attachment/todo forms
        self.client.force_login(self.viewer_cairo)
        r_view = self.client.get(reverse('contact_detail', args=[self.contact.id]))
        self.assertEqual(r_view.status_code, 200)
        self.assertContains(r_view, 'فرع مدينة نصر')
        self.assertNotContains(r_view, 'فرع الدقي السري')
        self.assertIsNone(r_view.context['customer_account'])
        self.assertIsNone(r_view.context['kpis']['customer_balance'])
        self.assertNotContains(r_view, 'المديونية الحالية')
        self.assertNotContains(r_view, reverse('contact_add_comment', args=[self.contact.id]))
        self.assertNotContains(r_view, '?tab=sales')
        self.assertNotContains(r_view, '?tab=visits')

        # Direct POST mutations denied for view-only user
        self.assertEqual(
            self.client.post(reverse('contact_add_comment', args=[self.contact.id]), {'comment': 'x'}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('contact_create_todo', args=[self.contact.id]), {'title': 'x'}).status_code,
            403,
        )

    def test_visits_tab_outcomes_answers_modal_planned_visits_api_and_datascope(self):
        today = timezone.localdate()
        v_ok = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.rep_a, date=today,
            status='finished', approval_status='approved', outcome_eligibility='counted',
            questionnaire_answers={str(self.q_outcome.id): 'successful', str(self.q_note.id): 'تم عرض الصنف الجديد'},
        )
        v_fail = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.rep_a, date=today - timedelta(days=1),
            status='finished', approval_status='pending', outcome_eligibility='unsuccessful',
            approval_notes='الطبيب غير متواجد',
        )
        v_unknown = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.rep_b, date=today - timedelta(days=2),
            status='finished', approval_status='approved', outcome_eligibility='unknown',
        )
        v_planned = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.rep_a, date=today + timedelta(days=1),
            status='planned', approval_status='pending', outcome_eligibility='unknown',
        )
        pday = PlannedVisitDay.objects.create(assignee=self.rep_a, date=today + timedelta(days=2), created_by=self.superadmin)
        PlannedVisitItem.objects.create(plan_day=pday, order=1, contact=self.contact, template=self.tpl)

        # SuperAdmin sees all 4 visits with exact Decision 3 outcomes, notes, modal data, and planned visit
        self.client.force_login(self.superadmin)
        resp = self.client.get(reverse('contact_detail', args=[self.contact.id]) + '?tab=visits')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'ناجحة')
        self.assertContains(resp, 'غير ناجحة')
        self.assertContains(resp, 'مكتملة')
        self.assertContains(resp, 'تم عرض الصنف الجديد')
        self.assertContains(resp, 'الطبيب غير متواجد')
        self.assertContains(resp, f'visit-answers-data-{v_ok.pk}')
        self.assertContains(resp, reverse('visit_detail', args=[v_ok.pk]))
        self.assertContains(resp, 'زيارات مخططة قادمة')
        # Never expose raw JSON
        self.assertNotContains(resp, f'"{self.q_outcome.id}":')

        # Filter by outcome=counted
        r_flt = self.client.get(reverse('contact_detail', args=[self.contact.id]) + '?tab=visits&v_outcome=counted')
        self.assertEqual([v.pk for v in r_flt.context['visits_page']], [v_ok.pk])

        # OWN DataScope on visits API: rep_a sees only own 3 visits, never rep_b's visit
        self.client.force_login(self.rep_a)
        r_api = self.client.get(reverse('contact_visits_api', args=[self.contact.id]))
        self.assertEqual(r_api.status_code, 200)
        api_ids = {row['id'] for row in r_api.json()['visits']}
        self.assertEqual(api_ids, {v_ok.pk, v_fail.pk, v_planned.pk})
        self.assertNotIn(v_unknown.pk, api_ids)

        # View-only user lacking activities:visits/list gets 403 on visits API
        self.client.force_login(self.viewer_cairo)
        self.assertEqual(
            self.client.get(reverse('contact_visits_api', args=[self.contact.id])).status_code,
            403,
        )

    def test_sales_purchases_agreements_todos_and_unified_timeline_with_permissions(self):
        cat = ProductCategory.objects.create(name='مكملات', code='CAT-SUP-1')
        prod = Product.objects.create(name='أوميجا بلس', sku_code='OMG-1', category=cat, retail_price=Decimal('100.00'))
        wh = Warehouse.objects.create(name='مخزن رئيسي', code='WH-CD-1', area=self.cairo)
        vault = Vault.objects.create(name='خزنة رئيسية', current_balance=Decimal('50000.00'))
        today = timezone.localdate()

        so = SalesOrder.objects.create(
            customer=self.contact, source_warehouse=wh, order_date=today, status='invoiced',
            grand_total=Decimal('500.00'), created_by=self.superadmin,
        )
        SalesOrderItem.objects.create(
            order=so, product=prod, quantity=5, unit_price=Decimal('100.00'),
        )
        sr = SalesReturnOrder.objects.create(
            customer=self.contact, sales_order=so, target_warehouse=wh, order_date=today, status='approved',
            grand_total=Decimal('100.00'), created_by=self.superadmin,
        )
        col_linked = Collection.objects.create(
            customer=self.contact, sales_order=so, vault=vault, amount=Decimal('200.00'),
            collection_date=today, payment_method='cash', created_by=self.superadmin,
        )
        col_free = Collection.objects.create(
            customer=self.contact, sales_order=None, vault=vault, amount=Decimal('50.00'),
            collection_date=today, payment_method='cash', created_by=self.superadmin,
        )

        po = PurchaseOrder.objects.create(
            supplier=self.contact, target_warehouse=wh, order_date=today, status='received',
            grand_total=Decimal('800.00'), created_by=self.superadmin,
        )
        pr = PurchaseReturnOrder.objects.create(
            supplier=self.contact, purchase_order=po, warehouse=wh, order_date=today, status='approved',
            grand_total=Decimal('150.00'), created_by=self.superadmin,
        )
        vp_linked = VendorPayment.objects.create(
            supplier=self.contact, purchase_order=po, vault=vault, amount=Decimal('300.00'),
            payment_date=today, created_by=self.superadmin,
        )
        vp_free = VendorPayment.objects.create(
            supplier=self.contact, purchase_order=None, vault=vault, amount=Decimal('75.00'),
            payment_date=today, created_by=self.superadmin,
        )

        ag_type = AgreementType.objects.create(name='Cash', display_name_ar='نقدي')
        ag = Agreement.objects.create(
            serial_num=9001, title='اتفاقية دعم صيدلية', type=ag_type, amount=Decimal('1200.00'),
            status='new', customer=self.contact, date=today, created_by=self.superadmin,
        )

        v = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.rep_a, date=today,
            status='finished', approval_status='approved', outcome_eligibility='counted',
        )
        ApprovalAuditLog.objects.create(
            record_type='visit', visit=v, action='created', actor=self.rep_a,
        )
        ApprovalAuditLog.objects.create(
            record_type='visit', visit=v, action='approved', actor=self.superadmin,
        )

        # 1. Sales tab shows orders, remaining, products purchased, returns, collections
        self.client.force_login(self.superadmin)
        r_sales = self.client.get(reverse('contact_detail', args=[self.contact.id]) + '?tab=sales')
        self.assertEqual(r_sales.status_code, 200)
        self.assertContains(r_sales, reverse('sales_order_detail', args=[so.id]))
        self.assertContains(r_sales, reverse('sales_return_order_detail', args=[sr.id]))
        self.assertContains(r_sales, 'أوميجا بلس')
        self.assertContains(r_sales, f'سند #{col_linked.serial_num}')
        self.assertContains(r_sales, f'search={col_free.serial_num}')

        # 2. Purchases tab shows POs, returns, vendor payments
        r_purch = self.client.get(reverse('contact_detail', args=[self.contact.id]) + '?tab=purchases')
        self.assertEqual(r_purch.status_code, 200)
        self.assertContains(r_purch, reverse('purchase_order_detail', args=[po.id]))
        self.assertContains(r_purch, reverse('purchase_return_order_detail', args=[pr.id]))
        self.assertContains(r_purch, f'دفعة #{vp_linked.serial_num}')
        self.assertContains(r_purch, f'search={vp_free.serial_num}')

        # 3. Activities tab shows real agreements linking to agreement_detail
        r_act = self.client.get(reverse('contact_detail', args=[self.contact.id]) + '?tab=activities')
        self.assertEqual(r_act.status_code, 200)
        self.assertContains(r_act, 'اتفاقية دعم صيدلية')
        self.assertContains(r_act, reverse('agreement_detail', args=[ag.id]))

        # 4. Todo with due_date
        r_todo = self.client.post(
            reverse('contact_create_todo', args=[self.contact.id]),
            {'title': 'متابعة التحصيل', 'due_date': '2026-12-25'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_todo.status_code, 200)
        self.assertEqual(r_todo.json()['todo']['due_date'], '25/12/2026')
        self.assertTrue(ContactTodo.objects.filter(contact=self.contact, title='متابعة التحصيل', due_date=date(2026, 12, 25)).exists())

        # 5. Unified Timeline JSON: includes all modules, skips duplicate ApprovalAuditLog(created), enforces Decision 2 links
        r_tl = self.client.get(reverse('contact_timeline_events', args=[self.contact.id]) + '?per_page=50')
        self.assertEqual(r_tl.status_code, 200)
        events = r_tl.json()['events']
        keys = {e['event_key'] for e in events}
        self.assertIn(f'visit:{v.pk}', keys)
        self.assertIn(f'agreement:{ag.pk}', keys)
        self.assertIn(f'sales_order:{so.pk}', keys)
        self.assertIn(f'sales_return:{sr.pk}', keys)
        self.assertIn(f'collection:{col_linked.pk}', keys)
        self.assertIn(f'collection:{col_free.pk}', keys)
        self.assertIn(f'purchase_order:{po.pk}', keys)
        self.assertIn(f'purchase_return:{pr.pk}', keys)
        self.assertIn(f'vendor_payment:{vp_linked.pk}', keys)
        self.assertIn(f'vendor_payment:{vp_free.pk}', keys)
        # Only 1 visit approval event ('approved'), NOT 'created'
        visit_app_events = [e for e in events if e['event_key'].startswith('visit_approval:')]
        self.assertEqual(len(visit_app_events), 1)
        # Decision 2 URLs verified
        ev_by_key = {e['event_key']: e for e in events}
        self.assertEqual(ev_by_key[f'collection:{col_linked.pk}']['url'], reverse('sales_order_detail', args=[so.id]))
        self.assertIn(f'search={col_free.serial_num}', ev_by_key[f'collection:{col_free.pk}']['url'])
        self.assertEqual(ev_by_key[f'vendor_payment:{vp_linked.pk}']['url'], reverse('purchase_order_detail', args=[po.id]))
        self.assertIn(f'search={vp_free.serial_num}', ev_by_key[f'vendor_payment:{vp_free.pk}']['url'])

        # 6. Timeline permission isolation: sales_list_user sees sales_order WITHOUT detail URL, and ZERO visits/purchases/collections
        self.client.force_login(self.sales_list_user)
        r_tl_lim = self.client.get(reverse('contact_timeline_events', args=[self.contact.id]) + '?per_page=50')
        self.assertEqual(r_tl_lim.status_code, 200)
        lim_events = r_tl_lim.json()['events']
        lim_by_key = {e['event_key']: e for e in lim_events}
        self.assertIn(f'sales_order:{so.pk}', lim_by_key)
        self.assertEqual(lim_by_key[f'sales_order:{so.pk}']['url'], '')  # No sales:orders/view!
        self.assertNotIn(f'visit:{v.pk}', lim_by_key)
        self.assertNotIn(f'collection:{col_linked.pk}', lim_by_key)
        self.assertNotIn(f'purchase_order:{po.pk}', lim_by_key)

    def test_visits_tab_and_overview_bounded_query_count_with_25_visits(self):
        today = timezone.localdate()
        Visit.objects.bulk_create([
            Visit(
                serial_num=88000 + i,
                contact=self.contact,
                template=self.tpl,
                owner=self.rep_a,
                date=today - timedelta(days=i),
                status='finished',
                approval_status='approved',
                outcome_eligibility='counted',
                questionnaire_answers={str(self.q_outcome.id): 'successful', str(self.q_note.id): f'ملاحظة {i}'},
            )
            for i in range(25)
        ])

        self.client.force_login(self.superadmin)
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx_ov:
            r_ov = self.client.get(reverse('contact_detail', args=[self.contact.id]))
        self.assertEqual(r_ov.status_code, 200)
        self.assertLessEqual(len(ctx_ov), 45)

        with CaptureQueriesContext(connection) as ctx_v25:
            r_v = self.client.get(reverse('contact_detail', args=[self.contact.id]) + '?tab=visits')
        self.assertEqual(r_v.status_code, 200)
        self.assertEqual(len(r_v.context['visits_page'].object_list), 15)

        # Double to 50 visits -> query count on Visits tab must stay identical (strict O(1) scaling!)
        Visit.objects.bulk_create([
            Visit(
                serial_num=89000 + i,
                contact=self.contact,
                template=self.tpl,
                owner=self.rep_a,
                date=today - timedelta(days=30 + i),
                status='finished',
                approval_status='approved',
                outcome_eligibility='counted',
                questionnaire_answers={str(self.q_outcome.id): 'successful', str(self.q_note.id): f'ملاحظة إضافية {i}'},
            )
            for i in range(25)
        ])
        with CaptureQueriesContext(connection) as ctx_v50:
            r_v2 = self.client.get(reverse('contact_detail', args=[self.contact.id]) + '?tab=visits')
        self.assertEqual(r_v2.status_code, 200)
        self.assertEqual(len(ctx_v50), len(ctx_v25))

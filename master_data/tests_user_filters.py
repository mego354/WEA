"""
Comprehensive tests for Phase 2 Scoped Creator (`المنشئ`) & Responsible-User (`المسؤول`)
filters across:
  - contacts/ (contacts_list, contacts_export)
  - visits/ (visits_list, visits_export)
  - sales/ (sales_orders_list, sales_orders_export)
  - sales/returns/ (sales_return_orders_list, sales_return_orders_export)
  - sales/collections/ (collections_list, collections_export)
  - sales/api/search/customers/ (sales_customers_search_api dynamic narrowing)
"""
from decimal import Decimal
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User, RoleModuleScope
from activities.models import Visit, VisitTemplate
from contacts.models import Contact
from inventory.models import Warehouse
from master_data.models import Area
from sales.models import SalesOrder, SalesReturnOrder, Collection
from treasury.models import Vault


class ScopedUserFiltersComprehensiveTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Geography: Cairo (Nasr City, Maadi) and Giza (Dokki)
        self.cairo = Area.objects.create(name='القاهرة اختبار', code='CAI-UF')
        self.nasr = Area.objects.create(name='مدينة نصر اختبار', code='NCR-UF', parent=self.cairo)
        self.maadi = Area.objects.create(name='المعادي اختبار', code='MAD-UF', parent=self.cairo)

        self.giza = Area.objects.create(name='الجيزة اختبار', code='GIZ-UF')
        self.dokki = Area.objects.create(name='الدقي اختبار', code='DOK-UF', parent=self.giza)

        # Roles (migrated/seeded)
        self.super_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True},
        )
        self.mgr_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير', 'is_area_manager': True, 'is_sales_team': True, 'is_system': True, 'is_active': True},
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_sales_team': True, 'is_system': True, 'is_active': True},
        )

        # Users
        self.super_user = User.objects.create_superuser(
            username='uf_super@wea.com', email='uf_super@wea.com', password='Password123!',
            name='مدير أعلى', role=self.super_role,
        )
        self.cairo_mgr = User.objects.create_user(
            username='uf_cairo_mgr@wea.com', email='uf_cairo_mgr@wea.com', password='Password123!',
            name='مدير القاهرة', role=self.mgr_role,
        )
        self.cairo_mgr.assigned_areas.add(self.cairo)

        self.giza_mgr = User.objects.create_user(
            username='uf_giza_mgr@wea.com', email='uf_giza_mgr@wea.com', password='Password123!',
            name='مدير الجيزة', role=self.mgr_role,
        )
        self.giza_mgr.assigned_areas.add(self.giza)

        self.nasr_rep = User.objects.create_user(
            username='uf_nasr_rep@wea.com', email='uf_nasr_rep@wea.com', password='Password123!',
            name='مندوب مدينة نصر', role=self.rep_role,
        )
        self.nasr_rep.assigned_areas.add(self.nasr)

        self.maadi_rep = User.objects.create_user(
            username='uf_maadi_rep@wea.com', email='uf_maadi_rep@wea.com', password='Password123!',
            name='مندوب المعادي', role=self.rep_role,
        )
        self.maadi_rep.assigned_areas.add(self.maadi)

        self.dokki_rep = User.objects.create_user(
            username='uf_dokki_rep@wea.com', email='uf_dokki_rep@wea.com', password='Password123!',
            name='مندوب الدقي', role=self.rep_role,
        )
        self.dokki_rep.assigned_areas.add(self.dokki)

        # Contacts (note: c_nasr_null simulates historical imported contact with created_by=NULL and no assigned_team)
        self.c_nasr = Contact.objects.create(
            name='صيدلية نصر 1', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, created_by=self.nasr_rep,
        )
        self.c_nasr_null = Contact.objects.create(
            name='صيدلية نصر تاريخية', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, created_by=None,
        )
        self.c_maadi = Contact.objects.create(
            name='صيدلية معادي 1', is_customer=True, status='customer',
            area=self.cairo, brick=self.maadi, created_by=self.maadi_rep,
        )
        self.c_dokki = Contact.objects.create(
            name='صيدلية دقي 1', is_customer=True, status='customer',
            area=self.giza, brick=self.dokki, created_by=self.dokki_rep,
        )

        # Warehouse & Vault
        self.wh = Warehouse.objects.create(name='مخزن اختبار', code='WH-UF', area=self.cairo, is_active=True)
        self.vault = Vault.objects.create(name='خزنة اختبار', area=self.cairo, is_active=True)

        # Visits (including one where created_by != owner to verify B1 owner_id compatibility)
        self.tpl = VisitTemplate.objects.create(name='UF Template', display_name_ar='قالب اختبار', active=True)
        today = timezone.localdate()
        self.v_nasr = Visit.objects.create(
            contact=self.c_nasr, template=self.tpl, owner=self.nasr_rep, created_by=self.cairo_mgr,
            date=today, status='finished', approval_status='approved', is_planned=True,
        )
        self.v_maadi = Visit.objects.create(
            contact=self.c_maadi, template=self.tpl, owner=self.maadi_rep, created_by=self.maadi_rep,
            date=today, status='finished', approval_status='approved', is_planned=False,
        )
        self.v_dokki = Visit.objects.create(
            contact=self.c_dokki, template=self.tpl, owner=self.dokki_rep, created_by=self.dokki_rep,
            date=today, status='finished', approval_status='approved', is_planned=False,
        )

        # Sales Orders (including historical created_by=NULL)
        self.so_nasr = SalesOrder.objects.create(
            serial_num=91001, order_number='SO-UF-1', customer=self.c_nasr, source_warehouse=self.wh,
            order_date=today, status='invoiced', grand_total=Decimal('1000.00'), created_by=self.nasr_rep,
        )
        self.so_nasr_null = SalesOrder.objects.create(
            serial_num=91002, order_number='SO-UF-NULL', customer=self.c_nasr_null, source_warehouse=self.wh,
            order_date=today, status='invoiced', grand_total=Decimal('500.00'), created_by=None,
        )
        self.so_maadi = SalesOrder.objects.create(
            serial_num=91003, order_number='SO-UF-2', customer=self.c_maadi, source_warehouse=self.wh,
            order_date=today, status='invoiced', grand_total=Decimal('2000.00'), created_by=self.maadi_rep,
        )
        self.so_dokki = SalesOrder.objects.create(
            serial_num=91004, order_number='SO-UF-3', customer=self.c_dokki, source_warehouse=self.wh,
            order_date=today, status='invoiced', grand_total=Decimal('3000.00'), created_by=self.dokki_rep,
        )

        # Sales Returns
        self.sr_nasr = SalesReturnOrder.objects.create(
            serial_num=92001, order_number='SR-UF-1', sales_order=self.so_nasr, customer=self.c_nasr,
            target_warehouse=self.wh, order_date=today, status='settled', grand_total=Decimal('100.00'),
            created_by=self.nasr_rep,
        )
        self.sr_maadi = SalesReturnOrder.objects.create(
            serial_num=92002, order_number='SR-UF-2', sales_order=self.so_maadi, customer=self.c_maadi,
            target_warehouse=self.wh, order_date=today, status='settled', grand_total=Decimal('200.00'),
            created_by=self.maadi_rep,
        )
        self.sr_dokki = SalesReturnOrder.objects.create(
            serial_num=92003, order_number='SR-UF-3', sales_order=self.so_dokki, customer=self.c_dokki,
            target_warehouse=self.wh, order_date=today, status='settled', grand_total=Decimal('300.00'),
            created_by=self.dokki_rep,
        )

        # Collections (account-level, sales_order=None)
        self.col_nasr = Collection.objects.create(
            serial_num=93001, customer=self.c_nasr, vault=self.vault, amount=Decimal('400.00'),
            collection_date=today, created_by=self.nasr_rep,
        )
        self.col_nasr_null = Collection.objects.create(
            serial_num=93002, customer=self.c_nasr_null, vault=self.vault, amount=Decimal('250.00'),
            collection_date=today, created_by=None,
        )
        self.col_maadi = Collection.objects.create(
            serial_num=93003, customer=self.c_maadi, vault=self.vault, amount=Decimal('600.00'),
            collection_date=today, created_by=self.maadi_rep,
        )
        self.col_dokki = Collection.objects.create(
            serial_num=93004, customer=self.c_dokki, vault=self.vault, amount=Decimal('800.00'),
            collection_date=today, created_by=self.dokki_rep,
        )

    # ------------------------------------------------------------------
    # 1. CONTACTS
    # ------------------------------------------------------------------
    def test_contacts_creator_and_scope_based_responsible_filters(self):
        self.client.force_login(self.super_user)

        # Creator filter: nasr_rep -> only c_nasr (excludes c_nasr_null with created_by=NULL)
        resp = self.client.get(reverse('contacts_list'), {'created_by': [self.nasr_rep.id]})
        self.assertEqual(resp.status_code, 200)
        ids = {c.id for c in resp.context['contacts']}
        self.assertEqual(ids, {self.c_nasr.id})

        # Responsible-user filter: nasr_rep (BRICK scope) -> BOTH c_nasr AND c_nasr_null (even though created_by=NULL & no assigned_team)
        resp = self.client.get(reverse('contacts_list'), {'responsible_user': [self.nasr_rep.id]})
        self.assertEqual(resp.status_code, 200)
        ids = {c.id for c in resp.context['contacts']}
        self.assertEqual(ids, {self.c_nasr.id, self.c_nasr_null.id})

        # Legacy ?user_id= compatibility still works with scope-based logic
        resp_legacy = self.client.get(reverse('contacts_list'), {'user_id': self.nasr_rep.id})
        self.assertEqual({c.id for c in resp_legacy.context['contacts']}, {self.c_nasr.id, self.c_nasr_null.id})

        # Multi-select responsible_user union: nasr_rep + maadi_rep -> Nasr + Maadi (not Dokki)
        resp_multi = self.client.get(reverse('contacts_list'), {'responsible_user': [self.nasr_rep.id, self.maadi_rep.id]})
        self.assertEqual({c.id for c in resp_multi.context['contacts']}, {self.c_nasr.id, self.c_nasr_null.id, self.c_maadi.id})

    def test_contacts_outer_scope_and_export_security(self):
        # Cairo Manager cannot probe Giza Rep in contacts_list or contacts_export
        self.client.force_login(self.cairo_mgr)
        resp = self.client.get(reverse('contacts_list'), {'responsible_user': [self.dokki_rep.id]})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context['contacts']), 0)

        # Selecting SuperAdmin (if forged) cannot expand Cairo Manager beyond Cairo
        resp_super_probe = self.client.get(reverse('contacts_list'), {'responsible_user': [self.super_user.id]})
        self.assertEqual(len(resp_super_probe.context['contacts']), 0)

        # Export must also fail closed on unauthorized user_id
        exp_resp = self.client.get(reverse('contacts_export'), {'user_id': self.dokki_rep.id})
        self.assertEqual(exp_resp.status_code, 200)
        self.assertIn('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', exp_resp['Content-Type'])

    # ------------------------------------------------------------------
    # 2. VISITS
    # ------------------------------------------------------------------
    def test_visits_renamed_owner_and_new_responsible_filters(self):
        self.client.force_login(self.super_user)

        # Renamed 'المنشئ' (?owner=) preserves Visit.owner_id filtering (v_nasr has owner=nasr_rep, created_by=cairo_mgr)
        resp_owner = self.client.get(reverse('visits_list'), {'owner': [self.nasr_rep.id]})
        self.assertEqual(resp_owner.status_code, 200)
        self.assertEqual({v.id for v in resp_owner.context['visits']}, {self.v_nasr.id})
        self.assertContains(resp_owner, 'المنشئ')
        self.assertContains(resp_owner, 'المسؤول')

        # Non-rep manager (is_rep=False) is excluded from responsible_user filter
        resp_mgr = self.client.get(reverse('visits_list'), {'responsible_user': [self.cairo_mgr.id]})
        self.assertEqual(len(resp_mgr.context['visits']), 0)

        # Multi-select responsible_user union: nasr_rep + dokki_rep
        resp_union = self.client.get(reverse('visits_list'), {'responsible_user': [self.nasr_rep.id, self.dokki_rep.id]})
        self.assertEqual({v.id for v in resp_union.context['visits']}, {self.v_nasr.id, self.v_dokki.id})

        # Combined: owner=nasr_rep AND responsible_user=maadi_rep -> empty intersection
        resp_both = self.client.get(reverse('visits_list'), {'owner': [self.nasr_rep.id], 'responsible_user': [self.maadi_rep.id]})
        self.assertEqual(len(resp_both.context['visits']), 0)

        # Manager cannot bypass outer boundary by passing dokki_rep
        self.client.force_login(self.cairo_mgr)
        resp_forged = self.client.get(reverse('visits_list'), {'responsible_user': [self.dokki_rep.id]})
        self.assertEqual(len(resp_forged.context['visits']), 0)

    def test_visits_list_hides_unstarted_and_cancelled_by_default_with_toggle(self):
        today = timezone.localdate()
        v_planned = Visit.objects.create(
            contact=self.c_nasr, template=self.tpl, owner=self.nasr_rep, created_by=self.nasr_rep,
            date=today, status='planned', approval_status='approved', is_planned=True,
        )
        v_cancelled = Visit.objects.create(
            contact=self.c_nasr, template=self.tpl, owner=self.nasr_rep, created_by=self.nasr_rep,
            date=today, status='cancelled', approval_status='approved', is_planned=False,
        )
        v_started = Visit.objects.create(
            contact=self.c_maadi, template=self.tpl, owner=self.maadi_rep, created_by=self.maadi_rep,
            date=today, status='started', approval_status='approved', is_planned=True,
        )

        self.client.force_login(self.super_user)
        # Default: only 'started' and 'finished' shown (excludes 'planned' and 'cancelled')
        resp_default = self.client.get(reverse('visits_list'))
        default_ids = {v.id for v in resp_default.context['visits']}
        self.assertIn(v_started.id, default_ids)
        self.assertIn(self.v_nasr.id, default_ids)
        self.assertNotIn(v_planned.id, default_ids)
        self.assertNotIn(v_cancelled.id, default_ids)

        # Toggle show_other_statuses=yes: shows planned and cancelled too
        resp_all = self.client.get(reverse('visits_list'), {'show_other_statuses': 'yes'})
        all_ids = {v.id for v in resp_all.context['visits']}
        self.assertIn(v_planned.id, all_ids)
        self.assertIn(v_cancelled.id, all_ids)
        self.assertIn(v_started.id, all_ids)

        # Explicit status=planned works even without show_other_statuses=yes
        resp_explicit = self.client.get(reverse('visits_list'), {'status': ['planned']})
        self.assertEqual({v.id for v in resp_explicit.context['visits']}, {v_planned.id})

    # ------------------------------------------------------------------
    # 3. SALES ORDERS, RETURNS, COLLECTIONS & CUSTOMER SEARCH API
    # ------------------------------------------------------------------
    def test_sales_orders_creator_responsible_and_column_label(self):
        self.client.force_login(self.super_user)

        # Column header standardized to 'المنشئ'
        resp_all = self.client.get(reverse('sales_orders_list'))
        self.assertContains(resp_all, 'data-col="created_by"')
        self.assertContains(resp_all, 'المنشئ')

        # Creator filter: nasr_rep -> only so_nasr (excludes so_nasr_null with created_by=NULL)
        resp_cr = self.client.get(reverse('sales_orders_list'), {'created_by': [self.nasr_rep.id]})
        self.assertEqual({o.id for o in resp_cr.context['orders']}, {self.so_nasr.id})

        # Non-rep manager (is_rep=False) is excluded from responsible_user filter
        resp_mgr = self.client.get(reverse('sales_orders_list'), {'responsible_user': [self.cairo_mgr.id]})
        self.assertEqual(len(resp_mgr.context['orders']), 0)

        # Multi-select responsible_user union: nasr_rep (OWN) + maadi_rep (OWN)
        resp_union = self.client.get(reverse('sales_orders_list'), {'responsible_user': [self.nasr_rep.id, self.maadi_rep.id]})
        self.assertEqual({o.id for o in resp_union.context['orders']}, {self.so_nasr.id, self.so_maadi.id})

        # Export returns valid xlsx
        exp = self.client.get(reverse('sales_orders_export'), {'responsible_user': [self.cairo_mgr.id]})
        self.assertEqual(exp.status_code, 200)

    def test_sales_returns_creator_and_responsible_filters(self):
        self.client.force_login(self.super_user)

        resp_cr = self.client.get(reverse('sales_return_orders_list'), {'created_by': [self.maadi_rep.id]})
        self.assertEqual({r.id for r in resp_cr.context['returns']}, {self.sr_maadi.id})

        # Non-rep manager (is_rep=False) is excluded from responsible_user filter; rep union returns Nasr + Maadi
        resp_mgr = self.client.get(reverse('sales_return_orders_list'), {'responsible_user': [self.cairo_mgr.id]})
        self.assertEqual(len(resp_mgr.context['returns']), 0)
        resp_reps = self.client.get(reverse('sales_return_orders_list'), {'responsible_user': [self.nasr_rep.id, self.maadi_rep.id]})
        self.assertEqual({r.id for r in resp_reps.context['returns']}, {self.sr_nasr.id, self.sr_maadi.id})

        # Manager cross-area tampering fails closed
        self.client.force_login(self.cairo_mgr)
        resp_tamper = self.client.get(reverse('sales_return_orders_list'), {'responsible_user': [self.dokki_rep.id]})
        self.assertEqual(len(resp_tamper.context['returns']), 0)

        exp = self.client.get(reverse('sales_return_orders_export'), {'responsible_user': [self.nasr_rep.id]})
        self.assertEqual(exp.status_code, 200)

    def test_collections_creator_and_responsible_filters(self):
        self.client.force_login(self.super_user)

        resp_cr = self.client.get(reverse('collections_list'), {'created_by': [self.nasr_rep.id]})
        self.assertEqual({c.id for c in resp_cr.context['collections']}, {self.col_nasr.id})

        # Non-rep manager (is_rep=False) is excluded from responsible_user filter; rep union returns Nasr + Maadi
        resp_mgr = self.client.get(reverse('collections_list'), {'responsible_user': [self.cairo_mgr.id]})
        self.assertEqual(len(resp_mgr.context['collections']), 0)
        resp_reps = self.client.get(reverse('collections_list'), {'responsible_user': [self.nasr_rep.id, self.maadi_rep.id]})
        self.assertEqual({c.id for c in resp_reps.context['collections']}, {self.col_nasr.id, self.col_maadi.id})

        exp = self.client.get(reverse('collections_export'), {'responsible_user': [self.cairo_mgr.id]})
        self.assertEqual(exp.status_code, 200)

    def test_sales_customers_search_api_dynamic_narrowing_and_security(self):
        # Superadmin narrowing by nasr_rep -> only Nasr City customers
        self.client.force_login(self.super_user)
        resp = self.client.get(reverse('sales_customers_search_api'), {'responsible_user': [self.nasr_rep.id]})
        self.assertEqual(resp.status_code, 200)
        ids = {item['id'] for item in resp.json()['results']}
        self.assertEqual(ids, {self.c_nasr.id, self.c_nasr_null.id})

        # Multi-select union: nasr_rep + maadi_rep -> Nasr + Maadi (not Dokki)
        resp_u = self.client.get(reverse('sales_customers_search_api'), {'responsible_user': [self.nasr_rep.id, self.maadi_rep.id]})
        ids_u = {item['id'] for item in resp_u.json()['results']}
        self.assertEqual(ids_u, {self.c_nasr.id, self.c_nasr_null.id, self.c_maadi.id})

        # Cairo Manager probing dokki_rep -> fail closed (empty results)
        self.client.force_login(self.cairo_mgr)
        resp_forged = self.client.get(reverse('sales_customers_search_api'), {'responsible_user': [self.dokki_rep.id]})
        self.assertEqual(resp_forged.status_code, 200)
        self.assertEqual(resp_forged.json()['results'], [])

    def test_dynamic_role_module_scope_change_reflected_immediately(self):
        # Change rep_role's sales view_scope from OWN -> BRICK in Role Settings
        rms, _ = RoleModuleScope.objects.get_or_create(role=self.rep_role, module='sales')
        rms.view_scope = 'brick'
        rms.save()

        self.client.force_login(self.super_user)
        # Now selecting nasr_rep in sales responsible_user includes so_nasr_null (in Nasr brick, created_by=NULL)
        resp = self.client.get(reverse('sales_orders_list'), {'responsible_user': [self.nasr_rep.id]})
        self.assertEqual({o.id for o in resp.context['orders']}, {self.so_nasr.id, self.so_nasr_null.id})

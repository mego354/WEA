"""
Tests for centralized Brick-based Contact Responsibility Resolver
(`contacts/responsibility_service.py`), Contacts Excel export (`/contacts/export/`),
Contacts list parity, O(1) query scaling, and DataScope isolation.
"""

from io import BytesIO
import openpyxl
from django.test import TestCase, Client
from django.urls import reverse

from accounts.models import Permission, Role, RoleModuleScope, User
from contacts.models import Contact, ContactAddress
from contacts.responsibility_service import (
    get_eligible_responsible_users_queryset,
    resolve_responsible_map_for_contacts,
)
from master_data.models import Area


class ContactResponsibilityAndExportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True},
        )
        cls.rep_role, _ = Role.objects.get_or_create(
            name='rep',
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_active': True},
        )
        cls.med_rep_role, _ = Role.objects.get_or_create(
            name='medical_rep',
            defaults={'display_name': 'مندوب دعاية طبية', 'is_rep': True, 'is_active': True},
        )
        cls.custom_rep_role, _ = Role.objects.get_or_create(
            name='custom_field_rep',
            defaults={'display_name': 'مندوب مخصص', 'is_rep': True, 'is_active': True},
        )
        cls.mgr_role, _ = Role.objects.get_or_create(
            name='manager',
            defaults={'display_name': 'مدير منطقة', 'is_area_manager': True, 'is_rep': False, 'is_active': True},
        )
        cls.inactive_rep_role, _ = Role.objects.get_or_create(
            name='inactive_rep_role',
            defaults={'display_name': 'مندوب معطل', 'is_rep': True, 'is_active': False},
        )

        # Grant contacts permissions to manager and rep
        p_mod, _ = Permission.objects.get_or_create(codename='module:contacts', defaults={'name': 'Contacts', 'module': 'contacts'})
        p_list, _ = Permission.objects.get_or_create(codename='contacts:contacts/list', defaults={'name': 'List', 'module': 'contacts'})
        p_exp, _ = Permission.objects.get_or_create(codename='contacts:contacts/export', defaults={'name': 'Export', 'module': 'contacts'})
        for r in (cls.mgr_role, cls.rep_role, cls.med_rep_role):
            r.permissions.add(p_mod, p_list, p_exp)

        RoleModuleScope.objects.update_or_create(role=cls.mgr_role, module='contacts', defaults={'view_scope': 'area', 'manage_scope': 'area'})
        RoleModuleScope.objects.update_or_create(role=cls.rep_role, module='contacts', defaults={'view_scope': 'brick', 'manage_scope': 'brick'})
        RoleModuleScope.objects.update_or_create(role=cls.med_rep_role, module='contacts', defaults={'view_scope': 'brick', 'manage_scope': 'brick'})

        cls.cairo = Area.objects.create(code='RESP-CAI', name='القاهرة', area_type='governorate')
        cls.nasr = Area.objects.create(code='RESP-NSR', name='مدينة نصر', area_type='subarea', parent=cls.cairo)
        cls.maadi = Area.objects.create(code='RESP-MAD', name='المعادي', area_type='subarea', parent=cls.cairo)
        cls.giza = Area.objects.create(code='RESP-GIZ', name='الجيزة', area_type='governorate')
        cls.dokki = Area.objects.create(code='RESP-DOK', name='الدقي', area_type='subarea', parent=cls.giza)

        cls.admin = User.objects.create_superuser(username='resp_admin', password='p', name='المدير العام', role=cls.super_role)
        cls.cairo_mgr = User.objects.create_user(username='resp_mgr_cai', password='p', name='مدير القاهرة', role=cls.mgr_role)
        cls.cairo_mgr.assigned_areas.add(cls.cairo)

        cls.rep_ahmed = User.objects.create_user(username='resp_ahmed', password='p', name='أحمد علي', role=cls.rep_role)
        cls.rep_ahmed.assigned_areas.add(cls.nasr, cls.maadi)

        cls.med_sara = User.objects.create_user(username='resp_sara', password='p', name='سارة محمد', role=cls.med_rep_role)
        cls.med_sara.assigned_areas.add(cls.nasr)

        cls.custom_omar = User.objects.create_user(username='resp_omar', password='p', name='عمر خالد', role=cls.custom_rep_role)
        cls.custom_omar.assigned_areas.add(cls.dokki)

        cls.gov_only_rep = User.objects.create_user(username='resp_gov_rep', password='p', name='ياسر الجيزة', role=cls.rep_role)
        cls.gov_only_rep.assigned_areas.add(cls.giza)  # governorate-only -> covers all Giza bricks

        cls.inactive_user = User.objects.create_user(username='resp_inact', password='p', name='مندوب غير نشط', role=cls.rep_role, is_active=False)
        cls.inactive_user.assigned_areas.add(cls.nasr)

        cls.inactive_role_user = User.objects.create_user(username='resp_inact_role', password='p', name='دور معطل', role=cls.inactive_rep_role)
        cls.inactive_role_user.assigned_areas.add(cls.nasr)

        # Contacts
        cls.c_nasr = Contact.objects.create(name='صيدلية النصر', area=cls.cairo, brick=cls.nasr, status='customer', is_customer=True, created_by=cls.admin)
        cls.c_main_addr_fallback = Contact.objects.create(name='عيادة المعادي', area=cls.cairo, brick=None, status='customer', is_customer=True, created_by=cls.admin)
        ContactAddress.objects.create(contact=cls.c_main_addr_fallback, area=cls.cairo, brick=cls.maadi, is_main=True, street_address='شارع 9')
        # Secondary address in another brick must NOT be unioned
        ContactAddress.objects.create(contact=cls.c_main_addr_fallback, area=cls.cairo, brick=cls.nasr, is_main=False, street_address='فرع ثانوي')
        # Ensure Contact.brick stays None to test main-address fallback cleanly
        Contact.objects.filter(pk=cls.c_main_addr_fallback.pk).update(brick=None)
        cls.c_main_addr_fallback.refresh_from_db()

        cls.c_no_brick = Contact.objects.create(name='حساب بدون خط', area=cls.cairo, brick=None, status='customer', is_customer=True, created_by=cls.admin)
        cls.c_dokki = Contact.objects.create(name='صيدلية الدقي', area=cls.giza, brick=cls.dokki, status='customer', is_customer=True, created_by=cls.admin)

    def test_direct_brick_multiple_reps_and_excludes_inactive_and_non_rep(self):
        rmap = resolve_responsible_map_for_contacts([self.c_nasr], viewer=self.admin, empty_value='—')
        # Deterministic Arabic comma-separated sorted names: أحمد علي، سارة محمد
        # Excludes cairo_mgr (is_rep=False), inactive_user (is_active=False), inactive_role_user (role.is_active=False)
        self.assertEqual(rmap[self.c_nasr.id], 'أحمد علي، سارة محمد')

    def test_main_address_fallback_does_not_union_secondary_address(self):
        rmap = resolve_responsible_map_for_contacts([self.c_main_addr_fallback], viewer=self.admin, empty_value='—')
        # Maadi has ONLY أحمد علي (Nasr secondary address has سارة محمد too, which must NOT be unioned)
        self.assertEqual(rmap[self.c_main_addr_fallback.id], 'أحمد علي')

    def test_contact_without_brick_returns_empty_value(self):
        rmap_dash = resolve_responsible_map_for_contacts([self.c_no_brick], viewer=self.admin, empty_value='—')
        rmap_blank = resolve_responsible_map_for_contacts([self.c_no_brick], viewer=self.admin, empty_value='')
        self.assertEqual(rmap_dash[self.c_no_brick.id], '—')
        self.assertEqual(rmap_blank[self.c_no_brick.id], '')

    def test_custom_is_rep_role_and_governorate_only_rep(self):
        rmap = resolve_responsible_map_for_contacts([self.c_dokki], viewer=self.admin, empty_value='—')
        # Dokki has custom_omar (direct brick) + gov_only_rep (governorate-only Giza)
        self.assertEqual(rmap[self.c_dokki.id], 'عمر خالد، ياسر الجيزة')

    def test_datascope_prevents_peer_rep_leakage(self):
        # Rep Ahmed (BRICK scope) viewing Nasr contact must see ONLY himself, NOT peer med_sara
        rmap_rep = resolve_responsible_map_for_contacts([self.c_nasr], viewer=self.rep_ahmed, module='contacts', empty_value='—')
        self.assertEqual(rmap_rep[self.c_nasr.id], 'أحمد علي')
        # Cairo Manager (AREA scope) sees both in-area reps
        rmap_mgr = resolve_responsible_map_for_contacts([self.c_nasr], viewer=self.cairo_mgr, module='contacts', empty_value='—')
        self.assertEqual(rmap_mgr[self.c_nasr.id], 'أحمد علي، سارة محمد')

    def test_constant_query_scaling_no_n_plus_1(self):
        # Create 30 additional contacts across bricks
        extra = [
            Contact.objects.create(
                name=f'عميل قياس {i}', area=self.cairo, brick=self.nasr if i % 2 == 0 else self.maadi,
                status='customer', is_customer=True, created_by=self.admin
            )
            for i in range(30)
        ]
        small_batch = extra[:5]
        large_batch = extra

        with self.assertNumQueries(2):
            resolve_responsible_map_for_contacts(small_batch, viewer=self.admin, empty_value='')
        with self.assertNumQueries(2):
            resolve_responsible_map_for_contacts(large_batch, viewer=self.admin, empty_value='')

    def test_contacts_export_and_list_parity(self):
        client = Client()
        client.force_login(self.admin)

        list_resp = client.get(reverse('contacts_list'))
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, 'أحمد علي، سارة محمد')

        exp_resp = client.get(reverse('contacts_export'))
        self.assertEqual(exp_resp.status_code, 200)
        wb = openpyxl.load_workbook(BytesIO(exp_resp.content))
        ws = wb.active

        # Find header row containing 'مسؤول' right after 'المنطقة'
        header_row_idx = None
        headers = []
        for r_idx in range(1, 10):
            vals = [ws.cell(row=r_idx, column=c).value for c in range(1, ws.max_column + 1)]
            if 'مسؤول' in vals and 'المنطقة' in vals:
                header_row_idx = r_idx
                headers = vals
                break
        self.assertIsNotNone(header_row_idx, "Header row with 'مسؤول' and 'المنطقة' not found")
        self.assertEqual(headers.index('مسؤول'), headers.index('المنطقة') + 1)

        name_col = headers.index('الاسم') + 1
        resp_col = headers.index('مسؤول') + 1
        exported_map = {}
        for r_idx in range(header_row_idx + 1, ws.max_row + 1):
            cname = ws.cell(row=r_idx, column=name_col).value
            if cname:
                exported_map[cname] = ws.cell(row=r_idx, column=resp_col).value or ''

        self.assertEqual(exported_map['صيدلية النصر'], 'أحمد علي، سارة محمد')
        self.assertEqual(exported_map['عيادة المعادي'], 'أحمد علي')
        self.assertEqual(exported_map['حساب بدون خط'], '')

import json

from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog, User
from contacts.models import Contact, ContactAddress
from master_data.models import Area


class ContactDetailAndEditAddressWorkflowTests(TestCase):
    """
    End-to-end verification of Contact Address creation & editing from BOTH
    `contact_detail` (modal) and `contact_edit` (inline cards), covering:
    - Area -> Brick dependent dropdown API (`/contacts/api/subareas/?area_id=...`)
    - Persisting Area, Brick, sub_area, title, street, is_main, GPS coordinates
    - Immediate display of Area & Brick names (never raw IDs or blanks)
    - Reopening address for edit with pre-populated Area & Brick
    - Changing Area resets/validates Brick properly
    - Rejecting mismatched Area/Brick pairs & out-of-scope IDs without existence leaks
    - Permission & DataScope enforcement across SuperAdmin, Manager, Rep, and View-only roles
    """

    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions', no_audit=True)
        cls.role_super = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        cls.role_mgr = Role.objects.get(name=Role.ROLE_MANAGER)
        cls.role_rep = Role.objects.get(name=Role.ROLE_REP)

        cls.cairo = Area.objects.create(name='القاهرة عناوين', code='CAI-ADR', area_type='governorate')
        cls.nasr = Area.objects.create(name='مدينة نصر عناوين', code='NSR-ADR', area_type='subarea', parent=cls.cairo)
        cls.maadi = Area.objects.create(name='المعادي عناوين', code='MAA-ADR', area_type='subarea', parent=cls.cairo)

        cls.giza = Area.objects.create(name='الجيزة عناوين', code='GIZ-ADR', area_type='governorate')
        cls.dokki = Area.objects.create(name='الدقي عناوين', code='DOK-ADR', area_type='subarea', parent=cls.giza)

        cls.admin = User.objects.create_superuser(
            username='adr_admin@wea.com', email='adr_admin@wea.com', password='Password123!',
            name='أدمن العناوين', role=cls.role_super,
        )
        cls.mgr_cairo = User.objects.create_user(
            username='adr_mgr_cai@wea.com', email='adr_mgr_cai@wea.com', password='Password123!',
            name='مدير القاهرة عناوين', role=cls.role_mgr,
        )
        cls.mgr_cairo.assigned_areas.add(cls.cairo)

        cls.rep_nasr = User.objects.create_user(
            username='adr_rep_nasr@wea.com', email='adr_rep_nasr@wea.com', password='Password123!',
            name='مندوب نصر عناوين', role=cls.role_rep,
        )
        cls.rep_nasr.assigned_areas.add(cls.nasr)

        # View-only contact role (contacts:contacts/view WITHOUT contacts:contacts/edit)
        cls.role_viewer = Role.objects.create(name='contacts_viewer_adr', display_name='عارض جهات اتصال')
        for code in ('module:contacts', 'contacts:contacts/list', 'contacts:contacts/view'):
            p = Permission.objects.filter(codename=code).first()
            if p:
                cls.role_viewer.permissions.add(p)
        RoleModuleScope.objects.update_or_create(
            role=cls.role_viewer, module='contacts',
            defaults={'view_scope': RoleModuleScope.SCOPE_ALL, 'manage_scope': RoleModuleScope.SCOPE_OWN},
        )
        cls.viewer = User.objects.create_user(
            username='adr_viewer@wea.com', email='adr_viewer@wea.com', password='Password123!',
            name='عارض فقط', role=cls.role_viewer,
        )

        cls.contact_cairo = Contact.objects.create(
            name='صيدلية الرحاب القاهرة', status='customer', is_customer=True,
            area=cls.cairo, brick=cls.nasr, created_by=cls.rep_nasr,
        )
        cls.contact_cairo.assigned_team.add(cls.rep_nasr)

        cls.contact_giza = Contact.objects.create(
            name='صيدلية الجيزة المعزولة', status='customer', is_customer=True,
            area=cls.giza, brick=cls.dokki, created_by=cls.admin,
        )

    def setUp(self):
        self.client = Client()

    def test_full_detail_page_add_reopen_edit_and_display_workflow(self):
        self.client.force_login(self.admin)

        # 1. Open contact detail page & verify canonical form field names + shared JS loaded
        r_detail = self.client.get(reverse('contact_detail', args=[self.contact_cairo.id]))
        self.assertEqual(r_detail.status_code, 200)
        html = r_detail.content.decode('utf-8')
        self.assertIn('contact_address_area_brick.js', html)
        self.assertIn('name="area_id" id="addAddrAreaSelect"', html)
        self.assertIn('name="brick_id" id="addAddrBrickSelect"', html)
        self.assertIn('القاهرة عناوين', html)

        # 2. Selecting Area loads valid Bricks via contact_subareas_api (?area_id=...)
        r_bricks = self.client.get(reverse('contact_subareas_api'), {'area_id': str(self.cairo.id)})
        self.assertEqual(r_bricks.status_code, 200)
        subareas = r_bricks.json()['subareas']
        self.assertEqual({s['id'] for s in subareas}, {self.nasr.id, self.maadi.id})
        self.assertNotIn(self.dokki.id, {s['id'] for s in subareas})

        # 3. Save new address via AJAX POST to contact_add_address
        r_add = self.client.post(
            reverse('contact_add_address', args=[self.contact_cairo.id]),
            {
                'title': 'فرع المعادي الجديد',
                'area_id': str(self.cairo.id),
                'brick_id': str(self.maadi.id),
                'street_address': 'شارع 9 المعادي',
                'is_main': '1',
                'latitude': '29.96020',
                'longitude': '31.25690',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_add.status_code, 200)
        payload = r_add.json()
        self.assertTrue(payload['success'])

        # 4. Verify saved DB relationships
        addr = ContactAddress.objects.select_related('area', 'brick').get(pk=payload['address_id'])
        self.assertEqual(addr.area_id, self.cairo.id)
        self.assertEqual(addr.brick_id, self.maadi.id)
        self.assertEqual(addr.sub_area, self.maadi.name)
        self.assertEqual(addr.street_address, 'شارع 9 المعادي')
        self.assertTrue(addr.is_main)

        # 5. Verify JSON response immediately supplies Area & Brick names for DOM rendering (no manual reload)
        self.assertEqual(payload['address']['area_name'], 'القاهرة عناوين')
        self.assertEqual(payload['address']['brick_name'], 'المعادي عناوين')
        self.assertEqual(payload['address']['location_display'], 'القاهرة عناوين | المعادي عناوين')

        # 6. Verify detail page renders saved Area & Brick names and populates JSON for reopening
        r_after = self.client.get(reverse('contact_detail', args=[self.contact_cairo.id]))
        self.assertEqual(r_after.status_code, 200)
        self.assertContains(r_after, 'فرع المعادي الجديد')
        self.assertContains(r_after, 'القاهرة عناوين | المعادي عناوين')
        serialized = next(a for a in r_after.context['addresses_serialized'] if a['id'] == addr.id)
        self.assertEqual(serialized['area_id'], self.cairo.id)
        self.assertEqual(serialized['brick_id'], self.maadi.id)

        # 7. Reopen & edit address changing Area -> Giza and Brick -> Dokki
        r_edit = self.client.post(
            reverse('contact_edit_address', args=[self.contact_cairo.id, addr.id]),
            {
                'title': 'فرع الدقي المحدث',
                'area_id': str(self.giza.id),
                'brick_id': str(self.dokki.id),
                'street_address': 'شارع التحرير الدقي',
                'is_main': '1',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_edit.status_code, 200)
        edit_data = r_edit.json()
        self.assertTrue(edit_data['success'])
        self.assertEqual(edit_data['address']['location_display'], 'الجيزة عناوين | الدقي عناوين')

        addr.refresh_from_db()
        self.assertEqual(addr.area_id, self.giza.id)
        self.assertEqual(addr.brick_id, self.dokki.id)
        self.assertEqual(addr.sub_area, self.dokki.name)
        self.assertTrue(SecurityAuditLog.objects.filter(module='contacts', record_id=str(addr.id)).exists())

    def test_invalid_area_brick_combinations_rejected_on_both_detail_and_edit(self):
        self.client.force_login(self.admin)

        # Mismatched: Cairo Area + Giza's Dokki Brick -> HTTP 400
        r_bad = self.client.post(
            reverse('contact_add_address', args=[self.contact_cairo.id]),
            {
                'title': 'عنوان متعارض',
                'area_id': str(self.cairo.id),
                'brick_id': str(self.dokki.id),
                'street_address': 'اختبار',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_bad.status_code, 400)
        self.assertFalse(r_bad.json()['success'])
        self.assertIn('لا تنتمي', r_bad.json()['message'])
        self.assertFalse(ContactAddress.objects.filter(contact=self.contact_cairo, title='عنوان متعارض').exists())

        # Non-numeric tampered IDs -> HTTP 400
        r_nan = self.client.post(
            reverse('contact_add_address', args=[self.contact_cairo.id]),
            {'title': 'تلاعب', 'area_id': 'abc', 'brick_id': 'xyz'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_nan.status_code, 400)
        self.assertFalse(r_nan.json()['success'])

        # Same mismatched Area/Brick rejected on contact_edit page as well
        r_edit_bad = self.client.post(
            reverse('contact_edit', args=[self.contact_cairo.id]),
            {
                'name': self.contact_cairo.name,
                'contact_type': 'organization',
                'relations': ['عميل'],
                'address_id[]': [''],
                'address_title[]': ['تعارض تعديل'],
                'address_area[]': [str(self.cairo.id)],
                'address_sub_area[]': [str(self.dokki.id)],
                'address_street[]': ['شارع'],
                'address_is_main_flag[]': ['1'],
            },
        )
        self.assertEqual(r_edit_bad.status_code, 200)  # Re-renders form with error
        self.assertFalse(ContactAddress.objects.filter(contact=self.contact_cairo, title='تعارض تعديل').exists())

    def test_permissions_and_data_scope_enforcement_without_existence_leaks(self):
        # 1. View-only user cannot add or edit address (403) and does not see Add modal on detail page
        self.client.force_login(self.viewer)
        r_v_det = self.client.get(reverse('contact_detail', args=[self.contact_cairo.id]))
        self.assertEqual(r_v_det.status_code, 200)
        self.assertNotContains(r_v_det, 'id="addAddressModal"')
        self.assertNotContains(r_v_det, 'onclick="event.stopPropagation(); openAddAddressModal();"')
        r_v_add = self.client.post(
            reverse('contact_add_address', args=[self.contact_cairo.id]),
            {'title': 'غير مصرح', 'area_id': str(self.cairo.id), 'brick_id': str(self.nasr.id)},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_v_add.status_code, 403)

        # 2. Cairo Manager cannot add address to Giza contact (404 from scoped queryset)
        self.client.force_login(self.mgr_cairo)
        r_mgr_giza = self.client.post(
            reverse('contact_add_address', args=[self.contact_giza.id]),
            {'title': 'تعدي', 'area_id': str(self.cairo.id), 'brick_id': str(self.nasr.id)},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertIn(r_mgr_giza.status_code, (403, 404))

        # 3. Cairo Manager attempting to assign Giza Area vs non-existent Area receives IDENTICAL uniform error (no existence leak!)
        r_mgr_out = self.client.post(
            reverse('contact_add_address', args=[self.contact_cairo.id]),
            {'title': 'خارج النطاق', 'area_id': str(self.giza.id)},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        r_mgr_nonexist = self.client.post(
            reverse('contact_add_address', args=[self.contact_cairo.id]),
            {'title': 'غير موجود', 'area_id': '99999999'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_mgr_out.status_code, 400)
        self.assertEqual(r_mgr_nonexist.status_code, 400)
        self.assertEqual(r_mgr_out.json()['message'], r_mgr_nonexist.json()['message'])

        # 4. Cairo Manager probing Giza subareas API gets empty list
        r_sub_probe = self.client.get(reverse('contact_subareas_api'), {'area_id': str(self.giza.id)})
        self.assertEqual(r_sub_probe.status_code, 200)
        self.assertEqual(r_sub_probe.json()['subareas'], [])

        # 5. Nasr Rep only gets Nasr Brick from subareas API (never Maadi or Dokki)
        self.client.force_login(self.rep_nasr)
        r_rep_sub = self.client.get(reverse('contact_subareas_api'), {'area_id': str(self.cairo.id)})
        self.assertEqual(r_rep_sub.status_code, 200)
        self.assertEqual([s['id'] for s in r_rep_sub.json()['subareas']], [self.nasr.id])

        # 6. Contact Edit page remains fully functional for authorized user
        self.client.force_login(self.mgr_cairo)
        r_ed = self.client.post(
            reverse('contact_edit', args=[self.contact_cairo.id]),
            {
                'name': self.contact_cairo.name,
                'contact_type': 'organization',
                'relations': ['عميل'],
                'address_id[]': [''],
                'address_title[]': ['عنوان صفحة التعديل'],
                'address_area[]': [str(self.cairo.id)],
                'address_sub_area[]': [str(self.nasr.id)],
                'address_street[]': ['شارع عباس العقاد'],
                'address_lat[]': ['30.0561'],
                'address_lng[]': ['31.3301'],
                'address_is_main_flag[]': ['1'],
            },
        )
        self.assertEqual(r_ed.status_code, 302)
        saved_ed = ContactAddress.objects.get(contact=self.contact_cairo, title='عنوان صفحة التعديل')
        self.assertEqual(saved_ed.area_id, self.cairo.id)
        self.assertEqual(saved_ed.brick_id, self.nasr.id)
        self.assertEqual(saved_ed.sub_area, self.nasr.name)


class ContactAddressDeletePermissionTests(TestCase):
    """Comprehensive tests for contacts:contacts/delete_address permission, main-address protection,
    contact_edit omission preservation + Arabic warning, DataScope/IDOR, UI SSR/JS, and Django Admin."""

    def setUp(self):
        from django.contrib.admin.sites import AdminSite
        from django.contrib.auth.models import Permission
        from django.core.management import call_command
        from io import StringIO
        from accounts.models import Role, RoleModuleScope, User

        call_command('setup_permissions', no_audit=True, stdout=StringIO())

        self.cairo = Area.objects.create(name='القاهرة حذف', code='CAI-DEL', area_type='governorate')
        self.nasr = Area.objects.create(name='مدينة نصر حذف', code='NSR-DEL', parent=self.cairo, area_type='subarea')
        self.giza = Area.objects.create(name='الجيزة حذف', code='GIZ-DEL', area_type='governorate')
        self.dokki = Area.objects.create(name='الدقي حذف', code='DOK-DEL', parent=self.giza, area_type='subarea')

        self.superadmin = User.objects.create_superuser(
            username='sa_addr_del@wea.com', email='sa_addr_del@wea.com', password='Password123!'
        )

        # Edit-only role (has contacts:contacts/edit, does NOT have contacts:contacts/delete_address)
        self.edit_only_role = Role.objects.create(name='addr_edit_only', display_name='تعديل فقط', is_active=True)
        self.edit_only_role.permissions.set(Permission.objects.filter(codename__in=[
            'module:contacts', 'contacts:contacts/list', 'contacts:contacts/view', 'contacts:contacts/edit',
        ]))
        RoleModuleScope.objects.create(role=self.edit_only_role, module='contacts', view_scope='area', manage_scope='area')

        self.edit_only_user = User.objects.create_user(
            username='edit_only_addr@wea.com', email='edit_only_addr@wea.com', password='Password123!',
            role=self.edit_only_role, is_staff=True,
        )
        self.edit_only_user.assigned_areas.add(self.cairo)

        # Delete-enabled role (has contacts:contacts/edit AND contacts:contacts/delete_address, area scope)
        self.del_role = Role.objects.create(name='addr_del_role', display_name='حذف عناوين', is_active=True)
        self.del_role.permissions.set(Permission.objects.filter(codename__in=[
            'module:contacts', 'contacts:contacts/list', 'contacts:contacts/view',
            'contacts:contacts/edit', 'contacts:contacts/delete_address',
        ]))
        RoleModuleScope.objects.create(role=self.del_role, module='contacts', view_scope='area', manage_scope='area')

        self.del_user = User.objects.create_user(
            username='del_addr@wea.com', email='del_addr@wea.com', password='Password123!',
            role=self.del_role, is_staff=True,
        )
        self.del_user.assigned_areas.add(self.cairo)

        self.contact_cairo = Contact.objects.create(
            name='صيدلية اختبار الحذف', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, created_by=self.superadmin,
        )
        self.addr_main = ContactAddress.objects.create(
            contact=self.contact_cairo, title='العنوان الرئيسي', area=self.cairo, brick=self.nasr,
            street_address='شارع النصر', is_main=True,
        )
        self.addr_branch = ContactAddress.objects.create(
            contact=self.contact_cairo, title='فرع فرعي', area=self.cairo, brick=self.nasr,
            street_address='شارع مكرم عبيد', is_main=False,
        )

        self.contact_giza = Contact.objects.create(
            name='صيدلية الجيزة خارج النطاق', is_customer=True, status='customer',
            area=self.giza, brick=self.dokki, created_by=self.superadmin,
        )
        self.addr_giza_branch = ContactAddress.objects.create(
            contact=self.contact_giza, title='فرع الجيزة', area=self.giza, brick=self.dokki,
            street_address='شارع الدقي', is_main=False,
        )
        self.admin_site = AdminSite()

    def test_authorized_user_deletes_in_scope_non_main_address_with_audit_and_activity(self):
        from accounts.models import SecurityAuditLog
        from contacts.models import ContactActivity

        self.client.force_login(self.del_user)
        resp = self.client.post(reverse('contact_delete_address', args=[self.contact_cairo.id, self.addr_branch.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(ContactAddress.objects.filter(pk=self.addr_branch.id).exists())
        self.assertTrue(ContactAddress.objects.filter(pk=self.addr_main.id, is_main=True).exists())
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='CONTACT_ADDRESS_DELETED', module='contacts', record_id=self.addr_branch.id
            ).exists()
        )
        self.assertTrue(
            ContactActivity.objects.filter(
                contact=self.contact_cairo, title__contains='فرع فرعي'
            ).exists()
        )

    def test_superadmin_standard_override_deletes_non_main_address(self):
        self.client.force_login(self.superadmin)
        resp = self.client.post(reverse('contact_delete_address', args=[self.contact_cairo.id, self.addr_branch.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(ContactAddress.objects.filter(pk=self.addr_branch.id).exists())

    def test_edit_only_user_blocked_from_delete_endpoint(self):
        self.client.force_login(self.edit_only_user)
        resp = self.client.post(reverse('contact_delete_address', args=[self.contact_cairo.id, self.addr_branch.id]))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(ContactAddress.objects.filter(pk=self.addr_branch.id).exists())

    def test_main_address_cannot_be_deleted_via_endpoint_even_by_superadmin(self):
        self.client.force_login(self.superadmin)
        resp = self.client.post(
            reverse('contact_delete_address', args=[self.contact_cairo.id, self.addr_main.id]),
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(ContactAddress.objects.filter(pk=self.addr_main.id, is_main=True).exists())
        self.assertFalse(ContactAddress.objects.get(pk=self.addr_branch.id).is_main)
        msgs = [str(m) for m in resp.context['messages']]
        self.assertTrue(any('لا يمكن حذف العنوان الرئيسي' in m for m in msgs))

    def test_edit_only_user_forged_edit_post_preserves_omitted_saved_address_with_warning(self):
        self.client.force_login(self.edit_only_user)
        resp = self.client.post(
            reverse('contact_edit', args=[self.contact_cairo.id]),
            {
                'name': 'صيدلية اختبار الحذف المعدلة',
                'contact_type': 'organization',
                'relations': ['عميل'],
                # Intentionally omit self.addr_branch.id
                'address_id[]': [str(self.addr_main.id)],
                'address_title[]': ['العنوان الرئيسي المحدث'],
                'address_area[]': [str(self.cairo.id)],
                'address_brick[]': [str(self.nasr.id)],
                'address_sub_area[]': [self.nasr.name],
                'address_street[]': ['شارع النصر الجديد'],
                'address_is_main_flag[]': ['1'],
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.contact_cairo.refresh_from_db()
        self.assertEqual(self.contact_cairo.name, 'صيدلية اختبار الحذف المعدلة')
        self.addr_main.refresh_from_db()
        self.assertEqual(self.addr_main.title, 'العنوان الرئيسي المحدث')
        # Omitted saved address MUST remain preserved!
        self.assertTrue(ContactAddress.objects.filter(pk=self.addr_branch.id).exists())
        msgs = [str(m) for m in resp.context['messages']]
        self.assertTrue(any('لا تملك صلاحية حذف عناوين جهات الاتصال' in m for m in msgs))

    def test_edit_only_user_can_add_new_address_and_keep_existing(self):
        self.client.force_login(self.edit_only_user)
        resp = self.client.post(
            reverse('contact_edit', args=[self.contact_cairo.id]),
            {
                'name': self.contact_cairo.name,
                'contact_type': 'organization',
                'relations': ['عميل'],
                'address_id[]': [str(self.addr_main.id), str(self.addr_branch.id), ''],
                'address_title[]': [self.addr_main.title, self.addr_branch.title, 'فرع جديد'],
                'address_area[]': [str(self.cairo.id), str(self.cairo.id), str(self.cairo.id)],
                'address_brick[]': [str(self.nasr.id), str(self.nasr.id), str(self.nasr.id)],
                'address_sub_area[]': [self.nasr.name, self.nasr.name, self.nasr.name],
                'address_street[]': ['س1', 'س2', 'س3'],
                'address_is_main_flag[]': ['1', '0', '0'],
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.contact_cairo.addresses.count(), 3)

    def test_authorized_user_can_delete_non_main_address_via_contact_edit_but_not_main(self):
        from accounts.models import SecurityAuditLog

        self.client.force_login(self.del_user)
        # 1. Remove non-main via edit form -> deleted + audited
        resp = self.client.post(
            reverse('contact_edit', args=[self.contact_cairo.id]),
            {
                'name': self.contact_cairo.name,
                'contact_type': 'organization',
                'relations': ['عميل'],
                'address_id[]': [str(self.addr_main.id)],
                'address_title[]': [self.addr_main.title],
                'address_area[]': [str(self.cairo.id)],
                'address_brick[]': [str(self.nasr.id)],
                'address_sub_area[]': [self.nasr.name],
                'address_street[]': ['شارع النصر'],
                'address_is_main_flag[]': ['1'],
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(ContactAddress.objects.filter(pk=self.addr_branch.id).exists())
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='CONTACT_ADDRESS_DELETED', record_id=self.addr_branch.id
            ).exists()
        )

        # 2. Attempt to omit main address via edit form -> main preserved + error message
        extra_branch = ContactAddress.objects.create(
            contact=self.contact_cairo, title='فرع بديل', area=self.cairo, brick=self.nasr, is_main=False,
        )
        resp2 = self.client.post(
            reverse('contact_edit', args=[self.contact_cairo.id]),
            {
                'name': self.contact_cairo.name,
                'contact_type': 'organization',
                'relations': ['عميل'],
                'address_id[]': [str(extra_branch.id)],
                'address_title[]': ['فرع بديل'],
                'address_area[]': [str(self.cairo.id)],
                'address_brick[]': [str(self.nasr.id)],
                'address_sub_area[]': [self.nasr.name],
                'address_street[]': ['شارع بديل'],
                'address_is_main_flag[]': ['1'],
            },
            follow=True,
        )
        self.assertEqual(resp2.status_code, 200)
        self.assertTrue(ContactAddress.objects.filter(pk=self.addr_main.id, is_main=True).exists())
        msgs = [str(m) for m in resp2.context['messages']]
        self.assertTrue(any('لا يمكن حذف العنوان الرئيسي' in m for m in msgs))

    def test_out_of_scope_and_cross_contact_idor_rejected(self):
        self.client.force_login(self.del_user)
        # Out-of-scope Giza contact
        r_scope = self.client.post(
            reverse('contact_delete_address', args=[self.contact_giza.id, self.addr_giza_branch.id])
        )
        self.assertIn(r_scope.status_code, (403, 404))
        self.assertTrue(ContactAddress.objects.filter(pk=self.addr_giza_branch.id).exists())

        # Cross-contact address ID mismatch (Cairo contact + Giza address ID)
        r_cross = self.client.post(
            reverse('contact_delete_address', args=[self.contact_cairo.id, self.addr_giza_branch.id])
        )
        self.assertEqual(r_cross.status_code, 404)
        self.assertTrue(ContactAddress.objects.filter(pk=self.addr_giza_branch.id).exists())

    def test_contact_detail_ssr_ajax_and_edit_ui_reflect_delete_permission(self):
        # Edit-only user: SSR hides delete button, JS flag false, AJAX returns can_delete_address=False
        self.client.force_login(self.edit_only_user)
        r_det = self.client.get(reverse('contact_detail', args=[self.contact_cairo.id]))
        self.assertEqual(r_det.status_code, 200)
        self.assertContains(r_det, 'let CAN_DELETE_ADDRESS = false;')
        self.assertNotContains(r_det, reverse('contact_delete_address', args=[self.contact_cairo.id, self.addr_branch.id]))
        self.assertContains(r_det, f'openEditAddressModal({self.addr_branch.id})')

        r_ajax = self.client.post(
            reverse('contact_add_address', args=[self.contact_cairo.id]),
            {'title': 'فرع AJAX', 'area_id': str(self.cairo.id), 'brick_id': str(self.nasr.id), 'street_address': 'شارع'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_ajax.status_code, 200)
        payload = r_ajax.json()
        self.assertFalse(payload['can_delete_address'])
        self.assertTrue(all(not a['can_delete'] and a['delete_url'] == '' for a in payload['addresses']))

        # Edit page hides remove button for persisted cards when unauthorized
        r_ed_get = self.client.get(reverse('contact_edit', args=[self.contact_cairo.id]))
        self.assertEqual(r_ed_get.status_code, 200)
        self.assertNotContains(r_ed_get, 'title="حذف العنوان"')

        # Delete-enabled user sees delete button on non-main, NOT on main
        self.client.force_login(self.del_user)
        r_det_del = self.client.get(reverse('contact_detail', args=[self.contact_cairo.id]))
        self.assertContains(r_det_del, 'let CAN_DELETE_ADDRESS = true;')
        self.assertContains(r_det_del, reverse('contact_delete_address', args=[self.contact_cairo.id, self.addr_branch.id]))
        self.assertNotContains(r_det_del, reverse('contact_delete_address', args=[self.contact_cairo.id, self.addr_main.id]))

    def test_django_admin_inline_and_standalone_delete_permissions_and_main_protection(self):
        from django.contrib.auth.models import Permission as DjangoPerm
        from django.contrib.contenttypes.models import ContentType
        from django.test import RequestFactory
        from contacts.admin import ContactAddressAdmin, ContactAddressInline, ContactAddressInlineFormSet

        rf = RequestFactory()
        ct = ContentType.objects.get_for_model(ContactAddress)
        dj_del_perm = DjangoPerm.objects.get(content_type=ct, codename='delete_contactaddress')
        self.edit_only_user.user_permissions.add(dj_del_perm)
        self.del_user.user_permissions.add(dj_del_perm)

        addr_admin = ContactAddressAdmin(ContactAddress, self.admin_site)
        addr_inline = ContactAddressInline(Contact, self.admin_site)

        # Edit-only staff user cannot delete in Admin or Inline
        req_edit = rf.get('/admin/')
        req_edit.user = self.edit_only_user
        self.assertFalse(addr_admin.has_delete_permission(req_edit, self.addr_branch))
        self.assertFalse(addr_inline.has_delete_permission(req_edit, self.contact_cairo))

        # Delete-enabled staff user can delete non-main, CANNOT delete main
        req_del = rf.get('/admin/')
        req_del.user = self.del_user
        self.assertTrue(addr_admin.has_delete_permission(req_del, self.addr_branch))
        self.assertFalse(addr_admin.has_delete_permission(req_del, self.addr_main))
        self.assertTrue(addr_inline.has_delete_permission(req_del, self.contact_cairo))

        # Superadmin can delete non-main, CANNOT delete main
        req_sa = rf.get('/admin/')
        req_sa.user = self.superadmin
        self.assertTrue(addr_admin.has_delete_permission(req_sa, self.addr_branch))
        self.assertFalse(addr_admin.has_delete_permission(req_sa, self.addr_main))

        # Inline formset rejects DELETE=True on main address
        from django.forms import inlineformset_factory
        FS = inlineformset_factory(
            Contact, ContactAddress,
            fields=('title', 'is_main'),
            formset=ContactAddressInlineFormSet,
            extra=0, can_delete=True,
        )
        formset = FS(
            data={
                'addresses-TOTAL_FORMS': '2',
                'addresses-INITIAL_FORMS': '2',
                'addresses-MIN_NUM_FORMS': '0',
                'addresses-MAX_NUM_FORMS': '1000',
                'addresses-0-id': str(self.addr_main.id),
                'addresses-0-title': self.addr_main.title,
                'addresses-0-is_main': 'on',
                'addresses-0-DELETE': 'on',
                'addresses-1-id': str(self.addr_branch.id),
                'addresses-1-title': self.addr_branch.title,
                'addresses-1-is_main': '',
            },
            instance=self.contact_cairo,
            prefix='addresses',
        )
        self.assertFalse(formset.is_valid())
        self.assertTrue(any('لا يمكن حذف العنوان الرئيسي' in str(e) for e in formset.non_form_errors()))

from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Role, RoleModuleScope, User
from accounts.permission_registry import normalize_permission_codename
from contacts.admin import ContactAddressAdminForm, ContactAdminForm
from contacts.models import Contact, ContactAddress
from master_data.models import Area


class ContactAreaBrickSmartSelectRegressionTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.gov_cairo = Area.objects.create(name='القاهرة', code='CAI-AB', area_type='governorate')
        self.brick_nasr = Area.objects.create(
            name='مدينة نصر', code='NSR-AB', area_type='subarea', parent=self.gov_cairo
        )
        self.gov_giza = Area.objects.create(name='الجيزة', code='GIZ-AB', area_type='governorate')
        self.brick_dokki = Area.objects.create(
            name='الدقي', code='DOK-AB', area_type='subarea', parent=self.gov_giza
        )

        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام', 'is_super': True, 'is_active': True},
        )
        self.super_user = User.objects.create_superuser(
            username='super_ab@example.com',
            email='super_ab@example.com',
            password='Password123!',
            role=self.super_role,
        )

    def _make_role(self, name, codenames, view_scope='all', manage_scope='brick'):
        role = Role.objects.create(name=name, display_name=name, is_active=True)
        ct = ContentType.objects.get_for_model(User)
        expanded = set(codenames)
        for c in list(expanded):
            if ':' in c:
                expanded.add(f"module:{c.split(':', 1)[0]}")
        for c in expanded:
            norm = normalize_permission_codename(c)
            perm = Permission.objects.filter(codename=norm).first() or Permission.objects.filter(codename=c).first()
            if not perm:
                perm = Permission.objects.create(codename=norm, content_type=ct, name=c)
            role.permissions.add(perm)
        RoleModuleScope.objects.create(
            role=role, module='contacts', view_scope=view_scope, manage_scope=manage_scope
        )
        return role

    def test_templates_render_smart_select_and_no_clone_node(self):
        self.client.force_login(self.super_user)
        c = Contact.objects.create(
            name='صيدلية اختبار سمارت',
            is_customer=True,
            status='customer',
            area=self.gov_cairo,
            brick=self.brick_nasr,
        )
        ContactAddress.objects.create(
            contact=c, title='الفرع الرئيسي', area=self.gov_cairo, brick=self.brick_nasr, is_main=True
        )

        create_html = self.client.get(reverse('contact_create')).content.decode('utf-8')
        self.assertIn('data-smart-select="true"', create_html)
        self.assertIn('contact_address_area_brick.js', create_html)
        self.assertIn('erp-address-brick-hidden', create_html)
        self.assertNotIn('cloneNode', create_html)

        edit_html = self.client.get(reverse('contact_edit', args=[c.pk])).content.decode('utf-8')
        self.assertIn('data-smart-select="true"', edit_html)
        self.assertIn('erp-address-brick-hidden', edit_html)

        detail_html = self.client.get(reverse('contact_detail', args=[c.pk])).content.decode('utf-8')
        self.assertIn('name="area_id" id="addAddrAreaSelect" data-smart-select="true"', detail_html)
        self.assertIn('name="brick_id" id="addAddrBrickSelect" data-smart-select="true"', detail_html)

    def test_contact_create_multi_card_no_index_shift_and_atomic_validation(self):
        self.client.force_login(self.super_user)

        # Card 1 has empty area & brick; Card 2 has Giza + Dokki -> must not shift onto Card 1
        resp = self.client.post(
            reverse('contact_create'),
            {
                'name': 'صيدلية متعددة الفروع',
                'is_customer': '1',
                'address_title[]': ['فرع بلا منطقة', 'فرع الدقي'],
                'address_area[]': ['', str(self.gov_giza.id)],
                'address_brick[]': ['', str(self.brick_dokki.id)],
                'address_street[]': ['شارع مؤقت', 'شارع التحرير'],
                'address_is_main_flag[]': ['1', '0'],
            },
        )
        self.assertEqual(resp.status_code, 302)
        c = Contact.objects.get(name='صيدلية متعددة الفروع')
        addrs = list(c.addresses.order_by('id'))
        self.assertEqual(len(addrs), 2)
        self.assertIsNone(addrs[0].brick_id)
        self.assertEqual(addrs[1].area_id, self.gov_giza.id)
        self.assertEqual(addrs[1].brick_id, self.brick_dokki.id)

        # Invalid parent-child combination must fail atomically with ZERO orphan Contact created
        before_count = Contact.objects.count()
        bad_resp = self.client.post(
            reverse('contact_create'),
            {
                'name': 'جهة اتصال يتيمة غير صالحة',
                'is_customer': '1',
                'address_title[]': ['فرع متضارب'],
                'address_area[]': [str(self.gov_cairo.id)],
                'address_brick[]': [str(self.brick_dokki.id)],
                'address_street[]': ['شارع'],
                'address_is_main_flag[]': ['1'],
            },
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertEqual(Contact.objects.count(), before_count)

    def test_contact_create_fail_closed_when_manage_scope_brick_has_no_assigned_areas(self):
        role = self._make_role('empty_brick_creator', ['contacts:contacts/create'], view_scope='all', manage_scope='brick')
        user = User.objects.create_user(
            username='empty_brick@example.com', email='empty_brick@example.com', password='Password123!', role=role
        )
        self.client.force_login(user)
        before_count = Contact.objects.count()
        resp = self.client.post(
            reverse('contact_create'),
            {
                'name': 'محاولة تجاوز النطاق',
                'is_customer': '1',
                'address_area[]': [str(self.gov_cairo.id)],
                'address_brick[]': [str(self.brick_nasr.id)],
                'address_is_main_flag[]': ['1'],
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Contact.objects.count(), before_count)

    def test_contact_edit_invalid_address_does_not_mutate_scalar_fields(self):
        self.client.force_login(self.super_user)
        c = Contact.objects.create(
            name='الاسم الأصلي',
            is_customer=True,
            status='customer',
            area=self.gov_cairo,
            brick=self.brick_nasr,
        )
        addr = ContactAddress.objects.create(
            contact=c, title='الفرع', area=self.gov_cairo, brick=self.brick_nasr, is_main=True
        )
        resp = self.client.post(
            reverse('contact_edit', args=[c.pk]),
            {
                'name': 'الاسم المعدل غير المحفوظ',
                'is_customer': '1',
                'address_id[]': [str(addr.id)],
                'address_title[]': ['الفرع'],
                'address_area[]': [str(self.gov_cairo.id)],
                'address_brick[]': [str(self.brick_dokki.id)],  # mismatched parent!
                'address_street[]': ['شارع'],
                'address_is_main_flag[]': ['1'],
            },
        )
        self.assertEqual(resp.status_code, 200)
        c.refresh_from_db()
        self.assertEqual(c.name, 'الاسم الأصلي')

    def test_search_apis_allow_edit_perm_use_arabic_normalization_and_manage_mode(self):
        role = self._make_role('edit_only_api_role', ['contacts:contacts/edit'], view_scope='all', manage_scope='brick')
        user = User.objects.create_user(
            username='edit_api@example.com', email='edit_api@example.com', password='Password123!', role=role
        )
        user.assigned_areas.add(self.brick_nasr)
        self.client.force_login(user)

        # Arabic normalization: القاهره (without ة) matches القاهرة
        area_resp = self.client.get(reverse('contacts_search_areas_api'), {'q': 'القاهره', 'mode': 'manage'})
        self.assertEqual(area_resp.status_code, 200)
        area_ids = [r['id'] for r in area_resp.json()['results']]
        self.assertEqual(area_ids, [self.gov_cairo.id])

        # Manage mode restricts bricks to assigned Nasr City only (excludes Dokki)
        brick_resp = self.client.get(reverse('contacts_search_bricks_api'), {'mode': 'manage'})
        self.assertEqual(brick_resp.status_code, 200)
        brick_ids = [r['id'] for r in brick_resp.json()['results']]
        self.assertEqual(brick_ids, [self.brick_nasr.id])

    def test_model_clean_and_admin_forms_enforce_area_brick_integrity(self):
        c = Contact.objects.create(name='عميل أدمن', is_customer=True, status='customer')
        bad_addr = ContactAddress(contact=c, title='خطأ', area=self.gov_cairo, brick=self.brick_dokki)
        with self.assertRaises(ValidationError):
            bad_addr.full_clean()

        contact_form = ContactAdminForm()
        self.assertIn(self.gov_cairo, contact_form.fields['area'].queryset)
        self.assertNotIn(self.brick_nasr, contact_form.fields['area'].queryset)
        self.assertIn(self.brick_nasr, contact_form.fields['brick'].queryset)
        self.assertNotIn(self.gov_cairo, contact_form.fields['brick'].queryset)

        addr_form = ContactAddressAdminForm()
        self.assertIn(self.gov_cairo, addr_form.fields['area'].queryset)
        self.assertNotIn(self.brick_nasr, addr_form.fields['area'].queryset)
        self.assertIn(self.brick_nasr, addr_form.fields['brick'].queryset)
        self.assertNotIn(self.gov_cairo, addr_form.fields['brick'].queryset)

from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, User
from activities.models import Visit
from contacts.models import Contact
from master_data.models import Area


class VisitDetailContactLinkTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.gov_cairo = Area.objects.create(name='القاهرة', code='CAI-VL', area_type='governorate')
        self.brick_nasr = Area.objects.create(
            name='مدينة نصر', code='NSR-VL', area_type='subarea', parent=self.gov_cairo
        )
        self.gov_giza = Area.objects.create(name='الجيزة', code='GIZ-VL', area_type='governorate')
        self.brick_dokki = Area.objects.create(
            name='الدقي', code='DOK-VL', area_type='subarea', parent=self.gov_giza
        )

        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'مدير النظام', 'is_super': True, 'is_active': True}
        )
        self.super_user = User.objects.create_superuser(
            username='super_vl@example.com',
            email='super_vl@example.com',
            password='Password123!',
            role=self.super_role,
        )

        self.contact = Contact.objects.create(
            name='صيدلية الأمل',
            code='C-VL-001',
            is_customer=True,
            status='customer',
            area=self.gov_cairo,
            brick=self.brick_nasr,
        )
        self.visit = Visit.objects.create(
            contact=self.contact,
            owner=self.super_user,
            created_by=self.super_user,
            date=timezone.localdate(),
            status='planned',
        )

    def _make_role_with_perms(self, name, codenames, activities_scope='all', contacts_scope='all'):
        from accounts.permission_registry import normalize_permission_codename
        role = Role.objects.create(name=name, display_name=name, is_active=True)
        ct = ContentType.objects.get_for_model(User)
        expanded = set(codenames)
        for code in list(expanded):
            if ':' in code:
                expanded.add(f"module:{code.split(':', 1)[0]}")
        for code in expanded:
            norm = normalize_permission_codename(code)
            perm = Permission.objects.filter(codename=norm).first() or Permission.objects.filter(codename=code).first()
            if not perm:
                perm = Permission.objects.create(codename=norm, content_type=ct, name=code)
            role.permissions.add(perm)
        RoleModuleScope.objects.create(
            role=role, module='activities', view_scope=activities_scope, manage_scope=activities_scope
        )
        RoleModuleScope.objects.create(
            role=role, module='contacts', view_scope=contacts_scope, manage_scope=contacts_scope
        )
        return role

    def test_authorized_viewer_sees_same_tab_contact_link_and_gps_modal_stays_plain(self):
        self.client.force_login(self.super_user)
        resp = self.client.get(reverse('visit_detail', args=[self.visit.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context['can_view_contact'])
        html = resp.content.decode('utf-8')
        contact_url = reverse('contact_detail', args=[self.contact.pk])
        self.assertIn(f'href="{contact_url}"', html)
        self.assertNotIn(f'href="{contact_url}" target="_blank"', html)
        self.assertNotIn('C-VL-001', html)
        # GPS modal customer name remains plain text (no anchor inside startVisitModal)
        modal_idx = html.find('id="startVisitModal"')
        if modal_idx != -1:
            modal_chunk = html[modal_idx:modal_idx + 1200]
            self.assertNotIn(f'href="{contact_url}"', modal_chunk)

    def test_active_started_visit_still_opens_contact_in_same_tab(self):
        self.visit.status = 'started'
        self.visit.started_at = timezone.now()
        self.visit.save(update_fields=['status', 'started_at'])
        self.client.force_login(self.super_user)
        resp = self.client.get(reverse('visit_detail', args=[self.visit.pk]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        contact_url = reverse('contact_detail', args=[self.contact.pk])
        self.assertIn(f'href="{contact_url}"', html)
        self.assertNotIn('target="_blank"', html.split('id="visit-customer-card"')[0][-300:] if 'id="visit-customer-card"' in html else '')

    def test_user_without_contact_view_perm_sees_plain_text(self):
        role = self._make_role_with_perms(
            'visit_only_role', ['activities:visits/view'], activities_scope='all', contacts_scope='all'
        )
        user = User.objects.create_user(
            username='visit_only@example.com', email='visit_only@example.com', password='Password123!', role=role
        )
        self.client.force_login(user)
        resp = self.client.get(reverse('visit_detail', args=[self.visit.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context['can_view_contact'])
        html = resp.content.decode('utf-8')
        contact_url = reverse('contact_detail', args=[self.contact.pk])
        self.assertNotIn(f'href="{contact_url}"', html)
        self.assertIn('صيدلية الأمل', html)

    def test_user_with_out_of_scope_contact_sees_plain_text(self):
        role = self._make_role_with_perms(
            'out_of_scope_contact_role',
            ['activities:visits/view', 'contacts:contacts/view'],
            activities_scope='all',
            contacts_scope='brick',
        )
        user = User.objects.create_user(
            username='giza_viewer@example.com', email='giza_viewer@example.com', password='Password123!', role=role
        )
        user.assigned_areas.add(self.brick_dokki)
        self.client.force_login(user)
        resp = self.client.get(reverse('visit_detail', args=[self.visit.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context['can_view_contact'])
        html = resp.content.decode('utf-8')
        contact_url = reverse('contact_detail', args=[self.contact.pk])
        self.assertNotIn(f'href="{contact_url}"', html)

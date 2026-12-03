import io
import openpyxl
from datetime import date

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog
from activities.models import Visit, VisitTemplate
from contacts.models import Contact, ContactActivity
from master_data.models import Area

User = get_user_model()


class ContactGoldClassificationTests(TestCase):
    """Comprehensive tests for Requirement B: Independent Gold Contacts classification."""

    def setUp(self):
        self.gov_cairo = Area.objects.create(code='GOV-GLD-CAI', name='القاهرة الذهبية', area_type='governorate')
        self.brick_nasr = Area.objects.create(code='BRK-GLD-NASR', name='مدينة نصر', area_type='subarea', parent=self.gov_cairo)
        self.gov_giza = Area.objects.create(code='GOV-GLD-GIZ', name='الجيزة', area_type='governorate')
        self.brick_dokki = Area.objects.create(code='BRK-GLD-DOK', name='الدقي', area_type='subarea', parent=self.gov_giza)

        self.superadmin_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'مدير النظام', 'is_super': True}
        )
        self.editor_no_gold_role, _ = Role.objects.get_or_create(
            name='test_contact_editor_nogold', defaults={'display_name': 'محرر عملاء بدون ذهبي'}
        )
        self.gold_manager_role, _ = Role.objects.get_or_create(
            name='test_gold_area_manager', defaults={'display_name': 'مدير منطقة ذهبي', 'is_area_manager': True}
        )

        base_perms = list(Permission.objects.filter(codename__in=[
            'module:contacts',
            'contacts:contacts/list',
            'contacts:contacts/view',
            'contacts:contacts/create',
            'contacts:contacts/edit',
            'contacts:contacts/export',
            'module:activities',
            'activities:visits/list',
            'activities:visits/view',
            'activities:visits/export',
            'activities:planned/list',
        ]))
        gold_perm = Permission.objects.get(codename='contacts:contacts/manage_gold')

        self.superadmin_role.permissions.add(*base_perms, gold_perm)
        self.editor_no_gold_role.permissions.set(base_perms)
        self.gold_manager_role.permissions.set(base_perms + [gold_perm])

        RoleModuleScope.objects.update_or_create(
            role=self.editor_no_gold_role, module='contacts',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.gold_manager_role, module='contacts',
            defaults={'view_scope': 'area', 'manage_scope': 'area'},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.gold_manager_role, module='activities',
            defaults={'view_scope': 'area', 'manage_scope': 'area'},
        )

        self.superadmin = User.objects.create_superuser(
            username='sa_gold@wea.com', email='sa_gold@wea.com', password='Password123!', role=self.superadmin_role
        )
        self.editor = User.objects.create_user(
            username='ed_nogold@wea.com', email='ed_nogold@wea.com', password='Password123!', role=self.editor_no_gold_role
        )
        self.cairo_mgr = User.objects.create_user(
            username='mgr_cairo_gold@wea.com', email='mgr_cairo_gold@wea.com', password='Password123!', role=self.gold_manager_role
        )
        self.cairo_mgr.assigned_areas.add(self.gov_cairo)

        self.gold_contact = Contact.objects.create(
            name='صيدلية الذهب القاهرة',
            is_customer=True,
            status='customer',
            account_type='Pharmacy',
            area=self.gov_cairo,
            brick=self.brick_nasr,
            is_gold=True,
            created_by=self.superadmin,
        )
        self.regular_contact = Contact.objects.create(
            name='عيادة عادية القاهرة',
            is_customer=True,
            status='lead',
            account_type='Clinic',
            area=self.gov_cairo,
            brick=self.brick_nasr,
            is_gold=False,
            created_by=self.superadmin,
        )
        self.giza_contact = Contact.objects.create(
            name='صيدلية الجيزة الخارجية',
            is_customer=True,
            status='customer',
            account_type='Pharmacy',
            area=self.gov_giza,
            brick=self.brick_dokki,
            is_gold=False,
            created_by=self.superadmin,
        )

    def test_default_is_gold_false_and_independent(self):
        c = Contact.objects.create(name='عميل افتراضي', is_customer=True, status='lead', is_kol=True)
        self.assertFalse(c.is_gold)
        self.assertTrue(c.is_kol)
        self.assertEqual(c.status, 'lead')

    def test_initial_permission_seeding_superadmin_only(self):
        for role_name in ('manager', 'accountant', 'rep', 'medical_rep'):
            role = Role.objects.filter(name=role_name).first()
            if role:
                self.assertFalse(role.permissions.filter(codename='contacts:contacts/manage_gold').exists())
        sa = Role.objects.filter(name='superadmin').first()
        self.assertTrue(sa.permissions.filter(codename='contacts:contacts/manage_gold').exists())

    def test_toggle_gold_permission_and_scope_idor(self):
        # 1. Editor WITHOUT manage_gold gets 403
        client = Client()
        client.force_login(self.editor)
        res = client.post(reverse('contact_toggle_gold', args=[self.regular_contact.pk]))
        self.assertEqual(res.status_code, 403)
        self.regular_contact.refresh_from_db()
        self.assertFalse(self.regular_contact.is_gold)

        # 2. Cairo manager WITH manage_gold cannot toggle Giza contact (IDOR)
        client.force_login(self.cairo_mgr)
        res_idor = client.post(reverse('contact_toggle_gold', args=[self.giza_contact.pk]))
        self.assertEqual(res_idor.status_code, 403)
        self.giza_contact.refresh_from_db()
        self.assertFalse(self.giza_contact.is_gold)

        # 3. Cairo manager CAN toggle Cairo contact -> writes audit log & ContactActivity
        res_ok = client.post(
            reverse('contact_toggle_gold', args=[self.regular_contact.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_ok.status_code, 200)
        data = res_ok.json()
        self.assertTrue(data['success'])
        self.assertTrue(data['is_gold'])
        self.regular_contact.refresh_from_db()
        self.assertTrue(self.regular_contact.is_gold)
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='CONTACT_GOLD_UPDATED', record_id=str(self.regular_contact.pk)).exists()
        )
        self.assertTrue(
            ContactActivity.objects.filter(contact=self.regular_contact, title__icontains='Gold').exists()
        )

    def test_contact_edit_preserves_is_gold_when_user_lacks_manage_gold(self):
        """An editor without manage_gold editing a Gold contact must NOT accidentally clear is_gold."""
        client = Client()
        client.force_login(self.editor)
        res = client.post(reverse('contact_edit', args=[self.gold_contact.pk]), {
            'name': 'صيدلية الذهب المعدلة',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'area_id': self.gov_cairo.id,
            'brick_id': self.brick_nasr.id,
            'mobile_number': '01011223344',
            # Forged is_gold=off or omitted
        })
        self.assertEqual(res.status_code, 302)
        self.gold_contact.refresh_from_db()
        self.assertEqual(self.gold_contact.name, 'صيدلية الذهب المعدلة')
        self.assertTrue(self.gold_contact.is_gold)

    def test_contacts_list_and_export_gold_filter(self):
        client = Client()
        client.force_login(self.superadmin)

        res_yes = client.get(reverse('contacts_list') + '?is_gold=yes')
        self.assertEqual(res_yes.status_code, 200)
        names_yes = [c.name for c in res_yes.context['contacts']]
        self.assertIn(self.gold_contact.name, names_yes)
        self.assertNotIn(self.regular_contact.name, names_yes)
        self.assertContains(res_yes, 'Gold')

        res_no = client.get(reverse('contacts_list') + '?is_gold=no')
        self.assertEqual(res_no.status_code, 200)
        names_no = [c.name for c in res_no.context['contacts']]
        self.assertNotIn(self.gold_contact.name, names_no)
        self.assertIn(self.regular_contact.name, names_no)

        # Export respects is_gold=yes and includes Gold column
        res_exp = client.get(reverse('contacts_export') + '?is_gold=yes')
        self.assertEqual(res_exp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(res_exp.content))
        ws = wb.active
        all_text = ' '.join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
        self.assertIn(self.gold_contact.name, all_text)
        self.assertNotIn(self.regular_contact.name, all_text)
        self.assertIn('عميل ذهبي (Gold)', all_text)

    def test_visits_list_export_and_planned_drawer_gold_filter(self):
        tpl = VisitTemplate.objects.create(name='Gold Test Template', display_name_ar='قالب اختبار ذهبي', active=True)
        v_gold = Visit.objects.create(
            contact=self.gold_contact, template=tpl, owner=self.superadmin,
            date=date.today(), status='finished', approval_status='approved',
        )
        v_reg = Visit.objects.create(
            contact=self.regular_contact, template=tpl, owner=self.superadmin,
            date=date.today(), status='finished', approval_status='approved',
        )

        client = Client()
        client.force_login(self.superadmin)

        res_v_yes = client.get(reverse('visits_list') + '?is_gold=yes')
        self.assertEqual(res_v_yes.status_code, 200)
        visit_ids_yes = [v.pk for v in res_v_yes.context['visits']]
        self.assertIn(v_gold.pk, visit_ids_yes)
        self.assertNotIn(v_reg.pk, visit_ids_yes)

        res_v_no = client.get(reverse('visits_list') + '?is_gold=no')
        visit_ids_no = [v.pk for v in res_v_no.context['visits']]
        self.assertNotIn(v_gold.pk, visit_ids_no)
        self.assertIn(v_reg.pk, visit_ids_no)

        # Planned visits drawer AJAX endpoint respects is_gold=yes
        res_drawer = client.get(
            reverse('planned_visits_list') + '?action=load_contacts&is_gold=yes',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_drawer.status_code, 200)
        payload = res_drawer.json()
        self.assertTrue(payload['success'])
        returned_ids = [c['id'] for c in payload['contacts']]
        self.assertIn(self.gold_contact.pk, returned_ids)
        self.assertNotIn(self.regular_contact.pk, returned_ids)
        self.assertTrue(all(c['is_gold'] for c in payload['contacts']))

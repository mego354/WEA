"""
Tests for Role.is_rep=True responsible-role eligibility, Role Settings UI & audit trail,
application-wide responsible-user filter decoupling (`المسؤول` vs `المنشئ`),
Finance Dashboard AR drill-down safety, and Reports `rep` filter remaining unrestricted.
"""

from django.test import TestCase, Client
from django.urls import reverse

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog, User
from contacts.models import Contact
from contacts.responsibility_service import (
    get_eligible_responsible_users_queryset,
    resolve_responsible_map_for_contacts,
)
from master_data.filter_utils import (
    get_visible_responsible_user_filter_data,
    get_visible_user_filter_data,
)
from master_data.models import Area


class ResponsibleRoleEligibilityAndFilterAlignmentTests(TestCase):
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
        cls.mgr_role, _ = Role.objects.get_or_create(
            name='manager',
            defaults={'display_name': 'مدير منطقة', 'is_area_manager': True, 'is_rep': False, 'is_active': True},
        )
        cls.acct_role, _ = Role.objects.get_or_create(
            name='accountant',
            defaults={'display_name': 'محاسب', 'is_rep': False, 'is_active': True},
        )

        cls.cairo = Area.objects.create(code='RF-CAI', name='القاهرة', area_type='governorate')
        cls.nasr = Area.objects.create(code='RF-NSR', name='مدينة نصر', area_type='subarea', parent=cls.cairo)

        cls.admin = User.objects.create_superuser(username='rf_admin', password='p', name='المدير الأعلى', role=cls.super_role)
        cls.mgr = User.objects.create_user(username='rf_mgr', password='p', name='مدير القاهرة', role=cls.mgr_role)
        cls.mgr.assigned_areas.add(cls.cairo)
        cls.acct = User.objects.create_user(username='rf_acct', password='p', name='المحاسب الأول', role=cls.acct_role)
        cls.rep = User.objects.create_user(username='rf_rep', password='p', name='مندوب نصر', role=cls.rep_role)
        cls.rep.assigned_areas.add(cls.nasr)

        cls.contact = Contact.objects.create(
            name='صيدلية الاختبار', area=cls.cairo, brick=cls.nasr,
            status='customer', is_customer=True, created_by=cls.acct,
        )

    def test_only_active_is_rep_roles_qualify_and_toggling_takes_immediate_effect(self):
        qs_ids = set(get_eligible_responsible_users_queryset(viewer=self.admin).values_list('id', flat=True))
        self.assertIn(self.rep.id, qs_ids)
        self.assertNotIn(self.mgr.id, qs_ids)
        self.assertNotIn(self.acct.id, qs_ids)

        # Toggle mgr_role.is_rep via Role Settings POST -> immediate effect + audit log
        client = Client()
        client.force_login(self.admin)
        resp = client.post(reverse('role_edit', args=[self.mgr_role.pk]), {
            'display_name': self.mgr_role.display_name,
            'description': '',
            'is_active': 'on',
            'is_area_manager': 'on',
            'is_rep': 'on',
        })
        self.assertEqual(resp.status_code, 302)
        self.mgr_role.refresh_from_db()
        self.assertTrue(self.mgr_role.is_rep)

        qs_ids_after = set(get_eligible_responsible_users_queryset(viewer=self.admin).values_list('id', flat=True))
        self.assertIn(self.mgr.id, qs_ids_after)

        # Verify audit log captured previous_values & new_values for is_rep
        log = SecurityAuditLog.objects.filter(action_type='ROLE_UPDATED', target_role=self.mgr_role).order_by('-id').first()
        self.assertIsNotNone(log)
        self.assertEqual(log.previous_values.get('is_rep'), False)
        self.assertEqual(log.new_values.get('is_rep'), True)

        # Revert is_rep -> immediately disappears again
        self.mgr_role.is_rep = False
        self.mgr_role.save(update_fields=['is_rep'])
        qs_ids_reverted = set(get_eligible_responsible_users_queryset(viewer=self.admin).values_list('id', flat=True))
        self.assertNotIn(self.mgr.id, qs_ids_reverted)

    def test_non_superadmin_cannot_modify_role_settings(self):
        client = Client()
        client.force_login(self.rep)
        resp = client.post(reverse('role_edit', args=[self.mgr_role.pk]), {'display_name': 'Hack', 'is_rep': 'on'})
        self.assertEqual(resp.status_code, 403)

    def test_creator_filter_decoupled_from_responsible_filter(self):
        # Creator helper includes non-rep creators (acct, mgr, admin)
        _, creator_map, _, _ = get_visible_user_filter_data(self.admin, 'contacts')
        self.assertIn(self.acct.id, creator_map)
        self.assertIn(self.mgr.id, creator_map)
        self.assertIn(self.rep.id, creator_map)

        # Responsible helper includes ONLY is_rep=True users
        _, resp_map, _, _ = get_visible_responsible_user_filter_data(self.admin, 'contacts')
        self.assertIn(self.rep.id, resp_map)
        self.assertNotIn(self.acct.id, resp_map)
        self.assertNotIn(self.mgr.id, resp_map)

    def test_contacts_and_sales_api_enforce_eligible_responsible_users_while_preserving_creators(self):
        client = Client()
        client.force_login(self.admin)

        # Filtering Contacts by created_by=acct (non-rep) still finds the contact!
        r_creator = client.get(reverse('contacts_list'), {'created_by': str(self.acct.id)})
        self.assertEqual(r_creator.status_code, 200)
        self.assertContains(r_creator, 'صيدلية الاختبار')

        # Filtering Contacts by responsible_user=rep (eligible) finds the contact
        r_resp_ok = client.get(reverse('contacts_list'), {'responsible_user': str(self.rep.id)})
        self.assertEqual(r_resp_ok.status_code, 200)
        self.assertContains(r_resp_ok, 'صيدلية الاختبار')

        # Filtering Sales customers search API by responsible_user=rep returns contact; non-rep acct returns empty
        r_api_ok = client.get(reverse('sales_customers_search_api'), {'responsible_user': str(self.rep.id)})
        self.assertEqual(r_api_ok.status_code, 200)
        self.assertGreaterEqual(r_api_ok.json()['count'], 1)

        r_api_non_rep = client.get(reverse('sales_customers_search_api'), {'responsible_user': str(self.acct.id)})
        self.assertEqual(r_api_non_rep.status_code, 200)
        self.assertEqual(r_api_non_rep.json()['count'], 0)

    def test_reports_performance_rep_filter_remains_unrestricted_by_is_rep(self):
        """Decision 4: /performance/overview/ & /reports/ keep all in-scope active users (including managers/accountants)."""
        client = Client()
        client.force_login(self.admin)
        resp = client.get(reverse('performance_overview'))
        self.assertEqual(resp.status_code, 200)
        rep_option_vals = {o['value'] for o in resp.context['rep_options']}
        self.assertIn(str(self.rep.id), rep_option_vals)
        self.assertIn(str(self.mgr.id), rep_option_vals)
        self.assertIn(str(self.acct.id), rep_option_vals)

    def test_toggling_is_rep_on_accountant_does_not_auto_provision_rep_warehouse_or_vault(self):
        """Enabling Role.is_rep=True on Accountant must not silently provision rep custody warehouse/vault on save/login."""
        from inventory.models import Warehouse
        from treasury.models import Vault

        orig = self.acct_role.is_rep
        self.acct_role.is_rep = True
        self.acct_role.save(update_fields=['is_rep'])
        try:
            wh_before = Warehouse.objects.filter(assigned_user=self.acct).count()
            v_before = Vault.objects.filter(assigned_user=self.acct).count()
            # Trigger User post_save (both login update_fields=['last_login'] and general save)
            self.acct.save(update_fields=['last_login'])
            self.acct.save()
            self.assertEqual(Warehouse.objects.filter(assigned_user=self.acct).count(), wh_before)
            self.assertEqual(Vault.objects.filter(assigned_user=self.acct).count(), v_before)
            # Yet Accountant DOES qualify for brick-based responsibility when Role.is_rep=True
            ids = set(get_eligible_responsible_users_queryset(viewer=self.admin).values_list('id', flat=True))
            self.assertIn(self.acct.id, ids)
        finally:
            self.acct_role.is_rep = orig
            self.acct_role.save(update_fields=['is_rep'])

    def test_resolve_scoped_responsible_filter_defaults_to_eligible_reps_when_map_omitted(self):
        from django.test import RequestFactory
        from master_data.filter_utils import resolve_scoped_responsible_filter

        req = RequestFactory().get('/contacts/', {'responsible_user': str(self.acct.id)})
        req.user = self.admin
        filtered_qs, auth_users, _, _, _ = resolve_scoped_responsible_filter(
            req, Contact.objects.all(), 'contacts', 'contact'
        )
        self.assertEqual(auth_users, [])
        self.assertEqual(filtered_qs.count(), 0)

    def test_finance_dashboard_ar_drilldown_omits_non_rep_handler_but_keeps_eligible_rep(self):
        client = Client()
        client.force_login(self.admin)

        # Filtering Finance Dashboard by non-rep Accountant must NOT forward responsible_user=<acct> to AR drilldown
        r_acct = client.get(reverse('accounting_dashboard'), {'responsible_user': str(self.acct.id)})
        self.assertEqual(r_acct.status_code, 200)
        self.assertNotIn(f"responsible_user={self.acct.id}", r_acct.context['ar_drilldown_qs'])

        # Filtering Finance Dashboard by eligible Rep DOES forward responsible_user=<rep> to AR drilldown
        r_rep = client.get(reverse('accounting_dashboard'), {'responsible_user': str(self.rep.id)})
        self.assertEqual(r_rep.status_code, 200)
        self.assertIn(f"responsible_user={self.rep.id}", r_rep.context['ar_drilldown_qs'])

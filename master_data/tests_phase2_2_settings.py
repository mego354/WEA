import re
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, SecurityAuditLog, User
from activities.models import Visit, VisitTemplate
from activities.services import create_and_start_unplanned_visit
from contacts.models import Contact, ContactAddress
from master_data.models import Area, CompanyProfile, LocationSettings


class Phase22SettingsCleanupAndHubsTests(TestCase):
    """Phase 2.2 regression tests: 6 Settings hubs, removed obsolete role pickers,
    Branding validation, verify_unplanned_visit_distance enforcement, and retired pages.
    """

    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')

    def setUp(self):
        self.superadmin = User.objects.create_superuser(
            username='p22_sa@wea.com',
            email='p22_sa@wea.com',
            password='Password123!',
        )
        self.rep_role = Role.objects.get(name='rep')
        self.custom_loc_role = Role.objects.create(
            name='loc_only_p22',
            display_name='مسؤول مواقع فقط',
            is_active=True,
        )
        self.custom_loc_role.permissions.add(
            Permission.objects.get(codename='module:settings'),
            Permission.objects.get(codename='settings:location/manage'),
        )

        self.rep = User.objects.create_user(
            username='p22_rep@wea.com',
            email='p22_rep@wea.com',
            password='Password123!',
            role=self.rep_role,
            is_active=True,
        )
        self.loc_only_user = User.objects.create_user(
            username='p22_loc@wea.com',
            email='p22_loc@wea.com',
            password='Password123!',
            role=self.custom_loc_role,
            is_active=True,
        )

        self.cairo = Area.objects.create(name='القاهرة p22', code='P22-CAI', area_type='governorate')
        self.nasr = Area.objects.create(name='مدينة نصر p22', code='P22-NSR', area_type='subarea', parent=self.cairo)
        self.rep.assigned_areas.add(self.nasr)

        self.customer = Contact.objects.create(
            name='صيدلية اختبار p22',
            is_customer=True,
            status='customer',
            account_type='Pharmacy',
            area=self.cairo,
            brick=self.nasr,
            created_by=self.superadmin,
        )
        self.address = ContactAddress.objects.create(
            contact=self.customer,
            title='الفرع الرئيسي',
            street_address='شارع عباس العقاد',
            area=self.cairo,
            brick=self.nasr,
            latitude=30.0561,
            longitude=31.3301,
            is_main=True,
        )
        self.template = VisitTemplate.objects.create(
            name='P22 Template',
            display_name_ar='قالب p22',
            allow_unplanned=True,
            active=True,
        )

    # ------------------------------------------------------------------
    # 1. Six Settings Hubs & Permission-Aware Navigation
    # ------------------------------------------------------------------
    def test_sidebar_settings_has_exactly_six_hubs_and_no_dead_links(self):
        self.client.force_login(self.superadmin)
        res = self.client.get(reverse('branding_settings'))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode('utf-8')
        sub_start = html.index('id="submenu-settings"')
        sub_end = html.index('</div>', sub_start)
        submenu_html = html[sub_start:sub_end]

        nav_items = re.findall(r'data-erp-nav-item="([^"]+)"', submenu_html)
        self.assertEqual(
            nav_items,
            [
                'settings_users_hub',
                'settings_field_hub',
                'areas_settings',
                'settings_company_hub',
                'report_groups_settings',
                'settings_hr_hub',
                'settings_accounting_hub',
                'settings_system_hub',
            ],
        )
        self.assertEqual(len(nav_items), len(set(nav_items)), "Duplicate Settings hub links found")
        for dead in ('expenses_settings', 'tickets_settings', 'requests_settings', '/settings/expenses/', '/settings/tickets/', '/settings/requests/'):
            self.assertNotIn(dead, submenu_html)

    def test_permission_aware_hub_entry_url_and_subtabs(self):
        """A user with only settings:location/manage sees Hub 2 linking directly to /settings/location/."""
        self.client.force_login(self.loc_only_user)
        res = self.client.get(reverse('location_settings'))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode('utf-8')
        sub_start = html.index('id="submenu-settings"')
        sub_end = html.index('</div>', sub_start)
        submenu_html = html[sub_start:sub_end]

        nav_items = re.findall(r'data-erp-nav-item="([^"]+)"', submenu_html)
        self.assertEqual(nav_items, ['settings_field_hub'])
        self.assertIn(f'href="{reverse("location_settings")}"', submenu_html)
        # Sub-tabs only show authorized tabs (location), never unauthorized ones
        self.assertNotIn(reverse('visit_templates_list'), html)
        self.assertNotIn(reverse('agreements_settings'), html)

    def test_all_grouped_hub_pages_load_with_tabs_for_superadmin(self):
        self.client.force_login(self.superadmin)
        grouped_urls = [
            ('users_list', 'roles_list'),
            ('roles_list', 'users_settings'),
            ('users_settings', 'users_list'),
            ('visit_templates_list', 'location_settings'),
            ('location_settings', 'agreements_settings'),
            ('agreements_settings', 'visit_templates_list'),
            ('branding_settings', 'inventory_settings'),
            ('sales_settings', 'purchase_settings'),
            ('purchase_settings', 'branding_settings'),
            ('inventory_settings', 'sales_settings'),
            ('audit_logs_list', 'r2_storage_settings'),
            ('r2_storage_settings', 'audit_logs_list'),
        ]
        for page_name, expected_sibling in grouped_urls:
            res = self.client.get(reverse(page_name))
            self.assertEqual(res.status_code, 200, f"Hub page {page_name} failed")
            html = res.content.decode('utf-8')
            self.assertIn(reverse(expected_sibling), html, f"Sibling tab {expected_sibling} missing on {page_name}")

    # ------------------------------------------------------------------
    # 2. Obsolete Role-Picker Controls Removed & Non-Mutable
    # ------------------------------------------------------------------
    def test_inventory_and_location_templates_hide_obsolete_role_controls(self):
        self.client.force_login(self.superadmin)

        inv_html = self.client.get(reverse('inventory_settings')).content.decode('utf-8')
        for obsolete in ('roles_can_stock_in', 'roles_can_stock_out', 'roles_can_transfer'):
            self.assertNotIn(obsolete, inv_html)

        loc_html = self.client.get(reverse('location_settings')).content.decode('utf-8')
        for obsolete in ('roles_can_bypass_distance_creation', 'roles_can_bypass_distance_ending'):
            self.assertNotIn(obsolete, loc_html)

    def test_tampered_post_cannot_mutate_obsolete_role_m2ms(self):
        self.client.force_login(self.superadmin)
        profile = CompanyProfile.get_settings()
        profile.roles_can_stock_in.clear()
        profile.roles_can_stock_out.clear()
        profile.roles_can_transfer.clear()

        res_inv = self.client.post(reverse('inventory_settings'), {
            'is_expiry_mandatory': 'on',
            'is_batch_mandatory': 'on',
            'roles_can_stock_in': [str(self.rep_role.id)],
            'roles_can_stock_out': [str(self.rep_role.id)],
            'roles_can_transfer': [str(self.rep_role.id)],
        })
        self.assertEqual(res_inv.status_code, 302)
        profile.refresh_from_db()
        self.assertEqual(profile.roles_can_stock_in.count(), 0)
        self.assertEqual(profile.roles_can_stock_out.count(), 0)
        self.assertEqual(profile.roles_can_transfer.count(), 0)
        self.assertTrue(profile.is_expiry_mandatory)
        self.assertTrue(profile.is_batch_mandatory)

        loc = LocationSettings.get_settings()
        loc.roles_can_bypass_distance_creation.clear()
        loc.roles_can_bypass_distance_ending.clear()

        res_loc = self.client.post(reverse('location_settings'), {
            'tolerance': '350',
            'verify_visits': '1',
            'distance_governance_submitted': '1',
            'roles_can_bypass_distance_creation': [str(self.rep_role.id)],
            'roles_can_bypass_distance_ending': [str(self.rep_role.id)],
        })
        self.assertEqual(res_loc.status_code, 302)
        loc.refresh_from_db()
        self.assertEqual(loc.roles_can_bypass_distance_creation.count(), 0)
        self.assertEqual(loc.roles_can_bypass_distance_ending.count(), 0)

    # ------------------------------------------------------------------
    # 3. Branding Settings Fixes (commercial_registry + email validation)
    # ------------------------------------------------------------------
    def test_branding_settings_renders_commercial_registry_and_email_input(self):
        self.client.force_login(self.superadmin)
        res = self.client.get(reverse('branding_settings'))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode('utf-8')
        self.assertIn('name="commercial_registry"', html)
        self.assertIn('type="email"', html)
        self.assertIn('name="email"', html)
        self.assertNotIn('<textarea name="email"', html)

    def test_branding_settings_rejects_invalid_email_and_saves_valid_with_audit(self):
        self.client.force_login(self.superadmin)
        before_audit = SecurityAuditLog.objects.filter(action_type='SETTINGS_UPDATED').count()

        # Invalid email -> HTTP 400, does not save
        bad_res = self.client.post(reverse('branding_settings'), {
            'company_name': 'شركة اختبار',
            'commercial_registry': 'CR-999',
            'email': 'not-an-email',
        })
        self.assertEqual(bad_res.status_code, 400)
        self.assertIn('CR-999', bad_res.content.decode('utf-8'))
        self.assertNotEqual(CompanyProfile.get_settings().email, 'not-an-email')
        self.assertEqual(SecurityAuditLog.objects.filter(action_type='SETTINGS_UPDATED').count(), before_audit)

        # Valid email -> 302, saves commercial_registry + email, writes audit log
        good_res = self.client.post(reverse('branding_settings'), {
            'company_name': 'شركة وي فارما الرسمية',
            'commercial_registry': 'CR-2026-88',
            'tax_id': 'TAX-555',
            'phone': '01099887766',
            'address': 'القاهرة الجديدة',
            'email': 'finance@weapharma.com',
        })
        self.assertEqual(good_res.status_code, 302)
        profile = CompanyProfile.get_settings()
        self.assertEqual(profile.commercial_registry, 'CR-2026-88')
        self.assertEqual(profile.email, 'finance@weapharma.com')
        self.assertEqual(SecurityAuditLog.objects.filter(action_type='SETTINGS_UPDATED').count(), before_audit + 1)

    def test_branding_settings_blocks_unauthorized_user(self):
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(reverse('branding_settings')).status_code, 403)
        self.assertEqual(self.client.post(reverse('branding_settings'), {'company_name': 'Hack'}).status_code, 403)

    # ------------------------------------------------------------------
    # 4. Location Settings: verify_unplanned_visit_distance End-to-End
    # ------------------------------------------------------------------
    def test_verify_unplanned_visit_distance_setting_governs_backend_enforcement(self):
        self.client.force_login(self.superadmin)
        # Turn verify_visits=True AND verify_unplanned_visit_distance=True
        res_on = self.client.post(reverse('location_settings'), {
            'tolerance': '200',
            'verify_visits': '1',
            'verify_unplanned_visit_distance': 'on',
            'distance_governance_submitted': '1',
        })
        self.assertEqual(res_on.status_code, 302)
        loc = LocationSettings.get_settings()
        self.assertTrue(loc.verify_visits)
        self.assertTrue(loc.verify_unplanned_visit_distance)

        # Rep far away (~10km) WITHOUT activities:visits/bypass_gps must be blocked
        with self.assertRaises(ValidationError):
            create_and_start_unplanned_visit(
                user=self.rep,
                contact=self.customer,
                template=self.template,
                contact_address_id=self.address.id,
                lat=30.1500,
                lng=31.4300,
            )
        self.assertEqual(Visit.objects.filter(owner=self.rep).count(), 0)

        # Turn verify_unplanned_visit_distance OFF while keeping verify_visits ON
        res_off = self.client.post(reverse('location_settings'), {
            'tolerance': '200',
            'verify_visits': '1',
            'distance_governance_submitted': '1',
        })
        self.assertEqual(res_off.status_code, 302)
        loc = LocationSettings.get_settings()
        self.assertTrue(loc.verify_visits)
        self.assertFalse(loc.verify_unplanned_visit_distance)

        # Now unplanned start succeeds even when far away
        visit = create_and_start_unplanned_visit(
            user=self.rep,
            contact=self.customer,
            template=self.template,
            contact_address_id=self.address.id,
            lat=30.1500,
            lng=31.4300,
        )
        self.assertEqual(visit.status, 'started')
        self.assertFalse(visit.location_verified)

    # ------------------------------------------------------------------
    # 5. Retired Dead Settings Pages Safe Handling
    # ------------------------------------------------------------------
    def test_retired_settings_pages_redirect_for_admin_and_403_for_rep(self):
        self.client.force_login(self.rep)
        for name in ('expenses_settings', 'tickets_settings', 'requests_settings'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)

        self.client.force_login(self.superadmin)
        for name in ('expenses_settings', 'tickets_settings', 'requests_settings', 'expenses_export', 'tickets_export', 'requests_export'):
            res = self.client.get(reverse(name))
            self.assertEqual(res.status_code, 302, f"Expected controlled redirect for {name}")
            self.assertEqual(res['Location'], reverse('branding_settings'))

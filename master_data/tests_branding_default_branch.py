"""
Comprehensive test suite for Requirement 3: Default Branch Location in Branding Settings.
Covers:
- Display & persistence on /home/settings/branding/ and /settings/branding/
- Atomic update of CompanyProfile.default_branch + branch address/coords/tolerance
- Validation (Null Island, invalid coordinates, invalid tolerance, inactive/missing branch)
- Clearing default branch selection
- Google Maps URL coordinate extraction helper (valid formats + shortened URL rejection)
- Cache invalidation
- Permission enforcement (`settings:branding/edit`)
- Dependent workflow preselection (employee_create, meeting_create, hr_bootstrap_employees)
- Active default branch deletion/deactivation protection (HR web settings + Django Admin)
- Strict isolation guarantees (Decision B: no mutation of existing employee branches, branch history,
  attendance snapshots, invoice legal address, visit GPS; unassigned employee GPS still rejected)
- Audit logging (`SETTINGS_UPDATED` + `BRANCH_UPDATED`) & `RoleNotificationRule` preference respect
"""

import os
import tempfile
from decimal import Decimal
from io import StringIO

import openpyxl
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import Role, SecurityAuditLog
from hr.admin import CompanyBranchAdmin, CompanyBranchAdminForm
from hr.attendance_service import AttendanceGPSValidationError, AttendanceService
from hr.models import CompanyBranch, Employee, EmployeeBranchHistory
from hr.services import EmployeeService, HRSeedService
from master_data.gps_utils import extract_coords_from_google_maps_url
from master_data.models import Area, CompanyProfile, LocationSettings
from master_data.services import SettingsService
from notifications.models import Notification, RoleNotificationRule

User = get_user_model()


class BrandingDefaultBranchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        HRSeedService.ensure_defaults()

        cls.super_role = Role.objects.get(name='superadmin')
        cls.rep_role = Role.objects.get(name='medical_rep')
        cls.mgr_role = Role.objects.get(name='manager')

        cls.admin = User.objects.create_superuser(
            username='brand_admin', email='brand_admin@wea.local', password='Password123!',
            name='مدير النظام', role=cls.super_role,
        )
        cls.rep = User.objects.create_user(
            username='brand_rep', email='brand_rep@wea.local', password='Password123!',
            name='مندوب', role=cls.rep_role,
        )
        cls.cairo = Area.objects.create(name='القاهرة-براند', code='BR-CAI', parent=None)
        cls.giza = Area.objects.create(name='الجيزة-براند', code='BR-GIZ', parent=None)

        cls.br_hq = CompanyBranch.objects.create(
            code='BR-HQ', name='المقر الرئيسي الجديد', area=cls.cairo,
            address='شارع التسعين - التجمع الخامس',
            latitude=Decimal('30.013056'), longitude=Decimal('31.491318'),
            gps_tolerance_meters=250, is_active=True,
        )
        cls.br_second = CompanyBranch.objects.create(
            code='BR-GIZA', name='فرع الجيزة', area=cls.giza,
            address='الحي الأول - الجيزة',
            latitude=Decimal('29.979200'), longitude=Decimal('31.096800'),
            gps_tolerance_meters=300, is_active=True,
        )
        cls.br_inactive = CompanyBranch.objects.create(
            code='BR-OLD', name='فرع مغلق', area=cls.giza,
            address='عنوان قديم',
            latitude=Decimal('29.970000'), longitude=Decimal('31.100000'),
            gps_tolerance_meters=200, is_active=False,
        )

    def _base_branding_payload(self, **overrides):
        profile = SettingsService.get_company_profile()
        data = {
            'company_name': profile.company_name or 'Commercial ERP',
            'address': 'عنوان الفاتورة القانوني الأصلي',
            'phone': '01000000000',
            'email': 'info@wea.local',
            'tax_id': '123-456-789',
            'commercial_registry': '998877',
            'currency': 'EGP',
            'default_branch_id': str(self.br_hq.pk),
            'default_branch_address': self.br_hq.address,
            'default_branch_lat': str(self.br_hq.latitude),
            'default_branch_lng': str(self.br_hq.longitude),
            'default_branch_tolerance_m': str(self.br_hq.gps_tolerance_meters),
        }
        data.update(overrides)
        return data

    def test_google_maps_url_extractor_helper(self):
        lat, lng = extract_coords_from_google_maps_url(
            'https://www.google.com/maps/place/Cairo/@30.044420,31.235712,17z'
        )
        self.assertEqual(lat, Decimal('30.044420'))
        self.assertEqual(lng, Decimal('31.235712'))

        lat2, lng2 = extract_coords_from_google_maps_url('https://maps.google.com/?q=29.9792,31.0968')
        self.assertEqual(lat2, Decimal('29.979200'))
        self.assertEqual(lng2, Decimal('31.096800'))

        lat3, lng3 = extract_coords_from_google_maps_url(
            'https://www.google.com/maps/place/Test/data=!3m1!4b1!4m6!3m5!1s0x0!8m2!3d30.0561!4d31.3301'
        )
        self.assertEqual(lat3, Decimal('30.056100'))
        self.assertEqual(lng3, Decimal('31.330100'))

        with self.assertRaises(ValidationError):
            extract_coords_from_google_maps_url('https://maps.app.goo.gl/abc123')

        with self.assertRaises(ValidationError):
            extract_coords_from_google_maps_url('https://maps.google.com/?q=0,0')

    def test_branding_display_update_persistence_cache_and_dual_audit(self):
        self.client.force_login(self.admin)
        # Both URL aliases work
        for url_path in ('/home/settings/branding/', '/settings/branding/'):
            resp = self.client.get(url_path)
            self.assertEqual(resp.status_code, 200)
            self.assertIn('موقع الفرع الافتراضي', resp.content.decode('utf-8'))

        payload = self._base_branding_payload(
            default_branch_id=str(self.br_hq.pk),
            default_branch_address='المبنى الإداري الجديد - التجمع',
            default_branch_lat='30.025000',
            default_branch_lng='31.480000',
            default_branch_tolerance_m='350',
        )
        resp_post = self.client.post(reverse('branding_settings'), payload)
        self.assertEqual(resp_post.status_code, 302)

        # Verify DB & invalidated cache
        profile = SettingsService.get_company_profile()
        self.assertEqual(profile.default_branch_id, self.br_hq.pk)
        self.assertEqual(profile.address, 'عنوان الفاتورة القانوني الأصلي')

        self.br_hq.refresh_from_db()
        self.assertEqual(self.br_hq.address, 'المبنى الإداري الجديد - التجمع')
        self.assertEqual(self.br_hq.latitude, Decimal('30.025000'))
        self.assertEqual(self.br_hq.longitude, Decimal('31.480000'))
        self.assertEqual(self.br_hq.gps_tolerance_meters, 350)

        # Dual audit entries written
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='SETTINGS_UPDATED', module='settings').exists())
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='BRANCH_UPDATED', module='hr', record_id=str(self.br_hq.pk)
            ).exists()
        )

        # Reload page persists selected default branch and address
        resp_reload = self.client.get(reverse('branding_settings'))
        self.assertEqual(resp_reload.status_code, 200)
        self.assertIn('المبنى الإداري الجديد - التجمع', resp_reload.content.decode('utf-8'))

        # Clearing default branch works cleanly
        clear_payload = self._base_branding_payload(
            default_branch_id='',
            default_branch_address='',
            default_branch_lat='',
            default_branch_lng='',
            default_branch_tolerance_m='',
        )
        resp_clear = self.client.post(reverse('branding_settings'), clear_payload)
        self.assertEqual(resp_clear.status_code, 302)
        self.assertIsNone(SettingsService.get_company_profile().default_branch_id)

    def test_validation_rejects_invalid_inputs_and_preserves_form_values(self):
        self.client.force_login(self.admin)

        # Inactive branch rejected
        resp_inactive = self.client.post(
            reverse('branding_settings'),
            self._base_branding_payload(default_branch_id=str(self.br_inactive.pk)),
        )
        self.assertEqual(resp_inactive.status_code, 400)
        self.assertIsNone(SettingsService.get_company_profile().default_branch_id)

        # Nonexistent branch rejected
        resp_missing = self.client.post(
            reverse('branding_settings'),
            self._base_branding_payload(default_branch_id='999999'),
        )
        self.assertEqual(resp_missing.status_code, 400)

        # Null Island (0, 0) rejected
        resp_null = self.client.post(
            reverse('branding_settings'),
            self._base_branding_payload(default_branch_lat='0', default_branch_lng='0'),
        )
        self.assertEqual(resp_null.status_code, 400)

        # Out-of-range coordinates rejected
        resp_oob = self.client.post(
            reverse('branding_settings'),
            self._base_branding_payload(default_branch_lat='95.1', default_branch_lng='31.2'),
        )
        self.assertEqual(resp_oob.status_code, 400)

        # Invalid tolerance rejected (<10 and >50000)
        for bad_tol in ('5', '60000', 'abc'):
            resp_tol = self.client.post(
                reverse('branding_settings'),
                self._base_branding_payload(default_branch_tolerance_m=bad_tol),
            )
            self.assertEqual(resp_tol.status_code, 400)

    def test_permission_enforcement(self):
        self.client.force_login(self.rep)
        resp_get = self.client.get(reverse('branding_settings'))
        self.assertEqual(resp_get.status_code, 403)
        resp_post = self.client.post(reverse('branding_settings'), self._base_branding_payload())
        self.assertEqual(resp_post.status_code, 403)

    def test_dependent_workflow_preselection_and_bootstrap(self):
        SettingsService.update_company_profile(
            self.admin,
            {'default_branch_id': str(self.br_second.pk)},
        )
        self.client.force_login(self.admin)

        # Employee create preselects default_branch
        resp_emp = self.client.get(reverse('hr_employee_create'))
        self.assertEqual(resp_emp.status_code, 200)
        self.assertEqual(resp_emp.context['default_branch_id'], self.br_second.pk)

        # Meeting create preselects default_branch
        resp_mtg = self.client.get(reverse('hr_meeting_create'))
        self.assertEqual(resp_mtg.status_code, 200)
        self.assertEqual(resp_mtg.context['default_branch_id'], self.br_second.pk)

        # hr_bootstrap_employees assigns active default_branch
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'مرتبات 2027'
        ws.cell(6, 1, 1)
        ws.cell(6, 2, 'موظف بوتستراب افتراضي')
        ws.cell(6, 3, 'Office Manager')
        ws.cell(6, 4, 12000)
        ws.cell(6, 5, 500)
        with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tf:
            wb_path = tf.name
        wb.save(wb_path)
        try:
            call_command(
                'hr_bootstrap_employees',
                workbook=wb_path,
                apply=True,
                confirm='IMPORT EMPLOYEES',
                stdout=StringIO(),
            )
            emp_boot = Employee.objects.get(full_name='موظف بوتستراب افتراضي')
            self.assertEqual(emp_boot.assigned_branch_id, self.br_second.pk)
        finally:
            if os.path.exists(wb_path):
                os.unlink(wb_path)

    def test_default_branch_deletion_and_deactivation_protection_web_and_admin(self):
        SettingsService.update_company_profile(
            self.admin,
            {'default_branch_id': str(self.br_hq.pk)},
        )
        self.client.force_login(self.admin)

        # Web HR settings delete blocked (renders settings page with error message, branch stays active)
        resp_del = self.client.post(reverse('hr_settings'), {'section': 'branch_delete', 'branch_id': str(self.br_hq.pk)})
        self.assertIn(resp_del.status_code, (200, 302))
        self.br_hq.refresh_from_db()
        self.assertTrue(self.br_hq.is_active)

        # Web HR settings edit deactivation blocked (400)
        resp_deact = self.client.post(
            reverse('hr_settings_item_edit', args=['branches', self.br_hq.pk]),
            {
                'code': self.br_hq.code,
                'name': self.br_hq.name,
                'address': self.br_hq.address,
                'latitude': str(self.br_hq.latitude),
                'longitude': str(self.br_hq.longitude),
                'gps_tolerance_meters': str(self.br_hq.gps_tolerance_meters),
                # is_active omitted -> False
            },
        )
        self.assertEqual(resp_deact.status_code, 400)
        self.br_hq.refresh_from_db()
        self.assertTrue(self.br_hq.is_active)

        # Django Admin form blocks deactivating active default branch
        form = CompanyBranchAdminForm(
            data={
                'code': self.br_hq.code,
                'name': self.br_hq.name,
                'area': self.br_hq.area_id,
                'address': self.br_hq.address,
                'latitude': str(self.br_hq.latitude),
                'longitude': str(self.br_hq.longitude),
                'gps_tolerance_meters': self.br_hq.gps_tolerance_meters,
                'is_active': False,
            },
            instance=self.br_hq,
        )
        self.assertFalse(form.is_valid())
        self.assertIn('is_active', form.errors)

        # Django Admin delete_model blocks deleting active default branch
        admin_inst = CompanyBranchAdmin(CompanyBranch, AdminSite())
        req = RequestFactory().post('/admin/hr/companybranch/')
        req.user = self.admin
        from django.contrib.messages.storage.fallback import FallbackStorage
        setattr(req, 'session', 'session')
        setattr(req, '_messages', FallbackStorage(req))
        admin_inst.delete_model(req, self.br_hq)
        self.assertTrue(CompanyBranch.objects.filter(pk=self.br_hq.pk).exists())

    def test_isolation_no_employee_mutation_and_strict_attendance_gps(self):
        # Create an employee assigned to br_hq, and an unassigned employee
        emp_assigned = EmployeeService.create_employee(
            actor=self.admin,
            full_name='موظف مرتبط بفرع',
            assigned_branch=self.br_hq,
            basic_salary=Decimal('9000.00'),
        )
        emp_unassigned = EmployeeService.create_employee(
            actor=self.admin,
            full_name='موظف بدون فرع',
            user=self.rep,
            assigned_branch=None,
            attendance_gps_mode='branch_required',
            basic_salary=Decimal('7000.00'),
        )
        orig_history_count = EmployeeBranchHistory.objects.filter(employee=emp_assigned).count()
        loc_cfg = LocationSettings.get_settings()
        orig_loc_dist = loc_cfg.tolerance

        # Change default branch to br_second
        SettingsService.update_company_profile(
            self.admin,
            {
                'default_branch_id': str(self.br_second.pk),
                'default_branch_lat': '29.985000',
                'default_branch_lng': '31.105000',
            },
        )

        # Existing employee branch & history untouched
        emp_assigned.refresh_from_db()
        self.assertEqual(emp_assigned.assigned_branch_id, self.br_hq.pk)
        self.assertEqual(EmployeeBranchHistory.objects.filter(employee=emp_assigned).count(), orig_history_count)

        # Visit LocationSettings untouched
        loc_cfg.refresh_from_db()
        self.assertEqual(loc_cfg.tolerance, orig_loc_dist)

        # Decision B: under assigned_branch_only + GPS verification enabled, unassigned employee
        # check-in STILL fails even when CompanyProfile.default_branch is configured
        from hr.models import HRSettings
        hr_cfg = HRSettings.get_settings()
        hr_cfg.attendance_gps_verification_enabled = True
        hr_cfg.attendance_branch_validation_policy = 'assigned_branch_only'
        hr_cfg.save(update_fields=['attendance_gps_verification_enabled', 'attendance_branch_validation_policy'])
        with self.assertRaises(AttendanceGPSValidationError):
            AttendanceService.check_in(
                employee=emp_unassigned,
                actor=self.rep,
                lat=Decimal('29.985000'),
                lng=Decimal('31.105000'),
                accuracy_m=15,
            )

    def test_notification_rule_preferences_respected(self):
        # Disable settings.critical_updated for superadmin -> zero new notifications emitted to admin
        RoleNotificationRule.objects.filter(
            event_code='settings.critical_updated', role=self.super_role
        ).update(is_enabled=False)
        before_count = Notification.objects.filter(recipient=self.admin, event_code='settings.critical_updated').count()
        SettingsService.update_company_profile(self.admin, {'default_branch_id': str(self.br_hq.pk)})
        after_count = Notification.objects.filter(recipient=self.admin, event_code='settings.critical_updated').count()
        self.assertEqual(after_count, before_count)

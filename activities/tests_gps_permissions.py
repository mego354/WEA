from decimal import Decimal
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope
from activities.models import Visit, VisitTemplate
from contacts.models import Contact, ContactAddress
from master_data.models import Area, LocationSettings

User = get_user_model()


class ThreeIndependentGPSPermissionsTests(TestCase):
    """
    Tests for the 3 independent GPS bypass permissions:
      - activities:visits/bypass_gps_start_unplanned
      - activities:visits/bypass_gps_start_planned
      - activities:visits/bypass_gps_end
    Plus End-Visit start-coordinate fallback removal and rep_bypass_gps non-SuperAdmin hardening.
    """

    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions', verbosity=0)
        cls.gov = Area.objects.create(code='GPS-GOV', name='محافظة GPS', area_type='governorate')
        cls.brick = Area.objects.create(code='GPS-BRK', name='خط GPS', area_type='subarea', parent=cls.gov)

        cls.tpl = VisitTemplate.objects.create(
            name='GPS Test Tpl', display_name_ar='قالب GPS', active=True, allow_unplanned=True
        )

        # Contact located in Cairo (~30.0444, 31.2357)
        cls.contact = Contact.objects.create(
            name='صيدلية GPS', is_customer=True, status='customer', area=cls.gov, brick=cls.brick
        )
        cls.addr = ContactAddress.objects.create(
            contact=cls.contact,
            title='الفرع الرئيسي',
            area=cls.gov,
            brick=cls.brick,
            latitude=Decimal('30.0444000'),
            longitude=Decimal('31.2357000'),
            is_main=True,
        )

        cls.loc = LocationSettings.get_settings()
        cls.loc.verify_visits = True
        cls.loc.verify_unplanned_visit_distance = True
        cls.loc.verify_end_visit_distance = True
        cls.loc.tolerance = 300
        cls.loc.bypass_reason_mandatory = False
        cls.loc.save()

        cls.perm_unplanned = Permission.objects.get(codename='activities:visits/bypass_gps_start_unplanned')
        cls.perm_planned = Permission.objects.get(codename='activities:visits/bypass_gps_start_planned')
        cls.perm_end = Permission.objects.get(codename='activities:visits/bypass_gps_end')

        cls.med_rep_role = Role.objects.get(name='medical_rep')
        cls.rep_role = Role.objects.get(name='rep')
        cls.mgr_role = Role.objects.get(name='manager')
        cls.acc_role = Role.objects.get(name='accountant')

    def _make_role_with_gps(self, name, gps_perms):
        role = Role.objects.create(
            name=name,
            display_name=name,
            is_active=True,
            is_rep=True,
            is_super=False,
        )
        base_perms = list(self.med_rep_role.permissions.all())
        role.permissions.set(base_perms + list(gps_perms))
        RoleModuleScope.objects.update_or_create(role=role, module='contacts', defaults={'view_scope': 'brick', 'manage_scope': 'brick'})
        RoleModuleScope.objects.update_or_create(role=role, module='activities', defaults={'view_scope': 'own', 'manage_scope': 'own'})
        return role

    def _make_user(self, username, role):
        u = User.objects.create_user(username=username, email=f'{username}@wea.com', password='Password123!', role=role)
        u.assigned_areas.add(self.brick)
        return u

    def test_canonical_roles_gps_permission_matrix(self):
        self.assertFalse(self.rep_role.permissions.filter(codename__icontains='bypass_gps').exists())
        self.assertFalse(self.med_rep_role.permissions.filter(codename__icontains='bypass_gps').exists())
        self.assertFalse(self.acc_role.permissions.filter(codename__icontains='bypass_gps').exists())
        for p in (self.perm_unplanned, self.perm_planned, self.perm_end):
            self.assertTrue(self.mgr_role.permissions.filter(pk=p.pk).exists())
        # Obsolete legacy permissions must no longer exist in registry/setup
        self.assertFalse(Permission.objects.filter(codename='activities:visits/gps_request_exception').exists())

    def test_start_unplanned_permission_is_independent(self):
        # User with ONLY start_unplanned bypass can start unplanned far away,
        # but CANNOT bypass start_planned or end_visit!
        role = self._make_role_with_gps('only_unplanned', [self.perm_unplanned])
        user = self._make_user('u_unplanned', role)
        c = Client()
        c.force_login(user)

        # 1. Start unplanned far away (~10km away: 30.1444, 31.2357) with force_bypass -> ALLOWED
        res = c.post(reverse('visit_create'), {
            'contact': self.contact.pk,
            'contact_address': self.addr.pk,
            'template': self.tpl.pk,
            'latitude': '30.1444',
            'longitude': '31.2357',
            'force_bypass_location': '1',
            'bypass_reason': 'test unplanned bypass',
        })
        self.assertEqual(res.status_code, 302)
        v = Visit.objects.filter(owner=user).first()
        self.assertIsNotNone(v)
        self.assertEqual(v.status, 'started')

        # 2. End that visit with empty coordinates (must NOT fall back to start coords!) -> BLOCKED
        res_end_empty = c.post(
            reverse('visit_detail', args=[v.pk]),
            {'action': 'complete', 'latitude': '', 'longitude': ''},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_end_empty.status_code, 400)
        v.refresh_from_db()
        self.assertEqual(v.status, 'started')

        # 3. End that visit with forged force_bypass_location=1 -> BLOCKED (lacks bypass_gps_end)
        res_end_forged = c.post(
            reverse('visit_detail', args=[v.pk]),
            {'action': 'complete', 'latitude': '30.1444', 'longitude': '31.2357', 'force_bypass_location': '1'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_end_forged.status_code, 400)
        v.refresh_from_db()
        self.assertEqual(v.status, 'started')

        # 4. End visit IN-RANGE -> ALLOWED
        res_end_ok = c.post(
            reverse('visit_detail', args=[v.pk]),
            {'action': 'complete', 'latitude': '30.0444', 'longitude': '31.2357'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_end_ok.status_code, 200)
        v.refresh_from_db()
        self.assertEqual(v.status, 'finished')

        # 5. Start planned visit far away with forged bypass -> BLOCKED (lacks bypass_gps_start_planned)
        planned_v = Visit.objects.create(
            contact=self.contact, contact_address=self.addr, template=self.tpl, owner=user,
            date=timezone.localdate(), is_planned=True, status='planned', approval_status='approved',
        )
        res_sp = c.post(
            reverse('visit_action', args=[planned_v.pk, 'start']),
            {'latitude': '30.1444', 'longitude': '31.2357', 'force_bypass_location': '1'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_sp.status_code, 400)
        planned_v.refresh_from_db()
        self.assertEqual(planned_v.status, 'planned')

    def test_start_planned_and_end_permissions_are_independent(self):
        # User with ONLY start_planned bypass
        role_sp = self._make_role_with_gps('only_planned', [self.perm_planned])
        user_sp = self._make_user('u_planned', role_sp)
        c = Client()
        c.force_login(user_sp)

        # Cannot bypass start_unplanned
        res_unp = c.post(reverse('visit_create'), {
            'contact': self.contact.pk,
            'contact_address': self.addr.pk,
            'template': self.tpl.pk,
            'latitude': '30.1444',
            'longitude': '31.2357',
            'force_bypass_location': '1',
        })
        self.assertEqual(res_unp.status_code, 200)
        self.assertEqual(Visit.objects.filter(owner=user_sp).count(), 0)

        # CAN bypass start_planned
        pv = Visit.objects.create(
            contact=self.contact, contact_address=self.addr, template=self.tpl, owner=user_sp,
            date=timezone.localdate(), is_planned=True, status='planned', approval_status='approved',
        )
        res_sp = c.post(
            reverse('visit_action', args=[pv.pk, 'start']),
            {'latitude': '30.1444', 'longitude': '31.2357', 'force_bypass_location': '1'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_sp.status_code, 200)
        pv.refresh_from_db()
        self.assertEqual(pv.status, 'started')

        # Cannot bypass end via visit_action('end')
        res_end = c.post(
            reverse('visit_action', args=[pv.pk, 'end']),
            {'latitude': '30.1444', 'longitude': '31.2357', 'force_bypass_location': '1'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_end.status_code, 400)
        pv.refresh_from_db()
        self.assertEqual(pv.status, 'started')

        # Now grant ONLY end bypass -> CAN bypass end!
        role_sp.permissions.add(self.perm_end)
        res_end_ok = c.post(
            reverse('visit_action', args=[pv.pk, 'end']),
            {'latitude': '30.1444', 'longitude': '31.2357', 'force_bypass_location': '1'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_end_ok.status_code, 200)
        pv.refresh_from_db()
        self.assertEqual(pv.status, 'finished')

    def test_end_visit_does_not_reuse_start_coordinates_when_end_coords_missing(self):
        user = self._make_user('u_med_strict', self.med_rep_role)
        c = Client()
        c.force_login(user)

        # Start visit strictly IN-RANGE (so visit.latitude/longitude are saved as 30.0444, 31.2357)
        v = Visit.objects.create(
            contact=self.contact, contact_address=self.addr, template=self.tpl, owner=user,
            date=timezone.localdate(), is_planned=True, status='started', approval_status='approved',
            latitude=Decimal('30.0444000'), longitude=Decimal('31.2357000'),
        )
        # Attempt to end visit WITHOUT sending fresh latitude/longitude -> MUST BE BLOCKED!
        res = c.post(
            reverse('visit_action', args=[v.pk, 'end']),
            {},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res.status_code, 400)
        v.refresh_from_db()
        self.assertEqual(v.status, 'started')

    def test_rep_bypass_gps_is_not_superadmin(self):
        role = self._make_role_with_gps('rep_bypass_gps_test', [self.perm_unplanned, self.perm_planned, self.perm_end])
        user = self._make_user('u_rep_bypass', role)
        self.assertFalse(role.is_super)
        self.assertFalse(user.is_super_admin)
        c = Client()
        c.force_login(user)
        # Must be forbidden from SuperAdmin Role Settings
        res = c.get(reverse('roles_list'))
        self.assertEqual(res.status_code, 403)

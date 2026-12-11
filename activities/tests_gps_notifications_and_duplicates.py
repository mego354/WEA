import datetime
from io import StringIO

from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, SecurityAuditLog, User
from activities.models import Visit, VisitTemplate
from activities.services import (
    check_duplicate_visit,
    create_and_start_unplanned_visit,
    end_visit,
    start_visit,
)
from contacts.models import Contact, ContactAddress
from master_data.classification_service import update_classification
from master_data.models import Area, ContactAccountType, LocationSettings
from master_data.services import SettingsService
from notifications.models import Notification
from notifications.services import NotificationService


class GPSBypassNotificationsAndDuplicateVisitTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=StringIO())
        NotificationService.seed_default_rules(overwrite=False)

        self.gov_cairo = Area.objects.create(code='GOV-CAI-G', name='القاهرة', area_type='governorate')
        self.brick_nasr = Area.objects.create(code='BRK-NSR-G', name='مدينة نصر', parent=self.gov_cairo, area_type='subarea')
        self.gov_giza = Area.objects.create(code='GOV-GIZ-G', name='الجيزة', area_type='governorate')
        self.brick_dokki = Area.objects.create(code='BRK-DOK-G', name='الدقي', parent=self.gov_giza, area_type='subarea')

        self.superadmin = User.objects.create_superuser(
            username='sa_gps', password='pw', email='sa_gps@test.com',
            role=Role.objects.get(name=Role.ROLE_SUPERADMIN),
        )
        self.mgr_cairo = User.objects.create_user(
            username='mgr_cairo_gps', password='pw', email='mc_gps@test.com',
            role=Role.objects.get(name=Role.ROLE_MANAGER),
        )
        self.mgr_cairo.assigned_areas.add(self.gov_cairo)

        self.mgr_giza = User.objects.create_user(
            username='mgr_giza_gps', password='pw', email='mg_gps@test.com',
            role=Role.objects.get(name=Role.ROLE_MANAGER),
        )
        self.mgr_giza.assigned_areas.add(self.gov_giza)

        # Custom role for rep with all 3 GPS bypass permissions
        bypass_role = Role.objects.create(
            name='rep_gps_test_role', display_name='مندوب تجاوز', is_active=True, is_rep=True, is_sub_area_bound=True,
        )
        med_rep_role = Role.objects.get(name=Role.ROLE_MEDICAL_REP)
        bypass_role.permissions.set(med_rep_role.permissions.all())
        for codename in (
            'activities:visits/bypass_gps_start_unplanned',
            'activities:visits/bypass_gps_start_planned',
            'activities:visits/bypass_gps_end',
        ):
            bypass_role.permissions.add(Permission.objects.get(codename=codename))

        self.rep1 = User.objects.create_user(
            username='rep1_gps', password='pw', email='r1_gps@test.com', role=bypass_role,
        )
        self.rep1.assigned_areas.add(self.brick_nasr)

        self.rep2 = User.objects.create_user(
            username='rep2_gps', password='pw', email='r2_gps@test.com', role=med_rep_role,
        )
        self.rep2.assigned_areas.add(self.brick_nasr)

        self.clinic = Contact.objects.create(
            name='عيادة الأمل', is_customer=True, status='customer', account_type='Clinic',
            area=self.gov_cairo, brick=self.brick_nasr,
        )
        self.clinic_addr = ContactAddress.objects.create(
            contact=self.clinic, title='العيادة الرئيسية', is_main=True,
            area=self.gov_cairo, brick=self.brick_nasr,
            latitude=30.0500, longitude=31.3300,
        )
        self.pharmacy = Contact.objects.create(
            name='صيدلية الرحمة', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.gov_cairo, brick=self.brick_nasr,
        )
        self.template = VisitTemplate.objects.create(
            name='General Visit', display_name_ar='زيارة عامة',
        )
        loc, _ = LocationSettings.objects.get_or_create(id=1)
        loc.verify_visits = True
        loc.verify_unplanned_visit_distance = True
        loc.verify_end_visit_distance = True
        loc.tolerance = 300
        loc.save()
        SettingsService.clear_cache()

    def test_gps_bypass_notification_defaults_and_stage_independence(self):
        loc = LocationSettings.get_settings()
        self.assertFalse(loc.notify_on_gps_bypass_start_unplanned)
        self.assertFalse(loc.notify_on_gps_bypass_start_planned)
        self.assertTrue(loc.notify_on_gps_bypass_end)

        # Start unplanned with bypass (notification OFF by default) -> audit logged, NO start notification
        with self.captureOnCommitCallbacks(execute=True):
            visit = create_and_start_unplanned_visit(
                self.rep1, self.clinic, self.template,
                lat=30.5000, lng=31.9000, force_bypass=True, bypass_reason='اختبار بدء',
                contact_address_id=self.clinic_addr.pk,
            )
        self.assertTrue(SecurityAuditLog.objects.filter(
            action_type='VISIT_DISTANCE_BYPASSED', record_id=visit.pk,
        ).exists())
        self.assertEqual(Notification.objects.filter(event_code='activities.visit_gps_bypass_start_unplanned').count(), 0)

        # End visit with bypass (notification ON by default) -> Cairo manager & superadmin notified, Giza manager & actor NOT
        with self.captureOnCommitCallbacks(execute=True):
            end_visit(
                visit, self.rep1, lat=30.5000, lng=31.9000, force_bypass=True, bypass_reason='اختبار إنهاء',
            )
        end_notifs = Notification.objects.filter(event_code='activities.visit_gps_bypass_end', target_object_id=visit.pk)
        recipient_ids = set(end_notifs.values_list('recipient_id', flat=True))
        self.assertIn(self.mgr_cairo.pk, recipient_ids)
        self.assertIn(self.superadmin.pk, recipient_ids)
        self.assertNotIn(self.mgr_giza.pk, recipient_ids)
        self.assertNotIn(self.rep1.pk, recipient_ids)

        # Now enable start_planned notification and test implicit missing-GPS bypass
        loc.notify_on_gps_bypass_start_planned = True
        loc.save()
        SettingsService.clear_cache()

        planned_v = Visit.objects.create(
            contact=self.clinic, contact_address=self.clinic_addr,
            template=self.template, owner=self.rep1, created_by=self.rep1,
            is_planned=True, date=timezone.localdate(), status='planned', approval_status='approved',
        )
        with self.captureOnCommitCallbacks(execute=True):
            start_visit(planned_v, self.rep1, lat=None, lng=None, force_bypass=False)

        planned_notifs = Notification.objects.filter(
            event_code='activities.visit_gps_bypass_start_planned', target_object_id=planned_v.pk,
        )
        self.assertIn(self.mgr_cairo.pk, set(planned_notifs.values_list('recipient_id', flat=True)))
        self.assertNotIn(self.mgr_giza.pk, set(planned_notifs.values_list('recipient_id', flat=True)))

    def test_duplicate_visit_strict_rules_boundaries_account_types_and_notification(self):
        today = timezone.localdate()

        # 1. Finished visit by ANOTHER rep -> NOT a duplicate for rep1
        Visit.objects.create(
            contact=self.clinic, template=self.template, owner=self.rep2, created_by=self.rep2,
            date=today, status='finished', approval_status='approved',
        )
        self.assertFalse(check_duplicate_visit(self.rep1, self.clinic, today)['is_duplicate'])

        # 2. Planned, cancelled, disapproved, and Day -7 visits by rep1 -> NOT duplicates
        Visit.objects.create(
            contact=self.clinic, template=self.template, owner=self.rep1, created_by=self.rep1,
            date=today, status='planned', approval_status='approved',
        )
        Visit.objects.create(
            contact=self.clinic, template=self.template, owner=self.rep1, created_by=self.rep1,
            date=today, status='cancelled', approval_status='approved',
        )
        Visit.objects.create(
            contact=self.clinic, template=self.template, owner=self.rep1, created_by=self.rep1,
            date=today, status='finished', approval_status='disapproved',
        )
        Visit.objects.create(
            contact=self.clinic, template=self.template, owner=self.rep1, created_by=self.rep1,
            date=today - datetime.timedelta(days=7), status='finished', approval_status='approved',
        )
        # Future visit -> NOT a duplicate (strict lookback only)
        Visit.objects.create(
            contact=self.clinic, template=self.template, owner=self.rep1, created_by=self.rep1,
            date=today + datetime.timedelta(days=2), status='finished', approval_status='approved',
        )
        self.assertFalse(check_duplicate_visit(self.rep1, self.clinic, today)['is_duplicate'])

        # 3. Finished visit on Day -6 by rep1 -> IS a duplicate for Clinic
        finished_v = Visit.objects.create(
            contact=self.clinic, template=self.template, owner=self.rep1, created_by=self.rep1,
            date=today - datetime.timedelta(days=6), status='finished', approval_status='approved',
        )
        res = check_duplicate_visit(self.rep1, self.clinic, today)
        self.assertTrue(res['is_duplicate'])
        self.assertEqual(res['visits_count'], 1)
        # Excluding self returns False
        self.assertFalse(check_duplicate_visit(self.rep1, self.clinic, today, exclude_visit_id=finished_v.pk)['is_duplicate'])

        # 4. Pharmacy is NOT in default ["Clinic", "Polyclinic"] -> NOT a duplicate
        Visit.objects.create(
            contact=self.pharmacy, template=self.template, owner=self.rep1, created_by=self.rep1,
            date=today, status='finished', approval_status='approved',
        )
        self.assertFalse(check_duplicate_visit(self.rep1, self.pharmacy, today)['is_duplicate'])

        # 5. Unplanned create without confirm_duplicate raises ValidationError
        with self.assertRaises(ValidationError):
            create_and_start_unplanned_visit(
                self.rep1, self.clinic, self.template,
                lat=30.0500, lng=31.3300, contact_address_id=self.clinic_addr.pk,
                confirm_duplicate=False,
            )

        # 6. Confirmed duplicate persists duplicate_confirmed=True and emits notification on commit
        with self.captureOnCommitCallbacks(execute=True):
            dup_visit = create_and_start_unplanned_visit(
                self.rep1, self.clinic, self.template,
                lat=30.0500, lng=31.3300, contact_address_id=self.clinic_addr.pk,
                confirm_duplicate=True,
            )
        self.assertTrue(dup_visit.duplicate_confirmed)
        dup_notifs = Notification.objects.filter(
            event_code='activities.visit_duplicate_confirmed', target_object_id=dup_visit.pk,
        )
        r_ids = set(dup_notifs.values_list('recipient_id', flat=True))
        self.assertIn(self.mgr_cairo.pk, r_ids)
        self.assertIn(self.superadmin.pk, r_ids)
        self.assertNotIn(self.mgr_giza.pk, r_ids)
        self.assertNotIn(self.rep1.pk, r_ids)

        # End dup_visit so rep1 can start another visit on Pharmacy
        end_visit(dup_visit, self.rep1, lat=30.0500, lng=31.3300)

        # 7. Forged confirm_duplicate=True on non-duplicate Pharmacy must NOT set flag or emit notification
        with self.captureOnCommitCallbacks(execute=True):
            pharm_visit = create_and_start_unplanned_visit(
                self.rep1, self.pharmacy, self.template,
                lat=30.0500, lng=31.3300, force_bypass=True,
                confirm_duplicate=True,
            )
        self.assertFalse(pharm_visit.duplicate_confirmed)
        self.assertEqual(
            Notification.objects.filter(
                event_code='activities.visit_duplicate_confirmed', target_object_id=pharm_visit.pk,
            ).count(),
            0,
        )

    def test_account_type_rename_propagates_to_location_settings(self):
        cat_obj = ContactAccountType.objects.filter(name__iexact='Clinic').first()
        if not cat_obj:
            cat_obj = ContactAccountType.objects.create(name='Clinic', display_name_ar='عيادة', is_active=True)
        update_classification('account_type', cat_obj, name='Medical Clinic', display_name_ar='عيادة طبية', actor=self.superadmin)
        loc = LocationSettings.objects.get(id=1)
        self.assertIn('Medical Clinic', loc.duplicate_visit_account_types)
        self.assertNotIn('Clinic', loc.duplicate_visit_account_types)

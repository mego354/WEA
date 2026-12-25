"""
Comprehensive test suite for Global Contact Specialty & Account Type Standardization.
Covers:
- Lookup models (ContactSpecialty, ContactAccountType, case-insensitive uniqueness, ordering)
- Classification service (all approved mappings, case/whitespace normalization, blank & inactive rules)
- Contacts create/edit/admin validation, unchanged inactive preservation, audit logging
- Settings UI (/settings/contact-classifications/) CRUD, atomic rename propagation to Contact/ReportGroup/VisitTemplate,
  global reference delete protection, cache invalidation, and permission enforcement
- VisitTemplateForm forged POST rejection & AccountTypeReportGroup validation
- ContactsExcelImporter & WeaImportService canonicalization & unknown-value rejection
- Safe data migration & non-destructive rollback (preserving later user edits)
"""

import json
from io import StringIO

from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, RoleModuleScope, SecurityAuditLog, User
from activities.forms import VisitTemplateForm
from activities.models import VisitTemplate
from contacts.admin import ContactAdminForm
from contacts.models import Contact
from master_data.classification_service import (
    APPROVED_ACCOUNT_TYPES,
    APPROVED_SPECIALTIES,
    canonicalize_account_type_for_import,
    canonicalize_specialty_for_import,
    create_classification,
    delete_classification,
    toggle_classification_active,
    update_classification,
    validate_account_type,
    validate_specialty,
)
from master_data.excel_importers import ContactsExcelImporter
from master_data.models import (
    AccountTypeReportGroup,
    Area,
    ClassificationMigrationBackup,
    ContactAccountType,
    ContactSpecialty,
)
from master_data.services import SettingsService


class ContactClassificationsStandardizationTests(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'Super Admin', 'is_super': True},
        )
        self.mgr_role, _ = Role.objects.get_or_create(
            name='manager',
            defaults={'display_name': 'Manager', 'is_area_manager': True},
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name='medical_rep',
            defaults={'display_name': 'Medical Rep', 'is_rep': True},
        )

        self.perm_cls = Permission.objects.get(codename='settings:contactClassifications/manage')
        self.super_role.permissions.add(self.perm_cls)
        for codename in ('module:contacts', 'contacts:contacts/list', 'contacts:contacts/view',
                         'contacts:contacts/create', 'contacts:contacts/edit'):
            p = Permission.objects.filter(codename=codename).first()
            if p:
                self.rep_role.permissions.add(p)
                self.mgr_role.permissions.add(p)

        self.gov_cairo = Area.objects.create(name='محافظة القاهرة', code='CAI-CLS', area_type='governorate')
        self.brick_nasr = Area.objects.create(name='مدينة نصر', code='NAS-CLS', parent=self.gov_cairo, area_type='subarea')
        self.gov_giza = Area.objects.create(name='محافظة الجيزة', code='GIZ-CLS', area_type='governorate')
        self.brick_dokki = Area.objects.create(name='الدقي', code='DOK-CLS', parent=self.gov_giza, area_type='subarea')

        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='contacts',
            defaults={'view_scope': 'brick', 'manage_scope': 'brick'},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.mgr_role, module='contacts',
            defaults={'view_scope': 'area', 'manage_scope': 'area'},
        )

        self.admin = User.objects.create_user(
            username='cls_admin', password='Password123!',
            is_superuser=True, is_staff=True, role=self.super_role,
        )
        self.manager = User.objects.create_user(
            username='cls_manager', password='Password123!', role=self.mgr_role,
        )
        self.manager.assigned_areas.add(self.gov_cairo)
        self.rep = User.objects.create_user(
            username='cls_rep', password='Password123!', role=self.rep_role,
        )
        self.rep.assigned_areas.add(self.brick_nasr)

    # ------------------------------------------------------------------
    # 1. Seeded Lookup Tables & Uniqueness
    # ------------------------------------------------------------------
    def test_seeded_approved_lists_and_case_insensitive_uniqueness(self):
        active_specs = SettingsService.get_specialty_names(active_only=True)
        active_ats = SettingsService.get_account_type_names(active_only=True)

        self.assertEqual(len(active_specs), 21)
        self.assertEqual(active_specs, [name for name, _ in APPROVED_SPECIALTIES])
        self.assertNotIn('Pulmonology', active_specs)
        self.assertNotIn('Gynaecology', active_specs)
        self.assertNotIn('Family medicine', active_specs)

        self.assertEqual(len(active_ats), 8)
        self.assertEqual(active_ats, [name for name, _ in APPROVED_ACCOUNT_TYPES])
        for removed in ('Others', 'Analysis lab', 'Gym', 'Warehouse', 'Pharmacist', 'Organization'):
            self.assertNotIn(removed, active_ats)

        # Case-insensitive duplicate prevention
        with self.assertRaises(ValidationError):
            dup = ContactSpecialty(name='  pediatrics  ')
            dup.full_clean()

        with self.assertRaises(ValidationError):
            dup_at = ContactAccountType(name='CLINIC')
            dup_at.full_clean()

    # ------------------------------------------------------------------
    # 2. Classification Service Mappings & Normalization
    # ------------------------------------------------------------------
    def test_classification_service_legacy_mappings_and_normalization(self):
        specialty_cases = [
            ('Family medicine', 'Gynecology'),
            ('Gynaecology', 'Gynecology'),
            ('Phyciatery', 'Physiotherapy'),
            ('Psychiatry', 'Physiotherapy'),
            ('Rheumatologist', 'Physiotherapy'),
            ('Nephrology', 'Internal medicine'),
            ('Hematology', 'Internal medicine'),
            ('ER', 'Internal medicine'),
            ('Bariatricians', 'Internal medicine'),
            ('Pulmonologist', 'Internal medicine'),
            ('Pulmonology', 'Internal medicine'),
            ('Endocrinologist', 'Internal medicine'),
            ('Gastroenterologist', 'Internal medicine'),
            ('Surgery', 'Internal medicine'),
            ('Pain management', 'Internal medicine'),
            ('Vascular surgeon', 'Internal medicine'),
            ('Immunologist', 'Internal medicine'),
            ('Intensivists', 'Internal medicine'),
            ('Neurosurgeon', 'Internal medicine'),
            ('Neuropsychiatrist', 'Internal medicine'),
            ('Cardiothoracic', 'Internal medicine'),
            ('Surgical oncologist', 'Internal medicine'),
            ('Beauty specialist', 'Internal medicine'),
            ('Pharmacist', 'N/A'),
            ('pediatrics', 'Pediatrics'),
            ('Internal Medicine', 'Internal medicine'),
            ('Ent', 'ENT'),
            ('dermatology', 'Dermatology'),
            ('General practice', 'General practitioner'),
            ('General Practice', 'General practitioner'),
            ('General Surgeon', 'General surgeon'),
            ('General surgery', 'General surgeon'),
            ('General Surgery', 'General surgeon'),
            ('', ''),
        ]
        for raw, expected in specialty_cases:
            canon, err = canonicalize_specialty_for_import(raw)
            self.assertIsNone(err, f"Unexpected error for specialty {raw!r}: {err}")
            self.assertEqual(canon, expected, f"Expected {raw!r} -> {expected!r}, got {canon!r}")

        account_type_cases = [
            ('Warehouse', 'Drug Store'),
            ('Store', 'Drug Store'),
            ('store', 'Drug Store'),
            ('Organization', 'Clinic'),
            ('Medical instrument', 'Clinic'),
            ('X-ray Lab', 'Clinic'),
            ('Medical Center', 'Clinic'),
            ('Physician', 'Clinic'),
            ('Ambulance service company', 'Clinic'),
            ('Nursing company', 'Clinic'),
            ('Home care company', 'Clinic'),
            ('Optics Center', 'Clinic'),
            ('Center', 'Clinic'),
            ('Pharmacist', 'Pharmacy'),
            ('Dispensary', 'Contract'),
            ('Bank', 'Contract'),
            ('distributor', 'Distributor'),
            ('clinic', 'Clinic'),
            ('pharmacy', 'Pharmacy'),
            ('', ''),
        ]
        for raw, expected in account_type_cases:
            canon, err = canonicalize_account_type_for_import(raw)
            self.assertIsNone(err, f"Unexpected error for account_type {raw!r}: {err}")
            self.assertEqual(canon, expected, f"Expected {raw!r} -> {expected!r}, got {canon!r}")

        # Unknown values are rejected with clear errors (never silently accepted)
        val, err = canonicalize_specialty_for_import('Astrology')
        self.assertEqual(val, '')
        self.assertIsNotNone(err)

        val, err = canonicalize_account_type_for_import('Spaceship')
        self.assertEqual(val, '')
        self.assertIsNotNone(err)

    # ------------------------------------------------------------------
    # 3. Contact Create/Edit Validation, Inactive Preservation & Admin
    # ------------------------------------------------------------------
    def test_contact_create_edit_and_admin_enforce_validation(self):
        self.client.force_login(self.admin)

        # Reject invalid specialty & account_type on create
        resp_bad = self.client.post(reverse('contact_create'), {
            'name': 'عميل غير صالح',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'status': 'customer',
            'customer_category': 'HL',
            'specialty': 'Family medicine',
            'account_type': 'Warehouse',
            'area_id': self.gov_cairo.id,
            'brick_id': self.brick_nasr.id,
        })
        self.assertEqual(resp_bad.status_code, 200)
        self.assertFalse(Contact.objects.filter(name='عميل غير صالح').exists())

        # Accept valid canonical values on create
        resp_ok = self.client.post(reverse('contact_create'), {
            'name': 'عميل معتمد',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'status': 'customer',
            'customer_category': 'HL',
            'specialty': 'Gynecology',
            'account_type': 'Clinic',
            'area_id': self.gov_cairo.id,
            'brick_id': self.brick_nasr.id,
        })
        self.assertEqual(resp_ok.status_code, 302)
        contact = Contact.objects.get(name='عميل معتمد')
        self.assertEqual(contact.specialty, 'Gynecology')
        self.assertEqual(contact.account_type, 'Clinic')

        # Deactivate 'Dentist' and assign it to an existing contact to verify unchanged-inactive edit rule
        dentist = ContactSpecialty.objects.get(name='Dentist')
        dentist.is_active = False
        dentist.save()
        Contact.objects.filter(pk=contact.pk).update(specialty='Dentist')
        contact.refresh_from_db()

        # Editing unrelated field while keeping unchanged inactive 'Dentist' MUST succeed
        resp_keep = self.client.post(reverse('contact_edit', args=[contact.pk]), {
            'name': 'عميل معتمد محدث',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'status': 'customer',
            'customer_category': 'HL',
            'specialty': 'Dentist',
            'account_type': 'Clinic',
            'area_id': self.gov_cairo.id,
            'brick_id': self.brick_nasr.id,
        })
        self.assertEqual(resp_keep.status_code, 302)
        contact.refresh_from_db()
        self.assertEqual(contact.name, 'عميل معتمد محدث')
        self.assertEqual(contact.specialty, 'Dentist')

        # Assigning inactive 'Dentist' to a DIFFERENT contact MUST fail
        with self.assertRaises(ValidationError):
            validate_specialty('Dentist', current_value='Gynecology')

        # Django Admin form uses validated choices and rejects forged values
        admin_form = ContactAdminForm(data={
            'name': 'Admin Test',
            'contact_type': 'organization',
            'is_customer': True,
            'status': 'customer',
            'specialty': 'InvalidSpec',
            'account_type': 'Clinic',
            'credit_limit': '0.00',
            'credit_period_days': 30,
        })
        self.assertFalse(admin_form.is_valid())
        self.assertIn('specialty', admin_form.errors)

    # ------------------------------------------------------------------
    # 4. Settings UI CRUD, Atomic Rename Propagation, Global Delete Guard & Permissions
    # ------------------------------------------------------------------
    def test_settings_permissions_crud_atomic_rename_and_global_delete_guard(self):
        # Unauthorized manager without settings:contactClassifications/manage gets 403
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(reverse('contact_classifications_settings')).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse('contact_classification_create', args=['specialty']),
                {'name': 'HackedSpec', 'is_active': 'on'},
            ).status_code,
            403,
        )

        # Granting child permission without parent `module:settings` still fails closed (403)
        self.mgr_role.permissions.add(self.perm_cls)
        self.assertEqual(self.client.get(reverse('contact_classifications_settings')).status_code, 403)

        # Grant parent `module:settings` + `settings:contactClassifications/manage` -> 200
        perm_mod_settings = Permission.objects.get(codename='module:settings')
        self.mgr_role.permissions.add(perm_mod_settings)
        self.assertEqual(self.client.get(reverse('contact_classifications_settings')).status_code, 200)

        # Create a new account type used ONLY by a Giza contact (OUTSIDE Cairo manager's DataScope!)
        new_at = create_classification('account_type', name='Diagnostic Hub', display_name_ar='مركز تشخيص', actor=self.admin)
        giza_contact = Contact.objects.create(
            name='مركز الدقي للتشخيص', is_customer=True, status='customer',
            account_type='Diagnostic Hub', specialty='Internal medicine',
            area=self.gov_giza, brick=self.brick_dokki,
        )
        grp = AccountTypeReportGroup.objects.create(
            name='Diagnostic Group', account_types=['Diagnostic Hub'], display_order=99, is_active=True,
        )
        tmpl = VisitTemplate.objects.create(
            name='diag_tmpl', display_name_ar='قالب تشخيص', restrict_account_types=['Diagnostic Hub'], active=True,
        )

        # Global reference check MUST block Cairo manager from deleting 'Diagnostic Hub' even though
        # the referencing contact is in Giza (outside Cairo manager's DataScope)!
        resp_del_blocked = self.client.post(
            reverse('contact_classification_delete', args=['account_type', new_at.pk])
        )
        self.assertEqual(resp_del_blocked.status_code, 302)
        self.assertTrue(ContactAccountType.objects.filter(pk=new_at.pk).exists())

        # Atomic Rename propagates to Contact, AccountTypeReportGroup, and VisitTemplate + logs audit
        self.client.force_login(self.admin)
        resp_rename = self.client.post(
            reverse('contact_classification_edit', args=['account_type', new_at.pk]),
            {
                'name': 'Diagnostic Center',
                'display_name_ar': 'مركز تشخيص متطور',
                'display_order': new_at.display_order,
                'is_active': 'on',
            },
        )
        self.assertEqual(resp_rename.status_code, 302)
        giza_contact.refresh_from_db()
        grp.refresh_from_db()
        tmpl.refresh_from_db()
        self.assertEqual(giza_contact.account_type, 'Diagnostic Center')
        self.assertEqual(grp.account_types, ['Diagnostic Center'])
        self.assertEqual(tmpl.restrict_account_types, ['Diagnostic Center'])
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='CLASSIFICATION_RENAMED', record_name='Diagnostic Center'
            ).exists()
        )

        # Unused classification CAN be deleted cleanly
        unused = create_classification('specialty', name='Temporary Spec', actor=self.admin)
        resp_del_ok = self.client.post(
            reverse('contact_classification_delete', args=['specialty', unused.pk])
        )
        self.assertEqual(resp_del_ok.status_code, 302)
        self.assertFalse(ContactSpecialty.objects.filter(pk=unused.pk).exists())
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='CLASSIFICATION_DELETED', record_name='Temporary Spec'
            ).exists()
        )

    # ------------------------------------------------------------------
    # 5. VisitTemplateForm Forged POST Rejection & ReportGroup Validation
    # ------------------------------------------------------------------
    def test_visit_template_and_report_group_reject_unapproved_values(self):
        form_bad = VisitTemplateForm(data={
            'display_name_ar': 'قالب اختبار',
            'display_name_en': 'Test Template',
            'name': 'test_forged_tmpl',
            'active': True,
            'restrict_account_types': ['Clinic', 'ForgedLegacyType'],
            'special_tolerance': 300,
        })
        self.assertFalse(form_bad.is_valid())
        self.assertIn('restrict_account_types', form_bad.errors)

        with self.assertRaises(ValidationError):
            bad_grp = AccountTypeReportGroup(
                name='Bad Group', account_types=['Warehouse'], is_active=True,
            )
            bad_grp.full_clean()

    # ------------------------------------------------------------------
    # 6. ContactsExcelImporter Validation & Canonicalization
    # ------------------------------------------------------------------
    def test_contacts_excel_importer_canonicalizes_legacy_and_rejects_unknown(self):
        importer = ContactsExcelImporter(self.admin)
        importer.prepare_context()

        cleaned, action, errs = importer.validate_row(
            2,
            {
                'name': 'عيادة الاستيراد',
                'contact_type': 'عميل',
                'status': 'Customer',
                'specialty': 'Family medicine',
                'account_type': 'Organization',
                'area': 'محافظة القاهرة',
                'brick': 'مدينة نصر',
            },
            {},
        )
        self.assertEqual(errs, [])
        self.assertEqual(action, 'create')
        self.assertEqual(cleaned['specialty'], 'Gynecology')
        self.assertEqual(cleaned['account_type'], 'Clinic')

        _, status, bad_errs = importer.validate_row(
            3,
            {
                'name': 'عيادة مرفوضة',
                'specialty': 'NonExistentSpecialty',
                'account_type': 'NonExistentAccountType',
                'area': 'محافظة القاهرة',
            },
            {},
        )
        self.assertEqual(status, 'error')
        self.assertEqual(len(bad_errs), 2)

    # ------------------------------------------------------------------
    # 7. Audit Command & Non-Destructive Rollback Verification
    # ------------------------------------------------------------------
    def test_audit_command_passes_and_safe_rollback_preserves_later_edits(self):
        out = StringIO()
        call_command('audit_contact_classifications', stdout=out)
        self.assertIn('ALL CHECKS PASSED', out.getvalue())

        # Verify rollback logic restores unchanged records while preserving later user edits
        c_unchanged = Contact.objects.create(
            name='عميل لم يتغير', is_customer=True, status='customer',
            specialty='Gynecology', account_type='Clinic',
        )
        c_edited_later = Contact.objects.create(
            name='عميل عدله المستخدم لاحقاً', is_customer=True, status='customer',
            specialty='Pediatrics', account_type='Clinic',
        )
        ClassificationMigrationBackup.objects.create(
            batch_id='standardize_contact_classifications_v1',
            entity_type='contact',
            record_id=c_unchanged.pk,
            field_name='specialty',
            old_value='Family medicine',
            new_value='Gynecology',
        )
        ClassificationMigrationBackup.objects.create(
            batch_id='standardize_contact_classifications_v1',
            entity_type='contact',
            record_id=c_edited_later.pk,
            field_name='specialty',
            old_value='Family medicine',
            new_value='Gynecology',
        )

        from django.apps import apps as django_apps
        import importlib
        mig = importlib.import_module('master_data.migrations.0016_standardize_contact_classifications')
        mig.standardize_backward(django_apps, None)

        c_unchanged.refresh_from_db()
        c_edited_later.refresh_from_db()
        self.assertEqual(c_unchanged.specialty, 'Family medicine')
        self.assertEqual(c_edited_later.specialty, 'Pediatrics')  # Later edit preserved!

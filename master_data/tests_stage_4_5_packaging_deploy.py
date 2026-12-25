"""
Automated Verification Suite — Stage 4 & Stage 5
(P1-02 Module Entitlements, P1-06 Industry Presets & Pharma Decoupling,
P1-04 Independent Deployment Portability, local_protected + X-Accel-Redirect,
bootstrap_company, and MariaDB/MySQL backup compatibility).

Runs strictly against isolated in-memory SQLite (zero production/wea_local access).
"""

from __future__ import annotations

import io
import os
import tempfile
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import Role
from accounts.permissions import can_user_access_module, has_perm_or_admin
from accounts.services import ensure_representative_resources
from accounting.erp_integration import _auto_post_enabled
from accounting.models import Account, FiscalYear
from activities.models import VisitTemplate, VisitTemplateQuestion
from contacts.models import Contact
from hr.models import CompanyBranch, Employee, HRSettings, LeaveType, WorkSchedule
from hr.services import EmployeeService, HRSeedService
from inventory.models import Warehouse
from master_data.db_ops.backup import build_mysqldump_command, is_mariadb_mysqldump
from master_data.industry_presets import INDUSTRY_PRESETS, apply_industry_preset
from master_data.media_service import store_attachment
from master_data.models import (
    AccountTypeReportGroup,
    Area,
    CompanyProfile,
    ContactAccountType,
    ContactSpecialty,
    DocumentSequence,
    ModuleEntitlement,
)
from master_data.module_registry import (
    COMMERCIAL_PACKAGES,
    clear_module_entitlement_cache,
    get_enabled_modules,
    get_package_modules,
    is_module_enabled,
    resolve_enabled_modules_with_dependencies,
)
from master_data.services import SettingsService
from notifications.models import Notification, PushDeliveryAttempt
from notifications.services import NotificationService
from treasury.models import Vault

User = get_user_model()


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (16, 16), color=(13, 148, 136)).save(buf, format='PNG')
    return buf.getvalue()


class ModuleEntitlementPackageMatrixTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=io.StringIO())
        clear_module_entitlement_cache()
        self.sa_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.rep_role = Role.objects.get(name=Role.ROLE_REP)
        self.superadmin = User.objects.create_superuser(
            username='pkg_superadmin',
            email='pkg_superadmin@example.test',
            password='Password123!',
            role=self.sa_role,
        )
        self.area = Area.objects.create(name='Test Region', code='TREG', area_type='governorate')

    def tearDown(self):
        clear_module_entitlement_cache()
        SettingsService.clear_cache()

    def test_dependency_resolver_auto_enables_required_modules(self):
        sales_set = resolve_enabled_modules_with_dependencies(['sales'])
        self.assertTrue({'core', 'contacts', 'catalog', 'inventory', 'treasury', 'sales'}.issubset(sales_set))

        acc_set = resolve_enabled_modules_with_dependencies(['accounting'])
        self.assertEqual(acc_set, frozenset({'core', 'treasury', 'accounting'}))

        act_set = resolve_enabled_modules_with_dependencies(['activities'])
        self.assertEqual(act_set, frozenset({'core', 'contacts', 'activities'}))

        with self.assertRaises(ValueError):
            resolve_enabled_modules_with_dependencies(['nonexistent_module'])

    def test_all_five_commercial_packages_enforce_404_and_permissions_even_for_superadmin(self):
        self.client.force_login(self.superadmin)
        module_probe_urls = {
            'contacts': '/contacts/',
            'activities': '/visits/',
            'catalog': '/products/',
            'inventory': '/inventory/warehouses/',
            'treasury': '/treasury/vaults/',
            'sales': '/sales/',
            'purchases': '/purchases/',
            'accounting': '/finance/dashboard/',
            'hr': '/hr/employees/',
            'reports': '/reports/',
        }
        module_probe_perms = {
            'contacts': 'contacts:contacts/list',
            'activities': 'activities:visits/list',
            'catalog': 'catalog:products/list',
            'inventory': 'inventory:warehouses/list',
            'treasury': 'treasury:vaults/list',
            'sales': 'sales:orders/list',
            'purchases': 'purchases:orders/list',
            'accounting': 'accounting:dashboard/view',
            'hr': 'hr:employees/list',
            'reports': 'reports:engine/list',
        }

        ent = ModuleEntitlement.get_settings()
        for pkg_key in COMMERCIAL_PACKAGES:
            expected_enabled = get_package_modules(pkg_key)
            ent.apply_module_set(expected_enabled, package_key=pkg_key)
            clear_module_entitlement_cache()
            self.assertEqual(get_enabled_modules(), expected_enabled, f"Package {pkg_key} mismatch")

            # Executive home & role create must always render 200 without crashing on disabled modules
            home_resp = self.client.get('/home/')
            self.assertEqual(home_resp.status_code, 200, f"/home/ failed for package {pkg_key}")
            role_resp = self.client.get('/settings/roles/create/')
            self.assertEqual(role_resp.status_code, 200, f"/settings/roles/create/ failed for package {pkg_key}")

            for mod_key, url in module_probe_urls.items():
                resp = self.client.get(url)
                perm = module_probe_perms[mod_key]
                if mod_key in expected_enabled:
                    self.assertNotEqual(
                        resp.status_code,
                        404,
                        f"Expected {url} enabled in {pkg_key}, got 404",
                    )
                    self.assertTrue(can_user_access_module(self.superadmin, mod_key))
                    self.assertTrue(has_perm_or_admin(self.superadmin, perm))
                else:
                    self.assertEqual(
                        resp.status_code,
                        404,
                        f"Expected {url} blocked (404) for SuperAdmin in {pkg_key}, got {resp.status_code}",
                    )
                    self.assertFalse(can_user_access_module(self.superadmin, mod_key))
                    self.assertFalse(has_perm_or_admin(self.superadmin, perm))

    @override_settings(ENABLED_MODULES='core,contacts,activities')
    def test_env_locked_enabled_modules_overrides_db_flags(self):
        clear_module_entitlement_cache()
        self.client.force_login(self.superadmin)
        self.assertTrue(is_module_enabled('contacts'))
        self.assertTrue(is_module_enabled('activities'))
        self.assertFalse(is_module_enabled('sales'))
        self.assertFalse(is_module_enabled('hr'))

        self.assertEqual(self.client.get('/sales/').status_code, 404)
        self.assertEqual(self.client.get('/hr/employees/').status_code, 404)
        self.assertNotEqual(self.client.get('/contacts/').status_code, 404)
        self.assertNotEqual(self.client.get('/visits/').status_code, 404)

    def test_hr_finance_package_runs_hr_workflows_with_sales_and_inventory_disabled(self):
        ent = ModuleEntitlement.get_settings()
        ent.apply_module_set(get_package_modules('hr_finance'), package_key='hr_finance')
        clear_module_entitlement_cache()

        self.client.force_login(self.superadmin)
        self.assertEqual(self.client.get('/sales/').status_code, 404)
        self.assertEqual(self.client.get('/inventory/warehouses/').status_code, 404)
        self.assertEqual(self.client.get('/hr/employees/').status_code, 200)
        self.assertEqual(self.client.get('/finance/dashboard/').status_code, 200)

        HRSeedService.ensure_defaults()
        branch = CompanyBranch.objects.create(
            name='HQ Branch',
            code='HQ-HRF',
            latitude=Decimal('30.044400'),
            longitude=Decimal('31.235700'),
        )
        emp = EmployeeService.create_employee(
            actor=self.superadmin,
            full_name='موظف اختبار حزمة الموارد والمالية',
            assigned_branch=branch,
            hiring_date=timezone.localdate(),
            employment_status='active',
            basic_salary=Decimal('10000.00'),
        )
        self.assertIsNotNone(emp.pk)

        # Offboarding check runs cleanly with inventory disabled (and vault check works with treasury enabled)
        EmployeeService.change_status(
            emp,
            new_status='resigned',
            effective_date=timezone.localdate(),
            reason='اختبار إنهاء خدمة بدون موديول المخازن',
            actor=self.superadmin,
        )
        emp.refresh_from_db()
        self.assertEqual(emp.employment_status, 'resigned')

    def test_cross_app_hooks_admin_and_notifications_respect_disabled_modules(self):
        ent = ModuleEntitlement.get_settings()
        ent.apply_module_set(get_package_modules('crm_field_force'), package_key='crm_field_force')
        clear_module_entitlement_cache()

        # 1. Rep provisioning skips Warehouse & Vault when inventory/treasury disabled
        rep = User.objects.create_user(
            username='crm_only_rep',
            email='crm_only_rep@example.test',
            password='Password123!',
            role=self.rep_role,
        )
        ensure_representative_resources(rep)
        self.assertFalse(Warehouse.objects.filter(assigned_user=rep).exists())
        self.assertFalse(Vault.objects.filter(assigned_user=rep).exists())

        # 2. GL auto-posting hook short-circuits when accounting is disabled
        self.assertFalse(_auto_post_enabled())

        # 3. NotificationService.emit() no-ops for disabled sales module
        NotificationService.seed_default_rules(overwrite=False)
        before_count = Notification.objects.count()
        emitted = NotificationService.emit(
            event_code='sales.order_created',
            target_obj=rep,
            actor=self.superadmin,
            title='Should Be Suppressed',
            body='Sales module disabled',
        )
        self.assertEqual(emitted, 0)
        self.assertEqual(Notification.objects.count(), before_count)

        # 4. Django Admin hides disabled apps
        rf = RequestFactory()
        req = rf.get('/admin/')
        req.user = self.superadmin
        app_labels = {a['app_label'] for a in admin.site.get_app_list(req)}
        self.assertNotIn('sales', app_labels)
        self.assertNotIn('inventory', app_labels)
        self.assertIn('accounts', app_labels)
        self.assertIn('contacts', app_labels)


class IndustryPresetsAndPharmaDecouplingTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=io.StringIO())
        clear_module_entitlement_cache()
        self.sa_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.superadmin = User.objects.create_superuser(
            username='preset_admin',
            email='preset_admin@example.test',
            password='Password123!',
            role=self.sa_role,
        )
        self.area = Area.objects.create(name='Central', code='CENT', area_type='governorate')

    def tearDown(self):
        SettingsService.clear_cache()
        clear_module_entitlement_cache()

    def test_all_four_industry_presets_apply_cleanly_and_idempotently(self):
        for preset_key, spec in INDUSTRY_PRESETS.items():
            # Clean slate for each preset assertion
            AccountTypeReportGroup.objects.all().delete()
            VisitTemplate.objects.all().delete()

            s1 = apply_industry_preset(preset_key, activities_enabled=True, overwrite_report_groups=True)
            s2 = apply_industry_preset(preset_key, activities_enabled=True, overwrite_report_groups=False)

            profile = CompanyProfile.get_settings()
            self.assertEqual(profile.enable_pharma_fields, spec['enable_pharma_fields'])
            rep_role = Role.objects.get(name=Role.ROLE_REP)
            self.assertEqual(rep_role.display_name, spec['rep_role_display_name'])

            # Second call creates zero duplicates
            self.assertEqual(s2['account_types_created'], 0)
            self.assertEqual(s2['specialties_created'], 0)
            self.assertEqual(s2['visit_templates_created'], 0)

            for acc_name in spec['account_types']:
                self.assertTrue(ContactAccountType.objects.filter(name=acc_name).exists())
            for spec_name in spec['specialties']:
                self.assertTrue(ContactSpecialty.objects.filter(name=spec_name).exists())
            for tpl_spec in spec['visit_templates']:
                tpl = VisitTemplate.objects.get(name=tpl_spec['name'])
                self.assertEqual(tpl.is_product_detailing_supported(), tpl_spec['enable_product_detailing'])
                self.assertTrue(
                    VisitTemplateQuestion.objects.filter(template=tpl, system_key='visit_outcome').exists()
                )
            self.assertGreaterEqual(s1['report_groups_created'], 1)

    def test_visit_template_product_detailing_strictly_flag_driven_without_pharma_name_heuristics(self):
        # Even if named 'single_visit_dr', enable_product_detailing=False MUST return False
        t_dr_off = VisitTemplate.objects.create(
            name='single_visit_dr_disabled',
            display_name_ar='زيارة فردية لطبيب',
            enable_product_detailing=False,
        )
        self.assertFalse(t_dr_off.is_product_detailing_supported())

        # Even if named 'coaching_visit', enable_product_detailing=True MUST return True
        t_coach_on = VisitTemplate.objects.create(
            name='coaching_visit_enabled',
            display_name_ar='زيارة مرافقة وتدريب',
            enable_product_detailing=True,
        )
        self.assertTrue(t_coach_on.is_product_detailing_supported())

        # Generic non-pharma template with enable_product_detailing=True returns True
        t_sales = VisitTemplate.objects.create(
            name='b2b_sales_call',
            display_name_ar='زيارة مبيعات شركات',
            enable_product_detailing=True,
            restrict_account_types=['شركة'],
        )
        self.assertTrue(t_sales.is_product_detailing_supported())

        # Contact eligibility no longer guesses 'clinic' from 'Dr.' prefix when account_type is blank
        c_unclassified = Contact.objects.create(
            name='Dr. Unclassified Contact',
            account_type='',
            is_customer=True,
            area=self.area,
        )
        self.assertTrue(t_sales.is_contact_eligible(c_unclassified))

    def test_enable_pharma_fields_gates_contact_and_catalog_ui(self):
        self.client.force_login(self.superadmin)
        profile = CompanyProfile.get_settings()
        profile.enable_pharma_fields = False
        profile.save()
        SettingsService.clear_cache()

        res_create = self.client.get('/contacts/create/')
        self.assertEqual(res_create.status_code, 200)
        self.assertNotContains(res_create, 'id="is_kol"')
        self.assertNotContains(res_create, 'id="customer_category"')

        res_prods = self.client.get('/products/')
        self.assertEqual(res_prods.status_code, 200)
        self.assertNotContains(res_prods, 'تصنيف علاجي معتمد')
        self.assertContains(res_prods, 'تصنيف معتمد')

        profile.enable_pharma_fields = True
        profile.save()
        SettingsService.clear_cache()

        res_create_pharma = self.client.get('/contacts/create/')
        self.assertContains(res_create_pharma, 'id="is_kol"')
        self.assertContains(res_create_pharma, 'id="customer_category"')

    def test_hr_configurable_national_id_regex(self):
        hr_cfg = HRSettings.get_settings()
        # Default Egypt 14-digit regex rejects short ID
        emp_bad = Employee(employee_code='EMP-NID-1', full_name='Test Emp', national_id='12345')
        with self.assertRaises(ValidationError):
            emp_bad.clean()

        # Custom Saudi/international regex accepts matching format
        hr_cfg.national_id_regex = r'^[A-Z]{2}\d{6}$'
        hr_cfg.save()
        emp_ok = Employee(employee_code='EMP-NID-2', full_name='Intl Emp', national_id='SA123456')
        emp_ok.clean()
        emp_bad2 = Employee(employee_code='EMP-NID-3', full_name='Intl Emp Bad', national_id='12345678')
        with self.assertRaises(ValidationError):
            emp_bad2.clean()

        # Blank regex disables strict format enforcement
        hr_cfg.national_id_regex = ''
        hr_cfg.save()
        emp_any = Employee(employee_code='EMP-NID-4', full_name='Any ID Emp', national_id='ID-XYZ-99')
        emp_any.clean()

    def test_geocoding_uses_company_country_code_and_caches_reverse(self):
        import json

        class _FakeUrlOpenResp:
            def __init__(self, payload):
                self._bytes = json.dumps(payload).encode('utf-8')

            def read(self):
                return self._bytes

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        self.client.force_login(self.superadmin)
        cache.clear()
        profile = CompanyProfile.get_settings()
        profile.country_code = 'SA'
        profile.save()
        SettingsService.clear_cache()

        search_payload = [{'display_name': 'Riyadh', 'lat': '24.7136', 'lon': '46.6753', 'address': {'city': 'Riyadh'}}]
        with patch('urllib.request.urlopen', return_value=_FakeUrlOpenResp(search_payload)) as mock_open:
            res = self.client.get('/api/geocoding/search/?q=Riyadh')
            self.assertEqual(res.status_code, 200)
            req_obj = mock_open.call_args.args[0]
            self.assertIn('countrycodes=sa', req_obj.full_url)

        rev_payload = {'display_name': 'Olaya, Riyadh', 'address': {'road': 'Olaya', 'city': 'Riyadh'}}
        with patch('urllib.request.urlopen', return_value=_FakeUrlOpenResp(rev_payload)) as mock_rev:
            r1 = self.client.get('/api/geocoding/reverse/?lat=24.7136&lng=46.6753')
            r2 = self.client.get('/api/geocoding/reverse/?lat=24.7136&lng=46.6753')
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            # Second call served strictly from cache
            self.assertEqual(mock_rev.call_count, 1)


class BootstrapAndPortableDeploymentTests(TestCase):
    def tearDown(self):
        clear_module_entitlement_cache()
        SettingsService.clear_cache()

    def test_bootstrap_company_idempotent_and_never_logs_password(self):
        secret_pw = 'SuperSecretInitPass99!'
        with patch.dict(os.environ, {'TEST_BOOTSTRAP_PW': secret_pw}):
            out1 = io.StringIO()
            call_command(
                'bootstrap_company',
                name='شركة النخبة للتوزيع',
                short_name='النخبة',
                currency='SAR',
                currency_symbol='ر.س',
                primary_color='#1d4ed8',
                export_prefix='ELITE',
                country_code='SA',
                phone_country_code='+966',
                package='complete_erp',
                preset='general_wholesale',
                admin_username='elite_admin',
                admin_email='admin@elite.example',
                admin_password_env='TEST_BOOTSTRAP_PW',
                non_interactive=True,
                stdout=out1,
            )
            txt1 = out1.getvalue()
            self.assertIn('Company bootstrap completed successfully.', txt1)
            self.assertNotIn(secret_pw, txt1)

            # Second run is 100% idempotent
            out2 = io.StringIO()
            call_command(
                'bootstrap_company',
                name='شركة النخبة للتوزيع',
                short_name='النخبة',
                currency='SAR',
                currency_symbol='ر.س',
                primary_color='#1d4ed8',
                export_prefix='ELITE',
                country_code='SA',
                phone_country_code='+966',
                package='complete_erp',
                preset='general_wholesale',
                admin_username='elite_admin',
                admin_email='admin@elite.example',
                admin_password_env='TEST_BOOTSTRAP_PW',
                non_interactive=True,
                stdout=out2,
            )
            self.assertIn('exists (elite_admin)', out2.getvalue())

        profile = CompanyProfile.get_settings()
        self.assertEqual(profile.company_name, 'شركة النخبة للتوزيع')
        self.assertEqual(profile.currency, 'SAR')
        self.assertEqual(profile.currency_symbol, 'ر.س')
        self.assertEqual(profile.primary_color, '#1d4ed8')
        self.assertEqual(profile.export_prefix, 'ELITE')
        self.assertEqual(profile.country_code, 'SA')
        self.assertFalse(profile.enable_pharma_fields)

        self.assertGreater(DocumentSequence.objects.count(), 0)
        self.assertGreater(Account.objects.count(), 0)
        self.assertGreater(FiscalYear.objects.count(), 0)
        self.assertTrue(LeaveType.objects.filter(code='annual').exists())
        self.assertTrue(WorkSchedule.objects.exists())

        admin_user = User.objects.get(username='elite_admin')
        self.assertTrue(admin_user.is_superuser)
        self.assertTrue(admin_user.check_password(secret_pw))

    def test_clean_production_boot_local_protected_without_r2_or_firebase(self):
        with tempfile.TemporaryDirectory() as tmp_media:
            prod_overrides = dict(
                DJANGO_ENV='production',
                IS_PRODUCTION=True,
                DEBUG=False,
                SECRET_KEY='prod-verified-secret-key-for-stage-5-test-only',
                ALLOWED_HOSTS=['erp.standalone.test', 'testserver'],
                CSRF_TRUSTED_ORIGINS=['https://erp.standalone.test'],
                MEDIA_STORAGE_MODE='local_protected',
                MEDIA_ROOT=tmp_media,
                R2_ENABLED=False,
                ENABLE_PUSH_NOTIFICATIONS=False,
                STORAGES={
                    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
                },
            )
            with override_settings(**prod_overrides), patch.dict(os.environ, {'TEST_PROD_PW': 'ProdBootPass123!'}):
                # 1. Bootstrap company in production mode (no R2, no Firebase)
                call_command(
                    'bootstrap_company',
                    name='شركة المستقبل التجارية',
                    currency='EGP',
                    currency_symbol='ج.م',
                    package='complete_erp',
                    preset='general_wholesale',
                    admin_username='prod_sa',
                    admin_email='sa@standalone.test',
                    admin_password_env='TEST_PROD_PW',
                    non_interactive=True,
                    stdout=io.StringIO(),
                )

                # 2. db_deploy_check passes cleanly in production without R2 or Firebase
                chk_out = io.StringIO()
                chk_err = io.StringIO()
                call_command('db_deploy_check', allow_sqlite=True, stdout=chk_out, stderr=chk_err)
                chk_txt = chk_out.getvalue()
                self.assertIn('Deployment check PASSED', chk_txt)
                self.assertIn('Firebase FCM  : DISABLED', chk_txt)
                self.assertIn('Local Media   : OK', chk_txt)

                # 3. /healthz/ returns 200 OK
                hz = self.client.get('/healthz/')
                self.assertEqual(hz.status_code, 200)
                self.assertEqual(hz.json(), {'status': 'ok'})

                # 4. Arabic PDF generation works locally with bundled fonts
                from master_data.pdf_builder import ERPReportPDFBuilder
                pdf_builder = ERPReportPDFBuilder(title='تقرير اختبار الإنتاج المستقل')
                pdf_builder.add_table(
                    title='ملخص البيانات',
                    columns=[
                        {'key': 'item', 'label': 'البند'},
                        {'key': 'val', 'label': 'القيمة'},
                    ],
                    rows=[{'item': 'إجمالي المبيعات', 'val': '15,000.00 ج.م'}],
                )
                pdf_bytes = pdf_builder.build_bytes()
                self.assertTrue(pdf_bytes.startswith(b'%PDF-'))

                # 5. Protected local attachment RBAC + FileResponse + Nginx X-Accel-Redirect
                sa_user = User.objects.get(username='prod_sa')
                rep_role = Role.objects.get(name=Role.ROLE_REP)
                area1 = Area.objects.create(name='Area One', code='A1', area_type='governorate')
                area2 = Area.objects.create(name='Area Two', code='A2', area_type='governorate')
                other_rep = User.objects.create_user(
                    username='other_scope_rep',
                    email='other_scope@standalone.test',
                    password='Password123!',
                    role=rep_role,
                )
                other_rep.assigned_areas.add(area2)

                contact = Contact.objects.create(
                    name='عميل مرفقات محمي',
                    is_customer=True,
                    status='customer',
                    area=area1,
                    created_by=sa_user,
                )
                png = _make_png_bytes()
                att, _ = store_attachment(
                    contact,
                    SimpleUploadedFile('contract.png', png, content_type='image/png'),
                    sa_user,
                )

                # Direct /media/ access to private attachment is strictly blocked (403)
                direct = self.client.get(f'/media/{att.storage_key}')
                self.assertEqual(direct.status_code, 403)

                # Unauthenticated -> 302 to login
                unauth = self.client.get(reverse('erp_attachment_download', args=[att.pk]))
                self.assertEqual(unauth.status_code, 302)

                # Out-of-scope rep -> 403
                self.client.force_login(other_rep)
                forbid = self.client.get(reverse('erp_attachment_download', args=[att.pk]))
                self.assertEqual(forbid.status_code, 403)

                # Authorized SuperAdmin -> 200 FileResponse stream
                self.client.force_login(sa_user)
                ok_stream = self.client.get(reverse('erp_attachment_download', args=[att.pk]))
                self.assertEqual(ok_stream.status_code, 200)
                self.assertEqual(ok_stream['X-Content-Type-Options'], 'nosniff')
                self.assertEqual(b''.join(ok_stream.streaming_content), png)

                # Authorized SuperAdmin with Nginx X-Accel-Redirect -> 200 header, zero WSGI body
                with override_settings(NGINX_INTERNAL_MEDIA_PREFIX='/protected_media'):
                    ok_accel = self.client.get(reverse('erp_attachment_view', args=[att.pk]))
                    self.assertEqual(ok_accel.status_code, 200)
                    self.assertTrue(ok_accel['X-Accel-Redirect'].startswith('/protected_media/'))
                    self.assertEqual(ok_accel['X-Content-Type-Options'], 'nosniff')
                    self.assertEqual(ok_accel.content, b'')

                # 6. Push notifications disabled -> 0 PushDeliveryAttempts created
                NotificationService.emit(
                    event_code='contacts.contact_created',
                    target_obj=contact,
                    actor=sa_user,
                    title='تم إنشاء جهة اتصال',
                    body='اختبار عدم إرسال Push عند تعطيل Firebase',
                )
                self.assertEqual(PushDeliveryAttempt.objects.count(), 0)

    def test_mariadb_vs_mysql_mysqldump_gtid_flag_detection(self):
        db_cfg = {
            'HOST': '127.0.0.1',
            'PORT': '3306',
            'USER': 'erp_user',
            'NAME': 'erp_db',
        }

        mysql_ver = SimpleNamespace(
            stdout='mysqldump  Ver 8.0.36 for Linux on x86_64 (MySQL Community Server - GPL)\n',
            stderr='',
        )
        with patch('master_data.db_ops.backup.subprocess.run', return_value=mysql_ver):
            self.assertFalse(is_mariadb_mysqldump('/usr/bin/mysqldump'))
            cmd_mysql = build_mysqldump_command('/usr/bin/mysqldump', db_cfg)
            self.assertIn('--set-gtid-purged=OFF', cmd_mysql)

        mariadb_ver = SimpleNamespace(
            stdout='mysqldump  Ver 10.19 Distrib 10.11.8-MariaDB, for debian-linux-gnu (x86_64)\n',
            stderr='',
        )
        with patch('master_data.db_ops.backup.subprocess.run', return_value=mariadb_ver):
            self.assertTrue(is_mariadb_mysqldump('/usr/bin/mysqldump'))
            cmd_maria = build_mysqldump_command('/usr/bin/mysqldump', db_cfg)
            self.assertNotIn('--set-gtid-purged=OFF', cmd_maria)

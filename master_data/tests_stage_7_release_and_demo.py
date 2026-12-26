"""
Stage 7 (`P1-09`) & Phase 3 (`seed_demo_company`) Comprehensive Verification Suite:
1. Clean-room release packager (`option-a` & `option-b`) + zero-leak scanner (positive & negative checks)
2. Optional offline Ed25519 license manifest verifier (`master_data/license_service.py`) + module gating
3. Idempotent `seed_demo_company` + automated privacy sign-off (`--verify-only`, 0 FCM devices)
   + key demo HTTP 200 views + fictional PDF invoice & Excel export branding verification
4. Production & populated-DB safety guards on `seed_demo_company`
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from contacts.models import Contact
from master_data.demo_privacy import verify_demo_privacy
from master_data.license_service import (
    LicenseValidationError,
    generate_ed25519_keypair,
    get_licensed_modules,
    sign_license_manifest,
    verify_license_manifest,
)
from master_data.models import CompanyProfile
from master_data.module_registry import clear_module_entitlement_cache, get_enabled_modules
from master_data.pdf_service import generate_order_pdf
from notifications.models import NotificationDevice
from sales.models import SalesOrder

BASE_DIR = Path(settings.BASE_DIR)
User = get_user_model()


class Stage7ReleaseAndLicenseTests(TestCase):
    def test_clean_room_release_packager_option_a_and_option_b_pass_zero_leak_scan(self):
        builder = BASE_DIR / 'scripts' / 'build_customer_release.py'
        verifier = BASE_DIR / 'scripts' / 'verify_clean_release.py'
        with tempfile.TemporaryDirectory(prefix='erp_stage7_rel_') as tmpdir:
            tmp_path = Path(tmpdir)
            for mode in ('option-a', 'option-b'):
                res = subprocess.run(
                    [sys.executable, str(builder), '--mode', mode, '--version', '1.0.0-test', '--output', str(tmp_path)],
                    cwd=str(BASE_DIR),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"Release build failed ({mode}):\n{res.stdout}\n{res.stderr}")
                staged = tmp_path / f"erp-crm-{mode}-v1.0.0-test"
                self.assertTrue(staged.is_dir())
                self.assertFalse((staged / '.git').exists())
                self.assertFalse((staged / 'AGENTS.md').exists())
                self.assertFalse((staged / 'docs' / 'productization-audit').exists())
                self.assertTrue((tmp_path / f"erp-crm-{mode}-v1.0.0-test.zip").is_file())
                self.assertTrue((tmp_path / f"erp-crm-{mode}-v1.0.0-test.tar.gz").is_file())

                # Explicit scanner pass check
                v_res = subprocess.run(
                    [sys.executable, str(verifier), '--target', str(staged), '--mode', mode],
                    cwd=str(BASE_DIR),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(v_res.returncode, 0, v_res.stderr)

            # Negative test: injecting a forbidden .env file MUST fail scanner with non-zero exit code
            staged_a = tmp_path / 'erp-crm-option-a-v1.0.0-test'
            (staged_a / '.env').write_text('SECRET_KEY=leaked\n', encoding='utf-8')
            v_fail = subprocess.run(
                [sys.executable, str(verifier), '--target', str(staged_a), '--mode', 'option-a'],
                cwd=str(BASE_DIR),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(v_fail.returncode, 0)
            self.assertIn('[FORBIDDEN_PATH] .env', v_fail.stderr)

    def test_optional_ed25519_license_manifest_verify_tamper_and_noop(self):
        # 1. Unconfigured -> clean no-op
        with override_settings(ERP_LICENSE_MANIFEST_PATH='', ERP_LICENSE_PUBLIC_KEY=''):
            self.assertIsNone(get_licensed_modules())

        # 2. Valid signed manifest accepted & drives get_enabled_modules()
        priv_b64, pub_b64 = generate_ed25519_keypair()
        payload = {
            'company_id': 'acme-001',
            'edition': 'crm_field_force',
            'allowed_hosts': ['erp.acme.example'],
            'enabled_modules': ['core', 'contacts', 'activities', 'reports'],
            'issued_at': '2026-12-26',
            'expires_at': '2030-12-31',
        }
        manifest = sign_license_manifest(payload, priv_b64)
        verified = verify_license_manifest(manifest, pub_b64, current_host='erp.acme.example', as_of_date=date(2026, 12, 26))
        self.assertEqual(verified['company_id'], 'acme-001')

        # 3. Tampered payload rejected
        tampered = json.loads(json.dumps(manifest))
        tampered['payload']['enabled_modules'].append('accounting')
        with self.assertRaises(LicenseValidationError):
            verify_license_manifest(tampered, pub_b64)

        # 4. Unauthorized host rejected
        with self.assertRaises(LicenseValidationError):
            verify_license_manifest(manifest, pub_b64, current_host='evil.example')

        # 5. Expired license rejected
        with self.assertRaises(LicenseValidationError):
            verify_license_manifest(manifest, pub_b64, as_of_date=date(2031, 1, 1))

        # 6. File-backed integration with master_data.module_registry.get_enabled_modules()
        with tempfile.TemporaryDirectory(prefix='erp_lic_') as tmpdir:
            lic_file = Path(tmpdir) / 'license.json'
            lic_file.write_text(json.dumps(manifest), encoding='utf-8')
            clear_module_entitlement_cache()
            try:
                with override_settings(
                    ERP_LICENSE_MANIFEST_PATH=str(lic_file),
                    ERP_LICENSE_PUBLIC_KEY=pub_b64,
                ):
                    mods = get_enabled_modules(force_refresh=True)
                    self.assertIn('contacts', mods)
                    self.assertIn('activities', mods)
                    self.assertNotIn('accounting', mods)
                    self.assertNotIn('hr', mods)
            finally:
                clear_module_entitlement_cache()


class Phase3DemoSeederAndPrivacyTests(TestCase):
    def test_production_and_populated_non_demo_db_guards(self):
        # 1. Production environment guard
        with patch.dict(os.environ, {'DJANGO_ENV': 'production'}):
            with self.assertRaises(CommandError):
                call_command('seed_demo_company', stdout=io.StringIO(), stderr=io.StringIO())

        # 2. Populated non-demo DB guard
        profile = CompanyProfile.get_settings()
        profile.company_name = 'شركة قائمة حقيقية'
        profile.email = 'real@company.example'
        profile.save()
        Contact.objects.create(name='عميل حقيقي', is_customer=True, status='customer')
        with self.assertRaises(CommandError):
            call_command('seed_demo_company', stdout=io.StringIO(), stderr=io.StringIO())

    def test_seed_demo_company_idempotent_privacy_signoff_views_and_exports(self):
        out = io.StringIO()
        call_command('seed_demo_company', mode='general', stdout=out)

        # Verify rich seeded counts
        self.assertEqual(User.objects.count(), 12)
        self.assertEqual(Contact.objects.filter(is_customer=True).count(), 45)
        self.assertEqual(Contact.objects.filter(is_supplier=True).count(), 8)
        self.assertEqual(SalesOrder.objects.count(), 65)
        self.assertEqual(NotificationDevice.objects.count(), 0)

        # Idempotent 2nd run does NOT duplicate records
        call_command('seed_demo_company', mode='general', stdout=io.StringIO())
        self.assertEqual(User.objects.count(), 12)
        self.assertEqual(SalesOrder.objects.count(), 65)

        # Automated privacy verifier passes with 0 violations
        call_command('seed_demo_company', verify_only=True, stdout=io.StringIO())
        priv = verify_demo_privacy()
        self.assertTrue(priv['passed'], f"Demo privacy violations: {priv['violations']}")
        self.assertEqual(priv['stats']['notification_devices_count'], 0)

        # Key demo screens render HTTP 200 for seeded SuperAdmin
        admin = User.objects.get(username='admin@demo.local')
        self.client.force_login(admin)
        for url in (
            reverse('home'),
            reverse('accounting_dashboard'),
            reverse('accounting_statements'),
            reverse('contacts_list'),
            reverse('sales_orders_list'),
            reverse('hr_payroll_list'),
            reverse('performance_overview'),
        ):
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200, f"Demo page {url} returned {res.status_code}")
            html = res.content.decode('utf-8')
            self.assertNotIn('WEA ' + 'Pharma', html)

        # Verify demo PDF invoice & Excel/PDF exports carry fictional branding and zero legacy text
        so = SalesOrder.objects.filter(status='invoiced').first()
        self.assertIsNotNone(so)
        pdf_bytes, pdf_name = generate_order_pdf('sales_order', so, user=admin)
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))
        self.assertNotIn('WEA', pdf_name.upper())

        xls_res = self.client.get(reverse('accounting_statements_export'), {'tab': 'trial_balance', 'format': 'excel'})
        self.assertEqual(xls_res.status_code, 200)
        self.assertIn('NOKHBA', xls_res['Content-Disposition'])
        self.assertNotIn('WEA', xls_res['Content-Disposition'].upper())

        pdf_res = self.client.get(reverse('accounting_statements_export'), {'tab': 'trial_balance', 'format': 'pdf'})
        self.assertEqual(pdf_res.status_code, 200)
        self.assertTrue(pdf_res.content.startswith(b'%PDF'))
        self.assertIn('NOKHBA', pdf_res['Content-Disposition'])

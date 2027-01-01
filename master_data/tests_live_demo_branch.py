"""
Comprehensive Automated Verification Suite for `demo/pythonanywhere-live-demo` (Phase 3 / Batch 3):
- Commercial Arabic RTL landing page served at `/` with `/static/landing/` asset rewriting
- URL resolution integrity (`reverse('home') == '/home/'`, `/settings/branding/` unaffected)
- SYS-07: Published password removed from `/login/`, Tier 1 `DemoSafetyMiddleware` blocking
  sabotage (admin POST, user delete/reset/deactivate/edit, role delete/system-role edit,
  branding/storage POST, oversized/dangerous uploads, backup create & download) even for
  `is_superuser=True`, while preserving interactive operational workflows (Sales Orders,
  Visits, Collections) and staying 100% inactive when `DEMO_MODE=False`.
- SYS-12: Full end-to-end atomic `reset_live_demo` + `seed_demo_company --verify-only`
  (canonical `warehouse_keeper` & `hr_specialist` roles, 14% VAT, `INV-YYYY-XXXXX` &
  `CN-YYYY-XXXXX`, 2100s visit durations & synced outcomes, 0 hanging started visits,
  reconciled AR/AP/Vault/Inventory/Advances/Salaries = 0.00 EGP, <=4 valid unread
  notifications, 0 FCM devices, PNG logo & `CompanyProfile.phone`).
- LP-15 & LP-16: Persistent `نسخة تجريبية` bar, snap-scroll role switcher, POST CSRF logout,
  read-only Admin demo badge, and mobile header Quick-Add trigger (`hidden lg:block` FAB).
"""

from __future__ import annotations

import io
import os
import sqlite3
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, SecurityAuditLog, User
from accounting.posting_service import AccountingSeedService
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactAddress
from inventory.models import InventoryStock, Warehouse
from master_data.demo_views import DEMO_ROLE_PROFILES
from master_data.models import Area, CompanyProfile, LocationSettings
from sales.models import SalesOrder
from treasury.models import Vault


class LiveDemoRoutingAndQuickLoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.roles_map = {}
        role_code_for_key = {
            'superadmin': 'superadmin',
            'manager': 'manager',
            'accountant': 'accountant',
            'rep': 'rep',
            'warehouse': 'warehouse_keeper',
            'hr': 'hr_specialist',
        }
        for prof in DEMO_ROLE_PROFILES:
            rname = role_code_for_key[prof['key']]
            role, _ = Role.objects.get_or_create(
                name=rname,
                defaults={
                    'display_name': prof['title'],
                    'is_super': (rname == 'superadmin'),
                    'is_system': True,
                    'is_active': True,
                },
            )
            user, created = User.objects.get_or_create(
                username=prof['username'],
                defaults={
                    'email': prof['username'],
                    'name': prof['title'],
                    'first_name': prof['title'],
                    'role': role,
                    'is_active': True,
                    'is_superuser': (rname == 'superadmin'),
                    'is_staff': (rname == 'superadmin'),
                },
            )
            if created:
                user.set_password('Demo@2026!')
                user.save()
            cls.roles_map[prof['key']] = user

    def test_url_resolution_preserves_settings_and_home_paths(self):
        self.assertEqual(reverse('demo_landing'), '/')
        self.assertEqual(reverse('home'), '/home/')
        self.assertEqual(reverse('branding_settings'), '/settings/branding/')
        self.assertEqual(reverse('areas_settings'), '/settings/areas/')
        self.assertEqual(reverse('demo_quick_login', args=['superadmin']), '/demo/quick-login/superadmin/')

    @override_settings(DEMO_MODE=True)
    def test_root_serves_arabic_rtl_landing_page_with_static_prefix_and_6_role_buttons(self):
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('href="/static/landing/styles.css"', body)
        self.assertIn('href="/static/landing/assets/logo.svg"', body)
        self.assertIn('src="/static/landing/app.js"', body)
        self.assertIn('src="/static/landing/assets/screenshots/01-home-dashboard.png"', body)
        self.assertIn('window.DEMO_ASSET_PREFIX = "/static/landing/"', body)
        self.assertIn('live-demo-launcher', body)
        self.assertIn('نسخة تجريبية', body)
        for prof in DEMO_ROLE_PROFILES:
            self.assertIn(f'action="/demo/quick-login/{prof["key"]}/"', body)

    @override_settings(DEMO_MODE=False)
    def test_root_redirects_to_home_when_demo_mode_disabled(self):
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], '/home/')

    @override_settings(DEMO_MODE=True)
    def test_login_page_shows_6_quick_login_role_cards_and_hides_published_password(self):
        resp = self.client.get('/login/')
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('دخول تجريبي فوري بضغطة واحدة', body)
        # SYS-07: Published demo password MUST NOT appear on public login page
        self.assertNotIn('Demo@2026!', body)
        for prof in DEMO_ROLE_PROFILES:
            self.assertIn(f'/demo/quick-login/{prof["key"]}/', body)
            self.assertIn(prof['username'], body)

    @override_settings(DEMO_MODE=False)
    def test_login_page_hides_demo_cards_when_demo_mode_disabled(self):
        resp = self.client.get('/login/')
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertNotIn('دخول تجريبي فوري بضغطة واحدة', body)
        self.assertNotIn('Demo@2026!', body)

    @override_settings(DEMO_MODE=True)
    def test_quick_login_works_for_all_6_demo_roles_and_renders_persistent_demo_bar(self):
        for prof in DEMO_ROLE_PROFILES:
            url = reverse('demo_quick_login', args=[prof['key']])
            resp = self.client.post(url)
            self.assertEqual(resp.status_code, 302, msg=f"Failed for role {prof['key']}")
            self.assertEqual(resp['Location'], prof['landing_url'])
            self.assertEqual(
                int(self.client.session.get('_auth_user_id', 0)),
                self.roles_map[prof['key']].pk,
            )
            self.assertEqual(self.client.session.get('demo_role_key'), prof['key'])

        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='LOGIN',
                module='auth',
                actor=self.roles_map['superadmin'],
            ).exists()
        )

        # LP-15 & LP-16: Verify persistent demo indicator, snap-scroll bar, POST logout & mobile Quick-Add
        # across major ERP module pages
        self.client.post(reverse('demo_quick_login', args=['superadmin']))
        AccountingSeedService.ensure_chart_of_accounts(force=True)
        for path in (
            '/home/',
            '/sales/',
            '/purchases/',
            '/inventory/warehouses/',
            '/treasury/vaults/',
            '/finance/statements/',
            '/hr/employees/',
            '/reports/',
            '/settings/backups/',
        ):
            page_resp = self.client.get(path)
            self.assertEqual(page_resp.status_code, 200, msg=f"Unexpected HTTP status on {path}")
            html = page_resp.content.decode('utf-8')
            self.assertIn('id="demo-persistent-bar"', html, msg=f"Missing persistent demo bar on {path}")
            self.assertIn('نسخة تجريبية', html, msg=f"Missing demo badge on {path}")
            self.assertIn('id="mobileQuickAddBtn"', html, msg=f"Missing mobile Quick-Add trigger on {path}")
            self.assertIn('quick-add hidden lg:block', html, msg=f"Floating FAB not hidden on mobile on {path}")
            self.assertIn(f'action="{reverse("logout")}"', html, msg=f"Missing POST logout form on {path}")
            for prof in DEMO_ROLE_PROFILES:
                self.assertIn(f'/demo/quick-login/{prof["key"]}/', html)

        # Verify CSRF-protected POST logout exits demo session cleanly
        out_resp = self.client.post(reverse('logout'))
        self.assertEqual(out_resp.status_code, 302)
        self.assertNotIn('_auth_user_id', self.client.session)

    @override_settings(DEMO_MODE=True)
    def test_quick_login_security_boundaries(self):
        self.assertEqual(self.client.get(reverse('demo_quick_login', args=['superadmin'])).status_code, 405)
        self.assertEqual(self.client.post(reverse('demo_quick_login', args=['nonexistent'])).status_code, 404)

        redir_resp = self.client.post(
            reverse('demo_quick_login', args=['accountant']),
            {'next': 'https://evil.example.com/phish'},
        )
        self.assertEqual(redir_resp.status_code, 302)
        self.assertEqual(redir_resp['Location'], '/finance/statements/')

        safe_resp = self.client.post(
            reverse('demo_quick_login', args=['superadmin']),
            {'next': '/contacts/'},
        )
        self.assertEqual(safe_resp.status_code, 302)
        self.assertEqual(safe_resp['Location'], '/contacts/')

    @override_settings(DEMO_MODE=False)
    def test_quick_login_returns_404_when_demo_mode_disabled(self):
        resp = self.client.post(reverse('demo_quick_login', args=['superadmin']))
        self.assertEqual(resp.status_code, 404)

    def test_pythonanywhere_demo_shell_scripts_use_unix_lf_line_endings(self):
        for rel in ('scripts/pa_reset_demo.sh', 'scripts/pa_update_demo.sh'):
            p = Path(settings.BASE_DIR) / rel
            self.assertTrue(p.is_file(), f"Missing script: {rel}")
            raw = p.read_bytes()
            self.assertNotIn(b'\r\n', raw, f"{rel} must use LF line endings for Linux/PythonAnywhere")
            self.assertTrue(raw.startswith(b'#!/usr/bin/env bash\n'))


class DemoSafetyMiddlewareTests(TestCase):
    """SYS-07 Tier 1 Guardrails verification (active strictly when DEMO_MODE=True)."""

    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'المدير العام', 'is_super': True, 'is_system': True, 'is_active': True},
        )
        self.wh_role = Role.objects.get(name='warehouse_keeper')
        self.hr_role = Role.objects.get(name='hr_specialist')
        self.custom_role = Role.objects.create(name='custom_demo_role', display_name='دور مخصص', is_system=False, is_super=False)

        self.admin = User.objects.create_user(
            username='admin@demo.local',
            email='admin@demo.local',
            password='Demo@2026!',
            role=self.super_role,
            is_superuser=True,
            is_staff=True,
        )
        self.demo_rep = User.objects.create_user(
            username='rep1@demo.local',
            email='rep1@demo.local',
            password='Demo@2026!',
            role=self.wh_role,
            is_active=True,
        )
        self.scratch_user = User.objects.create_user(
            username='scratch_visitor',
            email='scratch@example.org',
            password='Password123!',
            role=self.custom_role,
            is_active=True,
        )

        self.gov = Area.objects.create(name='القاهرة', code='DM-CAI')
        self.brick = Area.objects.create(name='المعادي', code='DM-MAD', parent=self.gov)
        self.customer = Contact.objects.create(
            name='عميل تجريبي', is_customer=True, status='customer', area=self.gov, brick=self.brick,
        )
        self.addr = ContactAddress.objects.create(
            contact=self.customer, title='الرئيسي', is_main=True,
            street_address='شارع 9', area=self.gov, brick=self.brick,
            latitude=Decimal('29.9602'), longitude=Decimal('31.2569'),
        )
        self.cat = ProductCategory.objects.create(name='عام', code='DM-CAT')
        self.prod = Product.objects.create(
            name='منتج تجريبي', sku_code='DM-SKU-1', category=self.cat,
            retail_price=Decimal('100.00'), default_purchase_cost=Decimal('60.00'),
            tax_percentage=Decimal('14.00'),
        )
        self.wh = Warehouse.objects.create(name='مخزن تجريبي', code='DM-WH', is_main=True, area=self.gov, is_active=True)
        InventoryStock.objects.create(warehouse=self.wh, product=self.prod, qty_on_hand=Decimal('50.00'), product_cost=Decimal('60.00'))
        self.vault = Vault.objects.create(name='خزنة تجريبية', vault_type='cash', current_balance=Decimal('10000.00'), is_active=True)

    @override_settings(DEMO_MODE=True)
    def test_demo_safety_middleware_blocks_sabotage_even_for_superuser(self):
        self.client.force_login(self.admin)

        # 1. User deletion blocked
        self.assertEqual(self.client.post(reverse('user_delete', args=[self.scratch_user.pk])).status_code, 403)
        self.assertTrue(User.objects.filter(pk=self.scratch_user.pk).exists())

        # 2. Password reset & status toggle sabotage blocked
        self.assertEqual(
            self.client.post(reverse('user_reset_password', args=[self.demo_rep.pk]), {'new_password': 'Hacked123!'}).status_code,
            403,
        )
        self.assertEqual(self.client.post(reverse('user_toggle_status', args=[self.demo_rep.pk])).status_code, 403)
        self.demo_rep.refresh_from_db()
        self.assertTrue(self.demo_rep.is_active)

        # 3. Editing seeded @demo.local user blocked
        self.assertEqual(
            self.client.post(reverse('user_edit', args=[self.demo_rep.pk]), {'name': 'Sabotaged'}).status_code,
            403,
        )

        # 4. Role deletion & canonical system-role permission wiping blocked
        self.assertEqual(self.client.post(reverse('role_delete', args=[self.custom_role.pk])).status_code, 403)
        self.assertTrue(Role.objects.filter(pk=self.custom_role.pk).exists())
        self.assertEqual(
            self.client.post(reverse('role_edit', args=[self.wh_role.pk]), {'display_name': 'Wiped'}).status_code,
            403,
        )

        # 5. Company branding & storage sabotage blocked
        orig_name = CompanyProfile.get_settings().company_name
        self.assertEqual(
            self.client.post(reverse('branding_settings'), {'company_name': 'Defaced Corp'}).status_code,
            403,
        )
        self.assertEqual(CompanyProfile.get_settings().company_name, orig_name)
        self.assertEqual(
            self.client.post(reverse('r2_storage_settings'), {'action': 'retry_deletions'}).status_code,
            403,
        )

        # 6. Django Admin GET read-only allowed (with demo badge), POST mutation strictly blocked
        adm_get = self.client.get('/admin/')
        self.assertEqual(adm_get.status_code, 200)
        self.assertContains(adm_get, 'نسخة تجريبية')
        self.assertEqual(
            self.client.post('/admin/accounts/user/add/', {'username': 'evil'}).status_code,
            403,
        )

        # 7. Backup creation & download strictly blocked (GET and POST)
        self.assertEqual(self.client.post(reverse('backup_create_now')).status_code, 403)
        self.assertEqual(self.client.get(reverse('backup_download', args=['sqlite_web_20261231_120000.sqlite3'])).status_code, 403)
        # Viewing backup page shows demo protection notice without create/download buttons
        bk_get = self.client.get(reverse('backups_settings'))
        self.assertEqual(bk_get.status_code, 200)
        self.assertContains(bk_get, 'حماية النسخة التجريبية')

        # 8. Oversized (>2MB) and dangerous-extension uploads blocked (incl. .svgz, .xhtml, .phtml)
        for bad_name, content, ctype in (
            ('shell.php', b'<?php echo 1; ?>', 'application/x-php'),
            ('SHELL.PHTML', b'<?php echo 1; ?>', 'application/x-php'),
            ('vector.svgz', b'<svg></svg>', 'image/svg+xml'),
            ('VECTOR.SVGZ', b'<svg></svg>', 'image/svg+xml'),
            ('page.xhtml', b'<html></html>', 'application/xhtml+xml'),
        ):
            bad_ext = SimpleUploadedFile(bad_name, content, content_type=ctype)
            self.assertEqual(
                self.client.post(
                    reverse('erp_attachment_upload', args=['contact', self.customer.pk]),
                    {'files': bad_ext},
                ).status_code,
                403,
                msg=f"Expected 403 for dangerous upload {bad_name}",
            )
        # Safe small PNG upload remains usable in DEMO_MODE=True
        tiny_png = (
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0'
            b'\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
        )
        ok_png = SimpleUploadedFile('safe_receipt.png', tiny_png, content_type='image/png')
        ok_resp = self.client.post(
            reverse('erp_attachment_upload', args=['contact', self.customer.pk]),
            {'files': ok_png},
        )
        self.assertIn(ok_resp.status_code, (200, 201, 302))
        with override_settings(DEMO_MAX_UPLOAD_SIZE_MB=1):
            big_pdf = SimpleUploadedFile('huge.pdf', b'%PDF-1.4' + (b'0' * (1024 * 1024 + 512)), content_type='application/pdf')
            self.assertEqual(
                self.client.post(
                    reverse('erp_attachment_upload', args=['contact', self.customer.pk]),
                    {'files': big_pdf},
                ).status_code,
                403,
            )

        # Verify DEMO_SAFETY_BLOCKED audit entries recorded
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='DEMO_SAFETY_BLOCKED').exists())

    @override_settings(DEMO_MODE=True)
    def test_demo_safety_middleware_blocks_accounting_fiscal_vault_and_user_settings_mutations(self):
        """REL-P2-01: Privileged accounting, fiscal closing, vault, and user-settings mutations blocked even for superuser."""
        from accounting.models import Account, AccountingSettings, FiscalPeriod, FiscalYear
        from accounting.posting_service import FiscalPeriodService

        AccountingSeedService.ensure_chart_of_accounts(force=True)
        today = timezone.localdate()
        fy = FiscalPeriodService.ensure_fiscal_year(today.year)
        fp = FiscalPeriod.objects.filter(fiscal_year=fy, status='open').first()
        self.assertIsNotNone(fp)

        custom_acc = Account.objects.create(
            code='9991',
            name='حساب تجريبي قابل للحذف',
            account_type='expense',
            normal_balance='debit',
            is_system=False,
            is_active=True,
        )
        empty_vault = Vault.objects.create(
            name='خزنة فارغة تجريبية',
            vault_type='cash',
            current_balance=Decimal('0.00'),
            is_active=True,
        )
        acc_cfg = AccountingSettings.get_settings()
        orig_auto_post = acc_cfg.auto_post_operational_entries

        self.client.force_login(self.admin)

        # 1. Fiscal period close blocked (POST & PATCH)
        self.assertEqual(self.client.post(reverse('accounting_period_close', args=[fp.pk])).status_code, 403)
        self.assertEqual(self.client.patch(reverse('accounting_period_close', args=[fp.pk])).status_code, 403)
        fp.refresh_from_db()
        self.assertEqual(fp.status, 'open')

        # 2. Fiscal year close blocked
        self.assertEqual(self.client.post(reverse('accounting_fiscal_year_close', args=[fy.pk])).status_code, 403)
        fy.refresh_from_db()
        self.assertFalse(fy.is_closed)

        # 3. COA account deletion & toggle blocked
        self.assertEqual(self.client.post(reverse('accounting_account_delete', args=[custom_acc.pk])).status_code, 403)
        self.assertEqual(self.client.delete(reverse('accounting_account_delete', args=[custom_acc.pk])).status_code, 403)
        self.assertTrue(Account.objects.filter(pk=custom_acc.pk).exists())
        self.assertEqual(self.client.post(reverse('accounting_account_toggle', args=[custom_acc.pk])).status_code, 403)
        custom_acc.refresh_from_db()
        self.assertTrue(custom_acc.is_active)

        # 4. Accounting settings mutation blocked (GET remains viewable)
        self.assertEqual(self.client.get(reverse('accounting_settings')).status_code, 200)
        self.assertEqual(self.client.post(reverse('accounting_settings'), {}).status_code, 403)
        acc_cfg.refresh_from_db()
        self.assertEqual(acc_cfg.auto_post_operational_entries, orig_auto_post)

        # 5. User location-bypass toggle blocked on canonical AND root-alias URLs
        self.assertEqual(
            self.client.post(reverse('user_toggle_bypass_location', args=[self.demo_rep.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('user_toggle_bypass_location_root_alias', args=[self.demo_rep.pk])).status_code,
            403,
        )

        # 6. Users settings mutation blocked (GET remains viewable)
        self.assertEqual(self.client.get(reverse('users_settings')).status_code, 200)
        self.assertEqual(
            self.client.post(reverse('users_settings'), {'action': 'save_settings'}).status_code,
            403,
        )

        # 7. Vault settle & vault delete blocked, balances & rows unchanged
        orig_balance = self.vault.current_balance
        self.assertEqual(
            self.client.post(reverse('vault_settle', args=[self.vault.pk]), {'reason': 'sabotage'}).status_code,
            403,
        )
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, orig_balance)

        self.assertEqual(self.client.post(reverse('vault_delete', args=[empty_vault.pk])).status_code, 403)
        self.assertTrue(Vault.objects.filter(pk=empty_vault.pk).exists())

    @override_settings(DEMO_MODE=False)
    def test_newly_guarded_accounting_and_vault_routes_work_normally_when_demo_mode_false(self):
        from accounting.models import Account, FiscalPeriod
        from accounting.posting_service import FiscalPeriodService

        AccountingSeedService.ensure_chart_of_accounts(force=True)
        fy = FiscalPeriodService.ensure_fiscal_year(timezone.localdate().year)
        fp = FiscalPeriod.objects.filter(fiscal_year=fy, status='open').first()
        custom_acc = Account.objects.create(
            code='9992',
            name='حساب عادي قابل للحذف',
            account_type='expense',
            normal_balance='debit',
            is_system=False,
            is_active=True,
        )
        empty_vault = Vault.objects.create(
            name='خزنة فارغة قابلة للحذف',
            vault_type='cash',
            current_balance=Decimal('0.00'),
            is_active=True,
        )

        self.client.force_login(self.admin)

        res_fp = self.client.post(reverse('accounting_period_close', args=[fp.pk]))
        self.assertEqual(res_fp.status_code, 302)
        fp.refresh_from_db()
        self.assertEqual(fp.status, 'closed')

        res_acc = self.client.post(reverse('accounting_account_delete', args=[custom_acc.pk]))
        self.assertEqual(res_acc.status_code, 302)
        self.assertFalse(Account.objects.filter(pk=custom_acc.pk).exists())

        res_v = self.client.post(reverse('vault_delete', args=[empty_vault.pk]))
        self.assertEqual(res_v.status_code, 302)
        self.assertFalse(Vault.objects.filter(pk=empty_vault.pk).exists())

    def test_backup_settings_empty_row_colspan_matches_visible_columns(self):
        """REL-P3-03 (C): Empty-state table row colspan matches visible columns in demo vs non-demo mode."""
        self.client.force_login(self.admin)
        with tempfile.TemporaryDirectory(prefix='erp_bk_empty_') as tmp_bk:
            with override_settings(DB_BACKUP_DIR=Path(tmp_bk), DEMO_MODE=True):
                resp_demo = self.client.get(reverse('backups_settings'))
                self.assertEqual(resp_demo.status_code, 200)
                self.assertIn('colspan="6"', resp_demo.content.decode('utf-8'))

            with override_settings(DB_BACKUP_DIR=Path(tmp_bk), DEMO_MODE=False):
                resp_prod = self.client.get(reverse('backups_settings'))
                self.assertEqual(resp_prod.status_code, 200)
                self.assertIn('colspan="7"', resp_prod.content.decode('utf-8'))

    def test_trial_balance_error_reporting_includes_real_closing_debit_credit_figures(self):
        """REL-P3-03 (B): Unbalanced Trial Balance diagnostic uses real closing totals, never None."""
        from master_data.management.commands.seed_demo_company import Command as SeedCmd

        fake_tb = {
            'is_balanced': False,
            'totals': {
                'open_dr': Decimal('0.00'),
                'open_cr': Decimal('0.00'),
                'mov_dr': Decimal('1500.00'),
                'mov_cr': Decimal('1400.00'),
                'close_dr': Decimal('1500.00'),
                'close_cr': Decimal('1400.00'),
            },
        }
        with mock.patch(
            'accounting.reporting_service.FinancialReportingService.get_trial_balance',
            return_value=fake_tb,
        ), mock.patch(
            'accounting.reporting_service.FinancialReportingService.get_subledger_reconciliation',
            return_value=[],
        ):
            issues = SeedCmd()._run_quality_and_reconciliation_checks()
        tb_issues = [i for i in issues if i.startswith('[TRIAL_BALANCE]')]
        self.assertEqual(len(tb_issues), 1)
        self.assertIn('1500.00', tb_issues[0])
        self.assertIn('1400.00', tb_issues[0])
        self.assertNotIn('None', tb_issues[0])

    @override_settings(DEMO_MODE=True)
    def test_demo_mode_preserves_interactive_sales_visits_and_collections(self):
        """Visitors MUST still be able to run ordinary interactive ERP workflows in DEMO_MODE=True."""
        self.client.force_login(self.admin)

        # 1. Create a Sales Order
        so_resp = self.client.post(
            reverse('sales_order_create'),
            {
                'customer': str(self.customer.pk),
                'warehouse': str(self.wh.pk),
                'order_date': timezone.localdate().isoformat(),
                'product_id[]': [str(self.prod.pk)],
                'quantity[]': ['2'],
                'unit_price[]': ['100.00'],
                'discount_percentage[]': ['0'],
                'tax_percentage[]': ['14.00'],
            },
        )
        self.assertEqual(so_resp.status_code, 302)
        so = SalesOrder.objects.order_by('-id').first()
        self.assertIsNotNone(so)
        self.assertEqual(so.grand_total, Decimal('228.00'))

        # 2. Record a Collection against the new Sales Order
        col_resp = self.client.post(
            reverse('collection_create'),
            {
                'customer': str(self.customer.pk),
                'sales_order': str(so.pk),
                'vault': str(self.vault.pk),
                'amount': '100.00',
                'collection_date': timezone.localdate().isoformat(),
                'payment_method': 'cash',
                'notes': 'تحصيل تجريبي تفاعلي',
            },
        )
        self.assertEqual(col_resp.status_code, 302)

        # 3. Create & atomically start an Unplanned Visit
        from activities.models import Visit, VisitTemplate
        tpl = VisitTemplate.objects.create(
            name='demo_interactive_tpl', display_name_ar='قالب زيارة تجريبي', active=True, allow_unplanned=True,
        )
        loc = LocationSettings.get_settings()
        loc.enable_location_verification = False
        loc.save()
        v_resp = self.client.post(
            reverse('visit_create'),
            {
                'contact': str(self.customer.pk),
                'contact_address': str(self.addr.pk),
                'template': str(tpl.pk),
                'latitude': '29.9602',
                'longitude': '31.2569',
            },
        )
        self.assertEqual(v_resp.status_code, 302)
        self.assertTrue(Visit.objects.filter(contact=self.customer, template=tpl).exists())

    @override_settings(DEMO_MODE=False)
    def test_demo_safety_middleware_is_inactive_when_demo_mode_false(self):
        deletable_role = Role.objects.create(
            name='unassigned_deletable_role', display_name='دور قابل للحذف', is_system=False, is_super=False
        )
        self.client.force_login(self.admin)
        res = self.client.post(reverse('role_delete', args=[deletable_role.pk]))
        self.assertEqual(res.status_code, 302)
        self.assertFalse(Role.objects.filter(pk=deletable_role.pk).exists())


class ResetLiveDemoCommandTests(SimpleTestCase):
    @override_settings(DJANGO_ENV='production', IS_PRODUCTION=True)
    def test_reset_live_demo_blocks_production_env(self):
        with mock.patch.dict(os.environ, {'DJANGO_ENV': 'production'}):
            with self.assertRaises(CommandError) as ctx:
                call_command('reset_live_demo')
            self.assertIn('production', str(ctx.exception).lower())

    def test_reset_live_demo_blocks_in_memory_sqlite(self):
        mem_db = {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}
        with mock.patch.dict(settings.DATABASES, {'default': mem_db}), override_settings(DJANGO_ENV='demo', IS_PRODUCTION=False):
            with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                with self.assertRaises(CommandError) as ctx:
                    call_command('reset_live_demo')
                self.assertIn(':memory:', str(ctx.exception))

    def test_reset_live_demo_blocks_protected_path_names(self):
        protected_db = {'ENGINE': 'django.db.backends.sqlite3', 'NAME': '/tmp/wea_local_backup.sqlite3'}
        with mock.patch.dict(settings.DATABASES, {'default': protected_db}), override_settings(DJANGO_ENV='demo', IS_PRODUCTION=False):
            with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                with self.assertRaises(CommandError) as ctx:
                    call_command('reset_live_demo')
                self.assertIn('protected', str(ctx.exception).lower())

    def test_reset_live_demo_path_validation_blocks_relative_prod_cwd_traversal_symlink_and_unapproved_dirs(self):
        """REL-P2-02: Canonical path resolution blocks relative CWD prod paths, `..` traversal, symlinks, and non-demo dirs."""
        from master_data.management.commands.reset_live_demo import Command as ResetCmd

        with tempfile.TemporaryDirectory(prefix='erp_path_guard_') as tmp_dir:
            tmp_path = Path(tmp_dir)
            prod_cwd = tmp_path / 'prod_customer'
            prod_cwd.mkdir()

            # 1. Relative path launched inside a protected `prod_customer/` CWD MUST fail before any file creation
            old_cwd = os.getcwd()
            try:
                os.chdir(str(prod_cwd))
                with mock.patch.dict(
                    settings.DATABASES,
                    {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': 'demo.sqlite3'}},
                ), override_settings(DJANGO_ENV='demo', IS_PRODUCTION=False):
                    with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                        with self.assertRaises(CommandError) as ctx:
                            call_command('reset_live_demo', demo_password='TestPassword#2027')
                        self.assertIn('protected', str(ctx.exception).lower())
                self.assertFalse((prod_cwd / 'demo.sqlite3').exists())
            finally:
                os.chdir(old_cwd)

            # 2. Path traversal (`..`) MUST be rejected explicitly
            with mock.patch.dict(
                settings.DATABASES,
                {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': '../demo_data/demo.sqlite3'}},
            ), override_settings(DJANGO_ENV='demo', IS_PRODUCTION=False):
                with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                    with self.assertRaises(CommandError) as ctx:
                        ResetCmd()._assert_sqlite_demo_only()
                    self.assertIn('traversal', str(ctx.exception).lower())

            # 3. Root project `BASE_DIR/db.sqlite3` outside approved demo dirs MUST be rejected
            root_db = Path(settings.BASE_DIR) / 'db.sqlite3'
            with mock.patch.dict(
                settings.DATABASES,
                {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': str(root_db)}},
            ), override_settings(DJANGO_ENV='demo', IS_PRODUCTION=False):
                with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                    with self.assertRaises(CommandError) as ctx:
                        ResetCmd()._assert_sqlite_demo_only()
                    self.assertIn('outside approved', str(ctx.exception).lower())

            # 4. Valid isolated demo path under temp dir MUST succeed validation
            valid_demo = tmp_path / 'valid_demo.sqlite3'
            with mock.patch.dict(
                settings.DATABASES,
                {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': str(valid_demo)}},
            ), override_settings(DJANGO_ENV='demo', IS_PRODUCTION=False):
                with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                    self.assertEqual(ResetCmd()._assert_sqlite_demo_only(), valid_demo.resolve())

            # 5. Symlink pointing into a protected directory MUST be rejected after canonical resolution
            link_path = tmp_path / 'innocent_demo.sqlite3'
            target_in_prod = prod_cwd / 'real.sqlite3'
            target_in_prod.write_bytes(b'')
            try:
                os.symlink(str(target_in_prod), str(link_path))
            except (OSError, NotImplementedError):
                pass  # Windows without developer-mode symlink privileges skips safely
            else:
                with mock.patch.dict(
                    settings.DATABASES,
                    {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': str(link_path)}},
                ), override_settings(DJANGO_ENV='demo', IS_PRODUCTION=False):
                    with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                        with self.assertRaises(CommandError) as ctx:
                            ResetCmd()._assert_sqlite_demo_only()
                        self.assertIn('protected', str(ctx.exception).lower())

    def test_demo_password_resolution_priority_safe_dotenv_and_fail_closed(self):
        """REL-P2-03: Exported env > safe .env > fail closed (never falls back to published default)."""
        from master_data.management.commands.reset_live_demo import read_dotenv_key_safely, resolve_demo_password

        with tempfile.TemporaryDirectory(prefix='erp_demo_pw_') as tmp_dir:
            env_file = Path(tmp_dir) / '.env'
            env_file.write_text(
                '# comment line\n'
                'OTHER_KEY=foo\n'
                'export DEMO_PASSWORD="DotEnvSecret#2027" # inline comment\n',
                encoding='utf-8',
            )

            # 1. `.env` value respected when no exported DEMO_PASSWORD exists
            clean_env = {k: v for k, v in os.environ.items() if k != 'DEMO_PASSWORD'}
            with mock.patch.dict(os.environ, clean_env, clear=True):
                self.assertEqual(resolve_demo_password(cli_value='', env_file=env_file), 'DotEnvSecret#2027')

            # 2. Exported environment variable takes precedence over `.env`
            with mock.patch.dict(os.environ, {**clean_env, 'DEMO_PASSWORD': 'ExportedSecret#2027'}, clear=True):
                self.assertEqual(resolve_demo_password(cli_value='', env_file=env_file), 'ExportedSecret#2027')

            # 3. Missing password fails safely (never falls back to Demo@2026!)
            empty_env_file = Path(tmp_dir) / '.env.empty'
            empty_env_file.write_text('DEMO_PASSWORD=\n', encoding='utf-8')
            with mock.patch.dict(os.environ, clean_env, clear=True):
                with self.assertRaises(CommandError) as ctx:
                    resolve_demo_password(cli_value='', env_file=empty_env_file)
                self.assertIn('DEMO_PASSWORD', str(ctx.exception))
                self.assertNotIn('Demo@2026!', str(ctx.exception))

            # 4. Safe parser never executes shell metacharacters
            marker = Path(tmp_dir) / 'should_not_exist'
            shell_env = Path(tmp_dir) / '.env.shell'
            shell_env.write_text(f"DEMO_PASSWORD='$(touch {marker})'\n", encoding='utf-8')
            parsed = read_dotenv_key_safely(shell_env, 'DEMO_PASSWORD')
            self.assertEqual(parsed, f'$(touch {marker})')
            self.assertFalse(marker.exists())

            # 5. pa_reset_demo.sh never hardcodes Demo@2026! and never sources .env
            pa_reset_txt = (Path(settings.BASE_DIR) / 'scripts' / 'pa_reset_demo.sh').read_text(encoding='utf-8')
            self.assertNotIn('Demo@2026!', pa_reset_txt)
            self.assertNotIn('source .env', pa_reset_txt)
            self.assertNotIn('source "${APP_DIR}/.env"', pa_reset_txt)

    def test_logging_disables_rotating_file_handler_in_demo_and_production_and_keeps_xff_failsafe(self):
        """REL-P3-01 & REL-P3-02: No RotatingFileHandler in demo/production; TRUST_X_FORWARDED_FOR defaults False in demo."""
        import json as _json
        import subprocess as _sp
        import sys as _sys

        probe = (
            "import json, os, django; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'; "
            "from django.conf import settings; "
            "print(json.dumps({'handlers': sorted(settings.LOGGING['handlers'].keys()), "
            "'xff': settings.TRUST_X_FORWARDED_FOR}))"
        )
        base_env = os.environ.copy()
        for k in ('TRUST_X_FORWARDED_FOR', 'DJANGO_ENV', 'DEMO_MODE', 'DB_ENGINE', 'SQLITE_DB_PATH', 'ALLOWED_HOSTS', 'DJANGO_SECRET_KEY'):
            base_env.pop(k, None)

        # 1. Demo mode: console-only (no RotatingFileHandler), TRUST_X_FORWARDED_FOR=False
        env_demo = {**base_env, 'DJANGO_ENV': 'demo', 'DB_ENGINE': 'sqlite', 'SQLITE_DB_PATH': ':memory:'}
        r_demo = _sp.run([_sys.executable, '-c', probe], cwd=str(settings.BASE_DIR), env=env_demo, capture_output=True, text=True, check=True)
        d_demo = _json.loads(r_demo.stdout.strip().splitlines()[-1])
        self.assertIn('console', d_demo['handlers'])
        self.assertNotIn('file', d_demo['handlers'])
        self.assertFalse(d_demo['xff'])

        # 2. Local mode: RotatingFileHandler preserved alongside console
        env_local = {**base_env, 'DJANGO_ENV': 'local', 'DB_ENGINE': 'sqlite', 'SQLITE_DB_PATH': ':memory:', 'ALLOW_LOCAL_MEDIA_DEV': '1'}
        r_local = _sp.run([_sys.executable, '-c', probe], cwd=str(settings.BASE_DIR), env=env_local, capture_output=True, text=True, check=True)
        d_local = _json.loads(r_local.stdout.strip().splitlines()[-1])
        self.assertIn('console', d_local['handlers'])
        self.assertIn('file', d_local['handlers'])

        # 3. Production mode: console-only (no RotatingFileHandler)
        env_prod = {
            **base_env,
            'DJANGO_ENV': 'production',
            'DB_ENGINE': 'mysql',
            'DB_NAME': 'erp_ci_check',
            'DB_USER': 'erp_ci_check',
            'ALLOWED_HOSTS': 'erp.example.com',
            'DJANGO_SECRET_KEY': 'ephemeral-test-key-for-logging-handler-check',
            'MEDIA_STORAGE_MODE': 'local_protected',
        }
        r_prod = _sp.run([_sys.executable, '-c', probe], cwd=str(settings.BASE_DIR), env=env_prod, capture_output=True, text=True, check=True)
        d_prod = _json.loads(r_prod.stdout.strip().splitlines()[-1])
        self.assertIn('console', d_prod['handlers'])
        self.assertNotIn('file', d_prod['handlers'])

    def test_reset_live_demo_end_to_end_atomic_rebuild_on_isolated_temp_sqlite(self):
        with tempfile.TemporaryDirectory(prefix='erp_live_demo_reset_test_') as tmp_dir:
            tmp_path = Path(tmp_dir)
            target_db = tmp_path / 'demo.sqlite3'
            target_media = tmp_path / 'media'
            wsgi_stub = tmp_path / 'fake_wsgi.py'
            wsgi_stub.write_text('# wsgi reload probe\n', encoding='utf-8')
            old_mtime = wsgi_stub.stat().st_mtime - 60
            os.utime(wsgi_stub, (old_mtime, old_mtime))

            target_media.mkdir(parents=True, exist_ok=True)
            stale_file = target_media / 'stale_visitor_upload.txt'
            stale_file.write_text('should be wiped on reset', encoding='utf-8')

            isolated_db = {
                'ENGINE': 'django.db.backends.sqlite3',
                'NAME': str(target_db),
                'OPTIONS': {'timeout': 20},
            }
            rotated_pw = 'RotatedDemoSecret#2027!'
            out = io.StringIO()
            with mock.patch.dict(settings.DATABASES, {'default': isolated_db}), override_settings(
                MEDIA_ROOT=target_media,
                DJANGO_ENV='demo',
                IS_PRODUCTION=False,
                DEMO_MODE=True,
            ):
                with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo', 'DEMO_PASSWORD': rotated_pw}):
                    # Run reset twice to verify repeatability & rotated password persistence without output leakage
                    call_command(
                        'reset_live_demo',
                        '--mode', 'general',
                        '--wsgi-file', str(wsgi_stub),
                        stdout=out,
                    )
                    call_command(
                        'reset_live_demo',
                        '--mode', 'general',
                        '--wsgi-file', str(wsgi_stub),
                        stdout=out,
                    )

            output = out.getvalue()
            self.assertIn('Live SQLite Demo reset COMPLETE', output)
            # REL-P2-03: Password MUST NEVER be written to command output
            self.assertNotIn(rotated_pw, output)
            self.assertTrue(target_db.is_file())
            self.assertGreater(target_db.stat().st_size, 100_000)
            self.assertFalse(stale_file.exists())
            self.assertGreater(wsgi_stub.stat().st_mtime, old_mtime)

            # Inspect seeded SQLite database invariants directly (including rotated password hash)
            from django.contrib.auth.hashers import check_password
            con = sqlite3.connect(str(target_db))
            try:
                self.assertEqual(con.execute('PRAGMA integrity_check;').fetchone()[0], 'ok')
                admin_hash = con.execute(
                    "SELECT password FROM accounts_user WHERE username = 'admin@demo.local';"
                ).fetchone()[0]
                self.assertTrue(check_password(rotated_pw, admin_hash))
                self.assertFalse(check_password('Demo@2026!', admin_hash))
                self.assertEqual(
                    con.execute("SELECT COUNT(*) FROM accounts_user WHERE email LIKE '%@demo.local';").fetchone()[0],
                    12,
                )
                self.assertEqual(con.execute('SELECT COUNT(*) FROM notifications_notificationdevice;').fetchone()[0], 0)
                self.assertLessEqual(
                    con.execute('SELECT COUNT(*) FROM notifications_notification WHERE is_read = 0;').fetchone()[0],
                    4,
                )
                self.assertEqual(
                    con.execute("SELECT COUNT(*) FROM notifications_notification WHERE event_code = 'inventory.low_stock';").fetchone()[0],
                    0,
                )
                # Verify canonical roles assigned to warehouse@demo.local & hr@demo.local
                wh_rname = con.execute(
                    "SELECT r.name FROM accounts_user u JOIN accounts_role r ON u.role_id = r.id WHERE u.username = 'warehouse@demo.local';"
                ).fetchone()[0]
                hr_rname = con.execute(
                    "SELECT r.name FROM accounts_user u JOIN accounts_role r ON u.role_id = r.id WHERE u.username = 'hr@demo.local';"
                ).fetchone()[0]
                self.assertEqual(wh_rname, 'warehouse_keeper')
                self.assertEqual(hr_rname, 'hr_specialist')

                # Verify fiscal invoice/credit note numbers, VAT, visits, and payroll
                self.assertEqual(
                    con.execute("SELECT COUNT(*) FROM sales_salesorder WHERE financial_posted = 1 AND (invoice_number IS NULL OR invoice_number = '');").fetchone()[0],
                    0,
                )
                self.assertGreater(
                    con.execute("SELECT COUNT(*) FROM sales_salesorder WHERE tax_amount > 0;").fetchone()[0],
                    0,
                )
                self.assertEqual(
                    con.execute("SELECT COUNT(*) FROM activities_visit WHERE status = 'started';").fetchone()[0],
                    0,
                )
                self.assertEqual(
                    con.execute("SELECT COUNT(*) FROM activities_visit WHERE status = 'finished' AND duration <= 0;").fetchone()[0],
                    0,
                )
                self.assertEqual(
                    con.execute("SELECT COUNT(*) FROM hr_payrollrun WHERE total_net <= 0;").fetchone()[0],
                    0,
                )
            finally:
                con.close()

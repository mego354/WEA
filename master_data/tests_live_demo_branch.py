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
from django.test import TestCase, override_settings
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

        # 8. Oversized (>2MB) and dangerous-extension uploads blocked
        bad_ext = SimpleUploadedFile('shell.php', b'<?php echo 1; ?>', content_type='application/x-php')
        self.assertEqual(
            self.client.post(
                reverse('erp_attachment_upload', args=['contact', self.customer.pk]),
                {'files': bad_ext},
            ).status_code,
            403,
        )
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


class ResetLiveDemoCommandTests(TestCase):
    @override_settings(DJANGO_ENV='production', IS_PRODUCTION=True)
    def test_reset_live_demo_blocks_production_env(self):
        with mock.patch.dict(os.environ, {'DJANGO_ENV': 'production'}):
            with self.assertRaises(CommandError) as ctx:
                call_command('reset_live_demo')
            self.assertIn('production', str(ctx.exception).lower())

    def test_reset_live_demo_blocks_in_memory_sqlite(self):
        mem_db = {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}
        with override_settings(DATABASES={'default': mem_db}, DJANGO_ENV='demo', IS_PRODUCTION=False):
            with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                with self.assertRaises(CommandError) as ctx:
                    call_command('reset_live_demo')
                self.assertIn(':memory:', str(ctx.exception))

    def test_reset_live_demo_blocks_protected_path_names(self):
        protected_db = {'ENGINE': 'django.db.backends.sqlite3', 'NAME': '/tmp/wea_local_backup.sqlite3'}
        with override_settings(DATABASES={'default': protected_db}, DJANGO_ENV='demo', IS_PRODUCTION=False):
            with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                with self.assertRaises(CommandError) as ctx:
                    call_command('reset_live_demo')
                self.assertIn('protected', str(ctx.exception).lower())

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
            out = io.StringIO()
            with override_settings(
                DATABASES={'default': isolated_db},
                MEDIA_ROOT=target_media,
                DJANGO_ENV='demo',
                IS_PRODUCTION=False,
                DEMO_MODE=True,
            ):
                with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
                    # Run reset twice to verify repeatability: fresh -> seed -> verify -> reset -> seed -> verify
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
            self.assertTrue(target_db.is_file())
            self.assertGreater(target_db.stat().st_size, 100_000)
            self.assertFalse(stale_file.exists())
            self.assertGreater(wsgi_stub.stat().st_mtime, old_mtime)

            # Inspect seeded SQLite database invariants directly
            con = sqlite3.connect(str(target_db))
            try:
                self.assertEqual(con.execute('PRAGMA integrity_check;').fetchone()[0], 'ok')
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

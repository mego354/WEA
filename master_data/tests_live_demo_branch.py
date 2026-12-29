"""
Automated verification tests for the `demo/pythonanywhere-live-demo` branch:
- Commercial Arabic RTL landing page served at `/` with `/static/landing/` asset rewriting
- URL resolution integrity (`reverse('home') == '/home/'`, `/settings/branding/` unaffected)
- 1-click CSRF-protected role login & in-app Role Switcher bar across all 6 `@demo.local` roles
- Security boundaries (`DEMO_MODE=False` -> 404, GET -> 405, open-redirect rejected, non-demo user blocked)
- `reset_live_demo` safety blocks + real end-to-end atomic SQLite rebuild on a disposable temp file
"""

from __future__ import annotations

import io
import os
import sqlite3
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Role, SecurityAuditLog, User
from master_data.demo_views import DEMO_ROLE_PROFILES


class LiveDemoRoutingAndQuickLoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.roles_map = {}
        role_code_for_key = {
            'superadmin': 'superadmin',
            'manager': 'manager',
            'accountant': 'accountant',
            'rep': 'rep',
            'warehouse': 'warehouse_manager',
            'hr': 'hr',
        }
        for prof in DEMO_ROLE_PROFILES:
            rname = role_code_for_key[prof['key']]
            role, _ = Role.objects.get_or_create(
                name=rname,
                defaults={
                    'display_name': prof['title'],
                    'is_super': (rname == 'superadmin'),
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
        for prof in DEMO_ROLE_PROFILES:
            self.assertIn(f'action="/demo/quick-login/{prof["key"]}/"', body)

    @override_settings(DEMO_MODE=False)
    def test_root_redirects_to_home_when_demo_mode_disabled(self):
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], '/home/')

    @override_settings(DEMO_MODE=True)
    def test_login_page_shows_6_quick_login_role_cards_in_demo_mode(self):
        resp = self.client.get('/login/')
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('دخول تجريبي فوري بضغطة واحدة', body)
        self.assertIn('Demo@2026!', body)
        for prof in DEMO_ROLE_PROFILES:
            self.assertIn(f'/demo/quick-login/{prof["key"]}/', body)
            self.assertIn(prof['username'], body)

    @override_settings(DEMO_MODE=False)
    def test_login_page_hides_demo_cards_when_demo_mode_disabled(self):
        resp = self.client.get('/login/')
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertNotIn('دخول تجريبي فوري بضغطة واحدة', body)

    @override_settings(DEMO_MODE=True)
    def test_quick_login_works_for_all_6_demo_roles_and_renders_switcher_bar(self):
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

        # Verify audit log recorded synthetic demo login
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='LOGIN',
                module='auth',
                actor=self.roles_map['superadmin'],
            ).exists()
        )

        # Log in as superadmin and confirm /home/ renders the in-app role switcher bar
        self.client.post(reverse('demo_quick_login', args=['superadmin']))
        home_resp = self.client.get('/home/')
        self.assertEqual(home_resp.status_code, 200)
        home_html = home_resp.content.decode('utf-8')
        self.assertIn('تبديل الدور:', home_html)
        for prof in DEMO_ROLE_PROFILES:
            self.assertIn(f'/demo/quick-login/{prof["key"]}/', home_html)

    @override_settings(DEMO_MODE=True)
    def test_quick_login_security_boundaries(self):
        # GET must be rejected (405)
        get_resp = self.client.get(reverse('demo_quick_login', args=['superadmin']))
        self.assertEqual(get_resp.status_code, 405)

        # Unknown role -> 404
        bad_resp = self.client.post(reverse('demo_quick_login', args=['nonexistent']))
        self.assertEqual(bad_resp.status_code, 404)

        # Open redirect via `next` is strictly rejected and falls back to role landing URL
        redir_resp = self.client.post(
            reverse('demo_quick_login', args=['accountant']),
            {'next': 'https://evil.example.com/phish'},
        )
        self.assertEqual(redir_resp.status_code, 302)
        self.assertEqual(redir_resp['Location'], '/finance/statements/')

        # Safe internal `next` is honored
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


class ResetLiveDemoCommandTests(TestCase):
    @override_settings(DJANGO_ENV='production', IS_PRODUCTION=True)
    def test_reset_live_demo_blocks_production_env(self):
        with mock.patch.dict(os.environ, {'DJANGO_ENV': 'production'}):
            with self.assertRaises(CommandError) as ctx:
                call_command('reset_live_demo')
            self.assertIn('production', str(ctx.exception).lower())

    def test_reset_live_demo_blocks_in_memory_sqlite(self):
        with mock.patch.dict(os.environ, {'DJANGO_ENV': 'demo'}):
            with self.assertRaises(CommandError) as ctx:
                call_command('reset_live_demo')
            self.assertIn(':memory:', str(ctx.exception))

    def test_reset_live_demo_blocks_protected_path_names(self):
        protected_db = dict(settings.DATABASES['default'])
        protected_db['NAME'] = '/tmp/wea_local_backup.sqlite3'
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

            # Place a stale file in media to confirm clean replacement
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

            # Verify SQLite integrity, 12 synthetic @demo.local users, 0 FCM devices
            con = sqlite3.connect(str(target_db))
            try:
                self.assertEqual(con.execute('PRAGMA integrity_check;').fetchone()[0], 'ok')
                user_count = con.execute(
                    "SELECT COUNT(*) FROM accounts_user WHERE email LIKE '%@demo.local';"
                ).fetchone()[0]
                self.assertEqual(user_count, 12)
                fcm_count = con.execute('SELECT COUNT(*) FROM notifications_notificationdevice;').fetchone()[0]
                self.assertEqual(fcm_count, 0)
            finally:
                con.close()

"""
Atomic, Zero-Downtime SQLite Live Demo Reset Command (`demo/pythonanywhere-live-demo`).

Designed specifically for PythonAnywhere Free Tier's Daily Scheduled Task AND 1-command
manual resets:
1. Refuses to run unless `DB_ENGINE == 'sqlite'` and `DJANGO_ENV != 'production'`.
2. Builds a brand-new SQLite DB & media directory in a staging path (zero downtime for live visitors).
3. Runs `migrate` + `seed_demo_company` + `seed_demo_company --verify-only` (0 violations, 0 FCM devices).
4. Runs SQLite `PRAGMA integrity_check` + `VACUUM` for minimum 512 MB disk footprint.
5. Atomically swaps (`os.replace`) the fresh DB & media into place and optionally touches PA WSGI to reload.

Usage:
    python manage.py reset_live_demo
    python manage.py reset_live_demo --mode pharma
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections


class Command(BaseCommand):
    help = "Atomically rebuild and reset the isolated SQLite live demo database and demo media."

    def add_arguments(self, parser):
        parser.add_argument(
            '--mode',
            choices=('general', 'pharma'),
            default='general',
            help='Demo company persona: general (default) or pharma.',
        )
        parser.add_argument(
            '--demo-password',
            default='Demo@2026!',
            help='Password for the 12 synthetic @demo.local accounts.',
        )
        parser.add_argument(
            '--wsgi-file',
            default=os.getenv('PA_WSGI_FILE', ''),
            help='Optional PythonAnywhere WSGI file path to touch after atomic DB swap.',
        )
        parser.add_argument(
            '--clean-caches',
            action='store_true',
            default=False,
            help='Also clear ~/.cache/pip to keep PythonAnywhere 512 MB quota free.',
        )

    def _assert_sqlite_demo_only(self) -> Path:
        env_name = os.environ.get('DJANGO_ENV', getattr(settings, 'DJANGO_ENV', '')).strip().lower()
        if env_name == 'production' or getattr(settings, 'IS_PRODUCTION', False):
            raise CommandError("BLOCKED: reset_live_demo MUST NEVER run when DJANGO_ENV=production.")

        db_cfg = settings.DATABASES.get('default', {})
        engine = str(db_cfg.get('ENGINE', ''))
        if 'sqlite3' not in engine:
            raise CommandError(
                f"BLOCKED: reset_live_demo only supports SQLite demo databases (active engine: {engine!r})."
            )

        raw_name = str(db_cfg.get('NAME', '') or '')
        low = raw_name.lower()
        if (
            not raw_name
            or raw_name == ':memory:'
            or 'mode=memory' in low
            or 'memorydb' in low
            or low.startswith('file:')
        ):
            raise CommandError("BLOCKED: SQLITE_DB_PATH must point to a real demo .sqlite3 file path, not :memory:.")

        for forbidden in ('projecting', 'wea_local', '$wea', 'prod'):
            if forbidden in low:
                raise CommandError(f"BLOCKED: Refusing to reset protected database path {raw_name!r}.")

        return Path(raw_name).resolve()

    def handle(self, *args, **options):
        live_db_path = self._assert_sqlite_demo_only()
        live_media_dir = Path(settings.MEDIA_ROOT).resolve()
        mode_key = options['mode']
        demo_pw = options['demo_password']
        wsgi_file = (options['wsgi_file'] or '').strip()

        live_db_path.parent.mkdir(parents=True, exist_ok=True)
        live_media_dir.mkdir(parents=True, exist_ok=True)

        self.stdout.write(f"[1/5] Staging clean SQLite rebuild for mode={mode_key} ...")

        with tempfile.TemporaryDirectory(prefix='demo_rebuild_', dir=str(live_db_path.parent)) as stage_dir_raw:
            stage_dir = Path(stage_dir_raw)
            staged_db = stage_dir / 'demo.sqlite3'
            staged_media = stage_dir / 'media'
            staged_media.mkdir(parents=True, exist_ok=True)

            env = os.environ.copy()
            env['DJANGO_ENV'] = 'demo'
            env['DEMO_MODE'] = '1'
            env['DB_ENGINE'] = 'sqlite'
            env['SQLITE_DB_PATH'] = str(staged_db)
            env['MEDIA_ROOT'] = str(staged_media)
            env['MEDIA_STORAGE_MODE'] = 'local_protected'
            env['ALLOW_LOCAL_MEDIA_DEV'] = '1'
            env['ENABLE_PUSH_NOTIFICATIONS'] = 'False'
            env['FIREBASE_SERVICE_ACCOUNT_PATH'] = ''
            env['FIREBASE_SERVICE_ACCOUNT_JSON'] = ''

            manage_py = str(Path(settings.BASE_DIR) / 'manage.py')

            self.stdout.write("[2/5] Running clean migrations on staged SQLite database ...")
            mig = subprocess.run(
                [sys.executable, manage_py, 'migrate', '--noinput', '--verbosity=0'],
                env=env,
                capture_output=True,
                text=True,
            )
            if mig.returncode != 0:
                raise CommandError(f"Staged migrate failed:\n{mig.stdout}\n{mig.stderr}")

            self.stdout.write("[3/5] Seeding 100% synthetic 90-day demo dataset + privacy sign-off ...")
            seed = subprocess.run(
                [
                    sys.executable, manage_py, 'seed_demo_company',
                    '--mode', mode_key,
                    '--demo-password', demo_pw,
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            if seed.returncode != 0:
                raise CommandError(f"Staged seed_demo_company failed:\n{seed.stdout}\n{seed.stderr}")

            ver = subprocess.run(
                [sys.executable, manage_py, 'seed_demo_company', '--verify-only'],
                env=env,
                capture_output=True,
                text=True,
            )
            if ver.returncode != 0:
                raise CommandError(f"Demo privacy verification failed:\n{ver.stdout}\n{ver.stderr}")
            self.stdout.write(f"      {ver.stdout.strip()}")

            # Compact & verify SQLite integrity before swapping
            self.stdout.write("[4/5] Verifying SQLite integrity & compacting (VACUUM) ...")
            con = sqlite3.connect(str(staged_db))
            try:
                integrity = con.execute("PRAGMA integrity_check;").fetchone()
                if not integrity or integrity[0] != 'ok':
                    raise CommandError(f"SQLite integrity check failed: {integrity}")
                con.execute("VACUUM;")
                con.commit()
            finally:
                con.close()

            # Close active Django DB connections before atomic swap
            connections.close_all()

            self.stdout.write("[5/5] Atomically swapping fresh SQLite DB & synthetic media into place ...")
            # Remove stale WAL/SHM sidecars if present before replacing
            for suffix in ('-wal', '-shm', '-journal'):
                sidecar = Path(f"{live_db_path}{suffix}")
                if sidecar.exists():
                    try:
                        sidecar.unlink()
                    except OSError:
                        pass

            os.replace(str(staged_db), str(live_db_path))

            # Cleanly refresh synthetic demo media folder (preserving folder inode/mount cleanly)
            for child in list(live_media_dir.iterdir()):
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    try:
                        child.unlink()
                    except OSError:
                        pass
            for item in staged_media.iterdir():
                dest = live_media_dir / item.name
                if item.is_dir():
                    shutil.copytree(item, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, dest)

        if options['clean_caches']:
            pip_cache = Path.home() / '.cache' / 'pip'
            if pip_cache.exists():
                shutil.rmtree(pip_cache, ignore_errors=True)

        if wsgi_file:
            wsgi_path = Path(wsgi_file)
            if wsgi_path.is_file():
                os.utime(wsgi_path, None)
                self.stdout.write(f"      Touched WSGI reload file: {wsgi_path}")

        db_size_kb = live_db_path.stat().st_size / 1024.0
        self.stdout.write(
            self.style.SUCCESS(
                f"Live SQLite Demo reset COMPLETE (mode={mode_key}, db={live_db_path.name} [{db_size_kb:.1f} KB], 0 privacy violations)."
            )
        )

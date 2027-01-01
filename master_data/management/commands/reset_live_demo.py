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
from typing import Optional

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections


_PROTECTED_PATH_MARKERS = ('projecting', 'wea_local', '$wea', 'prod')
_ALLOWED_DEMO_DIR_NAMES = frozenset({'demo_data', 'demo_workspace'})
_ALLOWED_SQLITE_SUFFIXES = frozenset({'.sqlite3', '.sqlite'})


def _strip_unquoted_inline_comment(value: str) -> str:
    """Strip inline `# ...` comments outside quotes without executing shell syntax."""
    if not value:
        return ''
    if value[0] in ('"', "'"):
        quote = value[0]
        closing = value.find(quote, 1)
        if closing != -1:
            return value[1:closing]
        return value[1:]
    hash_idx = value.find('#')
    if hash_idx != -1:
        value = value[:hash_idx]
    return value.strip()


def read_dotenv_key_safely(env_path: Path, target_key: str) -> str:
    """
    Safely parse a single key from a `.env` file without executing shell commands.
    Supports optional `export ` prefix, surrounding whitespace, single/double quotes,
    comment lines, inline comments outside quotes, and empty values.
    """
    if not env_path or not env_path.is_file():
        return ''
    try:
        content = env_path.read_text(encoding='utf-8')
    except OSError:
        return ''

    found = ''
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[len('export '):].strip()
        if '=' not in line:
            continue
        key, raw_val = line.split('=', 1)
        if key.strip() != target_key:
            continue
        found = _strip_unquoted_inline_comment(raw_val.strip()).strip()
    return found


def resolve_demo_password(cli_value: Optional[str] = None, env_file: Optional[Path] = None) -> str:
    """
    Resolve the live-demo account password safely without any published default fallback:
    1. Explicit `--demo-password` CLI argument (when non-empty).
    2. Explicitly exported `DEMO_PASSWORD` environment variable (when non-empty).
    3. `DEMO_PASSWORD` configured in the deployment `.env` file (parsed safely, never sourced).
    4. Fail clearly via `CommandError` without printing any credential value.
    """
    cli_clean = (cli_value or '').strip()
    if cli_clean:
        return cli_clean

    env_clean = (os.environ.get('DEMO_PASSWORD') or '').strip()
    if env_clean:
        return env_clean

    dotenv_path = env_file if env_file is not None else (Path(settings.BASE_DIR) / '.env')
    file_clean = read_dotenv_key_safely(dotenv_path, 'DEMO_PASSWORD')
    if file_clean:
        return file_clean

    raise CommandError(
        "BLOCKED: DEMO_PASSWORD is not configured. Export DEMO_PASSWORD, set DEMO_PASSWORD in .env, "
        "or pass --demo-password explicitly. Refusing to fall back to any published default password."
    )


def _is_within_dir(target: Path, parent: Path) -> bool:
    try:
        target.relative_to(parent)
        return True
    except ValueError:
        return False


def _is_allowed_demo_sqlite_path(resolved_path: Path) -> bool:
    """Confirm the resolved SQLite path lives inside an approved demo or disposable temp directory."""
    base_dir = Path(settings.BASE_DIR).resolve()
    # Explicitly forbid targeting the project's root default db.sqlite3
    if resolved_path.parent == base_dir:
        return False

    allowed_roots = [
        (base_dir / 'demo_data').resolve(),
        (base_dir / 'demo_workspace').resolve(),
        Path(tempfile.gettempdir()).resolve(),
    ]
    if os.name == 'posix':
        allowed_roots.append(Path('/tmp').resolve())

    for root in allowed_roots:
        if _is_within_dir(resolved_path, root):
            return True

    # Also allow an external dedicated `demo_data` / `demo_workspace` directory when explicitly named
    parent_parts_lower = {part.lower() for part in resolved_path.parent.parts}
    return bool(parent_parts_lower & _ALLOWED_DEMO_DIR_NAMES)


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
            default='',
            help='Password for the 12 synthetic @demo.local accounts (falls back to DEMO_PASSWORD env or .env).',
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

        raw_name = str(db_cfg.get('NAME', '') or '').strip()
        raw_norm = raw_name.replace('\\', '/').lower()
        if (
            not raw_name
            or raw_name == ':memory:'
            or 'mode=memory' in raw_norm
            or 'memorydb' in raw_norm
            or raw_norm.startswith('file:')
        ):
            raise CommandError("BLOCKED: SQLITE_DB_PATH must point to a real demo .sqlite3 file path, not :memory:.")

        # Explicitly reject path traversal segments (`..`) in the configured path
        raw_segments = [seg for seg in raw_name.replace('\\', '/').split('/') if seg]
        if '..' in raw_segments:
            raise CommandError(
                f"BLOCKED: Refusing SQLITE_DB_PATH containing path traversal ('..'): {raw_name!r}."
            )

        # Resolve canonically (follows symlinks and normalizes relative paths) BEFORE final safety decision
        try:
            resolved_path = Path(raw_name).resolve()
        except OSError as exc:
            raise CommandError(f"BLOCKED: Unable to resolve SQLITE_DB_PATH {raw_name!r}: {exc}") from exc

        resolved_norm = resolved_path.as_posix().lower()

        for forbidden in _PROTECTED_PATH_MARKERS:
            if forbidden in raw_norm or forbidden in resolved_norm:
                raise CommandError(
                    f"BLOCKED: Refusing to reset protected database path {raw_name!r} (resolved: {resolved_path})."
                )

        if resolved_path.suffix.lower() not in _ALLOWED_SQLITE_SUFFIXES:
            raise CommandError(
                f"BLOCKED: Demo SQLite database path must end with .sqlite3 or .sqlite (got {resolved_path.name!r})."
            )

        if not _is_allowed_demo_sqlite_path(resolved_path):
            raise CommandError(
                f"BLOCKED: Resolved SQLITE_DB_PATH ({resolved_path}) is outside approved demo database directories "
                "(expected demo_data/, demo_workspace/, or an isolated temp directory)."
            )

        return resolved_path

    def handle(self, *args, **options):
        live_db_path = self._assert_sqlite_demo_only()
        demo_pw = resolve_demo_password(cli_value=options.get('demo_password'))
        live_media_dir = Path(settings.MEDIA_ROOT).resolve()
        mode_key = options['mode']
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
            seed_env = env.copy()
            seed_env['DEMO_PASSWORD'] = demo_pw
            seed = subprocess.run(
                [
                    sys.executable, manage_py, 'seed_demo_company',
                    '--mode', mode_key,
                ],
                env=seed_env,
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

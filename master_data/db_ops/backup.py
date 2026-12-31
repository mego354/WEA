"""
Consistent MySQL (mysqldump + gzip + SHA-256) and SQLite (online backup API) backup,
verification, local restoration, and multi-tier retention cleanup service.

Security:
- Never passes MySQL passwords as CLI arguments (uses MYSQL_PWD in child process env).
- Never restores onto non-local or production targets from automated commands.
"""

from __future__ import annotations

import datetime
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import connection

from .safety import assert_local_only_target

BACKUP_FILENAME_RE = re.compile(
    r'^(?P<engine>mysql|sqlite)_(?P<label>[a-z0-9_-]+)_(?P<ts>\d{8}_\d{6})\.(?P<ext>sql\.gz|sqlite3)$'
)


@dataclass
class BackupMetadata:
    path: Path
    engine: str
    label: str
    timestamp: datetime.datetime
    size_bytes: int
    has_sha256: bool


def get_backup_dir(override: str | Path | None = None) -> Path:
    base = Path(override) if override else Path(getattr(settings, 'DB_BACKUP_DIR', settings.BASE_DIR / 'backups' / 'db'))
    if not base.is_absolute():
        base = (settings.BASE_DIR / base).resolve()
    base.mkdir(parents=True, exist_ok=True)
    return base


def compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def write_sha256_sidecar(file_path: Path) -> str:
    digest = compute_sha256(file_path)
    sidecar = Path(str(file_path) + '.sha256')
    sidecar.write_text(f"{digest}  {file_path.name}\n", encoding='utf-8')
    return digest


def _resolve_binary(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    # Fallback search for common Windows MySQL Server install paths
    for ver in ('9.0', '8.4', '8.0'):
        candidate = Path(rf'C:\Program Files\MySQL\MySQL Server {ver}\bin\{name}.exe')
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError(f"Required binary '{name}' was not found on PATH.")


def _sanitize_label(label: str) -> str:
    cleaned = re.sub(r'[^a-zA-Z0-9_-]+', '-', (label or 'manual').strip().lower()).strip('-')
    return cleaned or 'manual'


def is_mariadb_mysqldump(mysqldump_bin: str) -> bool:
    """
    Detect whether the `mysqldump` client binary is MariaDB (which does not support
    MySQL's `--set-gtid-purged=OFF` option).
    """
    try:
        res = subprocess.run(
            [mysqldump_bin, '--version'],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        version_text = f"{res.stdout or ''} {res.stderr or ''}".lower()
        return 'mariadb' in version_text
    except Exception:
        return False


def build_mysqldump_command(
    mysqldump_bin: str,
    db_cfg: dict[str, Any],
    *,
    is_mariadb: bool | None = None,
) -> list[str]:
    """Build portable mysqldump CLI args for both MySQL 8.0+ and MariaDB 10.6+."""
    if is_mariadb is None:
        is_mariadb = is_mariadb_mysqldump(mysqldump_bin)
    cmd = [
        mysqldump_bin,
        '--single-transaction',
        '--routines',
        '--triggers',
        '--hex-blob',
        '--quick',
        '--default-character-set=utf8mb4',
        '-h', str(db_cfg.get('HOST') or '127.0.0.1'),
        '-P', str(db_cfg.get('PORT') or '3306'),
        '-u', str(db_cfg.get('USER') or ''),
        str(db_cfg.get('NAME') or ''),
    ]
    if not is_mariadb:
        # Avoid GTID warnings on MySQL servers without GTID privileges; omitted on MariaDB.
        cmd.insert(1, '--set-gtid-purged=OFF')
    return cmd


def create_backup(label: str = 'manual', output_dir: str | Path | None = None) -> dict[str, Any]:
    """Create a verified, consistent backup of the active database (MySQL/MariaDB or SQLite)."""
    bdir = get_backup_dir(output_dir)
    safe_label = _sanitize_label(label)
    ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    db_cfg = settings.DATABASES['default']
    vendor = connection.vendor

    if vendor == 'mysql':
        mysqldump_bin = _resolve_binary('mysqldump')
        out_path = bdir / f"mysql_{safe_label}_{ts}.sql.gz"
        cmd = build_mysqldump_command(mysqldump_bin, db_cfg)

        child_env = os.environ.copy()
        if db_cfg.get('PASSWORD'):
            child_env['MYSQL_PWD'] = str(db_cfg['PASSWORD'])

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
        )
        assert proc.stdout is not None and proc.stderr is not None
        try:
            with gzip.open(out_path, 'wb', compresslevel=6) as gz:
                while True:
                    chunk = proc.stdout.read(256 * 1024)
                    if not chunk:
                        break
                    gz.write(chunk)
            stderr_bytes = proc.stderr.read()
            rc = proc.wait()
        except Exception:
            proc.kill()
            if out_path.exists():
                out_path.unlink(missing_ok=True)
            raise

        if rc != 0:
            if out_path.exists():
                out_path.unlink(missing_ok=True)
            err_msg = stderr_bytes.decode('utf-8', errors='replace').strip()
            raise RuntimeError(f"mysqldump failed (exit {rc}): {err_msg}")

        sha = write_sha256_sidecar(out_path)
        verification = verify_backup(out_path)
        if not verification['ok']:
            out_path.unlink(missing_ok=True)
            Path(f"{out_path}.sha256").unlink(missing_ok=True)
            raise RuntimeError(f"Backup created at {out_path} failed verification: {verification['errors']}")
        return {
            'path': str(out_path),
            'vendor': 'mysql',
            'label': safe_label,
            'size_bytes': out_path.stat().st_size,
            'sha256': sha,
            'verified': True,
        }

    if vendor == 'sqlite':
        src_path = Path(str(db_cfg.get('NAME', '')))
        if not src_path.is_file():
            raise RuntimeError(f"SQLite source database not found at {src_path}")
        out_path = bdir / f"sqlite_{safe_label}_{ts}.sqlite3"
        src_conn = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
        dst_conn = sqlite3.connect(str(out_path))
        try:
            with dst_conn:
                src_conn.backup(dst_conn)
        except Exception:
            dst_conn.close()
            src_conn.close()
            out_path.unlink(missing_ok=True)
            raise
        finally:
            try:
                dst_conn.close()
            except Exception:
                pass
            try:
                src_conn.close()
            except Exception:
                pass

        sha = write_sha256_sidecar(out_path)
        verification = verify_backup(out_path)
        if not verification['ok']:
            out_path.unlink(missing_ok=True)
            Path(f"{out_path}.sha256").unlink(missing_ok=True)
            raise RuntimeError(f"SQLite backup created at {out_path} failed verification: {verification['errors']}")
        return {
            'path': str(out_path),
            'vendor': 'sqlite',
            'label': safe_label,
            'size_bytes': out_path.stat().st_size,
            'sha256': sha,
            'verified': True,
        }

    raise RuntimeError(f"Unsupported database vendor for backup: {vendor}")


class BackupInProgressError(RuntimeError):
    """Raised when another backup process already holds the non-blocking backup lock."""


@contextmanager
def _acquire_backup_lock(bdir: Path, stale_seconds: int = 1800):
    """
    Process-safe, cross-platform non-blocking lockfile using atomic `O_CREAT | O_EXCL`.
    - Rejects concurrent overlapping backup executions cleanly (`BackupInProgressError`).
    - Safely recovers stale locks older than `stale_seconds` without deleting locks
      owned by another active process (verified by unique per-acquisition token).
    """
    lock_path = bdir / '.backup.lock'
    token = f"{os.getpid()}:{uuid.uuid4().hex}"
    payload = json.dumps({
        'pid': os.getpid(),
        'token': token,
        'started_at': time.time(),
    }).encode('utf-8')

    acquired = False
    for attempt in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            acquired = True
            break
        except FileExistsError:
            if attempt == 0:
                try:
                    st = lock_path.stat()
                    age = time.time() - st.st_mtime
                    if age >= stale_seconds:
                        # Stale lock recovery: verify token/mtime before removing
                        try:
                            existing = lock_path.read_text(encoding='utf-8', errors='ignore')
                            parsed = json.loads(existing) if existing.strip() else {}
                            started_at = float(parsed.get('started_at', st.st_mtime))
                        except Exception:
                            started_at = st.st_mtime
                        if (time.time() - started_at) >= stale_seconds:
                            lock_path.unlink(missing_ok=True)
                            continue
                except FileNotFoundError:
                    continue
            raise BackupInProgressError(
                "توجد عملية نسخ احتياطي أخرى قيد التنفيذ حالياً. يرجى المحاولة بعد قليل."
            )

    if not acquired:
        raise BackupInProgressError(
            "توجد عملية نسخ احتياطي أخرى قيد التنفيذ حالياً. يرجى المحاولة بعد قليل."
        )

    try:
        yield lock_path
    finally:
        # Only unlink if the lockfile still belongs to this exact acquisition token
        try:
            current = json.loads(lock_path.read_text(encoding='utf-8', errors='ignore'))
            if current.get('token') == token:
                lock_path.unlink(missing_ok=True)
        except Exception:
            pass


def _sanitize_error_message(exc: Exception) -> str:
    """Return a concise, secret- and path-free error summary safe for UI, DB logs, and notifications."""
    raw = str(exc or exc.__class__.__name__).strip()
    raw = re.sub(r'(password|passwd|pwd|secret|token|key)\s*[:=]\s*\S+', r'\1=[REDACTED]', raw, flags=re.IGNORECASE)
    raw = re.sub(r'://[^/\s]+@', '://[REDACTED]@', raw)
    # Strip Windows absolute paths (e.g. C:\Users\...) and Unix absolute paths (e.g. /app/..., /var/...)
    raw = re.sub(r'[A-Za-z]:\\[^\s\'",;)]+', '[PATH]', raw)
    raw = re.sub(r'(?<![A-Za-z0-9_:/])/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]*', '[PATH]', raw)
    return raw[:500]


sanitize_backup_error_message = _sanitize_error_message


def resolve_safe_backup_path(filename: str, backup_dir: str | Path | None = None) -> Path | None:
    """
    Strictly resolve a backup filename inside `DB_BACKUP_DIR`, rejecting any directory
    separators, `..` traversal, symlinks escaping `backup_dir`, or filenames not
    matching `BACKUP_FILENAME_RE`.
    """
    raw = str(filename or '').strip()
    if not raw or '/' in raw or '\\' in raw or '..' in raw:
        return None
    if not BACKUP_FILENAME_RE.match(raw):
        return None
    bdir = get_backup_dir(backup_dir).resolve()
    candidate = (bdir / raw).resolve()
    if candidate.parent != bdir or not candidate.is_file():
        return None
    return candidate


def run_logged_backup(
    *,
    label: str = 'manual',
    trigger_type: str = 'cli',
    user=None,
    output_dir: str | Path | None = None,
    request=None,
) -> dict[str, Any]:
    """
    Execute a verified local database backup while recording a `BackupRunLog` row,
    writing `SecurityAuditLog`, and emitting `system.backup_failed` on failure.
    Never leaks database passwords or server paths into error logs.
    """
    from django.utils import timezone as dj_tz
    from accounts.services import AuditLogService

    if trigger_type not in ('manual', 'scheduled', 'cli'):
        trigger_type = 'cli'

    bdir = get_backup_dir(output_dir)
    with _acquire_backup_lock(bdir):
        run_log = None
        try:
            from master_data.models import BackupRunLog
            run_log = BackupRunLog.objects.create(
                trigger_type=trigger_type,
                status='running',
                engine=connection.vendor,
                label=_sanitize_label(label),
                triggered_by=user if (user and getattr(user, 'is_authenticated', False)) else None,
                started_at=dj_tz.now(),
            )
        except Exception:
            run_log = None

        try:
            res = create_backup(label=label, output_dir=bdir)
            artifact_name = Path(res['path']).name
            if run_log is not None:
                run_log.status = 'success'
                run_log.engine = res.get('vendor', connection.vendor)
                run_log.artifact_filename = artifact_name
                run_log.size_bytes = int(res.get('size_bytes') or 0)
                run_log.sha256 = str(res.get('sha256') or '')[:64]
                run_log.verified = bool(res.get('verified', False))
                run_log.finished_at = dj_tz.now()
                run_log.save()
            AuditLogService.log(
                action_type='DB_BACKUP_CREATED',
                module='settings',
                actor=user if (user and getattr(user, 'is_authenticated', False)) else None,
                record_id=run_log.pk if run_log else None,
                record_name=artifact_name,
                description=f"تم إنشاء والتحقق من النسخة الاحتياطية لقاعدة البيانات ({artifact_name})",
                new_values={
                    'trigger_type': trigger_type,
                    'engine': res.get('vendor'),
                    'size_bytes': res.get('size_bytes'),
                    'sha256': res.get('sha256'),
                    'verified': res.get('verified'),
                },
                request=request,
            )
            res['run_log_id'] = run_log.pk if run_log else None
            res['filename'] = artifact_name
            return res
        except Exception as exc:
            safe_err = _sanitize_error_message(exc)
            if run_log is not None:
                run_log.status = 'failed'
                run_log.error_message = safe_err
                run_log.finished_at = dj_tz.now()
                run_log.save(update_fields=['status', 'error_message', 'finished_at'])
            AuditLogService.log(
                action_type='DB_BACKUP_FAILED',
                module='settings',
                actor=user if (user and getattr(user, 'is_authenticated', False)) else None,
                record_id=run_log.pk if run_log else None,
                record_name=_sanitize_label(label),
                status='FAILED',
                reason=safe_err,
                description=f"فشل تنفيذ النسخ الاحتياطي لقاعدة البيانات ({label}): {safe_err}",
                request=request,
            )
            try:
                from notifications.services import NotificationService
                if trigger_type == 'scheduled':
                    dedupe = f"system.backup_failed:scheduled:{dj_tz.localdate().isoformat()}"
                else:
                    dedupe = f"system.backup_failed:{run_log.pk if run_log else dj_tz.now().strftime('%Y%m%d%H%M')}"
                NotificationService.emit(
                    event_code='system.backup_failed',
                    target_obj=run_log,
                    actor=user if (user and getattr(user, 'is_authenticated', False)) else None,
                    title="فشل النسخ الاحتياطي لقاعدة البيانات",
                    body=f"تعذر إنشاء النسخة الاحتياطية ({_sanitize_label(label)}): {safe_err}",
                    action_url='/settings/backups/',
                    severity='danger',
                    dedupe_key=dedupe,
                )
            except Exception:
                pass
            raise


def verify_backup(backup_path: str | Path) -> dict[str, Any]:
    """
    Thoroughly verify a MySQL (.sql.gz) or SQLite (.sqlite3) backup:
    - Existence & non-zero size
    - SHA-256 sidecar match (if sidecar exists)
    - MySQL: full gzip stream integrity + '-- Dump completed' completion footer
    - SQLite: PRAGMA integrity_check == 'ok' + table count > 0
    """
    p = Path(backup_path)
    errors: list[str] = []
    details: dict[str, Any] = {'path': str(p), 'size_bytes': 0, 'sha256_ok': None}

    if not p.is_file():
        return {'ok': False, 'errors': [f"Backup file not found: {p}"], 'details': details}

    size = p.stat().st_size
    details['size_bytes'] = size
    if size < 128:
        errors.append(f"Backup file is suspiciously small ({size} bytes).")

    sidecar = Path(str(p) + '.sha256')
    if sidecar.is_file():
        expected = sidecar.read_text(encoding='utf-8').strip().split()[0].lower()
        actual = compute_sha256(p).lower()
        details['sha256'] = actual
        details['sha256_ok'] = (expected == actual)
        if expected != actual:
            errors.append(f"SHA-256 mismatch: expected {expected[:12]}..., got {actual[:12]}...")

    name_low = p.name.lower()
    if name_low.endswith('.sql.gz'):
        details['format'] = 'mysql_sql_gz'
        tail_buf = b''
        total_uncompressed = 0
        try:
            with gzip.open(p, 'rb') as gz:
                while True:
                    chunk = gz.read(256 * 1024)
                    if not chunk:
                        break
                    total_uncompressed += len(chunk)
                    tail_buf = (tail_buf + chunk)[-2048:]
            details['uncompressed_bytes'] = total_uncompressed
            tail_text = tail_buf.decode('utf-8', errors='replace')
            if 'Dump completed' not in tail_text:
                errors.append("MySQL dump footer '-- Dump completed' not found (possible truncated dump).")
        except Exception as exc:
            errors.append(f"gzip integrity check failed: {exc}")
    elif name_low.endswith('.sqlite3'):
        details['format'] = 'sqlite3'
        try:
            conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            try:
                res = conn.execute("PRAGMA integrity_check").fetchall()
                tcnt = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchone()[0]
                details['integrity'] = res
                details['table_count'] = int(tcnt)
                if res != [('ok',)]:
                    errors.append(f"SQLite PRAGMA integrity_check failed: {res}")
                if int(tcnt) == 0:
                    errors.append("SQLite backup contains 0 tables.")
            finally:
                conn.close()
        except Exception as exc:
            errors.append(f"SQLite verification failed: {exc}")
    else:
        errors.append(f"Unsupported backup extension: {p.name}")

    return {'ok': len(errors) == 0, 'errors': errors, 'details': details}


def list_backups(backup_dir: str | Path | None = None) -> list[BackupMetadata]:
    bdir = get_backup_dir(backup_dir)
    items: list[BackupMetadata] = []
    for p in sorted(bdir.iterdir()):
        if not p.is_file():
            continue
        m = BACKUP_FILENAME_RE.match(p.name)
        if not m:
            continue
        ts = datetime.datetime.strptime(m.group('ts'), '%Y%m%d_%H%M%S')
        items.append(
            BackupMetadata(
                path=p,
                engine=m.group('engine'),
                label=m.group('label'),
                timestamp=ts,
                size_bytes=p.stat().st_size,
                has_sha256=Path(str(p) + '.sha256').is_file(),
            )
        )
    items.sort(key=lambda x: x.timestamp, reverse=True)
    return items


def plan_retention_cleanup(
    backup_dir: str | Path | None = None,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    keep_monthly: int = 3,
    keep_pre_deploy: int = 5,
    min_release_days: int = 30,
) -> dict[str, Any]:
    """
    Compute which backups to KEEP vs DELETE without deleting anything.
    Never deletes the last valid backup, preflight backups, or backups within min_release_days of a migration/release label.
    """
    backups = list_backups(backup_dir)
    if not backups:
        return {'keep': [], 'delete': [], 'reasons': {}}

    now = datetime.datetime.now()
    keep_set: set[Path] = set()
    reasons: dict[str, list[str]] = {}

    def _mark(b: BackupMetadata, reason: str):
        keep_set.add(b.path)
        reasons.setdefault(b.path.name, []).append(reason)

    # Always protect the single most recent backup per engine
    seen_engines: set[str] = set()
    for b in backups:
        if b.engine not in seen_engines:
            _mark(b, f'latest-{b.engine}')
            seen_engines.add(b.engine)

    # Always protect preflight / migration baselines within min_release_days (and preflight forever)
    for b in backups:
        if 'preflight' in b.label:
            _mark(b, 'preflight-baseline')
        elif any(tag in b.label for tag in ('migration', 'migrate', 'release')):
            if (now - b.timestamp).days <= min_release_days:
                _mark(b, f'release-window-{min_release_days}d')

    # Pre-deploy bucket
    pre_deploy = [b for b in backups if 'pre-deploy' in b.label or 'pre_deploy' in b.label]
    for b in pre_deploy[:keep_pre_deploy]:
        _mark(b, 'pre-deploy')

    # Daily bucket (1 newest per calendar day)
    days_seen: set[datetime.date] = set()
    for b in backups:
        d = b.timestamp.date()
        if d not in days_seen and len(days_seen) < keep_daily:
            days_seen.add(d)
            _mark(b, 'daily')

    # Weekly bucket (1 newest per ISO year-week)
    weeks_seen: set[tuple[int, int]] = set()
    for b in backups:
        wk = b.timestamp.isocalendar()[:2]
        if wk not in weeks_seen and len(weeks_seen) < keep_weekly:
            weeks_seen.add(wk)
            _mark(b, 'weekly')

    # Monthly bucket (1 newest per year-month)
    months_seen: set[tuple[int, int]] = set()
    for b in backups:
        ym = (b.timestamp.year, b.timestamp.month)
        if ym not in months_seen and len(months_seen) < keep_monthly:
            months_seen.add(ym)
            _mark(b, 'monthly')

    keep_list = [b for b in backups if b.path in keep_set]
    delete_list = [b for b in backups if b.path not in keep_set]

    # Safety invariant: never leave 0 backups
    if not keep_list and delete_list:
        keep_list.append(delete_list.pop(0))

    return {'keep': keep_list, 'delete': delete_list, 'reasons': reasons}


def execute_retention_cleanup(plan: dict[str, Any]) -> list[str]:
    deleted: list[str] = []
    if not plan.get('keep'):
        raise RuntimeError("SAFETY BLOCK: Refusing cleanup because 0 backups would remain.")
    for b in plan.get('delete', []):
        p: Path = b.path
        if p.is_file():
            p.unlink()
            deleted.append(p.name)
        sidecar = Path(str(p) + '.sha256')
        if sidecar.is_file():
            sidecar.unlink()
    return deleted


def restore_local_backup(
    backup_path: str | Path,
    *,
    target_db_override: str | None = None,
    skip_pre_backup: bool = False,
) -> dict[str, Any]:
    """
    Restore a verified backup into a LOCAL database only.
    Hard-blocks non-local hosts and DJANGO_ENV != 'local'.
    """
    target_info = assert_local_only_target('db_restore')
    p = Path(backup_path)
    ver = verify_backup(p)
    if not ver['ok']:
        raise RuntimeError(f"Backup verification failed before restore: {ver['errors']}")

    db_cfg = settings.DATABASES['default']
    vendor = connection.vendor
    pre_backup_path = None

    if not skip_pre_backup and not target_db_override:
        try:
            pre = create_backup(label='pre-restore')
            pre_backup_path = pre['path']
        except Exception:
            pre_backup_path = None

    if p.name.lower().endswith('.sql.gz'):
        if vendor != 'mysql':
            raise RuntimeError("Cannot restore a MySQL .sql.gz backup while DB_ENGINE=sqlite.")
        mysql_bin = _resolve_binary('mysql')
        target_db = target_db_override or str(db_cfg.get('NAME', ''))
        if not target_db:
            raise RuntimeError("Target MySQL database name is empty.")

        child_env = os.environ.copy()
        if db_cfg.get('PASSWORD'):
            child_env['MYSQL_PWD'] = str(db_cfg['PASSWORD'])

        # Drop & recreate tables cleanly by resetting target database schema
        cmd = [
            mysql_bin,
            '--default-character-set=utf8mb4',
            '-h', str(db_cfg.get('HOST') or '127.0.0.1'),
            '-P', str(db_cfg.get('PORT') or '3306'),
            '-u', str(db_cfg.get('USER') or ''),
            target_db,
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, env=child_env)
        assert proc.stdin is not None and proc.stderr is not None
        try:
            with gzip.open(p, 'rb') as gz:
                while True:
                    chunk = gz.read(256 * 1024)
                    if not chunk:
                        break
                    proc.stdin.write(chunk)
            proc.stdin.close()
            stderr_bytes = proc.stderr.read()
            rc = proc.wait()
        except Exception:
            proc.kill()
            raise

        if rc != 0:
            err_msg = stderr_bytes.decode('utf-8', errors='replace').strip()
            raise RuntimeError(f"mysql restore failed (exit {rc}): {err_msg}")

        return {
            'restored_from': str(p),
            'target_database': target_db,
            'target_host': target_info['host'],
            'pre_restore_backup': pre_backup_path,
        }

    if p.name.lower().endswith('.sqlite3'):
        if vendor != 'sqlite':
            raise RuntimeError("Cannot restore a .sqlite3 backup while DB_ENGINE=mysql. Use db_transfer instead.")
        dst_path = Path(target_db_override) if target_db_override else Path(str(db_cfg.get('NAME', '')))
        connection.close()
        src_conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        dst_conn = sqlite3.connect(str(dst_path))
        try:
            with dst_conn:
                src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        return {
            'restored_from': str(p),
            'target_database': str(dst_path),
            'target_host': 'local-file',
            'pre_restore_backup': pre_backup_path,
        }

    raise RuntimeError(f"Unsupported backup format for restore: {p.name}")

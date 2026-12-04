"""
Bidirectional, chunked, signal-free SQLite <-> MySQL database portability service.

Guarantees:
- Preserves exact primary keys, foreign keys, M2M tables, django_content_type,
  auth_permission, django_migrations, Decimal precision, JSON, Unicode/Arabic, NULLs, and timestamps.
- Resets AUTO_INCREMENT (MySQL) / sqlite_sequence (SQLite) accurately.
- Never fires Django model signals or alters auto_now / auto_now_add timestamps.
- Refuses to overwrite a populated destination unless explicitly confirmed.
- Verifies 100% per-table row-count parity after transfer.
"""

from __future__ import annotations

import datetime
import decimal
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import MySQLdb
from django.conf import settings

from .backup import create_backup
from .safety import PROD_HOST_MARKER, is_local_mysql_host

DATETIME_TZ_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2}(?:\.\d+)?)(?:Z|[+-]\d{2}:?\d{2})?$')


def _get_mysql_params(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    overrides = overrides or {}
    db_cfg = settings.DATABASES['default']
    is_mysql_default = 'mysql' in db_cfg.get('ENGINE', '')
    host = overrides.get('host') or (db_cfg.get('HOST') if is_mysql_default else os.getenv('DB_HOST', '127.0.0.1'))
    port = int(overrides.get('port') or (db_cfg.get('PORT') if is_mysql_default else os.getenv('DB_PORT', '3306')) or 3306)
    name = overrides.get('name') or (db_cfg.get('NAME') if is_mysql_default else os.getenv('DB_NAME', 'wea_local'))
    user = overrides.get('user') or (db_cfg.get('USER') if is_mysql_default else os.getenv('DB_USER', 'wea_local'))
    password = overrides.get('password')
    if password is None:
        password = db_cfg.get('PASSWORD') if is_mysql_default else os.getenv('DB_PASSWORD', '')
    return {
        'host': str(host or '127.0.0.1').strip(),
        'port': port,
        'name': str(name or '').strip(),
        'user': str(user or '').strip(),
        'password': str(password or ''),
    }


def _connect_mysql(params: dict[str, Any]):
    return MySQLdb.connect(
        host=params['host'],
        port=params['port'],
        user=params['user'],
        passwd=params['password'],
        db=params['name'],
        charset='utf8mb4',
        use_unicode=True,
        connect_timeout=15,
    )


def _normalize_sqlite_val_for_mysql(val: Any, mysql_col_type: str) -> Any:
    if val is None:
        return None
    col_low = mysql_col_type.lower()
    if isinstance(val, str) and ('datetime' in col_low or 'timestamp' in col_low):
        m = DATETIME_TZ_RE.match(val.strip())
        if m:
            return f"{m.group(1)} {m.group(2)}"
    return val


def _normalize_mysql_val_for_sqlite(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, decimal.Decimal):
        return str(val)
    if isinstance(val, datetime.datetime):
        if val.microsecond:
            return val.strftime('%Y-%m-%d %H:%M:%S.%f')
        return val.strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(val, datetime.date):
        return val.isoformat()
    if isinstance(val, datetime.time):
        return val.isoformat()
    if isinstance(val, datetime.timedelta):
        return int(val.total_seconds() * 1_000_000)
    if isinstance(val, bool):
        return 1 if val else 0
    return val


def _ensure_sqlite_schema_migrated(sqlite_path: Path) -> None:
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env['DJANGO_ENV'] = 'local'
    env['DB_ENGINE'] = 'sqlite'
    env['SQLITE_DB_PATH'] = str(sqlite_path)
    res = subprocess.run(
        [sys.executable, str(settings.BASE_DIR / 'manage.py'), 'migrate', '--noinput'],
        env=env,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed to initialize SQLite schema at {sqlite_path}:\n{res.stderr or res.stdout}")


def _ensure_mysql_schema_migrated(mysql_params: dict[str, Any]) -> None:
    env = os.environ.copy()
    env['DB_ENGINE'] = 'mysql'
    env['DB_HOST'] = mysql_params['host']
    env['DB_PORT'] = str(mysql_params['port'])
    env['DB_NAME'] = mysql_params['name']
    env['DB_USER'] = mysql_params['user']
    env['DB_PASSWORD'] = mysql_params['password']
    res = subprocess.run(
        [sys.executable, str(settings.BASE_DIR / 'manage.py'), 'migrate', '--noinput'],
        env=env,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed to initialize MySQL schema on {mysql_params['name']}:\n{res.stderr or res.stdout}")


def _get_mysql_tables_and_columns(mcur) -> dict[str, list[tuple[str, str, str]]]:
    mcur.execute(
        "SELECT table_name, column_name, column_type, extra "
        "FROM information_schema.columns "
        "WHERE table_schema = DATABASE() "
        "ORDER BY table_name, ordinal_position"
    )
    info: dict[str, list[tuple[str, str, str]]] = {}
    for tname, cname, ctype, extra in mcur.fetchall():
        info.setdefault(tname, []).append((cname, ctype, extra or ''))
    return info


def _get_sqlite_tables_and_columns(scur) -> dict[str, list[str]]:
    scur.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    tables = [r[0] for r in scur.fetchall()]
    info: dict[str, list[str]] = {}
    for t in tables:
        cols = [r[1] for r in scur.execute(f'PRAGMA table_info("{t}")').fetchall()]
        info[t] = cols
    return info


def transfer_sqlite_to_mysql(
    sqlite_path: str | Path,
    *,
    mysql_overrides: dict[str, Any] | None = None,
    dry_run: bool = True,
    overwrite_target: bool = False,
    allow_production_target: bool = False,
    batch_size: int = 2000,
    progress_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Transfer all tables and rows from a SQLite database into a MySQL database."""
    log = progress_cb or (lambda _msg: None)
    src_path = Path(sqlite_path)
    if not src_path.is_absolute():
        src_path = (settings.BASE_DIR / src_path).resolve()
    if not src_path.is_file():
        raise RuntimeError(f"Source SQLite database not found: {src_path}")

    mysql_params = _get_mysql_params(mysql_overrides)
    if not mysql_params['name']:
        raise RuntimeError("Target MySQL database name is not configured.")

    is_prod_target = (
        PROD_HOST_MARKER in mysql_params['host'].lower()
        or not is_local_mysql_host(mysql_params['host'])
    )
    if is_prod_target and not allow_production_target:
        raise RuntimeError(
            f"SAFETY BLOCK: Refusing transfer into remote/production MySQL host {mysql_params['host']!r} "
            "without explicit --allow-production-target confirmation."
        )

    sconn = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    scur = sconn.cursor()
    integrity = scur.execute("PRAGMA integrity_check").fetchall()
    if integrity != [('ok',)]:
        sconn.close()
        raise RuntimeError(f"Source SQLite failed PRAGMA integrity_check: {integrity}")

    src_tables = _get_sqlite_tables_and_columns(scur)
    if not src_tables:
        sconn.close()
        raise RuntimeError(
            f"SAFETY BLOCK: Source SQLite file '{src_path}' contains 0 tables (it is an empty file). "
            "Verify you passed the path to your real populated .sqlite3 backup."
        )
    src_counts = {t: int(scur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]) for t in src_tables}
    total_src_rows = sum(src_counts.values())

    mconn = _connect_mysql(mysql_params)
    mcur = mconn.cursor()
    dst_tables = _get_mysql_tables_and_columns(mcur)

    # Check if MySQL target already has business data
    dst_existing_rows = 0
    for t in dst_tables:
        if t in ('django_migrations', 'django_content_type', 'auth_permission'):
            continue
        mcur.execute(f"SELECT COUNT(*) FROM `{t}`")
        dst_existing_rows += int(mcur.fetchone()[0])

    summary: dict[str, Any] = {
        'direction': 'sqlite_to_mysql',
        'source': str(src_path),
        'target': f"{mysql_params['host']}:{mysql_params['port']}/{mysql_params['name']}",
        'source_tables': len(src_tables),
        'source_rows': total_src_rows,
        'target_tables_before': len(dst_tables),
        'target_business_rows_before': dst_existing_rows,
        'dry_run': dry_run,
    }

    if dry_run:
        mconn.close()
        sconn.close()
        return summary

    if dst_existing_rows > 0 and not overwrite_target:
        mconn.close()
        sconn.close()
        raise RuntimeError(
            f"SAFETY BLOCK: Target MySQL database '{mysql_params['name']}' already contains "
            f"{dst_existing_rows} non-system rows. Pass --overwrite-target and --confirm {mysql_params['name']} "
            "to replace it (a pre-transfer backup will be taken automatically)."
        )

    # Pre-transfer backup if target has existing data
    if dst_existing_rows > 0 and getattr(settings, 'DB_ENGINE', '') == 'mysql':
        log("Creating pre-transfer MySQL safety backup...")
        try:
            pre = create_backup(label='pre-transfer')
            summary['pre_transfer_backup'] = pre['path']
        except Exception as exc:
            log(f"Warning: could not create pre-transfer backup via default DB: {exc}")

    if not dst_tables:
        mconn.close()
        log("Target MySQL database has 0 tables; running Django migrate to build schema...")
        _ensure_mysql_schema_migrated(mysql_params)
        mconn = _connect_mysql(mysql_params)
        mcur = mconn.cursor()
        dst_tables = _get_mysql_tables_and_columns(mcur)

    common_tables = [t for t in sorted(src_tables) if t in dst_tables]
    missing_in_mysql = sorted(set(src_tables) - set(dst_tables))
    if missing_in_mysql:
        log(f"Warning: {len(missing_in_mysql)} SQLite tables not in MySQL schema: {missing_in_mysql}")

    try:
        mcur.execute("SET SESSION FOREIGN_KEY_CHECKS = 0")
        mcur.execute("SET SESSION UNIQUE_CHECKS = 0")
        mcur.execute("SET SESSION sql_mode = 'STRICT_TRANS_TABLES,NO_AUTO_VALUE_ON_ZERO'")

        # Clear all target tables (including django_content_type, auth_permission, django_migrations)
        for t in common_tables:
            mcur.execute(f"DELETE FROM `{t}`")
        mconn.commit()

        transferred_rows = 0
        for idx, t in enumerate(common_tables, 1):
            src_cols = src_tables[t]
            dst_col_meta = {c: (ct, ex) for c, ct, ex in dst_tables[t]}
            cols = [c for c in src_cols if c in dst_col_meta]
            if not cols:
                continue

            col_sql_src = ', '.join(f'"{c}"' for c in cols)
            col_sql_dst = ', '.join(f'`{c}`' for c in cols)
            placeholders = ', '.join(['%s'] * len(cols))
            insert_sql = f"INSERT INTO `{t}` ({col_sql_dst}) VALUES ({placeholders})"
            col_types = [dst_col_meta[c][0] for c in cols]

            scur.execute(f'SELECT {col_sql_src} FROM "{t}"')
            table_rows = 0
            while True:
                batch = scur.fetchmany(batch_size)
                if not batch:
                    break
                norm_batch = [
                    tuple(_normalize_sqlite_val_for_mysql(v, ct) for v, ct in zip(row, col_types))
                    for row in batch
                ]
                mcur.executemany(insert_sql, norm_batch)
                mconn.commit()
                table_rows += len(norm_batch)
                transferred_rows += len(norm_batch)

            # Reset AUTO_INCREMENT sequence accurately
            for cname, _ctype, extra in dst_tables[t]:
                if 'auto_increment' in extra.lower():
                    mcur.execute(f"SELECT COALESCE(MAX(`{cname}`), 0) + 1 FROM `{t}`")
                    next_id = int(mcur.fetchone()[0])
                    mcur.execute(f"ALTER TABLE `{t}` AUTO_INCREMENT = {next_id}")
                    break

            if table_rows >= 5000 or idx == len(common_tables):
                log(f"[{idx}/{len(common_tables)}] {t}: {table_rows} rows transferred")

        mcur.execute("SET SESSION UNIQUE_CHECKS = 1")
        mcur.execute("SET SESSION FOREIGN_KEY_CHECKS = 1")
        mconn.commit()

        # Verify exact per-table row-count parity
        mismatches = []
        for t in common_tables:
            mcur.execute(f"SELECT COUNT(*) FROM `{t}`")
            dst_cnt = int(mcur.fetchone()[0])
            if dst_cnt != src_counts[t]:
                mismatches.append({'table': t, 'source': src_counts[t], 'target': dst_cnt})

        summary.update({
            'tables_transferred': len(common_tables),
            'rows_transferred': transferred_rows,
            'missing_in_target': missing_in_mysql,
            'row_count_mismatches': mismatches,
            'verified': len(mismatches) == 0 and len(missing_in_mysql) == 0,
        })
        return summary
    finally:
        mconn.close()
        sconn.close()


def transfer_mysql_to_sqlite(
    target_sqlite_path: str | Path,
    *,
    mysql_overrides: dict[str, Any] | None = None,
    dry_run: bool = True,
    overwrite_target: bool = False,
    batch_size: int = 2000,
    progress_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Transfer all tables and rows from a MySQL database into a portable SQLite database file."""
    log = progress_cb or (lambda _msg: None)
    dst_path = Path(target_sqlite_path)
    if not dst_path.is_absolute():
        dst_path = (settings.BASE_DIR / dst_path).resolve()

    mysql_params = _get_mysql_params(mysql_overrides)
    if not mysql_params['name']:
        raise RuntimeError("Source MySQL database name is not configured.")

    mconn = _connect_mysql(mysql_params)
    mcur = mconn.cursor()
    src_tables = _get_mysql_tables_and_columns(mcur)
    src_counts: dict[str, int] = {}
    for t in sorted(src_tables):
        mcur.execute(f"SELECT COUNT(*) FROM `{t}`")
        src_counts[t] = int(mcur.fetchone()[0])
    total_src_rows = sum(src_counts.values())

    summary: dict[str, Any] = {
        'direction': 'mysql_to_sqlite',
        'source': f"{mysql_params['host']}:{mysql_params['port']}/{mysql_params['name']}",
        'target': str(dst_path),
        'source_tables': len(src_tables),
        'source_rows': total_src_rows,
        'target_exists_before': dst_path.is_file(),
        'dry_run': dry_run,
    }

    if dry_run:
        mconn.close()
        return summary

    if dst_path.is_file():
        if not overwrite_target:
            mconn.close()
            raise RuntimeError(
                f"SAFETY BLOCK: Target SQLite file already exists at {dst_path}. "
                "Use a new path or pass --overwrite-target and --confirm <filename>."
            )
        # Create a safety backup of existing SQLite file before overwriting
        ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        pre_bak = settings.DB_BACKUP_DIR / f"sqlite_pre-transfer_{ts}.sqlite3"
        pre_bak.parent.mkdir(parents=True, exist_ok=True)
        b_src = sqlite3.connect(f"file:{dst_path}?mode=ro", uri=True)
        b_dst = sqlite3.connect(str(pre_bak))
        with b_dst:
            b_src.backup(b_dst)
        b_dst.close()
        b_src.close()
        summary['pre_transfer_backup'] = str(pre_bak)
        dst_path.unlink()

    log(f"Initializing fresh SQLite schema at {dst_path}...")
    _ensure_sqlite_schema_migrated(dst_path)

    sconn = sqlite3.connect(str(dst_path))
    scur = sconn.cursor()
    try:
        scur.execute("PRAGMA foreign_keys = OFF")
        scur.execute("PRAGMA synchronous = OFF")
        scur.execute("PRAGMA journal_mode = MEMORY")

        dst_tables = _get_sqlite_tables_and_columns(scur)
        common_tables = [t for t in sorted(src_tables) if t in dst_tables]
        missing_in_sqlite = sorted(set(src_tables) - set(dst_tables))

        for t in common_tables:
            scur.execute(f'DELETE FROM "{t}"')
        sconn.commit()

        transferred_rows = 0
        for idx, t in enumerate(common_tables, 1):
            src_col_names = [c for c, _ct, _ex in src_tables[t]]
            dst_col_set = set(dst_tables[t])
            cols = [c for c in src_col_names if c in dst_col_set]
            if not cols:
                continue

            col_sql_src = ', '.join(f'`{c}`' for c in cols)
            col_sql_dst = ', '.join(f'"{c}"' for c in cols)
            placeholders = ', '.join(['?'] * len(cols))
            insert_sql = f'INSERT INTO "{t}" ({col_sql_dst}) VALUES ({placeholders})'

            mcur.execute(f"SELECT {col_sql_src} FROM `{t}`")
            table_rows = 0
            while True:
                batch = mcur.fetchmany(batch_size)
                if not batch:
                    break
                norm_batch = [
                    tuple(_normalize_mysql_val_for_sqlite(v) for v in row)
                    for row in batch
                ]
                scur.executemany(insert_sql, norm_batch)
                sconn.commit()
                table_rows += len(norm_batch)
                transferred_rows += len(norm_batch)

            if table_rows >= 5000 or idx == len(common_tables):
                log(f"[{idx}/{len(common_tables)}] {t}: {table_rows} rows transferred")

        # Restore DELETE journal mode & FULL synchronous + check integrity/FKs
        scur.execute("PRAGMA journal_mode = DELETE")
        scur.execute("PRAGMA synchronous = FULL")
        scur.execute("PRAGMA foreign_keys = ON")
        sconn.commit()

        integrity = scur.execute("PRAGMA integrity_check").fetchall()
        fk_issues = scur.execute("PRAGMA foreign_key_check").fetchall()

        mismatches = []
        for t in common_tables:
            dst_cnt = int(scur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
            if dst_cnt != src_counts[t]:
                mismatches.append({'table': t, 'source': src_counts[t], 'target': dst_cnt})

        summary.update({
            'tables_transferred': len(common_tables),
            'rows_transferred': transferred_rows,
            'missing_in_target': missing_in_sqlite,
            'sqlite_integrity': integrity,
            'sqlite_fk_issues': len(fk_issues),
            'row_count_mismatches': mismatches,
            'verified': (
                integrity == [('ok',)]
                and len(fk_issues) == 0
                and len(mismatches) == 0
                and len(missing_in_sqlite) == 0
            ),
        })
        return summary
    finally:
        sconn.close()
        mconn.close()

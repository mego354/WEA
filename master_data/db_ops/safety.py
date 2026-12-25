"""
Environment safety guards, redacted DB status inspection, and ERP financial parity snapshots.
Never exposes database passwords or secret credentials.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import CommandError
from django.db import connection
from django.db.models import Sum

LOCAL_HOSTS = {'127.0.0.1', 'localhost', '::1', ''}
PROD_HOST_MARKER = 'pythonanywhere-services.com'


def get_prod_host_markers() -> tuple[str, ...]:
    configured = getattr(settings, 'PROD_DB_HOST_MARKERS', None)
    if configured:
        return tuple(str(m).strip().lower() for m in configured if str(m).strip())
    raw = os.environ.get('PROD_DB_HOST_MARKERS', PROD_HOST_MARKER).strip()
    return tuple(m.strip().lower() for m in raw.split(',') if m.strip())


def is_production_env() -> bool:
    """Return True when the active environment is production (based on DJANGO_ENV, never DEBUG)."""
    return (
        str(getattr(settings, 'DJANGO_ENV', '') or '').strip().lower() == 'production'
        or os.environ.get('DJANGO_ENV', '').strip().lower() == 'production'
    )


def assert_not_production_command(command_name: str) -> None:
    """
    Hard safety guard for development/seeding/test-cleanup management commands.
    Unconditionally refuses execution when DJANGO_ENV == 'production' (even if DEBUG=True).
    """
    if is_production_env():
        raise CommandError(
            f"SAFETY BLOCK: `{command_name}` is a development/maintenance command and is strictly "
            f"forbidden in production (DJANGO_ENV=production) to protect hosted operational data "
            f"and configuration. No database records were modified."
        )


def is_local_mysql_host(host: str) -> bool:
    h = (host or '').strip().lower()
    return h in LOCAL_HOSTS and not any(m in h for m in get_prod_host_markers())


def assert_local_only_target(operation_name: str) -> dict[str, Any]:
    """
    Hard safety guard for destructive local operations (restore / overwrite).
    Refuses to proceed if DJANGO_ENV != 'local' or if MySQL host is non-local.
    """
    env = getattr(settings, 'DJANGO_ENV', 'local')
    db_cfg = settings.DATABASES['default']
    engine = db_cfg.get('ENGINE', '')
    host = str(db_cfg.get('HOST', '') or '')
    name = str(db_cfg.get('NAME', '') or '')

    if env != 'local':
        raise RuntimeError(
            f"SAFETY BLOCK: '{operation_name}' is restricted to DJANGO_ENV=local "
            f"(current DJANGO_ENV={env!r}). Production restores must follow the explicit recovery runbook."
        )
    if 'mysql' in engine:
        markers = get_prod_host_markers()
        if not is_local_mysql_host(host) or any(m in host.lower() for m in markers):
            raise RuntimeError(
                f"SAFETY BLOCK: '{operation_name}' refused non-local MySQL host {host!r}."
            )
        prod_name_prefixes = tuple(
            p.strip().lower()
            for p in os.environ.get('PROD_DB_NAME_PREFIXES', '').split(',')
            if p.strip()
        )
        if any(name.lower().startswith(p) for p in prod_name_prefixes):
            raise RuntimeError(
                f"SAFETY BLOCK: '{operation_name}' refused protected production database name {name!r}."
            )
    return {
        'env': env,
        'engine': engine,
        'host': host or 'local-file',
        'name': name,
    }


def get_db_status_dict() -> dict[str, Any]:
    """Return complete, credential-free status of the active Django database connection."""
    db_cfg = settings.DATABASES['default']
    engine = db_cfg.get('ENGINE', '')
    vendor = connection.vendor
    info: dict[str, Any] = {
        'django_env': getattr(settings, 'DJANGO_ENV', 'local'),
        'debug': bool(settings.DEBUG),
        'db_engine_setting': getattr(settings, 'DB_ENGINE', vendor),
        'backend': engine,
        'vendor': vendor,
        'host': db_cfg.get('HOST') or ('local-file' if vendor == 'sqlite' else '127.0.0.1'),
        'port': str(db_cfg.get('PORT') or ('3306' if vendor == 'mysql' else '')),
        'database': str(db_cfg.get('NAME', '')),
        'user': db_cfg.get('USER') or ('n/a' if vendor == 'sqlite' else ''),
        'password_configured': bool(db_cfg.get('PASSWORD')),
        'conn_max_age': db_cfg.get('CONN_MAX_AGE', 0),
        'r2_enabled': bool(getattr(settings, 'R2_ENABLED', False)),
        'backup_dir': str(getattr(settings, 'DB_BACKUP_DIR', '')),
        'connected': False,
        'server_version': '',
        'charset': '',
        'collation': '',
        'sql_mode': '',
        'table_count': 0,
        'size_mb': 0.0,
    }

    with connection.cursor() as cur:
        if vendor == 'mysql':
            cur.execute("SELECT VERSION(), @@character_set_database, @@collation_database, @@sql_mode")
            ver, charset, collation, sql_mode = cur.fetchone()
            info['connected'] = True
            info['server_version'] = str(ver or '')
            info['charset'] = str(charset or '')
            info['collation'] = str(collation or '')
            info['sql_mode'] = str(sql_mode or '')
            cur.execute(
                "SELECT COUNT(*), COALESCE(ROUND(SUM(data_length + index_length) / 1024 / 1024, 2), 0) "
                "FROM information_schema.tables WHERE table_schema = DATABASE()"
            )
            tcnt, size_mb = cur.fetchone()
            info['table_count'] = int(tcnt or 0)
            info['size_mb'] = float(size_mb or 0.0)
        elif vendor == 'sqlite':
            cur.execute("SELECT sqlite_version()")
            ver = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
            tcnt = cur.fetchone()[0]
            db_path = Path(str(db_cfg.get('NAME', '')))
            info['connected'] = True
            info['server_version'] = f"SQLite {ver}"
            info['charset'] = 'UTF-8'
            info['table_count'] = int(tcnt or 0)
            if db_path.is_file():
                info['size_mb'] = round(db_path.stat().st_size / (1024 * 1024), 2)
    return info


def collect_db_snapshot() -> dict[str, Any]:
    """
    Collect authoritative table row counts, PK bounds, and core ERP financial/inventory totals
    from the currently active Django database for cross-engine and pre/post-deploy parity checks.
    """
    from activities.models import Visit
    from contacts.models import Contact
    from inventory.models import InventoryStock
    from purchases.models import PurchaseOrder, PurchaseReturnOrder
    from sales.models import Collection, CustomerAccount, CustomerTransaction, SalesOrder, SalesReturnOrder
    from treasury.models import Vault, VaultTransaction, VendorAccount, VendorPayment

    vendor = connection.vendor
    table_counts: dict[str, int] = {}
    with connection.cursor() as cur:
        if vendor == 'mysql':
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE' ORDER BY table_name"
            )
            tables = [r[0] for r in cur.fetchall()]
            for t in tables:
                cur.execute(f"SELECT COUNT(*) FROM `{t}`")
                table_counts[t] = int(cur.fetchone()[0])
        else:
            cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            tables = [r[0] for r in cur.fetchall()]
            for t in tables:
                cur.execute(f'SELECT COUNT(*) FROM "{t}"')
                table_counts[t] = int(cur.fetchone()[0])

    def _fmt_dec(val) -> str:
        if val is None:
            return '0.00'
        return f"{val:.2f}"

    erp_totals = {
        'contacts': Contact.objects.count(),
        'visits': Visit.objects.count(),
        'sales_orders': SalesOrder.objects.count(),
        'sales_grand_total': _fmt_dec(SalesOrder.objects.aggregate(s=Sum('grand_total'))['s']),
        'sales_returns': SalesReturnOrder.objects.count(),
        'collections_count': Collection.objects.count(),
        'collections_amount': _fmt_dec(Collection.objects.aggregate(s=Sum('amount'))['s']),
        'customer_accounts_balance': _fmt_dec(CustomerAccount.objects.aggregate(s=Sum('current_balance'))['s']),
        'customer_transactions': CustomerTransaction.objects.count(),
        'purchase_orders': PurchaseOrder.objects.count(),
        'purchase_grand_total': _fmt_dec(PurchaseOrder.objects.aggregate(s=Sum('grand_total'))['s']),
        'purchase_returns': PurchaseReturnOrder.objects.count(),
        'vendor_accounts_balance': _fmt_dec(VendorAccount.objects.aggregate(s=Sum('current_balance'))['s']),
        'vendor_payments_count': VendorPayment.objects.count(),
        'vendor_payments_amount': _fmt_dec(VendorPayment.objects.aggregate(s=Sum('amount'))['s']),
        'vaults_balance': _fmt_dec(Vault.objects.aggregate(s=Sum('current_balance'))['s']),
        'vault_transactions': VaultTransaction.objects.count(),
        'inventory_qty_on_hand': _fmt_dec(InventoryStock.objects.aggregate(s=Sum('qty_on_hand'))['s']),
        'inventory_qty_reserved': _fmt_dec(InventoryStock.objects.aggregate(s=Sum('qty_reserved'))['s']),
    }

    return {
        'captured_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'vendor': vendor,
        'database': str(settings.DATABASES['default'].get('NAME', '')),
        'table_count': len(table_counts),
        'total_rows': sum(table_counts.values()),
        'table_counts': table_counts,
        'erp_totals': erp_totals,
    }


def compare_snapshots(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """Compare two DB snapshots and report any table/row/financial mismatches."""
    left_tables = left.get('table_counts', {})
    right_tables = right.get('table_counts', {})
    all_tables = sorted(set(left_tables) | set(right_tables))

    table_diffs = []
    for t in all_tables:
        lv = left_tables.get(t)
        rv = right_tables.get(t)
        if lv != rv:
            table_diffs.append({'table': t, 'left': lv, 'right': rv})

    left_erp = left.get('erp_totals', {})
    right_erp = right.get('erp_totals', {})
    erp_diffs = []
    for k in sorted(set(left_erp) | set(right_erp)):
        lv = left_erp.get(k)
        rv = right_erp.get(k)
        if str(lv) != str(rv):
            erp_diffs.append({'metric': k, 'left': lv, 'right': rv})

    return {
        'ok': not table_diffs and not erp_diffs,
        'left_vendor': left.get('vendor'),
        'right_vendor': right.get('vendor'),
        'left_total_rows': left.get('total_rows'),
        'right_total_rows': right.get('total_rows'),
        'table_diffs': table_diffs,
        'erp_diffs': erp_diffs,
    }


def save_snapshot_json(snapshot: dict[str, Any], output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding='utf-8')
    return output_path

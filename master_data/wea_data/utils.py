"""
Shared utilities for WEA data reset, Excel streaming/parsing, local SQLite safety
verification, verified backups, pre-reset snapshots, report generation, and signal suppression.
"""
import contextlib
import csv
import datetime
import glob
import hashlib
import json
import os
import sqlite3
from collections import defaultdict
from decimal import Decimal, InvalidOperation

import openpyxl
from django.conf import settings
from django.core.management.base import CommandError
from django.db import connection
from django.db.models.signals import post_save, pre_save
from django.utils import timezone

from master_data.wea_integration_service import (
    VAULT_NAME_MAP,
    clean_str,
    parse_date,
    parse_dec,
    parse_dt,
    parse_ref_int,
)

__all__ = [
    'VAULT_NAME_MAP',
    'clean_str',
    'chunked',
    'parse_date',
    'parse_dec',
    'parse_dt',
    'parse_ref_int',
    'norm_text',
    'extract_status_code',
    'parse_gps_pair',
    'sha256_file',
    'resolve_data_file',
    'discover_matching_files',
    'iter_xlsx_rows',
    'iter_xlsx_all_sheets',
    'sanitize_csv_cell',
    'write_json_report',
    'write_csv_report',
    'verify_local_sqlite_db',
    'create_verified_sqlite_backup',
    'create_pre_reset_snapshot',
    'find_latest_return_items_snapshot',
    'suppress_notification_signals',
]


def norm_text(val) -> str:
    return ' '.join(clean_str(val).lower().split())


def chunked(iterable, size: int = 500):
    """
    Yield fixed-size lists from `iterable` (default 500) so SQL `IN` clauses
    never exceed SQLite's parameter limit. Handles empty iterables, sets, and dict keys.
    """
    if size <= 0:
        raise ValueError("Chunk size must be a positive integer.")
    batch = []
    for item in iterable:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def extract_status_code(val, mapping: dict, default: str) -> str:
    raw = clean_str(val)
    if ':' in raw:
        raw = raw.split(':')[-1]
    key = raw.lower().strip()
    if key in mapping:
        return mapping[key]
    return default


def parse_gps_pair(raw_val):
    """
    Parse a combined 'lat,lng' string into (Decimal(lat), Decimal(lng)) or (None, None).
    Returns (None, None, error_str) where error_str is None on valid or empty input.
    """
    s = clean_str(raw_val)
    if not s:
        return None, None, None
    parts = [p.strip() for p in s.split(',')]
    if len(parts) != 2:
        return None, None, f"صيغة إحداثيات GPS غير صالحة: '{s}'"
    try:
        lat = Decimal(parts[0]).quantize(Decimal('0.0000001'))
        lng = Decimal(parts[1]).quantize(Decimal('0.0000001'))
    except (InvalidOperation, ValueError):
        return None, None, f"قيم إحداثيات GPS غير رقمية: '{s}'"
    if not (Decimal('-90') <= lat <= Decimal('90')) or not (Decimal('-180') <= lng <= Decimal('180')):
        return None, None, f"إحداثيات GPS خارج النطاق الجغرافي: ({lat}, {lng})"
    return lat, lng, None


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def resolve_data_file(data_dir: str, *candidate_names: str):
    """
    Case-insensitively locate the first matching filename in `data_dir`.
    Returns absolute path or None if not found.
    """
    if not data_dir or not os.path.isdir(data_dir):
        return None
    entries = {name.lower(): name for name in os.listdir(data_dir)}
    for cand in candidate_names:
        hit = entries.get(cand.lower())
        if hit:
            return os.path.join(data_dir, hit)
    return None


def discover_matching_files(data_dir: str, patterns: tuple) -> list:
    """Discover sorted Excel files matching any glob pattern in `data_dir` (case-insensitive)."""
    if not data_dir or not os.path.isdir(data_dir):
        return []
    found = {}
    for entry in sorted(os.listdir(data_dir)):
        low = entry.lower()
        if not low.endswith('.xlsx') or entry.startswith('~$'):
            continue
        for pat in patterns:
            if glob.fnmatch.fnmatch(low, pat.lower()):
                found[low] = os.path.join(data_dir, entry)
                break
    return [found[k] for k in sorted(found.keys())]


def iter_xlsx_rows(filepath: str, sheet_name=None):
    """
    Stream rows from an Excel worksheet using `openpyxl(read_only=True, data_only=True)`.
    Yields `(row_num, dict_row)` where `row_num` is the 1-based Excel row index.
    Never evaluates formulas; skips completely empty trailing rows.
    """
    if not filepath or not os.path.exists(filepath):
        return
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
    try:
        ws = wb[sheet_name] if sheet_name else wb.active
        ws.reset_dimensions()
        row_iter = ws.iter_rows(values_only=True)
        try:
            header_row = next(row_iter)
        except StopIteration:
            return
        headers = [str(h).strip() if h is not None else '' for h in header_row]
        while headers and headers[-1] == '':
            headers.pop()
        ncols = len(headers)
        if ncols == 0:
            return
        for row_num, raw in enumerate(row_iter, start=2):
            vals = list(raw[:ncols])
            if len(vals) < ncols:
                vals.extend([None] * (ncols - len(vals)))
            if any(v is not None and str(v).strip() != '' for v in vals):
                yield row_num, dict(zip(headers, vals))
    finally:
        wb.close()


def iter_xlsx_all_sheets(filepath: str):
    """
    Stream rows across ALL visible sheets in an Excel workbook.
    Yields `(sheet_title, row_num, dict_row)`.
    """
    if not filepath or not os.path.exists(filepath):
        return
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            if getattr(ws, 'sheet_state', 'visible') != 'visible':
                continue
            ws.reset_dimensions()
            row_iter = ws.iter_rows(values_only=True)
            try:
                header_row = next(row_iter)
            except StopIteration:
                continue
            headers = [str(h).strip() if h is not None else '' for h in header_row]
            while headers and headers[-1] == '':
                headers.pop()
            ncols = len(headers)
            if ncols == 0:
                continue
            for row_num, raw in enumerate(row_iter, start=2):
                vals = list(raw[:ncols])
                if len(vals) < ncols:
                    vals.extend([None] * (ncols - len(vals)))
                if any(v is not None and str(v).strip() != '' for v in vals):
                    yield ws.title, row_num, dict(zip(headers, vals))
    finally:
        wb.close()


def sanitize_csv_cell(val) -> str:
    """Protect exported CSV cells against Excel formula injection (=, +, -, @, tab, CR)."""
    s = '' if val is None else str(val)
    if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + s
    return s


def _json_default(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.isoformat()
    return str(obj)


def write_json_report(path: str, payload: dict) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=_json_default)
    return path


def write_csv_report(path: str, fieldnames: list, rows: list) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            writer.writerow({k: sanitize_csv_cell(row.get(k, '')) for k in fieldnames})
    return path


def verify_local_sqlite_db(allow_non_debug: bool = False) -> dict:
    """
    Enforce Approved Decision #7:
    - Target DB MUST be SQLite (`django.db.backends.sqlite3`).
    - Production environments (`DEBUG=False` when not running Django's test runner) are strictly blocked.
    Returns dict with `engine`, `name`, `is_memory`, `is_test_db`.
    """
    db_cfg = settings.DATABASES.get('default', {})
    engine = str(db_cfg.get('ENGINE', ''))
    db_name = str(connection.settings_dict.get('NAME', db_cfg.get('NAME', '')))

    if 'sqlite3' not in engine:
        raise CommandError(
            f"SAFETY BLOCK: Destructive WEA reset/import operations are restricted to local SQLite "
            f"databases only. Active database engine is '{engine}'."
        )

    is_memory = (db_name == ':memory:' or 'mode=memory' in db_name)
    is_test_db = is_memory or os.path.basename(db_name).startswith('test_')

    # Block production when DEBUG is False (unless running inside an isolated Django test DB)
    if not settings.DEBUG and not is_test_db and not allow_non_debug:
        raise CommandError(
            "SAFETY BLOCK: Refusing to run destructive WEA data operation while DEBUG=False "
            "(production protection). These commands are restricted to local SQLite development."
        )

    return {
        'engine': engine,
        'name': db_name,
        'is_memory': is_memory,
        'is_test_db': is_test_db,
    }


def create_verified_sqlite_backup(backup_dir: str = None, prefix: str = 'db_pre_wea_reset') -> dict:
    """
    Create an online SQLite backup copy and verify it with `PRAGMA integrity_check` + SHA-256.
    For in-memory SQLite test databases, returns a skipped metadata dict without failing.
    """
    db_info = verify_local_sqlite_db()
    if db_info['is_memory']:
        return {
            'skipped': True,
            'reason': 'in-memory SQLite test database',
            'backup_path': None,
            'backup_sha256': None,
            'backup_size_mb': 0.0,
        }

    db_path = db_info['name']
    if not os.path.exists(db_path):
        raise CommandError(f"SQLite database file not found at: {db_path}")

    target_dir = backup_dir or os.path.join(settings.BASE_DIR, 'backups')
    os.makedirs(target_dir, exist_ok=True)
    ts = timezone.localtime().strftime('%Y%m%d_%H%M%S')
    backup_path = os.path.join(target_dir, f'{prefix}_{ts}.sqlite3')

    src_conn = sqlite3.connect(db_path)
    dst_conn = sqlite3.connect(backup_path)
    try:
        src_conn.backup(dst_conn)
        res = dst_conn.execute('PRAGMA integrity_check;').fetchall()
        if res != [('ok',)]:
            dst_conn.execute('REINDEX;')
            dst_conn.commit()
            res_after = dst_conn.execute('PRAGMA integrity_check;').fetchall()
            if res_after != [('ok',)]:
                raise CommandError(
                    f"Backup SQLite integrity check failed even after REINDEX: {res_after}"
                )
    finally:
        dst_conn.close()
        src_conn.close()

    return {
        'skipped': False,
        'backup_path': backup_path,
        'backup_sha256': sha256_file(backup_path),
        'backup_size_mb': round(os.path.getsize(backup_path) / (1024 * 1024), 2),
    }


def create_pre_reset_snapshot(snapshot_dir: str, sections: list) -> dict:
    """
    Export JSON snapshots of records that cannot be fully recovered from Excel alone
    (SalesReturnOrderItem, Visits, Agreements) prior to destructive reset.
    """
    from activities.models import Agreement, Visit
    from sales.models import SalesReturnOrderItem

    os.makedirs(snapshot_dir, exist_ok=True)
    ts = timezone.localtime().strftime('%Y%m%d_%H%M%S')
    written = {}

    if 'sales' in sections:
        items_by_serial = defaultdict(list)
        total_items = 0
        for it in SalesReturnOrderItem.objects.select_related('order', 'product').order_by('id'):
            items_by_serial[str(it.order.serial_num)].append({
                'product_id': it.product_id,
                'product_sku': it.product.sku_code,
                'condition': it.condition,
                'quantity': str(it.quantity),
                'unit_price': str(it.unit_price),
                'discount_percentage': str(it.discount_percentage),
                'discount_amount': str(it.discount_amount),
                'tax_percentage': str(it.tax_percentage),
                'tax_amount': str(it.tax_amount),
                'subtotal': str(it.subtotal),
                'total': str(it.total),
                'batch_number': it.batch_number,
                'expiry_date': it.expiry_date.isoformat() if it.expiry_date else None,
            })
            total_items += 1
        snap_path = os.path.join(snapshot_dir, f'sales_return_items_snapshot_{ts}.json')
        write_json_report(snap_path, dict(items_by_serial))
        written['sales_return_items'] = {'path': snap_path, 'returns': len(items_by_serial), 'items': total_items}

    if 'visits' in sections:
        visits_data = list(
            Visit.objects.select_related('contact', 'owner').values(
                'id', 'serial_num', 'contact__serial_num', 'contact__name',
                'owner__username', 'date', 'status', 'is_planned',
                'approval_status', 'approval_notes', 'started_at', 'ended_at',
                'latitude', 'longitude',
            )
        )
        snap_path = os.path.join(snapshot_dir, f'visits_snapshot_{ts}.json')
        write_json_report(snap_path, {'count': len(visits_data), 'visits': visits_data})
        written['visits'] = {'path': snap_path, 'count': len(visits_data)}

    if 'agreements' in sections:
        agreements_data = list(
            Agreement.objects.select_related('customer', 'type', 'created_by').values(
                'id', 'serial_num', 'title', 'description', 'type__name',
                'amount', 'status', 'customer__serial_num', 'customer__name',
                'date', 'created_by__username',
            )
        )
        snap_path = os.path.join(snapshot_dir, f'agreements_snapshot_{ts}.json')
        write_json_report(snap_path, {'count': len(agreements_data), 'agreements': agreements_data})
        written['agreements'] = {'path': snap_path, 'count': len(agreements_data)}

    return written


def find_latest_return_items_snapshot(search_dir: str = None):
    """Locate the most recent `sales_return_items_snapshot_*.json` in `backups/`."""
    target_dir = search_dir or os.path.join(settings.BASE_DIR, 'backups')
    if not os.path.isdir(target_dir):
        return None
    matches = sorted(glob.glob(os.path.join(target_dir, 'sales_return_items_snapshot_*.json')))
    return matches[-1] if matches else None


@contextlib.contextmanager
def suppress_notification_signals():
    """
    Temporarily disconnect `notifications.signals` receivers during bulk historical
    imports/resets so thousands of unintended notifications are never emitted.
    """
    from activities.models import Agreement, Visit
    from contacts.models import Contact, ContactTodo
    from inventory.models import InventoryStock

    disconnected = []
    pairs = [
        (post_save, Visit, 'wea_notif_visit'),
        (pre_save, Agreement, 'wea_notif_agreement_pre'),
        (post_save, Agreement, 'wea_notif_agreement_post'),
        (pre_save, Contact, 'wea_notif_contact_pre'),
        (post_save, Contact, 'wea_notif_contact_post'),
        (post_save, ContactTodo, 'wea_notif_contact_todo'),
        (pre_save, InventoryStock, 'wea_notif_stock_pre'),
        (post_save, InventoryStock, 'wea_notif_stock_post'),
    ]
    try:
        import notifications.signals as notif_signals

        uid_to_fn = {
            'wea_notif_visit': getattr(notif_signals, 'on_visit_post_save', None),
            'wea_notif_agreement_pre': getattr(notif_signals, 'on_agreement_pre_save', None),
            'wea_notif_agreement_post': getattr(notif_signals, 'on_agreement_post_save', None),
            'wea_notif_contact_pre': getattr(notif_signals, 'on_contact_pre_save', None),
            'wea_notif_contact_post': getattr(notif_signals, 'on_contact_post_save', None),
            'wea_notif_contact_todo': getattr(notif_signals, 'on_contact_todo_post_save', None),
            'wea_notif_stock_pre': getattr(notif_signals, 'on_stock_pre_save', None),
            'wea_notif_stock_post': getattr(notif_signals, 'on_stock_post_save', None),
        }
        for sig, sender, uid in pairs:
            fn = uid_to_fn.get(uid)
            if fn and sig.disconnect(receiver=fn, sender=sender, dispatch_uid=uid):
                disconnected.append((sig, fn, sender, uid))
    except Exception:
        pass

    try:
        yield
    finally:
        for sig, fn, sender, uid in disconnected:
            sig.connect(receiver=fn, sender=sender, dispatch_uid=uid)

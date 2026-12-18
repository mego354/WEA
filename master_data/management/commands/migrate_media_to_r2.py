"""
Safely audit and migrate existing local MEDIA_ROOT files to Cloudflare R2.
Features:
- --dry-run (default-safe preview without uploading)
- --verify (verifies ContentLength & SHA-256 of existing and newly uploaded R2 objects)
- --model (optional filter by app.Model label)
- --limit (optional batch limit for resumable migrations)
- --report-file (optional path to save full JSON report)
- --json (structured machine-readable stdout report)
- Classifies every DB-referenced media key into:
    1. verified_in_r2
    2. local_only_needs_upload
    3. exists_in_both_differs
    4. missing_everywhere
    5. invalid_or_inaccessible
- Uploads using exact DB storage keys (via `_save`, never renaming via `get_available_name`).
- Never deletes local files, never overwrites differing R2 objects, and never rewrites DB keys.
"""

import hashlib
import json
import os
from collections import defaultdict

from django.conf import settings
from django.core.files.base import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from catalog.models import Product
from contacts.models import ContactAttachment
from hr.models import Employee, EmployeeDocument, LeaveRequest
from master_data.models import CompanyProfile, ERPAttachment
from master_data.storage import R2StorageError
from purchases.models import PurchaseOrderAttachment


MEDIA_MODEL_SPECS = (
    ('master_data.CompanyProfile', CompanyProfile, 'logo'),
    ('catalog.Product', Product, 'thumbnail'),
    ('accounts.User', User, 'avatar'),
    ('contacts.ContactAttachment', ContactAttachment, 'file'),
    ('purchases.PurchaseOrderAttachment', PurchaseOrderAttachment, 'file'),
    ('master_data.ERPAttachment', ERPAttachment, 'file'),
    ('hr.Employee', Employee, 'photo'),
    ('hr.EmployeeDocument', EmployeeDocument, 'file'),
    ('hr.LeaveRequest', LeaveRequest, 'attachment'),
)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as fp:
        for chunk in iter(lambda: fp.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _format_bytes(num_bytes: int) -> str:
    size = float(num_bytes or 0)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024.0 or unit == 'GB':
            return f"{size:.2f} {unit}" if unit != 'B' else f"{int(size)} B"
        size /= 1024.0
    return f"{int(num_bytes or 0)} B"


def collect_db_media_inventory(model_filter: str = '') -> dict:
    """
    Collects all DB-referenced media keys across every FileField/ImageField model.
    Returns a dict with:
      - refs: {normalized_key: [ref_meta, ...]}
      - model_counts: {model_label: count}
      - path_anomalies: list of raw path anomalies (leading slash, backslash, file!=storage_key, empty)
      - shared_keys: {key: count} for deduplicated keys referenced by >1 DB row
      - filename_collisions: {basename: [keys...]} when multiple keys share the same basename
    """
    refs: dict = {}
    model_counts: dict = {}
    path_anomalies: list = []
    basename_map: dict = defaultdict(list)

    sources = [
        ('master_data.CompanyProfile', CompanyProfile.objects.exclude(logo='').exclude(logo__isnull=True), 'logo'),
        ('catalog.Product', Product.objects.exclude(thumbnail='').exclude(thumbnail__isnull=True), 'thumbnail'),
        ('accounts.User', User.objects.exclude(avatar='').exclude(avatar__isnull=True), 'avatar'),
        ('contacts.ContactAttachment', ContactAttachment.objects.all(), 'file'),
        ('purchases.PurchaseOrderAttachment', PurchaseOrderAttachment.objects.all(), 'file'),
        ('master_data.ERPAttachment', ERPAttachment.objects.select_related('content_type').all(), 'file'),
        ('hr.Employee', Employee.objects.exclude(photo='').exclude(photo__isnull=True), 'photo'),
        ('hr.EmployeeDocument', EmployeeDocument.objects.all(), 'file'),
        ('hr.LeaveRequest', LeaveRequest.objects.exclude(attachment='').exclude(attachment__isnull=True), 'attachment'),
    ]

    norm_filter = (model_filter or '').strip().lower()
    storage_key_models = {'master_data.ERPAttachment', 'hr.EmployeeDocument'}

    for label, qs, attr in sources:
        if norm_filter and label.lower() != norm_filter:
            continue
        count_for_model = 0
        for obj in qs.iterator():
            raw_key = ''
            file_field = getattr(obj, attr, None)
            file_name = (getattr(file_field, 'name', '') or '').strip() if file_field else ''
            storage_key = (getattr(obj, 'storage_key', '') or '').strip() if label in storage_key_models else ''

            if label in storage_key_models:
                if storage_key and file_name and storage_key != file_name:
                    path_anomalies.append({
                        'model': label,
                        'pk': obj.pk,
                        'reason': 'storage_key_file_mismatch',
                        'storage_key': storage_key,
                        'file_name': file_name,
                    })
                raw_key = storage_key or file_name
                if not raw_key:
                    path_anomalies.append({
                        'model': label,
                        'pk': obj.pk,
                        'reason': 'empty_storage_key_and_file',
                    })
                    continue
            else:
                raw_key = file_name
                if not raw_key:
                    continue

            if raw_key.startswith('/') or '\\' in raw_key:
                path_anomalies.append({
                    'model': label,
                    'pk': obj.pk,
                    'reason': 'non_canonical_separators_or_leading_slash',
                    'raw_key': raw_key,
                })

            key = raw_key.lstrip('/').replace('\\', '/')
            count_for_model += 1

            ref_meta = {
                'model': label,
                'pk': obj.pk,
                'expected_hash': getattr(obj, 'file_hash', '') or '',
                'expected_size': getattr(obj, 'file_size_bytes', None),
            }
            if label == 'master_data.ERPAttachment' and getattr(obj, 'content_type', None):
                ref_meta['target_model'] = f"{obj.content_type.app_label}.{obj.content_type.model}"
                ref_meta['target_pk'] = obj.object_id
            refs.setdefault(key, []).append(ref_meta)
        model_counts[label] = count_for_model

    for key in sorted(refs.keys()):
        base = os.path.basename(key)
        if base:
            basename_map[base].append(key)

    shared_keys = {k: len(v) for k, v in refs.items() if len(v) > 1}
    filename_collisions = {b: ks for b, ks in basename_map.items() if len(ks) > 1}

    return {
        'refs': refs,
        'model_counts': model_counts,
        'path_anomalies': path_anomalies,
        'shared_keys': shared_keys,
        'filename_collisions': filename_collisions,
    }


def collect_db_media_keys(model_filter: str = '') -> dict:
    """Returns {storage_key: [{'model': ..., 'pk': ..., 'expected_hash': ..., 'expected_size': ...}]}."""
    return collect_db_media_inventory(model_filter=model_filter)['refs']


def _upload_exact_key(key: str, local_path: str) -> str:
    """
    Upload local_path to default_storage under the EXACT storage key without allowing
    Django's Storage.save() -> get_available_name() to append a random suffix.
    """
    with open(local_path, 'rb') as fp:
        content = File(fp, name=key)
        if hasattr(default_storage, '_save'):
            return default_storage._save(key, content)
        return default_storage.save(key, content)


class Command(BaseCommand):
    help = "Classify, migrate, and verify DB-referenced local media files to Cloudflare R2 without deleting local files."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Preview classification without uploading.')
        parser.add_argument('--verify', action='store_true', help='Verify ContentLength and SHA-256 metadata.')
        parser.add_argument('--model', default='', help='Optional app.Model filter (e.g. master_data.ERPAttachment).')
        parser.add_argument('--limit', type=int, default=0, help='Optional max number of local-only files to upload in this run (0 = unlimited).')
        parser.add_argument('--report-file', default='', help='Optional path to write full JSON report.')
        parser.add_argument('--json', action='store_true', dest='as_json', help='Emit structured JSON report.')

    def handle(self, *args, **options):
        dry_run = bool(options['dry_run'])
        verify = bool(options['verify'])
        model_filter = (options.get('model') or '').strip()
        limit = max(0, int(options.get('limit') or 0))
        report_file = (options.get('report_file') or '').strip()
        as_json = bool(options['as_json'])
        r2_enabled = bool(getattr(settings, 'R2_ENABLED', False))

        if not r2_enabled and not dry_run:
            raise CommandError("R2_ENABLED is False. Configure CLOUDFLARE_R2_* env vars or pass --dry-run.")

        media_root = str(settings.MEDIA_ROOT)
        inventory = collect_db_media_inventory(model_filter=model_filter)
        refs = inventory['refs']

        report = {
            'r2_enabled': r2_enabled,
            'media_storage_mode': getattr(settings, 'MEDIA_STORAGE_MODE', ''),
            'dry_run': dry_run,
            'verify': verify,
            'model_filter': model_filter,
            'limit': limit,
            'total_unique_keys': len(refs),
            'model_counts': inventory['model_counts'],
            'path_anomalies_count': len(inventory['path_anomalies']),
            'path_anomalies': inventory['path_anomalies'],
            'verified_in_r2': [],
            'local_only_needs_upload': [],
            'local_only_total_bytes': 0,
            'uploaded_and_verified': [],
            'uploaded_total_bytes': 0,
            'skipped_by_limit': 0,
            'exists_in_both_differs': [],
            'missing_everywhere': [],
            'invalid_or_inaccessible': [],
            'upload_failures': [],
        }

        uploaded_this_run = 0
        sorted_keys = sorted(refs.keys())
        total_keys = len(sorted_keys)

        for idx, key in enumerate(sorted_keys, start=1):
            if '..' in key.split('/'):
                report['invalid_or_inaccessible'].append({'key': key, 'reason': 'path_traversal'})
                continue

            local_path = os.path.join(media_root, key.replace('/', os.sep))
            local_exists = os.path.isfile(local_path)
            local_size = os.path.getsize(local_path) if local_exists else None

            expected_hashes = {r['expected_hash'] for r in refs[key] if r.get('expected_hash')}
            expected_hash = next(iter(expected_hashes)) if len(expected_hashes) == 1 else ''

            r2_exists = False
            r2_head = None
            if r2_enabled:
                try:
                    if hasattr(default_storage, 'head_metadata'):
                        r2_head = default_storage.head_metadata(key)
                        r2_exists = r2_head is not None
                    else:
                        r2_exists = default_storage.exists(key)
                except (R2StorageError, Exception) as exc:
                    report['invalid_or_inaccessible'].append({'key': key, 'reason': str(exc)[:200]})
                    continue

            if r2_exists and local_exists:
                r2_len = int(r2_head.get('ContentLength', -1)) if isinstance(r2_head, dict) else None
                r2_sha = (r2_head.get('Metadata') or {}).get('sha256', '') if isinstance(r2_head, dict) else ''
                differs = False
                if r2_len is not None and local_size is not None and r2_len != local_size:
                    differs = True
                elif verify and r2_sha:
                    if _sha256_file(local_path) != r2_sha:
                        differs = True
                if differs:
                    report['exists_in_both_differs'].append({
                        'key': key, 'local_size': local_size, 'r2_size': r2_len,
                    })
                else:
                    report['verified_in_r2'].append({'key': key, 'size': r2_len})
            elif r2_exists and not local_exists:
                r2_len = int(r2_head.get('ContentLength', -1)) if isinstance(r2_head, dict) else None
                report['verified_in_r2'].append({'key': key, 'size': r2_len})
            elif local_exists and not r2_exists:
                if local_size == 0:
                    report['invalid_or_inaccessible'].append({'key': key, 'reason': 'empty_local_file_0_bytes'})
                    continue

                local_sha = _sha256_file(local_path) if (verify or expected_hash) else ''
                if expected_hash and local_sha and local_sha != expected_hash:
                    report['invalid_or_inaccessible'].append({
                        'key': key,
                        'reason': 'local_sha256_mismatch_vs_db',
                        'expected_hash': expected_hash,
                        'actual_hash': local_sha,
                    })
                    continue

                if dry_run:
                    report['local_only_needs_upload'].append({
                        'key': key,
                        'local_size': local_size,
                        'sha256_verified_against_db': bool(expected_hash and local_sha == expected_hash),
                    })
                    report['local_only_total_bytes'] += int(local_size or 0)
                else:
                    if limit and uploaded_this_run >= limit:
                        report['skipped_by_limit'] += 1
                        report['local_only_needs_upload'].append({'key': key, 'local_size': local_size})
                        report['local_only_total_bytes'] += int(local_size or 0)
                        continue
                    try:
                        saved_key = _upload_exact_key(key, local_path)
                        if saved_key != key:
                            raise R2StorageError(f"Saved key mismatch: expected {key!r}, got {saved_key!r}.")
                        if verify and hasattr(default_storage, 'head_metadata'):
                            post_head = default_storage.head_metadata(key)
                            if not post_head or int(post_head.get('ContentLength', -1)) != local_size:
                                raise R2StorageError("Post-upload ContentLength verification failed.")
                            post_sha = (post_head.get('Metadata') or {}).get('sha256', '')
                            if local_sha and post_sha and post_sha != local_sha:
                                raise R2StorageError("Post-upload SHA-256 verification failed.")
                        uploaded_this_run += 1
                        report['uploaded_and_verified'].append({
                            'key': key,
                            'size': local_size,
                            'sha256': local_sha,
                        })
                        report['uploaded_total_bytes'] += int(local_size or 0)
                        if not as_json:
                            self.stdout.write(f"  [{idx}/{total_keys}] Uploaded & verified: {key} ({_format_bytes(local_size)})")
                    except Exception as exc:
                        report['upload_failures'].append({'key': key, 'error': str(exc)[:200]})
                        if not as_json:
                            self.stderr.write(f"  [{idx}/{total_keys}] FAILED: {key} -> {exc}")
            else:
                report['missing_everywhere'].append({'key': key, 'references': refs[key]})

        if report_file:
            report_dir = os.path.dirname(os.path.abspath(report_file))
            if report_dir:
                os.makedirs(report_dir, exist_ok=True)
            with open(report_file, 'w', encoding='utf-8') as out_fp:
                json.dump(report, out_fp, indent=2, ensure_ascii=False)

        if as_json:
            self.stdout.write(json.dumps(report, indent=2, ensure_ascii=False))
            if report['upload_failures']:
                raise CommandError(f"{len(report['upload_failures'])} upload(s) failed.")
            return

        mode_label = "DRY-RUN" if dry_run else "EXECUTE"
        self.stdout.write(self.style.MIGRATE_HEADING(f"Cloudflare R2 Media Migration Report ({mode_label})"))
        self.stdout.write(f"  Total DB media keys       : {report['total_unique_keys']}")
        self.stdout.write(f"  Already verified in R2    : {len(report['verified_in_r2'])}")
        self.stdout.write(
            f"  Local-only (needs upload) : {len(report['local_only_needs_upload'])} "
            f"({_format_bytes(report['local_only_total_bytes'])})"
        )
        self.stdout.write(
            f"  Uploaded & verified       : {len(report['uploaded_and_verified'])} "
            f"({_format_bytes(report['uploaded_total_bytes'])})"
        )
        if report['skipped_by_limit']:
            self.stdout.write(f"  Deferred by --limit       : {report['skipped_by_limit']}")
        self.stdout.write(f"  Exists in both (differs)  : {len(report['exists_in_both_differs'])}")
        self.stdout.write(f"  Missing everywhere        : {len(report['missing_everywhere'])}")
        self.stdout.write(f"  Invalid / inaccessible    : {len(report['invalid_or_inaccessible'])}")
        self.stdout.write(f"  DB path anomalies         : {report['path_anomalies_count']}")
        self.stdout.write(f"  Upload failures           : {len(report['upload_failures'])}")
        if report_file:
            self.stdout.write(f"  JSON report written to    : {report_file}")
        if report['upload_failures']:
            raise CommandError(f"{len(report['upload_failures'])} upload(s) failed.")

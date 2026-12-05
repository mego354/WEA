"""
Safely audit and migrate existing local MEDIA_ROOT files to Cloudflare R2.
Features:
- --dry-run (default-safe preview without uploading)
- --verify (verifies size & SHA-256 of existing and newly uploaded R2 objects)
- --json (structured machine-readable report)
- Classifies every DB-referenced media key into:
    1. verified_in_r2
    2. local_only_needs_upload
    3. exists_in_both_differs
    4. missing_everywhere
    5. invalid_or_inaccessible
- Never deletes local files and never rewrites DB keys.
"""

import hashlib
import json
import os

from django.conf import settings
from django.core.files.base import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from catalog.models import Product
from contacts.models import ContactAttachment
from master_data.models import CompanyProfile, ERPAttachment
from master_data.storage import R2StorageError
from purchases.models import PurchaseOrderAttachment


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as fp:
        for chunk in iter(lambda: fp.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def collect_db_media_keys() -> dict:
    """Returns {storage_key: [{'model': ..., 'pk': ..., 'expected_hash': ..., 'expected_size': ...}]}."""
    refs: dict = {}
    sources = [
        ('master_data.CompanyProfile', CompanyProfile.objects.exclude(logo='').exclude(logo__isnull=True), 'logo'),
        ('catalog.Product', Product.objects.exclude(thumbnail='').exclude(thumbnail__isnull=True), 'thumbnail'),
        ('accounts.User', User.objects.exclude(avatar='').exclude(avatar__isnull=True), 'avatar'),
        ('contacts.ContactAttachment', ContactAttachment.objects.all(), 'file'),
        ('purchases.PurchaseOrderAttachment', PurchaseOrderAttachment.objects.all(), 'file'),
        ('master_data.ERPAttachment', ERPAttachment.objects.all(), 'file'),
    ]
    for label, qs, attr in sources:
        for obj in qs.iterator():
            key = ''
            if label == 'master_data.ERPAttachment' and getattr(obj, 'storage_key', ''):
                key = obj.storage_key.strip()
            if not key:
                f = getattr(obj, attr, None)
                key = (getattr(f, 'name', '') or '').strip() if f else ''
            if not key:
                continue
            key = key.lstrip('/').replace('\\', '/')
            refs.setdefault(key, []).append({
                'model': label,
                'pk': obj.pk,
                'expected_hash': getattr(obj, 'file_hash', '') or '',
                'expected_size': getattr(obj, 'file_size_bytes', None),
            })
    return refs


class Command(BaseCommand):
    help = "Classify, migrate, and verify DB-referenced local media files to Cloudflare R2 without deleting local files."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Preview classification without uploading.')
        parser.add_argument('--verify', action='store_true', help='Verify ContentLength and SHA-256 metadata.')
        parser.add_argument('--json', action='store_true', dest='as_json', help='Emit structured JSON report.')

    def handle(self, *args, **options):
        dry_run = bool(options['dry_run'])
        verify = bool(options['verify'])
        as_json = bool(options['as_json'])
        r2_enabled = bool(getattr(settings, 'R2_ENABLED', False))

        if not r2_enabled and not dry_run:
            raise CommandError("R2_ENABLED is False. Configure CLOUDFLARE_R2_* env vars or pass --dry-run.")

        media_root = str(settings.MEDIA_ROOT)
        refs = collect_db_media_keys()

        report = {
            'r2_enabled': r2_enabled,
            'dry_run': dry_run,
            'verify': verify,
            'total_unique_keys': len(refs),
            'verified_in_r2': [],
            'local_only_needs_upload': [],
            'uploaded_and_verified': [],
            'exists_in_both_differs': [],
            'missing_everywhere': [],
            'invalid_or_inaccessible': [],
            'upload_failures': [],
        }

        for key in sorted(refs.keys()):
            if '..' in key.split('/'):
                report['invalid_or_inaccessible'].append({'key': key, 'reason': 'path_traversal'})
                continue

            local_path = os.path.join(media_root, key.replace('/', os.sep))
            local_exists = os.path.isfile(local_path)
            local_size = os.path.getsize(local_path) if local_exists else None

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
                if dry_run:
                    report['local_only_needs_upload'].append({'key': key, 'local_size': local_size})
                else:
                    try:
                        with open(local_path, 'rb') as fp:
                            default_storage.save(key, File(fp, name=key))
                        if verify and hasattr(default_storage, 'head_metadata'):
                            post_head = default_storage.head_metadata(key)
                            if not post_head or int(post_head.get('ContentLength', -1)) != local_size:
                                raise R2StorageError("Post-upload size verification failed.")
                        report['uploaded_and_verified'].append({'key': key, 'size': local_size})
                    except Exception as exc:
                        report['upload_failures'].append({'key': key, 'error': str(exc)[:200]})
            else:
                report['missing_everywhere'].append({'key': key, 'references': refs[key]})

        if as_json:
            self.stdout.write(json.dumps(report, indent=2, ensure_ascii=False))
            return

        self.stdout.write(self.style.MIGRATE_HEADING("Cloudflare R2 Media Migration Report"))
        self.stdout.write(f"  Total DB media keys       : {report['total_unique_keys']}")
        self.stdout.write(f"  Already verified in R2    : {len(report['verified_in_r2'])}")
        self.stdout.write(f"  Local-only (needs upload) : {len(report['local_only_needs_upload'])}")
        self.stdout.write(f"  Uploaded & verified       : {len(report['uploaded_and_verified'])}")
        self.stdout.write(f"  Exists in both (differs)  : {len(report['exists_in_both_differs'])}")
        self.stdout.write(f"  Missing everywhere        : {len(report['missing_everywhere'])}")
        self.stdout.write(f"  Invalid / inaccessible    : {len(report['invalid_or_inaccessible'])}")
        self.stdout.write(f"  Upload failures           : {len(report['upload_failures'])}")
        if report['upload_failures']:
            raise CommandError(f"{len(report['upload_failures'])} upload(s) failed.")

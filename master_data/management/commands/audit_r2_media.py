"""
Read-only Cloudflare R2 & Local Media Integrity Audit Command.
Identifies:
- Database references missing in active storage (R2 / local)
- R2 objects without any database reference (orphans)
- PendingStorageDeletion queue entries
- Local MEDIA_ROOT files not yet migrated or orphaned
"""

import json
import os

from django.conf import settings
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand

from master_data.management.commands.migrate_media_to_r2 import collect_db_media_keys
from master_data.models import PendingStorageDeletion
from master_data.storage import R2StorageError


class Command(BaseCommand):
    help = "Read-only audit of DB media references, Cloudflare R2 objects, orphans, and pending deletions."

    def add_arguments(self, parser):
        parser.add_argument('--json', action='store_true', dest='as_json', help='Output structured JSON report.')
        parser.add_argument('--check-r2-orphans', action='store_true', help='List R2 bucket keys to detect unreferenced objects.')

    def handle(self, *args, **options):
        as_json = bool(options['as_json'])
        check_r2_orphans = bool(options['check_r2_orphans'])
        r2_enabled = bool(getattr(settings, 'R2_ENABLED', False))

        refs = collect_db_media_keys()
        db_keys = set(refs.keys())

        missing_in_storage = []
        storage_errors = []
        for key in sorted(db_keys):
            try:
                if not default_storage.exists(key):
                    missing_in_storage.append({'key': key, 'references': refs[key]})
            except (R2StorageError, Exception) as exc:
                storage_errors.append({'key': key, 'error': str(exc)[:200]})

        # Local MEDIA_ROOT scan (read-only)
        media_root = str(settings.MEDIA_ROOT)
        local_files = []
        if os.path.isdir(media_root):
            for root, _dirs, files in os.walk(media_root):
                for fname in files:
                    full = os.path.join(root, fname)
                    rel = os.path.relpath(full, media_root).replace('\\', '/')
                    local_files.append({
                        'key': rel,
                        'size': os.path.getsize(full),
                        'referenced_in_db': rel in db_keys,
                    })

        r2_orphans = []
        if r2_enabled and check_r2_orphans and hasattr(default_storage, 'client'):
            try:
                paginator = default_storage.client.get_paginator('list_objects_v2')
                for page in paginator.paginate(Bucket=default_storage.bucket_name):
                    for obj in page.get('Contents', []):
                        k = obj.get('Key', '')
                        if k and k not in db_keys:
                            r2_orphans.append({'key': k, 'size': obj.get('Size', 0)})
            except Exception as exc:
                storage_errors.append({'key': '__list_objects_v2__', 'error': str(exc)[:200]})

        pending_deletions = list(
            PendingStorageDeletion.objects.values('storage_key', 'attempts', 'last_error')
        )

        report = {
            'r2_enabled': r2_enabled,
            'media_storage_mode': getattr(settings, 'MEDIA_STORAGE_MODE', ''),
            'db_referenced_keys_count': len(db_keys),
            'missing_in_storage_count': len(missing_in_storage),
            'missing_in_storage': missing_in_storage,
            'storage_errors': storage_errors,
            'r2_orphans_count': len(r2_orphans),
            'r2_orphans': r2_orphans,
            'pending_deletions_count': len(pending_deletions),
            'pending_deletions': pending_deletions,
            'local_media_files_count': len(local_files),
            'local_referenced_count': sum(1 for x in local_files if x['referenced_in_db']),
            'local_unreferenced_count': sum(1 for x in local_files if not x['referenced_in_db']),
        }

        if as_json:
            self.stdout.write(json.dumps(report, indent=2, ensure_ascii=False))
            return

        self.stdout.write(self.style.MIGRATE_HEADING("Media Storage Integrity Audit"))
        self.stdout.write(f"  Storage Mode / R2 Enabled : {report['media_storage_mode']} / {r2_enabled}")
        self.stdout.write(f"  DB Referenced Keys        : {report['db_referenced_keys_count']}")
        self.stdout.write(f"  Missing in Active Storage : {report['missing_in_storage_count']}")
        self.stdout.write(f"  Storage Errors            : {len(storage_errors)}")
        self.stdout.write(f"  Pending Deletions Queue   : {report['pending_deletions_count']}")
        self.stdout.write(f"  Local Files (Ref / Unref) : {report['local_media_files_count']} ({report['local_referenced_count']} ref / {report['local_unreferenced_count']} unref)")
        if check_r2_orphans:
            self.stdout.write(f"  R2 Unreferenced Orphans   : {report['r2_orphans_count']}")

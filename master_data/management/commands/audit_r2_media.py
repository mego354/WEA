"""
Read-only Cloudflare R2 & Local Media Integrity Audit Command.
Identifies:
- Database references by model/module and raw path anomalies
- Exact classification per DB key:
    * verified_in_r2 (already in active R2/storage + URL generation check)
    * local_only_needs_upload (exists in local MEDIA_ROOT, missing in R2, with byte totals)
    * exists_in_both_differs (exists in both with size mismatch)
    * missing_everywhere (referenced in DB, missing from both local and R2)
- R2 objects without any database reference (orphans, with --check-r2-orphans)
- Local MEDIA_ROOT files not referenced by any database record
- Shared deduplicated keys & cross-directory filename collisions
- PendingStorageDeletion queue entries
"""

import json
import os

from django.conf import settings
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand

from master_data.management.commands.migrate_media_to_r2 import (
    _format_bytes,
    collect_db_media_inventory,
)
from master_data.models import PendingStorageDeletion
from master_data.storage import R2StorageError


class Command(BaseCommand):
    help = "Read-only audit of DB media references, local MEDIA_ROOT, Cloudflare R2 objects, URL resolution, and orphans."

    def add_arguments(self, parser):
        parser.add_argument('--json', action='store_true', dest='as_json', help='Output structured JSON report.')
        parser.add_argument('--check-r2-orphans', action='store_true', help='List R2 bucket keys to detect unreferenced objects.')
        parser.add_argument('--report-file', default='', help='Optional path to write full JSON audit report.')

    def handle(self, *args, **options):
        as_json = bool(options['as_json'])
        check_r2_orphans = bool(options['check_r2_orphans'])
        report_file = (options.get('report_file') or '').strip()
        r2_enabled = bool(getattr(settings, 'R2_ENABLED', False))

        inventory = collect_db_media_inventory()
        refs = inventory['refs']
        db_keys = set(refs.keys())
        media_root = str(settings.MEDIA_ROOT)

        missing_in_storage = []
        verified_in_r2 = []
        local_only_needs_upload = []
        local_only_total_bytes = 0
        exists_in_both_differs = []
        missing_everywhere = []
        storage_errors = []
        url_generation_errors = []

        for key in sorted(db_keys):
            local_path = os.path.join(media_root, key.replace('/', os.sep))
            local_exists = os.path.isfile(local_path)
            local_size = os.path.getsize(local_path) if local_exists else None

            storage_exists = False
            r2_head = None
            try:
                if r2_enabled and hasattr(default_storage, 'head_metadata'):
                    r2_head = default_storage.head_metadata(key)
                    storage_exists = r2_head is not None
                else:
                    storage_exists = default_storage.exists(key)
            except (R2StorageError, Exception) as exc:
                storage_errors.append({'key': key, 'error': str(exc)[:200]})
                continue

            if storage_exists:
                r2_size = int(r2_head.get('ContentLength', -1)) if isinstance(r2_head, dict) else None
                try:
                    _ = default_storage.url(key)
                except Exception as exc:
                    url_generation_errors.append({'key': key, 'error': str(exc)[:200]})

                if r2_enabled and local_exists and r2_size is not None and local_size is not None and r2_size != local_size:
                    exists_in_both_differs.append({
                        'key': key,
                        'local_size': local_size,
                        'r2_size': r2_size,
                        'references': refs[key],
                    })
                else:
                    verified_in_r2.append({'key': key, 'size': r2_size if r2_size is not None else local_size})
            else:
                missing_in_storage.append({'key': key, 'local_exists': local_exists, 'local_size': local_size, 'references': refs[key]})
                if local_exists:
                    local_only_needs_upload.append({'key': key, 'local_size': local_size, 'references': refs[key]})
                    local_only_total_bytes += int(local_size or 0)
                else:
                    missing_everywhere.append({'key': key, 'references': refs[key]})

        # Local MEDIA_ROOT scan (read-only)
        local_files = []
        local_total_bytes = 0
        if os.path.isdir(media_root):
            for root, _dirs, files in os.walk(media_root):
                for fname in files:
                    full = os.path.join(root, fname)
                    rel = os.path.relpath(full, media_root).replace('\\', '/')
                    sz = os.path.getsize(full)
                    local_total_bytes += sz
                    local_files.append({
                        'key': rel,
                        'size': sz,
                        'referenced_in_db': rel in db_keys,
                    })

        r2_orphans = []
        r2_total_objects = 0
        if r2_enabled and check_r2_orphans and hasattr(default_storage, 'client'):
            try:
                paginator = default_storage.client.get_paginator('list_objects_v2')
                for page in paginator.paginate(Bucket=default_storage.bucket_name):
                    for obj in page.get('Contents', []):
                        k = obj.get('Key', '')
                        if not k:
                            continue
                        r2_total_objects += 1
                        if k not in db_keys:
                            r2_orphans.append({'key': k, 'size': obj.get('Size', 0)})
            except Exception as exc:
                storage_errors.append({'key': '__list_objects_v2__', 'error': str(exc)[:200]})

        pending_deletions = list(
            PendingStorageDeletion.objects.values('storage_key', 'attempts', 'last_error')
        )

        report = {
            'r2_enabled': r2_enabled,
            'media_storage_mode': getattr(settings, 'MEDIA_STORAGE_MODE', ''),
            'custom_domain_configured': bool(getattr(settings, 'CLOUDFLARE_R2_CUSTOM_DOMAIN', '')),
            'db_referenced_keys_count': len(db_keys),
            'model_counts': inventory['model_counts'],
            'verified_in_r2_count': len(verified_in_r2),
            'local_only_needs_upload_count': len(local_only_needs_upload),
            'local_only_total_bytes': local_only_total_bytes,
            'local_only_needs_upload': local_only_needs_upload,
            'exists_in_both_differs_count': len(exists_in_both_differs),
            'exists_in_both_differs': exists_in_both_differs,
            'missing_everywhere_count': len(missing_everywhere),
            'missing_everywhere': missing_everywhere,
            'missing_in_storage_count': len(missing_in_storage),
            'missing_in_storage': missing_in_storage,
            'db_path_anomalies_count': len(inventory['path_anomalies']),
            'db_path_anomalies': inventory['path_anomalies'],
            'shared_keys_count': len(inventory['shared_keys']),
            'filename_collisions_count': len(inventory['filename_collisions']),
            'url_generation_errors': url_generation_errors,
            'storage_errors': storage_errors,
            'r2_total_objects': r2_total_objects if check_r2_orphans else None,
            'r2_orphans_count': len(r2_orphans),
            'r2_orphans': r2_orphans,
            'pending_deletions_count': len(pending_deletions),
            'pending_deletions': pending_deletions,
            'local_media_files_count': len(local_files),
            'local_media_total_bytes': local_total_bytes,
            'local_referenced_count': sum(1 for x in local_files if x['referenced_in_db']),
            'local_unreferenced_count': sum(1 for x in local_files if not x['referenced_in_db']),
        }

        if report_file:
            report_dir = os.path.dirname(os.path.abspath(report_file))
            if report_dir:
                os.makedirs(report_dir, exist_ok=True)
            with open(report_file, 'w', encoding='utf-8') as out_fp:
                json.dump(report, out_fp, indent=2, ensure_ascii=False)

        if as_json:
            self.stdout.write(json.dumps(report, indent=2, ensure_ascii=False))
            return

        self.stdout.write(self.style.MIGRATE_HEADING("Media Storage Integrity Audit"))
        self.stdout.write(f"  Storage Mode / R2 Enabled : {report['media_storage_mode']} / {r2_enabled}")
        self.stdout.write(f"  DB Referenced Keys        : {report['db_referenced_keys_count']}")
        for m_lbl, m_cnt in report['model_counts'].items():
            self.stdout.write(f"    - {m_lbl:36s}: {m_cnt}")
        self.stdout.write(f"  Verified in Active Storage: {report['verified_in_r2_count']}")
        self.stdout.write(
            f"  Local-only (needs upload) : {report['local_only_needs_upload_count']} "
            f"({_format_bytes(report['local_only_total_bytes'])})"
        )
        self.stdout.write(f"  Exists in Both (differs)  : {report['exists_in_both_differs_count']}")
        self.stdout.write(f"  Missing Everywhere        : {report['missing_everywhere_count']}")
        self.stdout.write(f"  DB Path Anomalies         : {report['db_path_anomalies_count']}")
        self.stdout.write(f"  Shared Keys / Collisions  : {report['shared_keys_count']} / {report['filename_collisions_count']}")
        self.stdout.write(f"  URL Generation Errors     : {len(url_generation_errors)}")
        self.stdout.write(f"  Storage Errors            : {len(storage_errors)}")
        self.stdout.write(f"  Pending Deletions Queue   : {report['pending_deletions_count']}")
        self.stdout.write(
            f"  Local Files (Ref / Unref) : {report['local_media_files_count']} "
            f"({_format_bytes(report['local_media_total_bytes'])}; "
            f"{report['local_referenced_count']} ref / {report['local_unreferenced_count']} unref)"
        )
        if check_r2_orphans:
            self.stdout.write(f"  R2 Objects / Orphans      : {report['r2_total_objects']} / {report['r2_orphans_count']}")
        if report_file:
            self.stdout.write(f"  JSON report written to    : {report_file}")

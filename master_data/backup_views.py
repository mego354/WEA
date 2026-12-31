"""
Web UI & Protected Download Views for Local Database Backup Management (`SYS-16`).

Security controls:
- `GET /settings/backups/`: requires `settings:backups/view`
- `POST /settings/backups/create/`: requires `settings:backups/create`
- `GET /settings/backups/download/<filename>/`: requires explicit Role Settings permission
  `settings:backups/download` (in `EXPLICIT_ROLE_ONLY_PERMISSIONS`, never auto-bypassed)
  plus strict basename / `BACKUP_FILENAME_RE` / directory-containment path traversal guard.
- Honest local-storage operational messaging (no off-site/managed service claims).
"""

import logging

from django.conf import settings
from django.contrib import messages
from django.db import connection
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from accounts.permissions import (
    has_explicit_role_permission,
    has_perm_or_admin,
    render_forbidden_response,
    require_permission,
)
from accounts.services import AuditLogService
from master_data.db_ops.backup import (
    BackupInProgressError,
    get_backup_dir,
    list_backups,
    resolve_safe_backup_path,
    run_logged_backup,
    sanitize_backup_error_message,
)
from master_data.models import BackupRunLog

logger = logging.getLogger(__name__)


def _format_size_human(size_bytes: int) -> str:
    size = float(size_bytes or 0)
    if size >= 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024 * 1024):.2f} GB"
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{int(size)} B"


@require_permission('settings:backups/view')
def backups_settings_view(request):
    bdir = get_backup_dir()
    disk_backups = list_backups(bdir)
    disk_backups.sort(key=lambda b: b.timestamp, reverse=True)

    artifact_rows = [
        {
            'filename': b.path.name,
            'engine': b.engine,
            'label': b.label,
            'timestamp': b.timestamp,
            'size_bytes': b.size_bytes,
            'size_human': _format_size_human(b.size_bytes),
            'has_sha256': b.has_sha256,
        }
        for b in disk_backups
    ]

    run_logs = list(BackupRunLog.objects.select_related('triggered_by').all()[:30])
    last_success = BackupRunLog.objects.filter(status='success').order_by('-started_at').first()
    last_failed = BackupRunLog.objects.filter(status='failed').order_by('-started_at').first()
    total_size_bytes = sum(b.size_bytes for b in disk_backups)

    can_create = has_perm_or_admin(request.user, 'settings:backups/create')
    can_download = has_explicit_role_permission(request.user, 'settings:backups/download')

    return render(request, 'settings/backups_settings.html', {
        'db_engine': connection.vendor,
        'backup_dir_label': bdir.name,
        'artifacts': artifact_rows,
        'artifacts_count': len(artifact_rows),
        'total_size_human': _format_size_human(total_size_bytes),
        'run_logs': run_logs,
        'last_success': last_success,
        'last_failed': last_failed,
        'can_create': can_create,
        'can_download': can_download,
        'is_production': getattr(settings, 'IS_PRODUCTION', False),
    })


@require_POST
@require_permission('settings:backups/create')
def backup_create_now_view(request):
    try:
        res = run_logged_backup(
            label='web',
            trigger_type='manual',
            user=request.user,
            request=request,
        )
        messages.success(
            request,
            f"تم إنشاء النسخة الاحتياطية والتحقق من سلامتها بنجاح: {res['filename']} ({_format_size_human(res['size_bytes'])}).",
        )
    except BackupInProgressError as exc:
        messages.warning(request, str(exc))
    except Exception as exc:
        logger.error("Web manual backup failed: %s", exc, exc_info=True)
        safe_msg = sanitize_backup_error_message(exc)
        messages.error(request, f"تعذر إنشاء النسخة الاحتياطية لقاعدة البيانات: {safe_msg}")
    return redirect('backups_settings')


@require_permission('settings:backups/download')
def backup_download_view(request, filename):
    # Defense-in-depth: explicit Role Settings check (never auto-bypassed)
    if not has_explicit_role_permission(request.user, 'settings:backups/download'):
        return render_forbidden_response(
            request,
            "تنزيل ملفات النسخ الاحتياطي يتطلب تفعيل صلاحية (settings:backups/download) صراحةً للدور الوظيفي.",
            perm_codename='settings:backups/download',
        )

    safe_path = resolve_safe_backup_path(filename)
    if safe_path is None:
        raise Http404("ملف النسخة الاحتياطية غير موجود أو غير صالح.")

    AuditLogService.log(
        action_type='DB_BACKUP_DOWNLOADED',
        module='settings',
        actor=request.user,
        record_name=safe_path.name,
        description=f"تنزيل ملف النسخة الاحتياطية لقاعدة البيانات: {safe_path.name}",
        new_values={'filename': safe_path.name, 'size_bytes': safe_path.stat().st_size},
        request=request,
    )

    content_type = 'application/gzip' if safe_path.name.endswith('.sql.gz') else 'application/x-sqlite3'
    resp = FileResponse(safe_path.open('rb'), as_attachment=True, filename=safe_path.name, content_type=content_type)
    resp['X-Content-Type-Options'] = 'nosniff'
    return resp

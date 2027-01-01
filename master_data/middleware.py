"""
Server-side Module Entitlement Middleware (`P1-02`, Choke Point 1) and
Tier 1 Live Demo Safety Middleware (`SYS-07`).

- `ModuleEntitlementMiddleware`: Blocks HTTP access to disabled commercial modules —
  even for `is_superuser` — returning HTTP 404 (JSON for API/AJAX requests, standard 404 for pages).
- `DemoSafetyMiddleware`: Active STRICTLY when `settings.DEMO_MODE is True`.
  Protects the shared public demo SQLite database against administrative sabotage
  (Django Admin mutations, user/role deletion, seeded-user credential/status tampering,
  system-role permission wiping, branding/storage sabotage, backup creation/download,
  and oversized/dangerous file uploads) regardless of `is_superuser=True`, while keeping
  ordinary operational workflows (sales orders, visits, collections, transfers, etc.) interactive.
"""

from pathlib import PurePosixPath

from django.conf import settings
from django.contrib import messages
from django.http import Http404, JsonResponse
from django.urls import Resolver404, resolve

from master_data.module_registry import is_module_enabled, resolve_module_for_path


class ModuleEntitlementMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        mod = resolve_module_for_path(request.path_info)
        if mod and not is_module_enabled(mod, request=request):
            is_api = (
                request.headers.get('x-requested-with') == 'XMLHttpRequest'
                or request.path_info.startswith('/api/')
                or '/api/' in request.path_info
                or 'application/json' in request.headers.get('accept', '').lower()
            )
            if is_api:
                return JsonResponse(
                    {
                        'error': 'ModuleDisabled',
                        'module': mod,
                        'detail': 'هذه الوحدة غير مفعلة في باقة النظام الحالية.',
                    },
                    status=404,
                )
            raise Http404("هذه الوحدة غير مفعلة في باقة النظام الحالية.")

        return self.get_response(request)


_MUTATING_METHODS = frozenset({'POST', 'PUT', 'PATCH', 'DELETE'})

# Backup creation and download are strictly blocked on ALL HTTP methods in DEMO_MODE
_DEMO_BLOCKED_ALL_METHODS_URL_NAMES = frozenset({
    'backup_create_now',
    'backup_download',
})

# Destructive administrative mutations blocked for ALL users (including is_superuser) in DEMO_MODE
_DEMO_BLOCKED_MUTATION_URL_NAMES = frozenset({
    'user_delete',
    'user_delete_root_alias',
    'user_reset_password',
    'user_reset_password_root_alias',
    'user_toggle_status',
    'user_toggle_status_root_alias',
    'user_toggle_bypass_location',
    'user_toggle_bypass_location_root_alias',
    'users_settings',
    'role_delete',
    'branding_settings',
    'r2_storage_settings',
    'accounting_period_close',
    'accounting_fiscal_year_close',
    'accounting_account_delete',
    'accounting_account_toggle',
    'accounting_settings',
    'vault_settle',
    'vault_delete',
})

_DEMO_PROTECTED_USER_EDIT_URL_NAMES = frozenset({
    'user_edit',
    'user_edit_root_alias',
})

_DEMO_PROTECTED_ROLE_EDIT_URL_NAMES = frozenset({
    'role_edit',
})

_CANONICAL_ROLE_NAMES = frozenset({
    'superadmin',
    'manager',
    'accountant',
    'rep',
    'medical_rep',
    'warehouse_keeper',
    'hr_specialist',
})

_DEMO_FORBIDDEN_UPLOAD_EXTENSIONS = frozenset({
    '.exe', '.dll', '.msi', '.sh', '.bash', '.bat', '.cmd', '.ps1', '.vbs',
    '.php', '.phtml', '.py', '.rb', '.pl', '.js', '.mjs', '.cjs',
    '.html', '.htm', '.xhtml', '.svg', '.svgz',
    '.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz',
    '.sqlite', '.sqlite3', '.sql', '.db', '.mdb',
})

_DEMO_BLOCK_MSG_DEFAULT = (
    "هذا الإجراء الإداري محمي ومعطّل في النسخة التجريبية العامة حفاظاً على استقرار العرض. "
    "يمكنك تجربة العمليات التشغيلية اليومية (المبيعات، الزيارات، التحصيلات، المخازن، الموارد البشرية) بحرية تامة."
)


class DemoSafetyMiddleware:
    """
    Tier 1 Public Demo Write Guardrails (`SYS-07`).

    Strictly inactive (`no-op`) whenever `settings.DEMO_MODE` is False.
    Enforced independently of `is_superuser` so even `admin@demo.local` cannot
    sabotage shared demo state, wipe system roles, alter branding, mutate `/admin/`,
    trigger/download backups, or upload destructive payloads.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    @staticmethod
    def _is_api_request(request) -> bool:
        return (
            request.headers.get('x-requested-with') == 'XMLHttpRequest'
            or request.path_info.startswith('/api/')
            or '/api/' in request.path_info
            or 'application/json' in request.headers.get('accept', '').lower()
        )

    @staticmethod
    def _block_response(request, reason: str, audit_detail: str):
        try:
            from accounts.services import AuditLogService
            actor = request.user if getattr(getattr(request, 'user', None), 'is_authenticated', False) else None
            AuditLogService.log(
                action_type='DEMO_SAFETY_BLOCKED',
                module='security',
                actor=actor,
                description=audit_detail[:500],
                status='FAILURE',
                request=request,
            )
        except Exception:
            pass

        if DemoSafetyMiddleware._is_api_request(request):
            return JsonResponse(
                {
                    'error': 'DemoModeProtected',
                    'detail': reason,
                },
                status=403,
            )

        try:
            messages.warning(request, reason)
        except Exception:
            pass

        from accounts.permissions import render_forbidden_response
        return render_forbidden_response(request, message=reason)

    @staticmethod
    def _check_upload_guard(request):
        max_mb = max(1, int(getattr(settings, 'DEMO_MAX_UPLOAD_SIZE_MB', 2)))
        max_bytes = max_mb * 1024 * 1024

        content_len_raw = request.META.get('CONTENT_LENGTH')
        if content_len_raw:
            try:
                content_len = int(content_len_raw)
            except (TypeError, ValueError):
                content_len = 0
            # Allow modest multipart overhead only when a file upload or oversized payload is sent
            if content_len > max_bytes + 65536 and (
                'multipart/form-data' in (request.content_type or '').lower()
                or content_len > max_bytes * 2
            ):
                return (
                    f"حجم الملف المرفوع يتجاوز الحد الأقصى المسموح به في النسخة التجريبية ({max_mb} ميجابايت).",
                    f"Blocked oversized upload ({content_len} bytes > {max_bytes}) on {request.path_info}",
                )

        if request.FILES:
            for field_name in request.FILES:
                for uploaded in request.FILES.getlist(field_name):
                    size = getattr(uploaded, 'size', 0) or 0
                    fname = (getattr(uploaded, 'name', '') or '').strip()
                    suffix = PurePosixPath(fname.replace('\\', '/')).suffix.lower()
                    if size > max_bytes:
                        return (
                            f"حجم الملف «{fname}» يتجاوز الحد الأقصى المسموح به في النسخة التجريبية ({max_mb} ميجابايت).",
                            f"Blocked oversized file {fname!r} ({size} bytes) on {request.path_info}",
                        )
                    if suffix in _DEMO_FORBIDDEN_UPLOAD_EXTENSIONS:
                        return (
                            f"نوع الملف «{suffix}» غير مسموح برفعه في النسخة التجريبية العامة.",
                            f"Blocked disallowed upload extension {suffix!r} ({fname!r}) on {request.path_info}",
                        )
        return None

    def __call__(self, request):
        if not getattr(settings, 'DEMO_MODE', False):
            return self.get_response(request)

        path = request.path_info or '/'
        method = (request.method or 'GET').upper()

        # 1. Resolve route name safely
        url_name = ''
        url_kwargs = {}
        try:
            match = resolve(path)
            url_name = match.url_name or ''
            url_kwargs = match.kwargs or {}
        except Resolver404:
            pass

        # 2. Backup creation & download strictly blocked on ALL methods (GET/POST/etc.)
        if (
            url_name in _DEMO_BLOCKED_ALL_METHODS_URL_NAMES
            or path.startswith('/settings/backups/create')
            or path.startswith('/settings/backups/download')
            or path.startswith('/home/settings/backups/create')
            or path.startswith('/home/settings/backups/download')
        ):
            return self._block_response(
                request,
                "إنشاء وتنزيل النسخ الاحتياطية لقاعدة البيانات معطّل ومحمّي في النسخة التجريبية العامة.",
                f"Blocked demo backup operation ({method} {path})",
            )

        if method not in _MUTATING_METHODS:
            return self.get_response(request)

        # 3. Django Admin mutations strictly blocked (read-only inspection permitted; admin logout allowed)
        if path.startswith('/admin/') and not path.startswith('/admin/logout'):
            return self._block_response(
                request,
                "لوحة Django Admin متاحة للقراءة والاستعراض فقط في النسخة التجريبية العامة ولا يُسمح بالتعديل أو الحذف.",
                f"Blocked Django Admin mutation ({method} {path})",
            )

        # 4. Direct destructive administrative routes (users, roles, branding, storage)
        if url_name in _DEMO_BLOCKED_MUTATION_URL_NAMES or path.startswith('/home/settings/branding'):
            return self._block_response(
                request,
                _DEMO_BLOCK_MSG_DEFAULT,
                f"Blocked protected demo admin route {url_name} ({method} {path})",
            )

        # 5. Editing seeded @demo.local or superuser accounts blocked to prevent lockout/sabotage
        if url_name in _DEMO_PROTECTED_USER_EDIT_URL_NAMES:
            pk = url_kwargs.get('pk')
            if pk is not None:
                from accounts.models import User
                target = User.objects.filter(pk=pk).only('username', 'email', 'is_superuser').first()
                if target and (
                    target.is_superuser
                    or (target.email or '').lower().endswith('@demo.local')
                    or (target.username or '').lower().endswith('@demo.local')
                ):
                    return self._block_response(
                        request,
                        "تعديل بيانات أو صلاحيات حسابات العرض التجريبي الأساسية محمي في النسخة التجريبية العامة.",
                        f"Blocked demo user edit on protected account pk={pk} ({target.username})",
                    )

        # 6. Editing canonical/system roles blocked to prevent permission wiping across visitors
        if url_name in _DEMO_PROTECTED_ROLE_EDIT_URL_NAMES:
            pk = url_kwargs.get('pk')
            if pk is not None:
                from accounts.models import Role
                role = Role.objects.filter(pk=pk).only('name', 'is_system', 'is_super').first()
                if role and (
                    role.is_system
                    or role.is_super
                    or (role.name or '').strip().lower() in _CANONICAL_ROLE_NAMES
                ):
                    return self._block_response(
                        request,
                        "تعديل صلاحيات الأدوار النظامية الأساسية محمي في النسخة التجريبية العامة للحفاظ على تجربة جميع الزوار.",
                        f"Blocked demo system-role edit on role pk={pk} ({role.name})",
                    )

        # 7. Upload size & dangerous file type guardrails (protects 512 MB shared demo quota)
        upload_block = self._check_upload_guard(request)
        if upload_block:
            return self._block_response(request, upload_block[0], upload_block[1])

        return self.get_response(request)

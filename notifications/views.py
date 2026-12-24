import json
import logging
from functools import wraps
from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from accounts.permissions import has_perm_or_admin, require_permission
from accounts.scope_service import ScopeResolutionService
from master_data.pagination_utils import paginate_queryset

from .fcm_provider import FCMProvider
from .formatters import resolve_destination_url
from .models import Notification, NotificationDevice, PushDeliveryAttempt
from .registry import NOTIFICATION_MODULES_META, get_event_definition
from .services import NotificationService

logger = logging.getLogger(__name__)

TARGET_MODEL_APP_MAP = {
    'salesorder': ('sales', 'SalesOrder'),
    'salesreturnorder': ('sales', 'SalesReturnOrder'),
    'collection': ('sales', 'Collection'),
    'customeraccount': ('sales', 'CustomerAccount'),
    'purchaseorder': ('purchases', 'PurchaseOrder'),
    'purchasereturnorder': ('purchases', 'PurchaseReturnOrder'),
    'vendorpayment': ('treasury', 'VendorPayment'),
    'vendoraccount': ('treasury', 'VendorAccount'),
    'vault': ('treasury', 'Vault'),
    'vaulttransaction': ('treasury', 'VaultTransaction'),
    'producttransferrequest': ('inventory', 'ProductTransferRequest'),
    'inventorymemo': ('inventory', 'InventoryMemo'),
    'inventorystock': ('inventory', 'InventoryStock'),
    'warehouse': ('inventory', 'Warehouse'),
    'visit': ('activities', 'Visit'),
    'visitplan': ('activities', 'VisitPlan'),
    'agreement': ('activities', 'Agreement'),
    'contact': ('contacts', 'Contact'),
    'product': ('catalog', 'Product'),
    'user': ('accounts', 'User'),
    'role': ('accounts', 'Role'),
    'salestarget': ('reports', 'SalesTarget'),
    'coachingevaluation': ('reports', 'CoachingEvaluation'),
    # HR
    'employee': ('hr', 'Employee'),
    'leavebalance': ('hr', 'LeaveBalance'),
    'leaverequest': ('hr', 'LeaveRequest'),
    'attendancerecord': ('hr', 'AttendanceRecord'),
    'attendanceexceptionrequest': ('hr', 'AttendanceExceptionRequest'),
    'meeting': ('hr', 'Meeting'),
    'meetingattendance': ('hr', 'MeetingAttendance'),
    'employeeadvance': ('hr', 'EmployeeAdvance'),
    'employeeadjustment': ('hr', 'EmployeeAdjustment'),
    'employeeincentiveaward': ('hr', 'EmployeeIncentiveAward'),
    'payrollrun': ('hr', 'PayrollRun'),
    'payrollentry': ('hr', 'PayrollEntry'),
    'payrolldisbursement': ('hr', 'PayrollDisbursement'),
    # Accounting
    'expensevoucher': ('accounting', 'ExpenseVoucher'),
    'vendorbill': ('accounting', 'VendorBill'),
}


def api_login_required(view_func):
    """Returns HTTP 401 JSON instead of a 302 HTML login redirect for API clients & Capacitor WebView."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse(
                {
                    'status': 'error',
                    'code': 'authentication_required',
                    'message': 'انتهت جلسة العمل، يرجى تسجيل الدخول مجدداً.',
                    'login_url': getattr(settings, 'LOGIN_URL', '/auth/login/'),
                },
                status=401,
            )
        return view_func(request, *args, **kwargs)
    return _wrapped


def api_require_notifications_view(view_func):
    """Enforces notifications:notifications/view on authenticated JSON notification endpoints."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not has_perm_or_admin(request.user, 'notifications:notifications/view'):
            return JsonResponse(
                {
                    'status': 'error',
                    'code': 'permission_denied',
                    'message': 'ليس لديك صلاحية عرض الإشعارات.',
                },
                status=403,
            )
        return view_func(request, *args, **kwargs)
    return _wrapped


def _parse_json_body(request):
    if request.content_type and 'application/json' in request.content_type:
        try:
            return json.loads(request.body.decode('utf-8') or '{}')
        except Exception:
            return {}
    return request.POST


def _check_rate_limit(scope_key: str, user_id: int, limit: int, window_seconds: int) -> bool:
    """Returns True if request is within rate limit, False if exceeded."""
    cache_key = f"rl:{scope_key}:u:{user_id}"
    try:
        current = cache.get(cache_key)
        if current is None:
            cache.set(cache_key, 1, timeout=window_seconds)
            return True
        if int(current) >= limit:
            return False
        try:
            cache.incr(cache_key)
        except Exception:
            cache.set(cache_key, int(current) + 1, timeout=window_seconds)
        return True
    except Exception:
        return True


def _is_safe_internal_target_url(request, target: str) -> bool:
    clean = (target or '').strip()
    if not clean or clean.startswith('//') or clean.lower().startswith(('javascript:', 'data:', 'file:', 'vbscript:')):
        return False
    return url_has_allowed_host_and_scheme(clean, allowed_hosts={request.get_host()}, require_https=False)


@login_required
@require_permission('notifications:notifications/view')
def notifications_inbox(request):
    """Full-page responsive Notifications Inbox for Web & Mobile."""
    from master_data.filter_utils import parse_multi_str
    filter_read = request.GET.get('read', 'all').strip()
    selected_modules = [m for m in parse_multi_str(request.GET, 'module') if m in NOTIFICATION_MODULES_META]
    severity_choices = [('info', 'معلومات'), ('success', 'نجاح'), ('warning', 'تنبيه'), ('danger', 'عاجل')]
    valid_severities = dict(severity_choices)
    selected_severities = [s for s in parse_multi_str(request.GET, 'severity') if s in valid_severities]
    filter_module = selected_modules[0] if len(selected_modules) == 1 else ''
    filter_severity = selected_severities[0] if len(selected_severities) == 1 else ''

    qs = Notification.objects.filter(recipient=request.user).select_related('actor').order_by('-created_at', '-id')
    if filter_read == 'unread':
        qs = qs.filter(is_read=False)
    elif filter_read == 'read':
        qs = qs.filter(is_read=True)
    if selected_modules:
        qs = qs.filter(module__in=selected_modules)
    if selected_severities:
        qs = qs.filter(severity__in=selected_severities)

    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25, max_per_page=100)
    unread_count = NotificationService.get_unread_count(request.user)
    user_devices = list(NotificationDevice.objects.filter(user=request.user).order_by('-last_seen_at')[:5])
    fcm_status = FCMProvider.get_config_status()

    module_options = [{'value': mk, 'label': mv['name_ar']} for mk, mv in NOTIFICATION_MODULES_META.items()]
    selected_module_items = [o for o in module_options if o['value'] in selected_modules]
    severity_options = [{'value': k, 'label': v} for k, v in severity_choices]
    selected_severity_items = [o for o in severity_options if o['value'] in selected_severities]

    return render(request, 'notifications/notifications_list.html', {
        'notifications': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'total_count': paginator.count,
        'unread_count': unread_count,
        'filter_read': filter_read,
        'filter_module': filter_module,
        'filter_severity': filter_severity,
        'selected_modules': selected_modules,
        'module_options': module_options,
        'selected_module_items': selected_module_items,
        'selected_severities': selected_severities,
        'severity_options': severity_options,
        'selected_severity_items': selected_severity_items,
        'modules_meta': NOTIFICATION_MODULES_META,
        'user_devices': user_devices,
        'fcm_status': fcm_status,
        'can_send_test_push': has_perm_or_admin(request.user, 'notifications:push/test'),
    })


@login_required
@require_permission('notifications:notifications/view')
def notification_open(request, pk):
    """
    Marks notification read (recipient-owned only), verifies target record existence
    and current user permissions gracefully, and safely redirects to its action_url.
    """
    n = Notification.objects.filter(pk=pk, recipient=request.user).first()
    if not n:
        messages.warning(request, "عذراً، هذا الإشعار غير موجود أو لا ينتمي إلى حسابك.")
        return redirect('notifications_inbox')

    NotificationService.mark_as_read(request.user, n.id)
    # Record user-open telemetry on linked push delivery attempts (distinct from FCM acceptance)
    PushDeliveryAttempt.objects.filter(
        notification=n,
        recipient=request.user,
        opened_at__isnull=True,
    ).update(opened_at=timezone.now())

    is_super = bool(request.user.is_superuser or getattr(request.user, 'is_super_admin', False))

    # 1. Verify RBAC permission for the event before redirecting
    ev_def = get_event_definition(n.event_code) or {}
    req_perm = ev_def.get('required_permission')
    if req_perm and not is_super and not has_perm_or_admin(request.user, req_perm):
        messages.error(request, "عذراً، لم تعد تملك صلاحية عرض الصفحة المرتبطة بهذا الإشعار.")
        return redirect('notifications_inbox')

    # 2. Check if the target record was deleted or user no longer has DataScope access
    t_model = (n.target_model or '').strip().lower()
    t_obj_id = n.target_object_id
    target_instance = None
    if t_model in TARGET_MODEL_APP_MAP and t_obj_id:
        app_label, model_name = TARGET_MODEL_APP_MAP[t_model]
        try:
            model_cls = apps.get_model(app_label, model_name)
            target_instance = model_cls.objects.filter(pk=t_obj_id).first()
            if target_instance is None:
                messages.warning(request, "عذراً، السجل المرتبط بهذا الإشعار تم حذفه أو لم يعد موجوداً.")
                return redirect('notifications_inbox')
            if not is_super and t_model in ScopeResolutionService.MODEL_MODULE_MAP:
                if not ScopeResolutionService.can_user_access_object(request.user, target_instance, 'view'):
                    messages.error(request, "عذراً، لم تعد تملك صلاحية عرض السجل المرتبط بهذا الإشعار.")
                    return redirect('notifications_inbox')
        except Exception:
            logger.exception("Error validating target record for notification %s", n.id)

    # 3. Prefer structured route_key resolution, falling back safely to validated action_url
    target = ''
    if n.route_key:
        target = resolve_destination_url(
            route_key=n.route_key,
            record_id=t_obj_id,
            target_obj=target_instance,
            fallback_url=(n.action_url or '').strip(),
        )
    if not target:
        target = (n.action_url or '').strip()

    if _is_safe_internal_target_url(request, target):
        return redirect(target)
    return redirect('notifications_inbox')


# ==========================================
# CAPACITOR-READY AUTHENTICATED JSON API (v1)
# ==========================================

@api_login_required
@api_require_notifications_view
@require_GET
def api_notifications_list(request):
    """Paginated JSON notifications list for Web UI and Capacitor Android/iOS clients."""
    qs = Notification.objects.filter(recipient=request.user).select_related('actor').order_by('-created_at', '-id')

    is_read_param = request.GET.get('is_read', '').strip().lower()
    if is_read_param in ('true', '1', 'yes'):
        qs = qs.filter(is_read=True)
    elif is_read_param in ('false', '0', 'no'):
        qs = qs.filter(is_read=False)

    module = request.GET.get('module', '').strip()
    if module:
        qs = qs.filter(module=module)

    severity = request.GET.get('severity', '').strip()
    if severity:
        qs = qs.filter(severity=severity)

    try:
        page_size = min(100, max(1, int(request.GET.get('page_size') or request.GET.get('limit') or 20)))
    except ValueError:
        page_size = 20
    try:
        page_num = max(1, int(request.GET.get('page') or 1))
    except ValueError:
        page_num = 1

    total_count = qs.count()
    offset = (page_num - 1) * page_size
    items = list(qs[offset:offset + page_size])
    total_pages = max(1, (total_count + page_size - 1) // page_size)

    return JsonResponse({
        'status': 'ok',
        'unread_count': NotificationService.get_unread_count(request.user),
        'results': [NotificationService.serialize_notification(n) for n in items],
        'pagination': {
            'page': page_num,
            'page_size': page_size,
            'total_count': total_count,
            'total_pages': total_pages,
            'has_next': page_num < total_pages,
            'has_previous': page_num > 1,
        },
    })


@api_login_required
@api_require_notifications_view
@require_GET
def api_notifications_unread_count(request):
    """Lightweight unread counter endpoint for visibility-aware polling & Capacitor badges."""
    return JsonResponse({
        'status': 'ok',
        'unread_count': NotificationService.get_unread_count(request.user),
    })


@api_login_required
@api_require_notifications_view
@require_GET
def api_notifications_summary(request):
    """Combined unread count + latest items for header bell popover & mobile drawer."""
    try:
        limit = min(30, max(1, int(request.GET.get('limit') or 10)))
    except ValueError:
        limit = 10

    items = list(
        Notification.objects.filter(recipient=request.user)
        .select_related('actor')
        .order_by('-created_at', '-id')[:limit]
    )
    return JsonResponse({
        'status': 'ok',
        'unread_count': NotificationService.get_unread_count(request.user),
        'items': [NotificationService.serialize_notification(n) for n in items],
    })


@api_login_required
@api_require_notifications_view
@require_GET
def api_notification_detail(request, pk):
    """Returns a single notification strictly owned by the authenticated user."""
    n = Notification.objects.filter(pk=pk, recipient=request.user).select_related('actor').first()
    if not n:
        return JsonResponse({'status': 'error', 'message': 'الإشعار غير موجود أو غير مصرح بالوصول إليه.'}, status=404)
    return JsonResponse({
        'status': 'ok',
        'notification': NotificationService.serialize_notification(n),
    })


@api_login_required
@api_require_notifications_view
@require_POST
def api_notification_mark_read(request, pk):
    """Marks a single recipient-owned notification as read."""
    n = NotificationService.mark_as_read(request.user, pk)
    if not n:
        return JsonResponse({'status': 'error', 'message': 'الإشعار غير موجود أو غير مصرح بالوصول إليه.'}, status=404)
    return JsonResponse({
        'status': 'ok',
        'notification_id': n.id,
        'is_read': True,
        'unread_count': NotificationService.get_unread_count(request.user),
    })


@api_login_required
@api_require_notifications_view
@require_POST
def api_notifications_mark_all_read(request):
    """Marks all (or filtered) unread notifications for the authenticated user as read."""
    payload = _parse_json_body(request)
    module = (payload.get('module') or '').strip() if hasattr(payload, 'get') else ''
    ids = payload.get('ids') if isinstance(payload, dict) else None
    if isinstance(ids, list):
        ids = [int(x) for x in ids if str(x).isdigit()]
    else:
        ids = None

    updated = NotificationService.mark_all_as_read(request.user, module=module, ids=ids)
    return JsonResponse({
        'status': 'ok',
        'updated_count': updated,
        'unread_count': NotificationService.get_unread_count(request.user),
    })


@api_login_required
@api_require_notifications_view
@require_POST
def api_device_register(request):
    """
    Registers or updates a Capacitor Android/iOS native FCM device token against the authenticated user.
    Accepts `device_token` (or `token` alias) and optional `device_uid` for safe token rotation.
    Rejects browser Web Push tokens when a native platform is specified.
    """
    if not _check_rate_limit('push_device_register', request.user.pk, limit=30, window_seconds=300):
        return JsonResponse(
            {'status': 'error', 'code': 'rate_limited', 'message': 'تم تجاوز الحد المسموح لتسجيل الجهاز. يرجى المحاولة بعد دقائق.'},
            status=429,
        )
    payload = _parse_json_body(request)
    token = ''
    if hasattr(payload, 'get'):
        token = (payload.get('device_token') or payload.get('token') or '').strip()
    if not token:
        return JsonResponse({'status': 'error', 'message': 'رمز الجهاز (device_token) مطلوب.'}, status=400)

    platform = (payload.get('platform') or 'android').strip().lower() if hasattr(payload, 'get') else 'android'
    # Both Android and iOS use FCM tokens (Firebase Messaging bridges APNs -> FCM on iOS)
    provider = (payload.get('provider') or 'fcm').strip().lower() if hasattr(payload, 'get') else 'fcm'
    device_name = (payload.get('device_name') or payload.get('deviceName') or '').strip() if hasattr(payload, 'get') else ''
    device_uid = (
        payload.get('device_uid')
        or payload.get('deviceUid')
        or payload.get('installation_id')
        or payload.get('installationId')
        or ''
    ).strip() if hasattr(payload, 'get') else ''
    app_version = (payload.get('app_version') or payload.get('appVersion') or '').strip() if hasattr(payload, 'get') else ''
    app_id = (payload.get('app_id') or payload.get('appId') or payload.get('app') or '').strip() if hasattr(payload, 'get') else ''
    permission_status = (payload.get('permission_status') or payload.get('permissionStatus') or 'granted').strip() if hasattr(payload, 'get') else 'granted'

    try:
        device = NotificationService.register_device(
            user=request.user,
            device_token=token,
            platform=platform,
            provider=provider,
            device_name=device_name,
            app_version=app_version,
            app_id=app_id,
            permission_status=permission_status,
            device_uid=device_uid,
        )
    except ValueError as exc:
        logger.warning("[api_device_register] Rejected token for user=%s: %s", request.user.pk, str(exc))
        return JsonResponse({'status': 'error', 'message': str(exc)}, status=400)

    fcm_status = FCMProvider.get_config_status()
    return JsonResponse({
        'status': 'ok',
        'device_id': device.id,
        'device_uid': device.device_uid,
        'masked_token': device.masked_token,
        'platform': device.platform,
        'provider': device.provider,
        'app_id': device.app_id,
        'is_active': device.is_active,
        'user_id': request.user.pk,
        'username': request.user.username,
        'push_delivery_enabled': fcm_status['fcm_configured'],
        'firebase_project_id': fcm_status['firebase_project_id'],
    })


@api_login_required
@api_require_notifications_view
@require_POST
def api_device_unregister(request):
    """Deactivates a previously registered device token/uid for the authenticated user."""
    payload = _parse_json_body(request)
    token = ''
    device_uid = ''
    if hasattr(payload, 'get'):
        token = (payload.get('device_token') or payload.get('token') or '').strip()
        device_uid = (
            payload.get('device_uid')
            or payload.get('deviceUid')
            or payload.get('installation_id')
            or ''
        ).strip()
    if not token and not device_uid:
        return JsonResponse({'status': 'error', 'message': 'رمز الجهاز (device_token) مطلوب.'}, status=400)
    updated = NotificationService.unregister_device(request.user, device_token=token, device_uid=device_uid)
    return JsonResponse({'status': 'ok', 'deactivated_count': updated})


@api_login_required
@require_POST
def api_send_test_push(request):
    """
    Authenticated, permission-gated, rate-limited endpoint to trigger an end-to-end test push
    strictly to the authenticated user's own active registered device(s).
    """
    if not has_perm_or_admin(request.user, 'notifications:push/test'):
        return JsonResponse(
            {'status': 'error', 'code': 'permission_denied', 'message': 'ليس لديك صلاحية إرسال إشعار تجريبي.'},
            status=403,
        )
    if not _check_rate_limit('push_test_send', request.user.pk, limit=5, window_seconds=300):
        return JsonResponse(
            {'status': 'error', 'code': 'rate_limited', 'message': 'تم تجاوز الحد المسموح للإشعارات التجريبية (5 كل 5 دقائق).'},
            status=429,
        )

    payload = _parse_json_body(request)
    title = (payload.get('title') or '').strip() if hasattr(payload, 'get') else ''
    body = (payload.get('body') or '').strip() if hasattr(payload, 'get') else ''
    target_url = (payload.get('target_url') or '/notifications/').strip() if hasattr(payload, 'get') else '/notifications/'
    raw_device_id = payload.get('device_id') if hasattr(payload, 'get') else None
    device_id = int(raw_device_id) if raw_device_id and str(raw_device_id).isdigit() else None

    if not _is_safe_internal_target_url(request, target_url):
        return JsonResponse({
            'status': 'error',
            'message': 'الرابط المستهدف غير صالح. يجب أن يكون مساراً داخلياً ينتمي لنفس النطاق (مثل /notifications/).',
        }, status=400)

    result = NotificationService.send_test_push_to_user(
        user=request.user,
        title=title,
        body=body,
        target_url=target_url,
        device_id=device_id,
    )
    http_status = 200 if result.get('success') or result.get('status') in ('ok', 'no_devices', 'provider_error') else 400
    return JsonResponse(result, status=http_status)


@api_login_required
@require_GET
def api_push_diagnostics(request):
    """
    Authorized, permission-gated diagnostic endpoint returning the authenticated user's
    registered devices (masked tokens), secret-free FCM provider status, and recent attempts.
    """
    if not has_perm_or_admin(request.user, 'notifications:push/diagnostics'):
        return JsonResponse(
            {'status': 'error', 'code': 'permission_denied', 'message': 'ليس لديك صلاحية عرض تشخيصات الإشعارات.'},
            status=403,
        )
    fcm_config = FCMProvider.get_config_status()
    devices = list(NotificationDevice.objects.filter(user=request.user).order_by('-last_seen_at')[:10])
    attempts = list(
        PushDeliveryAttempt.objects.filter(recipient=request.user)
        .select_related('device')
        .order_by('-created_at', '-id')[:15]
    )

    return JsonResponse({
        'status': 'ok',
        'user': {
            'id': request.user.pk,
            'username': request.user.username,
            'name': getattr(request.user, 'name', '') or request.user.username,
        },
        'fcm_provider': fcm_config,
        'devices': [
            {
                'id': d.id,
                'device_uid': d.device_uid,
                'platform': d.platform,
                'provider': d.provider,
                'masked_token': d.masked_token,
                'device_name': d.device_name,
                'app_version': d.app_version,
                'app_id': d.app_id,
                'permission_status': d.permission_status,
                'is_active': d.is_active,
                'last_seen_at': d.last_seen_at.isoformat() if d.last_seen_at else None,
                'last_push_attempt_at': d.last_push_attempt_at.isoformat() if d.last_push_attempt_at else None,
                'last_push_success_at': d.last_push_success_at.isoformat() if d.last_push_success_at else None,
                'last_push_error': d.last_push_error,
                'failure_count': d.failure_count,
                'deactivated_reason': d.deactivated_reason,
            }
            for d in devices
        ],
        'recent_attempts': [
            {
                'id': a.id,
                'notification_id': a.notification_id,
                'device_id': a.device_id,
                'masked_token': a.device.masked_token if a.device else '***',
                'provider': a.provider,
                'status': a.status,
                'target_url': a.target_url,
                'provider_message_id': a.provider_message_id,
                'error_code': a.error_code,
                'error_message': a.error_message,
                'created_at': a.created_at.isoformat() if a.created_at else None,
            }
            for a in attempts
        ],
    })

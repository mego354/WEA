"""
Firebase Cloud Messaging (FCM HTTP v1) Native Push Delivery Provider for Commercial ERP/CRM.
- Uses server-side Service Account credentials (from FIREBASE_SERVICE_ACCOUNT_JSON or FIREBASE_SERVICE_ACCOUNT_PATH).
- Never embeds or logs private keys, access tokens, or full device tokens.
- Supports structured notification + deep-link data payloads for Android and iOS (APNs via FCM).
- Automatically deactivates invalid/expired tokens (UNREGISTERED, INVALID_ARGUMENT, SENDER_ID_MISMATCH)
  and records PushDeliveryAttempt audit rows.
"""

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

FCM_SCOPE = 'https://www.googleapis.com/auth/firebase.messaging'
OAUTH_TOKEN_URI = 'https://oauth2.googleapis.com/token'

# Permanent token error codes returned by FCM HTTP v1 that require deactivating the device token
PERMANENT_TOKEN_ERROR_CODES = {
    'UNREGISTERED',
    'INVALID_ARGUMENT',
    'SENDER_ID_MISMATCH',
    'NOT_FOUND',
}

# Transient HTTP status codes & FCM error codes eligible for exponential-backoff retry
RETRYABLE_HTTP_STATUS_CODES = {408, 429, 500, 502, 503, 504}
RETRYABLE_FCM_ERROR_CODES = {'UNAVAILABLE', 'INTERNAL', 'QUOTA_EXCEEDED', 'RESOURCE_EXHAUSTED'}


class FCMAuthError(Exception):
    """Raised when Firebase OAuth2 authentication cannot be completed."""

    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code
        self.message = message


def mask_token(token: str) -> str:
    tok = (token or '').strip()
    if len(tok) <= 14:
        return f"{tok[:4]}...{tok[-2:]}" if len(tok) > 6 else "***"
    return f"{tok[:8]}...{tok[-6:]}"


def is_Likely_webpush_or_invalid_native_token(token: str, platform: str = 'android') -> Tuple[bool, str]:
    """
    Detects if a browser Web Push subscription or malformed token was accidentally sent
    when a native FCM/APNs token is expected.
    """
    tok = (token or '').strip()
    if not tok:
        return True, 'رمز الجهاز (device_token) فارغ.'
    if len(tok) < 12:
        return True, 'رمز الجهاز قصير جداً ولا يطابق تنسيق FCM/APNs الصالح.'
    if platform in ('android', 'ios'):
        if tok.startswith('http://') or tok.startswith('https://'):
            return True, 'تم استلام رابط Web Push بدلاً من رمز تسجيل FCM الأصلي للتطبيق.'
        if tok.startswith('{') and ('endpoint' in tok or 'keys' in tok):
            return True, 'تم استلام كائن Web Push Subscription بدلاً من رمز تسجيل FCM الأصلي للتطبيق.'
    return False, ''


class FCMProvider:
    _cached_access_token: Optional[str] = None
    _cached_token_expiry: float = 0.0
    _cached_project_id: Optional[str] = None

    @classmethod
    def _load_service_account_info(cls) -> Tuple[Optional[Dict[str, Any]], str]:
        """
        Loads Firebase Service Account JSON dictionary from settings or environment.
        Returns (service_account_dict, source_label).
        """
        raw_json = getattr(settings, 'FIREBASE_SERVICE_ACCOUNT_JSON', '') or os.getenv('FIREBASE_SERVICE_ACCOUNT_JSON', '')
        if raw_json and raw_json.strip():
            try:
                info = json.loads(raw_json.strip())
                if isinstance(info, dict) and info.get('private_key') and info.get('client_email'):
                    return info, 'env:FIREBASE_SERVICE_ACCOUNT_JSON'
            except Exception as exc:
                logger.error("[FCMProvider] Failed to parse FIREBASE_SERVICE_ACCOUNT_JSON: %s", type(exc).__name__)

        sa_path = (
            getattr(settings, 'FIREBASE_SERVICE_ACCOUNT_PATH', '')
            or os.getenv('FIREBASE_SERVICE_ACCOUNT_PATH', '')
            or os.getenv('GOOGLE_APPLICATION_CREDENTIALS', '')
        ).strip()
        if sa_path and os.path.isfile(sa_path):
            try:
                with open(sa_path, 'r', encoding='utf-8') as f:
                    info = json.load(f)
                if isinstance(info, dict) and info.get('private_key') and info.get('client_email'):
                    return info, f"file:{os.path.basename(sa_path)}"
            except Exception as exc:
                logger.error("[FCMProvider] Failed to load service account file: %s", type(exc).__name__)

        return None, 'unconfigured'

    @classmethod
    def _is_google_auth_available(cls) -> bool:
        try:
            from google.auth.transport.requests import Request as _GoogleAuthRequest  # noqa: F401
            from google.oauth2 import service_account as _service_account  # noqa: F401
            return True
        except Exception:
            return False

    @classmethod
    def validate_configuration(cls) -> Dict[str, Any]:
        """
        Validates Firebase service account credentials, file readability, project ID
        consistency, and google-auth dependency without ever exposing secret values.
        """
        errors: List[str] = []
        warnings: List[str] = []

        raw_json = (
            getattr(settings, 'FIREBASE_SERVICE_ACCOUNT_JSON', '')
            or os.getenv('FIREBASE_SERVICE_ACCOUNT_JSON', '')
        ).strip()
        sa_path = (
            getattr(settings, 'FIREBASE_SERVICE_ACCOUNT_PATH', '')
            or os.getenv('FIREBASE_SERVICE_ACCOUNT_PATH', '')
            or os.getenv('GOOGLE_APPLICATION_CREDENTIALS', '')
        ).strip()
        settings_project_id = (
            getattr(settings, 'FIREBASE_PROJECT_ID', '')
            or os.getenv('FIREBASE_PROJECT_ID', '')
        ).strip()

        path_exists = bool(sa_path and os.path.isfile(sa_path))
        path_readable = bool(path_exists and os.access(sa_path, os.R_OK))
        google_auth_ok = cls._is_google_auth_available()
        if not google_auth_ok:
            errors.append("Missing required dependency 'google-auth' for FCM HTTP v1 OAuth2 authentication.")

        info, source = cls._load_service_account_info()
        if info is None:
            if raw_json:
                errors.append("FIREBASE_SERVICE_ACCOUNT_JSON is set but invalid JSON or missing private_key/client_email.")
            elif sa_path:
                if not path_exists:
                    errors.append(
                        f"FIREBASE_SERVICE_ACCOUNT_PATH file does not exist (filename: {os.path.basename(sa_path)})."
                    )
                elif not path_readable:
                    errors.append(
                        f"FIREBASE_SERVICE_ACCOUNT_PATH file is not readable (filename: {os.path.basename(sa_path)})."
                    )
                else:
                    errors.append(
                        f"FIREBASE_SERVICE_ACCOUNT_PATH file is invalid JSON or missing private_key/client_email "
                        f"(filename: {os.path.basename(sa_path)})."
                    )
            else:
                errors.append(
                    "Firebase Service Account credentials are not configured "
                    "(set FIREBASE_SERVICE_ACCOUNT_PATH or FIREBASE_SERVICE_ACCOUNT_JSON)."
                )

        sa_project_id = (info.get('project_id', '') if isinstance(info, dict) else '').strip()
        project_id = sa_project_id or settings_project_id
        project_id_mismatch = bool(sa_project_id and settings_project_id and sa_project_id != settings_project_id)
        if project_id_mismatch:
            errors.append(
                f"Firebase project_id mismatch: settings has '{settings_project_id}' "
                f"but service account belongs to '{sa_project_id}'."
            )
        if not project_id:
            errors.append("FIREBASE_PROJECT_ID is not configured and missing from service account JSON.")

        configured = bool(
            info
            and project_id
            and info.get('private_key')
            and info.get('client_email')
            and google_auth_ok
            and not project_id_mismatch
        )
        return {
            'fcm_configured': configured,
            'firebase_project_id': project_id or None,
            'settings_project_id': settings_project_id or None,
            'service_account_project_id': sa_project_id or None,
            'project_id_mismatch': project_id_mismatch,
            'credentials_source': source,
            'service_account_path_configured': bool(sa_path),
            'service_account_file_exists': path_exists,
            'service_account_file_readable': path_readable,
            'google_auth_available': google_auth_ok,
            'channel_id': getattr(settings, 'FCM_DEFAULT_CHANNEL_ID', 'app_push_notifications_channel'),
            'errors': errors,
            'warnings': warnings,
        }

    @classmethod
    def get_config_status(cls) -> Dict[str, Any]:
        validation = cls.validate_configuration()
        return {
            'fcm_configured': validation['fcm_configured'],
            'firebase_project_id': validation['firebase_project_id'],
            'credentials_source': validation['credentials_source'],
            'channel_id': validation['channel_id'],
            'google_auth_available': validation['google_auth_available'],
            'project_id_mismatch': validation['project_id_mismatch'],
            'errors': validation['errors'],
        }

    @classmethod
    def is_configured(cls) -> bool:
        return bool(cls.get_config_status()['fcm_configured'])

    @classmethod
    def get_project_id(cls) -> str:
        return cls.get_config_status()['firebase_project_id'] or ''

    @classmethod
    def _get_access_token(cls, service_account_info: Dict[str, Any]) -> str:
        """
        Generates an OAuth2 Bearer access token for FCM HTTP v1 using the service account.
        Caches the token in memory until 5 minutes before expiration.
        """
        now = time.time()
        project_id = service_account_info.get('project_id', '')
        if (
            cls._cached_access_token
            and cls._cached_project_id == project_id
            and now < (cls._cached_token_expiry - 300)
        ):
            return cls._cached_access_token

        # Use the supported google-auth library exclusively (no broken PyJWT fallback)
        try:
            from google.auth.transport.requests import Request as GoogleAuthRequest
            from google.oauth2 import service_account
        except ImportError as exc:
            logger.error("[FCMProvider] google-auth dependency is not installed: %s", exc)
            raise FCMAuthError(
                'GOOGLE_AUTH_DEPENDENCY_MISSING',
                "google-auth is not installed in the Python environment.",
            ) from exc

        try:
            creds = service_account.Credentials.from_service_account_info(
                service_account_info,
                scopes=[FCM_SCOPE],
            )
            creds.refresh(GoogleAuthRequest())
            if not creds.token:
                raise FCMAuthError('FCM_OAUTH_ERROR', "Google OAuth2 returned an empty access token.")
            cls._cached_access_token = creds.token
            cls._cached_project_id = project_id
            cls._cached_token_expiry = creds.expiry.timestamp() if creds.expiry else (now + 3300)
            return creds.token
        except FCMAuthError:
            raise
        except Exception as exc:
            safe_detail = f"{type(exc).__name__}: {str(exc)[:250]}"
            logger.error("[FCMProvider] Google OAuth2 token refresh failed for project=%s: %s", project_id, safe_detail)
            raise FCMAuthError('FCM_OAUTH_ERROR', f"Google OAuth2 refresh failed ({safe_detail})") from exc

    @classmethod
    def build_fcm_v1_payload(
        cls,
        device_token: str,
        title: str,
        body: str,
        notification_id: str = '',
        event_type: str = 'system',
        route_key: str = '',
        object_type: str = '',
        object_id: str = '',
        target_url: str = '/notifications/',
        module: str = 'general',
        severity: str = 'info',
        extra_data: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Builds a canonical FCM HTTP v1 message payload with structured deep-link data.
        All values in `message.data` are strictly strings as required by FCM HTTP v1.
        """
        from .formatters import get_default_route_key

        clean_target = (target_url or '').strip() or '/notifications/'
        open_url = f"/notifications/{notification_id}/open/" if notification_id and str(notification_id).isdigit() else clean_target
        resolved_route_key = (route_key or '').strip() or get_default_route_key(event_type)
        channel_id = getattr(settings, 'FCM_DEFAULT_CHANNEL_ID', 'app_push_notifications_channel')

        data_dict: Dict[str, str] = {
            'notification_id': str(notification_id or ''),
            'title': str(title or ''),
            'body': str(body or ''),
            'type': str(event_type or 'system'),
            'event_code': str(event_type or 'system'),
            'module': str(module or 'general'),
            'severity': str(severity or 'info'),
            'route_key': str(resolved_route_key),
            'record_type': str(object_type or ''),
            'record_id': str(object_id or ''),
            'object_type': str(object_type or ''),
            'object_id': str(object_id or ''),
            'open_url': str(open_url),
            'target_url': str(clean_target),
            'action_url': str(clean_target),
        }
        if extra_data:
            for k, v in extra_data.items():
                if v is not None and k not in data_dict:
                    data_dict[str(k)] = str(v)

        return {
            'message': {
                'token': device_token,
                'notification': {
                    'title': str(title or ''),
                    'body': str(body or ''),
                },
                'data': data_dict,
                'android': {
                    'priority': 'high',
                    'notification': {
                        'channel_id': channel_id,
                        'sound': 'default',
                        'default_vibrate_timings': True,
                    },
                },
                'apns': {
                    'headers': {
                        'apns-priority': '10',
                    },
                    'payload': {
                        'aps': {
                            'alert': {
                                'title': str(title or ''),
                                'body': str(body or ''),
                            },
                            'sound': 'default',
                        },
                    },
                },
            },
        }

    @classmethod
    def _extract_fcm_error(cls, response: requests.Response) -> Tuple[str, str]:
        """Extracts canonical FCM v1 error code (e.g. UNREGISTERED) and message from HTTP error response."""
        try:
            body = response.json()
            err = body.get('error', {}) if isinstance(body, dict) else {}
            status_code_str = str(err.get('status') or f"HTTP_{response.status_code}")
            msg = str(err.get('message') or response.text[:300])
            for detail in err.get('details', []) or []:
                if isinstance(detail, dict) and detail.get('errorCode'):
                    status_code_str = str(detail['errorCode'])
                    break
            return status_code_str, msg
        except Exception:
            return f"HTTP_{response.status_code}", (response.text or '')[:300]

    @classmethod
    def _compute_backoff_seconds(cls, attempt_count: int) -> int:
        base = int(getattr(settings, 'PUSH_RETRY_BASE_SECONDS', 30))
        cap = int(getattr(settings, 'PUSH_RETRY_MAX_SECONDS', 3600))
        exponent = max(0, int(attempt_count) - 1)
        return min(cap, base * (2 ** exponent))

    @classmethod
    def _save_attempt(
        cls,
        *,
        attempt,
        notification_obj,
        device,
        final_target: str,
        status: str,
        now,
        provider_message_id: str = '',
        error_code: str = '',
        error_message: str = '',
        next_retry_at=None,
    ):
        from .models import PushDeliveryAttempt

        safe_target = (final_target or '')[:500]
        safe_msg_id = (provider_message_id or '')[:255]
        safe_err_code = (error_code or '')[:100]
        safe_err_msg = str(error_message or '')[:2000]

        if attempt is None:
            return PushDeliveryAttempt.objects.create(
                notification=notification_obj,
                device=device,
                recipient=device.user,
                provider=device.provider,
                status=status,
                target_url=safe_target,
                provider_message_id=safe_msg_id,
                error_code=safe_err_code,
                error_message=safe_err_msg,
                attempt_count=1,
                last_attempt_at=now,
                next_retry_at=next_retry_at,
                locked_at=None,
            )

        attempt.status = status
        attempt.target_url = safe_target
        attempt.provider_message_id = safe_msg_id
        attempt.error_code = safe_err_code
        attempt.error_message = safe_err_msg
        attempt.attempt_count = (attempt.attempt_count or 0) + 1
        attempt.last_attempt_at = now
        attempt.next_retry_at = next_retry_at
        attempt.locked_at = None
        if notification_obj is not None and not attempt.notification_id:
            attempt.notification = notification_obj
        attempt.save(update_fields=[
            'notification', 'status', 'target_url', 'provider_message_id',
            'error_code', 'error_message', 'attempt_count', 'last_attempt_at',
            'next_retry_at', 'locked_at', 'updated_at',
        ])
        return attempt

    @classmethod
    def send_to_device(
        cls,
        device,
        title: str,
        body: str,
        notification_obj=None,
        notification_id: str = '',
        event_type: str = 'system',
        route_key: str = '',
        object_type: str = '',
        object_id: str = '',
        target_url: str = '/notifications/',
        module: str = 'general',
        severity: str = 'info',
        extra_data: Optional[Dict[str, Any]] = None,
        attempt=None,
        timeout=(5, 10),
    ) -> Dict[str, Any]:
        """
        Dispatches a single notification to a registered NotificationDevice via FCM HTTP v1,
        updates device diagnostic timestamps, deactivates dead tokens, schedules exponential
        backoff retries on transient errors, and updates/creates a PushDeliveryAttempt row.
        """
        from datetime import timedelta

        now = timezone.now()
        notif_id_str = str(notification_id or (notification_obj.pk if notification_obj else '') or '')
        final_target = (target_url or (notification_obj.action_url if notification_obj else '') or '').strip()[:500]
        if not final_target:
            final_target = f"/notifications/{notif_id_str}/open/" if notif_id_str.isdigit() else '/notifications/'

        next_attempt_num = (attempt.attempt_count + 1) if attempt is not None else 1
        max_attempts = (attempt.max_attempts if attempt is not None else 5) or 5

        # 1. Validate token format before calling provider
        is_bad, bad_reason = is_Likely_webpush_or_invalid_native_token(device.device_token, device.platform)
        if is_bad:
            device.is_active = False
            device.last_push_attempt_at = now
            device.last_push_error = f"INVALID_TOKEN_FORMAT: {bad_reason}"[:1000]
            device.deactivated_reason = 'INVALID_TOKEN_FORMAT'
            device.failure_count = (device.failure_count or 0) + 1
            device.save(update_fields=[
                'is_active', 'last_push_attempt_at', 'last_push_error', 'deactivated_reason', 'failure_count'
            ])
            saved_attempt = cls._save_attempt(
                attempt=attempt,
                notification_obj=notification_obj,
                device=device,
                final_target=final_target,
                status='invalid_token',
                now=now,
                error_code='INVALID_TOKEN_FORMAT',
                error_message=bad_reason,
            )
            logger.warning(
                "[FCMProvider] Deactivated malformed token for user=%s device=%s token=%s reason=%s",
                device.user_id, device.id, device.masked_token, bad_reason,
            )
            return {
                'success': False,
                'status': 'invalid_token',
                'attempt_id': saved_attempt.id,
                'device_id': device.id,
                'masked_token': device.masked_token,
                'error_code': 'INVALID_TOKEN_FORMAT',
                'error_message': bad_reason,
                'retryable': False,
            }

        # 2. Check if server-side Firebase credentials exist & are valid
        sa_info, source = cls._load_service_account_info()
        project_id = (
            (sa_info.get('project_id') if sa_info else '')
            or getattr(settings, 'FIREBASE_PROJECT_ID', '')
            or os.getenv('FIREBASE_PROJECT_ID', '')
        ).strip()

        if not sa_info or not project_id:
            err_msg = (
                "FCM HTTP v1 credentials are not configured on the Django server. "
                "Set FIREBASE_SERVICE_ACCOUNT_PATH or FIREBASE_SERVICE_ACCOUNT_JSON in environment variables."
            )
            is_prod = bool(getattr(settings, 'IS_PRODUCTION', False))
            attempt_status = 'failed_permanent' if is_prod else 'skipped'
            device.last_push_attempt_at = now
            device.last_push_error = f"MISSING_FCM_CREDENTIALS: {err_msg}"[:1000]
            device.save(update_fields=['last_push_attempt_at', 'last_push_error'])
            saved_attempt = cls._save_attempt(
                attempt=attempt,
                notification_obj=notification_obj,
                device=device,
                final_target=final_target,
                status=attempt_status,
                now=now,
                error_code='MISSING_FCM_CREDENTIALS',
                error_message=err_msg,
            )
            log_fn = logger.error if is_prod else logger.warning
            log_fn(
                "[FCMProvider] Push %s (credentials missing) for user=%s device=%s token=%s",
                attempt_status, device.user_id, device.id, device.masked_token,
            )
            return {
                'success': False,
                'status': attempt_status,
                'attempt_id': saved_attempt.id,
                'device_id': device.id,
                'masked_token': device.masked_token,
                'error_code': 'MISSING_FCM_CREDENTIALS',
                'error_message': err_msg,
                'retryable': False,
            }

        # 3. Build payload & authenticate with Google OAuth2
        payload = cls.build_fcm_v1_payload(
            device_token=device.device_token,
            title=title,
            body=body,
            notification_id=notif_id_str,
            event_type=event_type,
            route_key=route_key or (getattr(notification_obj, 'route_key', '') if notification_obj else ''),
            object_type=object_type,
            object_id=object_id,
            target_url=final_target,
            module=module,
            severity=severity,
            extra_data=extra_data,
        )

        try:
            access_token = cls._get_access_token(sa_info)
        except FCMAuthError as auth_exc:
            device.last_push_attempt_at = now
            device.last_push_error = f"{auth_exc.error_code}: {auth_exc.message}"[:1000]
            device.failure_count = (device.failure_count or 0) + 1
            device.save(update_fields=['last_push_attempt_at', 'last_push_error', 'failure_count'])
            saved_attempt = cls._save_attempt(
                attempt=attempt,
                notification_obj=notification_obj,
                device=device,
                final_target=final_target,
                status='failed_permanent',
                now=now,
                error_code=auth_exc.error_code,
                error_message=auth_exc.message,
            )
            return {
                'success': False,
                'status': 'failed_permanent',
                'attempt_id': saved_attempt.id,
                'device_id': device.id,
                'masked_token': device.masked_token,
                'error_code': auth_exc.error_code,
                'error_message': auth_exc.message,
                'retryable': False,
            }

        try:
            endpoint = f"https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
            logger.info(
                "[FCMProvider] Sending FCM v1 push: project=%s user=%s device=%s token=%s type=%s target_url=%s",
                project_id, device.user_id, device.id, device.masked_token, event_type, final_target,
            )
            resp = requests.post(
                endpoint,
                headers={
                    'Authorization': f"Bearer {access_token}",
                    'Content-Type': 'application/json; charset=UTF-8',
                },
                json=payload,
                timeout=timeout,
            )

            if 200 <= resp.status_code < 300:
                resp_data = resp.json() if resp.content else {}
                msg_id = str(resp_data.get('name') or '')[:255]
                device.last_push_attempt_at = now
                device.last_push_success_at = now
                device.last_push_error = ''
                device.failure_count = 0
                device.save(update_fields=[
                    'last_push_attempt_at', 'last_push_success_at', 'last_push_error', 'failure_count'
                ])
                saved_attempt = cls._save_attempt(
                    attempt=attempt,
                    notification_obj=notification_obj,
                    device=device,
                    final_target=final_target,
                    status='sent',
                    now=now,
                    provider_message_id=msg_id,
                )
                logger.info(
                    "[FCMProvider] Push accepted by FCM: user=%s device=%s token=%s message_id=%s",
                    device.user_id, device.id, device.masked_token, msg_id,
                )
                return {
                    'success': True,
                    'status': 'sent',
                    'attempt_id': saved_attempt.id,
                    'device_id': device.id,
                    'masked_token': device.masked_token,
                    'provider_message_id': msg_id,
                    'target_url': final_target,
                    'retryable': False,
                }

            # Handle FCM rejection / error
            err_code, err_msg = cls._extract_fcm_error(resp)
            err_code_clean = (err_code or f"HTTP_{resp.status_code}")[:100]
            is_permanent_token = (
                err_code_clean in PERMANENT_TOKEN_ERROR_CODES
                or resp.status_code == 404
                or 'not a valid fcm registration token' in err_msg.lower()
                or 'requested entity was not found' in err_msg.lower()
            )
            is_retryable = (
                not is_permanent_token
                and (
                    resp.status_code in RETRYABLE_HTTP_STATUS_CODES
                    or err_code_clean in RETRYABLE_FCM_ERROR_CODES
                )
            )

            next_retry_at = None
            if is_permanent_token:
                attempt_status = 'invalid_token'
            elif is_retryable:
                if next_attempt_num < max_attempts:
                    attempt_status = 'retrying'
                    next_retry_at = now + timedelta(seconds=cls._compute_backoff_seconds(next_attempt_num))
                else:
                    attempt_status = 'dead_letter'
            else:
                attempt_status = 'failed_permanent'

            device.last_push_attempt_at = now
            device.last_push_error = f"{err_code_clean}: {err_msg}"[:1000]
            device.failure_count = (device.failure_count or 0) + 1
            update_fields = ['last_push_attempt_at', 'last_push_error', 'failure_count']
            if is_permanent_token:
                device.is_active = False
                device.deactivated_reason = err_code_clean[:150]
                update_fields.extend(['is_active', 'deactivated_reason'])
            device.save(update_fields=update_fields)

            saved_attempt = cls._save_attempt(
                attempt=attempt,
                notification_obj=notification_obj,
                device=device,
                final_target=final_target,
                status=attempt_status,
                now=now,
                error_code=err_code_clean,
                error_message=err_msg,
                next_retry_at=next_retry_at,
            )
            logger.warning(
                "[FCMProvider] Push rejected by FCM: user=%s device=%s token=%s code=%s status=%s deactivated=%s msg=%s",
                device.user_id, device.id, device.masked_token, err_code_clean, attempt_status, is_permanent_token, err_msg,
            )
            return {
                'success': False,
                'status': attempt_status,
                'attempt_id': saved_attempt.id,
                'device_id': device.id,
                'masked_token': device.masked_token,
                'error_code': err_code_clean,
                'error_message': err_msg,
                'deactivated': is_permanent_token,
                'retryable': attempt_status == 'retrying',
                'next_retry_at': next_retry_at.isoformat() if next_retry_at else None,
            }

        except (requests.Timeout, requests.ConnectionError) as net_exc:
            err_code_clean = 'NETWORK_TIMEOUT' if isinstance(net_exc, requests.Timeout) else 'CONNECTION_ERROR'
            err_msg = f"{type(net_exc).__name__}: {str(net_exc)[:300]}"
            if next_attempt_num < max_attempts:
                attempt_status = 'retrying'
                next_retry_at = now + timedelta(seconds=cls._compute_backoff_seconds(next_attempt_num))
            else:
                attempt_status = 'dead_letter'
                next_retry_at = None

            device.last_push_attempt_at = now
            device.last_push_error = f"{err_code_clean}: {err_msg}"[:1000]
            device.failure_count = (device.failure_count or 0) + 1
            device.save(update_fields=['last_push_attempt_at', 'last_push_error', 'failure_count'])
            saved_attempt = cls._save_attempt(
                attempt=attempt,
                notification_obj=notification_obj,
                device=device,
                final_target=final_target,
                status=attempt_status,
                now=now,
                error_code=err_code_clean,
                error_message=err_msg,
                next_retry_at=next_retry_at,
            )
            logger.warning(
                "[FCMProvider] Transient network failure (%s) for user=%s device=%s token=%s status=%s: %s",
                err_code_clean, device.user_id, device.id, device.masked_token, attempt_status, err_msg,
            )
            return {
                'success': False,
                'status': attempt_status,
                'attempt_id': saved_attempt.id,
                'device_id': device.id,
                'masked_token': device.masked_token,
                'error_code': err_code_clean,
                'error_message': err_msg,
                'retryable': attempt_status == 'retrying',
                'next_retry_at': next_retry_at.isoformat() if next_retry_at else None,
            }

        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {str(exc)[:300]}"
            device.last_push_attempt_at = now
            device.last_push_error = err_msg[:1000]
            device.failure_count = (device.failure_count or 0) + 1
            device.save(update_fields=['last_push_attempt_at', 'last_push_error', 'failure_count'])
            saved_attempt = cls._save_attempt(
                attempt=attempt,
                notification_obj=notification_obj,
                device=device,
                final_target=final_target,
                status='failed',
                now=now,
                error_code='TRANSPORT_ERROR',
                error_message=err_msg,
            )
            logger.error(
                "[FCMProvider] Unexpected transport exception for user=%s device=%s token=%s: %s",
                device.user_id, device.id, device.masked_token, err_msg,
            )
            return {
                'success': False,
                'status': 'failed',
                'attempt_id': saved_attempt.id,
                'device_id': device.id,
                'masked_token': device.masked_token,
                'error_code': 'TRANSPORT_ERROR',
                'error_message': err_msg,
                'retryable': False,
            }

    @classmethod
    def dispatch_queued_attempt(cls, attempt, timeout=(5, 12)) -> Dict[str, Any]:
        """Re-dispatches a queued PushDeliveryAttempt using its payload_snapshot or linked Notification."""
        device = attempt.device
        if not device or not device.is_active:
            now = timezone.now()
            cls._save_attempt(
                attempt=attempt,
                notification_obj=attempt.notification,
                device=device,
                final_target=attempt.target_url,
                status='invalid_token',
                now=now,
                error_code='DEVICE_INACTIVE',
                error_message='Device was deactivated before retry delivery.',
            )
            return {'success': False, 'status': 'invalid_token', 'attempt_id': attempt.id}

        snap = attempt.payload_snapshot if isinstance(attempt.payload_snapshot, dict) else {}
        notif = attempt.notification
        title = snap.get('title') or (notif.title if notif else 'إشعار جديد')
        body = snap.get('body') or (notif.body if notif else '')
        notif_id = snap.get('notification_id') or (str(notif.pk) if notif else '')
        event_type = snap.get('event_type') or (notif.event_code if notif else 'system')
        route_key = snap.get('route_key') or (notif.route_key if notif else '')
        object_type = snap.get('object_type') or (notif.target_model if notif else '')
        object_id = snap.get('object_id') or (str(notif.target_object_id or '') if notif else '')
        target_url = snap.get('target_url') or attempt.target_url or '/notifications/'
        module = snap.get('module') or (notif.module if notif else 'general')
        severity = snap.get('severity') or (notif.severity if notif else 'info')
        extra_data = snap.get('extra_data') if isinstance(snap.get('extra_data'), dict) else None

        return cls.send_to_device(
            device=device,
            title=title,
            body=body,
            notification_obj=notif,
            notification_id=notif_id,
            event_type=event_type,
            route_key=route_key,
            object_type=object_type,
            object_id=object_id,
            target_url=target_url,
            module=module,
            severity=severity,
            extra_data=extra_data,
            attempt=attempt,
            timeout=timeout,
        )

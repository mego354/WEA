"""
Pluggable Notification Delivery Channels.
- InAppDatabaseChannel: Active primary channel (persists Notification rows in DB and guarantees
  hydrated .pk on both MySQL and SQLite before push dispatch).
- ExternalPushChannelAdapter: DB-backed queueable FCM HTTP v1 push delivery channel with
  idempotency, bounded fast-path dispatch, and automatic retry scheduling via `process_push_queue`.
"""

import logging
from typing import Dict, List

from django.conf import settings
from django.db import connection, transaction

from .fcm_provider import FCMProvider

logger = logging.getLogger(__name__)


class BaseNotificationChannel:
    channel_name: str = 'base'
    is_enabled: bool = False

    def deliver(self, notifications: List) -> int:
        raise NotImplementedError


class InAppDatabaseChannel(BaseNotificationChannel):
    channel_name = 'in_app_db'
    is_enabled = True

    def deliver(self, notifications: List) -> int:
        from .models import Notification
        if not notifications:
            return 0
        # MySQL (and older SQLite < 3.35) does not support INSERT ... RETURNING, so bulk_create()
        # leaves notif.pk = None. Hydrate primary keys inside a single atomic block so downstream
        # push channels always receive valid Notification.pk for /notifications/<pk>/open/ & FKs.
        if connection.features.can_return_rows_from_bulk_insert:
            created = Notification.objects.bulk_create(notifications, batch_size=200)
            return len(created)

        with transaction.atomic():
            for notif in notifications:
                notif.save(force_insert=True)
        return len(notifications)


class ExternalPushChannelAdapter(BaseNotificationChannel):
    """
    Capacitor FCM HTTP v1 native push delivery channel.
    1. Persists a PushDeliveryAttempt queue row (status='pending') per (notification, active_device)
       with an idempotency key so committed notifications are never silently lost.
    2. Performs a bounded fast-path delivery attempt (short timeout, capped per WSGI request) so
       user-facing HTTP requests stay responsive; any transient failure or overflow remains
       queued for `python manage.py process_push_queue` with exponential backoff.
    """
    channel_name = 'external_push'
    is_enabled = True

    def deliver(self, notifications: List) -> int:
        from .models import NotificationDevice, PushDeliveryAttempt

        if not notifications:
            return 0

        recipient_ids = list({n.recipient_id for n in notifications if getattr(n, 'recipient_id', None)})
        if not recipient_ids:
            return 0

        active_devices = list(
            NotificationDevice.objects.filter(
                user_id__in=recipient_ids,
                is_active=True,
                platform__in=('android', 'ios'),
            ).select_related('user')
        )
        if not active_devices:
            return 0

        devices_by_user: Dict[int, List[NotificationDevice]] = {}
        for dev in active_devices:
            devices_by_user.setdefault(dev.user_id, []).append(dev)

        fast_path_limit = int(getattr(settings, 'PUSH_SYNC_FAST_PATH_MAX_DEVICES', 5))
        fast_path_timeout = (3, 5)
        pushed_count = 0
        attempted_sync = 0
        seen_dispatches = set()

        # Pre-compute existing idempotency keys in 1 batch query (avoids N .exists() calls)
        candidate_idem_keys = set()
        for notif in notifications:
            nid = str(notif.pk or '')
            if not nid:
                continue
            for dev in devices_by_user.get(notif.recipient_id) or ():
                candidate_idem_keys.add(f"push:{nid}:dev:{dev.id}"[:180])
        existing_idem_keys = (
            set(
                PushDeliveryAttempt.objects.filter(
                    idempotency_key__in=candidate_idem_keys
                ).values_list('idempotency_key', flat=True)
            )
            if candidate_idem_keys
            else set()
        )

        for notif in notifications:
            user_devices = devices_by_user.get(notif.recipient_id)
            if not user_devices:
                continue

            notif_id_str = str(notif.pk or '')
            target_url = (notif.action_url or '').strip()[:500]
            if not target_url:
                target_url = f"/notifications/{notif_id_str}/open/" if notif_id_str else '/notifications/'

            payload_snapshot = {
                'title': (notif.title or '')[:200],
                'body': (notif.body or '')[:2000],
                'notification_id': notif_id_str,
                'event_type': (notif.event_code or 'system')[:100],
                'route_key': (notif.route_key or '')[:80],
                'object_type': (notif.target_model or '')[:80],
                'object_id': str(notif.target_object_id or ''),
                'target_url': target_url,
                'module': (notif.module or 'general')[:40],
                'severity': (notif.severity or 'info')[:20],
                'extra_data': notif.metadata if isinstance(notif.metadata, dict) else {},
            }

            for device in user_devices:
                dispatch_key = (device.id, notif.dedupe_key or notif_id_str or notif.title)
                if dispatch_key in seen_dispatches:
                    continue
                seen_dispatches.add(dispatch_key)

                idem_key = f"push:{notif_id_str or notif.dedupe_key}:dev:{device.id}"[:180]
                if notif_id_str and idem_key in existing_idem_keys:
                    continue
                existing_idem_keys.add(idem_key)

                attempt = PushDeliveryAttempt.objects.create(
                    notification=notif if notif.pk else None,
                    device=device,
                    recipient=device.user,
                    provider=device.provider,
                    status='pending',
                    target_url=target_url,
                    idempotency_key=idem_key,
                    payload_snapshot=payload_snapshot,
                )

                if attempted_sync < fast_path_limit:
                    attempted_sync += 1
                    result = FCMProvider.send_to_device(
                        device=device,
                        title=notif.title,
                        body=notif.body,
                        notification_obj=notif if notif.pk else None,
                        notification_id=notif_id_str,
                        event_type=notif.event_code,
                        route_key=notif.route_key or '',
                        object_type=notif.target_model or '',
                        object_id=str(notif.target_object_id or ''),
                        target_url=target_url,
                        module=notif.module or 'general',
                        severity=notif.severity or 'info',
                        extra_data=notif.metadata if isinstance(notif.metadata, dict) else None,
                        attempt=attempt,
                        timeout=fast_path_timeout,
                    )
                    if result.get('success'):
                        pushed_count += 1

        return pushed_count


ACTIVE_CHANNELS: List[BaseNotificationChannel] = [
    InAppDatabaseChannel(),
    ExternalPushChannelAdapter(),
]

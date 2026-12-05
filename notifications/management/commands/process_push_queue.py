"""
Process queued & retrying FCM push delivery attempts safely.
Compatible with both PythonAnywhere Scheduled Tasks (one-shot default) and Always-On Tasks (--loop).
Uses database-safe locking (`select_for_update(skip_locked=True)` when supported, safe fallback otherwise).
"""

import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from notifications.fcm_provider import FCMProvider
from notifications.models import PushDeliveryAttempt


class Command(BaseCommand):
    help = "Process pending and retrying PushDeliveryAttempt records with safe locking and exponential backoff."

    def add_arguments(self, parser):
        parser.add_argument('--batch-size', type=int, default=50, help='Maximum attempts to claim per batch.')
        parser.add_argument('--lock-timeout-seconds', type=int, default=300, help='Reclaim locks older than N seconds.')
        parser.add_argument('--loop', action='store_true', help='Run continuously (for Always-On Task deployment).')
        parser.add_argument('--sleep', type=int, default=15, help='Seconds to sleep between iterations in --loop mode.')
        parser.add_argument('--max-iterations', type=int, default=0, help='Optional iteration cap for --loop mode (0=unlimited).')

    def _claim_batch(self, batch_size: int, lock_timeout_seconds: int):
        now = timezone.now()
        stale_lock_cutoff = now - timedelta(seconds=max(30, lock_timeout_seconds))

        eligible_q = (
            Q(status__in=('pending', 'retrying'))
            & (Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now))
            & (Q(locked_at__isnull=True) | Q(locked_at__lt=stale_lock_cutoff))
        )

        with transaction.atomic():
            qs = PushDeliveryAttempt.objects.filter(eligible_q).order_by('next_retry_at', 'id')
            if connection.features.has_select_for_update:
                if connection.features.has_select_for_update_skip_locked:
                    qs = qs.select_for_update(skip_locked=True)
                else:
                    qs = qs.select_for_update()
            ids = list(qs.values_list('id', flat=True)[:batch_size])
            if not ids:
                return []
            PushDeliveryAttempt.objects.filter(pk__in=ids).update(locked_at=now)
            return ids

    def _process_once(self, batch_size: int, lock_timeout_seconds: int) -> dict:
        ids = self._claim_batch(batch_size, lock_timeout_seconds)
        stats = {'claimed': len(ids), 'sent': 0, 'retrying': 0, 'dead_letter': 0, 'invalid_token': 0, 'failed': 0}
        if not ids:
            return stats

        attempts = (
            PushDeliveryAttempt.objects.filter(pk__in=ids)
            .select_related('device', 'device__user', 'notification')
            .order_by('id')
        )
        for attempt in attempts:
            try:
                res = FCMProvider.dispatch_queued_attempt(attempt)
                st = res.get('status', 'failed')
                if st == 'sent':
                    stats['sent'] += 1
                elif st == 'retrying':
                    stats['retrying'] += 1
                elif st == 'dead_letter':
                    stats['dead_letter'] += 1
                elif st == 'invalid_token':
                    stats['invalid_token'] += 1
                else:
                    stats['failed'] += 1
            except Exception as exc:
                # Guarantee lock release even on unexpected error
                PushDeliveryAttempt.objects.filter(pk=attempt.pk).update(
                    locked_at=None,
                    error_code='WORKER_EXCEPTION',
                    error_message=f"{type(exc).__name__}: {str(exc)[:300]}",
                )
                stats['failed'] += 1
        return stats

    def handle(self, *args, **options):
        batch_size = max(1, int(options['batch_size']))
        lock_timeout = max(30, int(options['lock_timeout_seconds']))
        loop_mode = bool(options['loop'])
        sleep_s = max(1, int(options['sleep']))
        max_iter = max(0, int(options['max_iterations']))

        iteration = 0
        while True:
            iteration += 1
            stats = self._process_once(batch_size, lock_timeout)
            self.stdout.write(
                f"process_push_queue: claimed={stats['claimed']} sent={stats['sent']} "
                f"retrying={stats['retrying']} invalid_token={stats['invalid_token']} "
                f"dead_letter={stats['dead_letter']} failed={stats['failed']}"
            )
            if not loop_mode:
                break
            if max_iter and iteration >= max_iter:
                break
            time.sleep(sleep_s)

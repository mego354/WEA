from django.core.management.base import BaseCommand
from notifications.services import NotificationService


class Command(BaseCommand):
    help = (
        "Prunes notifications and terminal PushDeliveryAttempt records older than N days "
        "(default: 90 days retention policy). Preserves pending/retrying/locked push attempts."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--days',
            type=int,
            default=90,
            help='Retention window in days for notifications (default: 90).',
        )
        parser.add_argument(
            '--push-days',
            type=int,
            default=None,
            help='Optional separate retention window in days for terminal push delivery attempts (defaults to --days).',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Report how many notifications and terminal push attempts would be pruned without deleting.',
        )

    def handle(self, *args, **options):
        result = NotificationService.prune_retention_data(
            days=options['days'],
            push_days=options['push_days'],
            dry_run=bool(options['dry_run']),
        )
        verb = "[DRY-RUN] Would prune" if result['dry_run'] else "Pruned"
        self.stdout.write(
            self.style.SUCCESS(
                f"{verb} {result['notifications']} notifications (> {result['days']}d) and "
                f"{result['push_attempts']} terminal push delivery attempts (> {result['push_days']}d)."
            )
        )

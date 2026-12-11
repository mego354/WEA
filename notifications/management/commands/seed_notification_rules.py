import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from notifications.services import NotificationService


class Command(BaseCommand):
    help = "Safely seeds missing RoleNotificationRule rows for all active roles across all registered notification events."

    def add_arguments(self, parser):
        parser.add_argument('--overwrite', action='store_true', help='Overwrite existing rule settings with defaults.')
        parser.add_argument(
            '--confirm-overwrite',
            action='store_true',
            help='Required with --overwrite in production to confirm resetting customized notification rules.',
        )

    def handle(self, *args, **options):
        is_prod = (
            getattr(settings, 'DJANGO_ENV', '') == 'production'
            or os.environ.get('DJANGO_ENV', '').strip().lower() == 'production'
        )
        if options['overwrite'] and is_prod and not options.get('confirm_overwrite'):
            raise CommandError(
                "SAFETY BLOCK: `seed_notification_rules --overwrite` resets all customized RoleNotificationRule "
                "settings in production. Run without `--overwrite` to add only missing rules safely, or pass "
                "`--overwrite --confirm-overwrite` if a full reset is genuinely intended."
            )
        count = NotificationService.seed_default_rules(overwrite=options['overwrite'])
        self.stdout.write(self.style.SUCCESS(f"Seeded {count} RoleNotificationRule records."))

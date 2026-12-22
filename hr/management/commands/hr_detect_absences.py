"""
Idempotent daily automatic absence detection management command.
Defaults to safe READ-ONLY dry-run; pass `--apply` to create absent AttendanceRecords
and trigger configured automatic absence penalties.
"""

from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from hr.attendance_service import AttendanceService


class Command(BaseCommand):
    help = (
        "Idempotently detects and optionally marks absent employees for a target date or date range "
        "(dry-run by default; pass --apply to write records)."
    )

    def add_arguments(self, parser):
        parser.add_argument('--date', dest='target_date', default='', help='Target date YYYY-MM-DD (default: yesterday).')
        parser.add_argument('--from', dest='from_date', default='', help='Range start date YYYY-MM-DD.')
        parser.add_argument('--to', dest='to_date', default='', help='Range end date YYYY-MM-DD.')
        parser.add_argument('--apply', action='store_true', help='Actually create absent records (default is read-only dry-run).')
        parser.add_argument('--force', action='store_true', help='Run even if HRSettings.auto_absence_detection_enabled is False.')

    def handle(self, *args, **options):
        today = timezone.localdate()
        if options['from_date'] or options['to_date']:
            if not (options['from_date'] and options['to_date']):
                raise CommandError('Both --from and --to are required for range mode.')
            d_from = date.fromisoformat(options['from_date'])
            d_to = date.fromisoformat(options['to_date'])
            if d_to < d_from:
                raise CommandError('--to must be >= --from.')
        elif options['target_date']:
            d_from = d_to = date.fromisoformat(options['target_date'])
        else:
            d_from = d_to = today - timedelta(days=1)

        dry_run = not options['apply']
        total_created = 0
        total_skipped = 0
        curr = d_from
        while curr <= d_to:
            res = AttendanceService.detect_absences_for_date(
                target_date=curr,
                actor=None,
                dry_run=dry_run,
                force=options['force'],
            )
            if not res.get('enabled', True):
                self.stdout.write(self.style.WARNING(f"[{curr}] Skipped: {res.get('message')}"))
                return
            total_created += res['created_count']
            total_skipped += res['skipped_count']
            self.stdout.write(
                f"[{curr}] {'DRY-RUN' if dry_run else 'APPLIED'}: "
                f"absences={res['created_count']}, skipped={res['skipped_count']}"
            )
            curr += timedelta(days=1)

        mode_lbl = 'DRY-RUN COMPLETE (0 records modified)' if dry_run else 'APPLIED COMPLETE'
        self.stdout.write(
            self.style.SUCCESS(f"{mode_lbl}: total_absences={total_created}, total_skipped={total_skipped}.")
        )

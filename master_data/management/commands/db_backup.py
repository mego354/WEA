import json
from django.core.management.base import BaseCommand, CommandError
from master_data.db_ops.backup import run_logged_backup


class Command(BaseCommand):
    help = "Create a consistent, verified backup of the active database (MySQL or SQLite)."

    def add_arguments(self, parser):
        parser.add_argument('--label', default='manual', help='Short backup label (e.g. daily, pre-deploy, manual).')
        parser.add_argument('--output-dir', default=None, help='Override backup output directory.')
        parser.add_argument('--json', action='store_true', dest='as_json', help='Output JSON result.')

    def handle(self, *args, **options):
        label = options['label']
        trigger = 'scheduled' if str(label).strip().lower() in ('daily', 'scheduled', 'weekly', 'monthly') else 'cli'
        try:
            res = run_logged_backup(
                label=label,
                trigger_type=trigger,
                output_dir=options['output_dir'],
            )
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        if options['as_json']:
            self.stdout.write(json.dumps(res, indent=2))
            return

        size_mb = res['size_bytes'] / (1024 * 1024)
        self.stdout.write(self.style.SUCCESS(f"Backup created and verified: {res['path']}"))
        self.stdout.write(f"  Engine : {res['vendor']}")
        self.stdout.write(f"  Size   : {size_mb:.2f} MB ({res['size_bytes']} bytes)")
        self.stdout.write(f"  SHA256 : {res['sha256']}")

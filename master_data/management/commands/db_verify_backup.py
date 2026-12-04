import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from master_data.db_ops.backup import list_backups, verify_backup


class Command(BaseCommand):
    help = "Verify backup integrity (existence, size, gzip/SQLite PRAGMA, SHA-256, completion marker)."

    def add_arguments(self, parser):
        parser.add_argument('backup_path', nargs='?', default=None, help='Path to backup file (or omit with --latest).')
        parser.add_argument('--latest', action='store_true', help='Verify the most recent backup in backup_dir.')
        parser.add_argument('--dir', dest='backup_dir', default=None, help='Override backup directory when using --latest.')
        parser.add_argument('--json', action='store_true', dest='as_json')

    def handle(self, *args, **options):
        target = options['backup_path']
        if options['latest']:
            items = list_backups(options['backup_dir'])
            if not items:
                raise CommandError("No backups found to verify.")
            target = str(items[0].path)
        if not target:
            raise CommandError("Provide a backup_path or pass --latest.")

        res = verify_backup(Path(target))
        if options['as_json']:
            self.stdout.write(json.dumps(res, indent=2))
        else:
            if res['ok']:
                self.stdout.write(self.style.SUCCESS(f"VERIFIED OK: {target}"))
                for k, v in res['details'].items():
                    self.stdout.write(f"  {k}: {v}")
            else:
                self.stderr.write(self.style.ERROR(f"VERIFICATION FAILED: {target}"))
                for err in res['errors']:
                    self.stderr.write(f"  - {err}")

        if not res['ok']:
            raise CommandError("Backup verification failed.")

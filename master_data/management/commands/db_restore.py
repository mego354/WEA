from pathlib import Path
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from master_data.db_ops.backup import restore_local_backup
from master_data.db_ops.safety import assert_local_only_target


class Command(BaseCommand):
    help = "Restore a verified backup into the LOCAL database only (hard-blocked in production)."

    def add_arguments(self, parser):
        parser.add_argument('backup_path', help='Path to verified .sql.gz or .sqlite3 backup file.')
        parser.add_argument('--target-db', default=None, help='Optional local MySQL DB name or SQLite file override.')
        parser.add_argument('--confirm', default='', help='Required confirmation: exact target database name.')
        parser.add_argument('--skip-pre-backup', action='store_true', help='Skip pre-restore safety backup.')

    def handle(self, *args, **options):
        try:
            target_info = assert_local_only_target('db_restore')
        except RuntimeError as exc:
            raise CommandError(str(exc)) from exc

        expected_name = options['target_db'] or Path(str(settings.DATABASES['default']['NAME'])).name
        if options['confirm'] != expected_name:
            raise CommandError(
                f"Destructive local restore requires explicit confirmation: pass --confirm {expected_name}"
            )

        try:
            res = restore_local_backup(
                options['backup_path'],
                target_db_override=options['target_db'],
                skip_pre_backup=options['skip_pre_backup'],
            )
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(self.style.SUCCESS(f"Restore completed into {res['target_database']} ({res['target_host']})."))
        if res.get('pre_restore_backup'):
            self.stdout.write(f"  Pre-restore backup saved at: {res['pre_restore_backup']}")

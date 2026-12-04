import json
from pathlib import Path
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from master_data.db_ops.transfer import transfer_mysql_to_sqlite, transfer_sqlite_to_mysql


class Command(BaseCommand):
    help = "Bidirectional, verified data transfer between SQLite and MySQL (defaults to --dry-run)."

    def add_arguments(self, parser):
        parser.add_argument('--from', dest='src_engine', required=True, choices=['sqlite', 'mysql'])
        parser.add_argument('--to', dest='dst_engine', required=True, choices=['sqlite', 'mysql'])
        parser.add_argument('--sqlite-path', default=str(settings.BASE_DIR / 'db.sqlite3'), help='Path to SQLite file (source or target).')
        parser.add_argument('--mysql-host', default=None)
        parser.add_argument('--mysql-port', type=int, default=None)
        parser.add_argument('--mysql-db', default=None)
        parser.add_argument('--mysql-user', default=None)
        parser.add_argument('--apply', action='store_true', help='Execute transfer (omit for safe --dry-run preview).')
        parser.add_argument('--overwrite-target', action='store_true', help='Allow replacing an existing populated destination (creates backup first).')
        parser.add_argument('--confirm', default='', help='Required when overwriting: exact target DB name or SQLite filename.')
        parser.add_argument('--allow-production-target', action='store_true', help='Explicitly permit writing into a remote/production MySQL host.')
        parser.add_argument('--batch-size', type=int, default=2000)

    def handle(self, *args, **options):
        src = options['src_engine']
        dst = options['dst_engine']
        if src == dst:
            raise CommandError("--from and --to must be different engines (sqlite vs mysql).")

        dry_run = not options['apply']
        mysql_overrides = {}
        if options['mysql_host']:
            mysql_overrides['host'] = options['mysql_host']
        if options['mysql_port']:
            mysql_overrides['port'] = options['mysql_port']
        if options['mysql_db']:
            mysql_overrides['name'] = options['mysql_db']
        if options['mysql_user']:
            mysql_overrides['user'] = options['mysql_user']

        if options['overwrite_target'] and not dry_run:
            if dst == 'mysql':
                expected = options['mysql_db'] or settings.DATABASES['default'].get('NAME', '')
            else:
                expected = Path(options['sqlite_path']).name
            if options['confirm'] != str(expected):
                raise CommandError(
                    f"Confirmation required for --overwrite-target: pass --confirm {expected}"
                )

        try:
            if src == 'sqlite' and dst == 'mysql':
                res = transfer_sqlite_to_mysql(
                    options['sqlite_path'],
                    mysql_overrides=mysql_overrides or None,
                    dry_run=dry_run,
                    overwrite_target=options['overwrite_target'],
                    allow_production_target=options['allow_production_target'],
                    batch_size=options['batch_size'],
                    progress_cb=lambda msg: self.stdout.write(f"  {msg}"),
                )
            else:
                res = transfer_mysql_to_sqlite(
                    options['sqlite_path'],
                    mysql_overrides=mysql_overrides or None,
                    dry_run=dry_run,
                    overwrite_target=options['overwrite_target'],
                    batch_size=options['batch_size'],
                    progress_cb=lambda msg: self.stdout.write(f"  {msg}"),
                )
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(json.dumps(res, indent=2))
        if dry_run:
            self.stdout.write(self.style.WARNING("Dry-run preview complete. Re-run with --apply to execute transfer."))
        elif res.get('verified'):
            self.stdout.write(self.style.SUCCESS("TRANSFER COMPLETE & 100% ROW-COUNT VERIFIED."))
        else:
            raise CommandError("Transfer completed with verification mismatches! Inspect JSON output above.")

import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from master_data.db_ops.safety import collect_db_snapshot, get_db_status_dict, save_snapshot_json


class Command(BaseCommand):
    help = "Verify DB health, charset/sql_mode, migration state, and ERP row/financial totals."

    def add_arguments(self, parser):
        parser.add_argument('--save-snapshot', default=None, help='Save JSON snapshot to this file path.')
        parser.add_argument('--json', action='store_true', dest='as_json')

    def handle(self, *args, **options):
        issues = []
        status = get_db_status_dict()
        if not status['connected']:
            issues.append("Database connection failed.")

        if status['vendor'] == 'mysql':
            if 'utf8mb4' not in status['charset'].lower():
                issues.append(f"MySQL database charset is {status['charset']!r} (expected utf8mb4).")
            if 'strict_trans_tables' not in status['sql_mode'].lower():
                issues.append(f"MySQL sql_mode missing STRICT_TRANS_TABLES: {status['sql_mode']!r}.")
        elif status['vendor'] == 'sqlite':
            with connection.cursor() as cur:
                res = cur.execute("PRAGMA integrity_check").fetchall()
                if res != [('ok',)]:
                    issues.append(f"SQLite PRAGMA integrity_check failed: {res}")

        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if pending:
            issues.append(f"{len(pending)} pending unapplied migration(s) detected.")

        snapshot = collect_db_snapshot()
        if options['save_snapshot']:
            save_snapshot_json(snapshot, Path(options['save_snapshot']))

        result = {
            'ok': len(issues) == 0,
            'issues': issues,
            'pending_migrations': len(pending),
            'status': status,
            'snapshot': {
                'table_count': snapshot['table_count'],
                'total_rows': snapshot['total_rows'],
                'erp_totals': snapshot['erp_totals'],
            },
        }

        if options['as_json']:
            self.stdout.write(json.dumps(result, indent=2))
        else:
            self.stdout.write(self.style.MIGRATE_HEADING(f"DB Health Check [{status['django_env'].upper()} / {status['vendor']}]"))
            self.stdout.write(f"  Database      : {status['database']} ({status['server_version']})")
            self.stdout.write(f"  Tables / Rows : {snapshot['table_count']} tables / {snapshot['total_rows']:,} rows")
            self.stdout.write(f"  Pending Migs  : {len(pending)}")
            self.stdout.write("  ERP Totals    :")
            for k, v in snapshot['erp_totals'].items():
                self.stdout.write(f"    - {k:28s}: {v}")
            if issues:
                for i in issues:
                    self.stderr.write(self.style.ERROR(f"  ISSUE: {i}"))
            else:
                self.stdout.write(self.style.SUCCESS("  DB CHECK PASSED (0 issues)."))

        if issues:
            raise CommandError("db_check found issues.")

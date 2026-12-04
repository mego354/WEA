import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from master_data.db_ops.safety import collect_db_snapshot, compare_snapshots


class Command(BaseCommand):
    help = "Compare row counts and ERP financial totals between two snapshots (or a snapshot vs active DB)."

    def add_arguments(self, parser):
        parser.add_argument('left_snapshot', help='Path to baseline JSON snapshot (created by db_check --save-snapshot).')
        parser.add_argument('right_snapshot', nargs='?', default=None, help='Optional second JSON snapshot; omit to compare against the active database.')

    def handle(self, *args, **options):
        left_path = Path(options['left_snapshot'])
        if not left_path.is_file():
            raise CommandError(f"Snapshot file not found: {left_path}")
        left = json.loads(left_path.read_text(encoding='utf-8'))

        if options['right_snapshot']:
            right_path = Path(options['right_snapshot'])
            if not right_path.is_file():
                raise CommandError(f"Snapshot file not found: {right_path}")
            right = json.loads(right_path.read_text(encoding='utf-8'))
        else:
            right = collect_db_snapshot()

        diff = compare_snapshots(left, right)
        self.stdout.write(self.style.MIGRATE_HEADING("Database Parity Comparison"))
        self.stdout.write(f"  Left  : {diff['left_vendor']} ({diff['left_total_rows']:,} rows)")
        self.stdout.write(f"  Right : {diff['right_vendor']} ({diff['right_total_rows']:,} rows)")

        if diff['table_diffs']:
            self.stderr.write(self.style.ERROR(f"  Table row mismatches ({len(diff['table_diffs'])}):"))
            for d in diff['table_diffs'][:30]:
                self.stderr.write(f"    - {d['table']}: left={d['left']} vs right={d['right']}")
        if diff['erp_diffs']:
            self.stderr.write(self.style.ERROR(f"  ERP financial/metric mismatches ({len(diff['erp_diffs'])}):"))
            for d in diff['erp_diffs']:
                self.stderr.write(f"    - {d['metric']}: left={d['left']} vs right={d['right']}")

        if not diff['ok']:
            raise CommandError("Parity comparison FAILED.")
        self.stdout.write(self.style.SUCCESS("PARITY VERIFIED: 100% match across all tables and ERP financial totals."))

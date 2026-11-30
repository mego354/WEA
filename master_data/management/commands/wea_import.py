"""
WEA Pharma ERP — Controlled, Dependency-Ordered Excel Re-import Command.

Usage:
    python manage.py wea_import --sections contacts --validate-only
    python manage.py wea_import --sections sales,customer_accounting --dry-run
    python manage.py wea_import --sections contacts --apply --on-existing skip
    python manage.py wea_import --sections all --apply --report-dir reports/wea

Defaults to --dry-run (rolls back transaction, zero DB mutations).
Refuses non-empty financial/transactional target tables to prevent duplicates.
"""
import os

from django.conf import settings
from django.core.management.base import BaseCommand

from master_data.wea_data.constants import IMPORT_SECTION_ORDER
from master_data.wea_data.import_service import WeaImportService


class Command(BaseCommand):
    help = (
        "Import selected WEA Excel datasets in dependency order with strict non-empty "
        "target protection, validation, and CSV/JSON reporting. Defaults to dry-run."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--sections',
            required=True,
            help=f"Comma-separated sections to import, or 'all'. Valid: {', '.join(IMPORT_SECTION_ORDER)}.",
        )
        parser.add_argument(
            '--data-dir',
            default=os.path.join(settings.BASE_DIR, 'wea data'),
            help="Directory containing WEA Excel files (default: 'wea data/').",
        )
        mode_grp = parser.add_mutually_exclusive_group()
        mode_grp.add_argument(
            '--dry-run',
            action='store_true',
            default=False,
            help='Run full import inside a transaction and roll back (default).',
        )
        mode_grp.add_argument(
            '--validate-only',
            action='store_true',
            default=False,
            help='Parse and validate Excel files without writing to the database.',
        )
        mode_grp.add_argument(
            '--apply',
            action='store_true',
            default=False,
            help='Commit the validated import atomically to local SQLite.',
        )
        parser.add_argument(
            '--on-existing',
            choices=['skip', 'update', 'fail'],
            default='skip',
            help='Behavior for existing Contact records (default: skip). Contact #6489 is always preserved.',
        )
        parser.add_argument(
            '--return-items-snapshot',
            type=str,
            default=None,
            help='Optional path to sales_return_items_snapshot_*.json (auto-discovers latest in backups/ if omitted).',
        )
        parser.add_argument(
            '--no-approved-overrides',
            action='store_true',
            default=False,
            help='Disable documented balance overrides (e.g. W0047) and use pure ledger net.',
        )
        parser.add_argument(
            '--report-dir',
            type=str,
            default=None,
            help='Optional directory to write JSON/CSV import reports (skipped, invalid, unmatched).',
        )
        parser.add_argument(
            '--batch-size',
            type=int,
            default=500,
            help='Bulk insert batch size (default: 500).',
        )

    def handle(self, *args, **options):
        if options['apply']:
            mode = 'apply'
        elif options['validate_only']:
            mode = 'validate-only'
        else:
            mode = 'dry-run'

        service = WeaImportService(
            data_dir=options['data_dir'],
            on_existing=options['on_existing'],
            batch_size=options['batch_size'],
            return_items_snapshot=options['return_items_snapshot'],
            apply_approved_overrides=not options['no_approved_overrides'],
        )
        result = service.execute(
            options['sections'],
            mode=mode,
            report_dir=options['report_dir'],
        )

        self.stdout.write(self.style.MIGRATE_HEADING(f"\n=== WEA DATA IMPORT ({mode.upper()}) ==="))
        self.stdout.write(f"Source Dir      : {result['data_dir']}")
        self.stdout.write(f"Database Path   : {result['db_info']['name']}")
        self.stdout.write(f"Sections (order): {', '.join(result['sections'])}")

        for sec, res in result['section_results'].items():
            self.stdout.write(f"\n  [{sec}]")
            for k, v in res.items():
                if k in ('skipped', 'invalid', 'unmatched'):
                    self.stdout.write(f"    {k:<38}: {len(v):,}")
                elif k == 'incomplete_returns_sample':
                    continue
                else:
                    self.stdout.write(f"    {k:<38}: {v}")

        totals = result['totals']
        self.stdout.write(
            f"\nTotals -> Skipped: {totals['skipped']:,} | "
            f"Invalid: {totals['invalid']:,} | Unmatched: {totals['unmatched']:,}"
        )

        if result['report_files']:
            self.stdout.write(self.style.SUCCESS("\nReports written:"))
            for rk, rpath in result['report_files'].items():
                self.stdout.write(f"  {rk}: {rpath}")

        if mode == 'apply':
            self.stdout.write(self.style.SUCCESS("\nImport committed atomically and logged to SecurityAuditLog."))
        else:
            self.stdout.write(self.style.SUCCESS(f"\n{mode.upper()} finished with zero persisted DB mutations."))

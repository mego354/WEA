"""
WEA Pharma ERP — Three-Way Financial Reconciliation Command.

Compares Original Bricks Reference Totals vs Excel Source Files vs Imported Database.
Returns a non-zero exit code when critical reconciliation checks fail.

Usage:
    python manage.py wea_reconcile --side all
    python manage.py wea_reconcile --side customers --expected expected.json --report-dir reports/wea
    python manage.py wea_reconcile --side all --strict-expected
"""
import os
import sys

from django.conf import settings
from django.core.management.base import BaseCommand

from master_data.wea_data.reconciliation_service import WeaReconciliationService


class Command(BaseCommand):
    help = (
        "Run three-way financial reconciliation (Bricks Reference vs Excel Source vs Imported DB). "
        "Exits with non-zero status on critical mismatches."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--side',
            choices=['customers', 'vendors', 'all'],
            default='all',
            help='Accounting side to reconcile (default: all).',
        )
        parser.add_argument(
            '--data-dir',
            default=os.path.join(settings.BASE_DIR, 'wea data'),
            help="Directory containing WEA Excel files (default: 'wea data/').",
        )
        parser.add_argument(
            '--expected',
            type=str,
            default=None,
            help='Optional JSON file with Bricks reference totals (customers/vendors).',
        )
        parser.add_argument(
            '--report-dir',
            type=str,
            default=None,
            help='Optional directory to write JSON and CSV reconciliation reports.',
        )
        parser.add_argument(
            '--strict-expected',
            action='store_true',
            default=False,
            help='Also treat DB vs Bricks-Expected differences as critical failures (non-zero exit).',
        )

    def handle(self, *args, **options):
        svc = WeaReconciliationService(
            data_dir=options['data_dir'],
            expected_path=options['expected'],
        )
        result = svc.run(
            side=options['side'],
            report_dir=options['report_dir'],
            strict_expected=options['strict_expected'],
        )

        self.stdout.write(self.style.MIGRATE_HEADING(f"\n=== WEA FINANCIAL RECONCILIATION ({options['side'].upper()}) ==="))
        header = f"{'Metric':<46} | {'Bricks Ref':>14} | {'Excel Source':>14} | {'Imported DB':>14} | {'DB-Excel':>12}"
        self.stdout.write(header)
        self.stdout.write('-' * len(header))
        for r in result['comparison_table']:
            self.stdout.write(
                f"{r['metric']:<46} | {r['bricks_expected']:>14} | {r['excel_source']:>14} | "
                f"{r['imported_db']:>14} | {r['diff_db_vs_excel']:>12}"
            )

        for side_key, s_det in result['details'].items():
            db = s_det['db']
            xl = s_det['excel']
            self.stdout.write(f"\n--- {side_key.upper()} Counts & Integrity ---")
            self.stdout.write(
                f"  Accounts: DB={db['accounts_count']:,} / Excel={xl['accounts_count']:,} | "
                f"Transactions: DB={db['transactions_count']:,} / Excel={xl['transactions_count']:,}"
            )
            self.stdout.write(
                f"  Unexplained Account Discrepancies: {len(db['account_discrepancies'])} | "
                f"Approved Exceptions: {len(db['approved_exceptions'])} | "
                f"Broken Running-Balance Rows: {db['broken_running_balance_rows']}"
            )
            if side_key == 'customers':
                self.stdout.write(
                    f"  Sales Orders: DB={db['sales_orders_count']:,} (Excel={xl['sales_orders_count']:,}, Ledger sales={xl['sales_ledger_count']:,}) | "
                    f"Sales Returns: DB={db['sales_returns_count']:,} (Excel={xl['sales_returns_count']:,}, Ledger returns={xl['returns_ledger_count']:,}) | "
                    f"Collections: DB={db['collections_count']:,} ({db['collections_sum']:,.2f})"
                )
            else:
                self.stdout.write(
                    f"  Purchase Orders: DB={db['purchase_orders_count']:,} (Excel={xl['purchase_orders_count']:,}, Ledger={xl['purchase_ledger_count']:,}) | "
                    f"Purchase Returns: DB={db['purchase_returns_count']:,} | "
                    f"Vendor Payments: DB={db['vendor_payments_count']:,} ({db['vendor_payments_sum']:,.2f}, Orphan={db['orphan_payments_count']})"
                )

        if result['report_files']:
            self.stdout.write(self.style.SUCCESS("\nReports written:"))
            for rk, rpath in result['report_files'].items():
                self.stdout.write(f"  {rk}: {rpath}")

        if not result['passed']:
            self.stdout.write(self.style.ERROR("\nCRITICAL RECONCILIATION FAILURES:"))
            for fail in result['critical_failures']:
                self.stdout.write(self.style.ERROR(f"  [FAIL] {fail}"))
            sys.exit(1)

        self.stdout.write(self.style.SUCCESS("\nReconciliation PASSED (all critical DB-vs-Excel and ledger checks matched)."))

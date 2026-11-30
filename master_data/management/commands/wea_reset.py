"""
WEA Pharma ERP — Controlled, Dependency-Aware Data Reset Command.

Usage:
    python manage.py wea_reset --sections contacts
    python manage.py wea_reset --sections sales,customer_accounting --apply --confirm "RESET sales,customer_accounting"
    python manage.py wea_reset --sections all --apply --confirm "RESET all" --snapshot-dir backups/snapshots

Defaults to DRY-RUN (zero database mutations).
Restricted strictly to local SQLite development databases.
"""
from django.core.management.base import BaseCommand

from master_data.wea_data.constants import RESET_SECTION_ORDER
from master_data.wea_data.reset_service import WeaResetService


class Command(BaseCommand):
    help = (
        "Safely reset selected WEA business data sections (or 'all') on local SQLite. "
        "Defaults to dry-run; requires --apply and exact --confirm phrase."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--sections',
            required=True,
            help=(
                "Comma-separated sections to reset, or 'all'. "
                f"Valid: {', '.join(RESET_SECTION_ORDER)}."
            ),
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            default=False,
            help='Execute the destructive reset (default is dry-run).',
        )
        parser.add_argument(
            '--confirm',
            type=str,
            default='',
            help='Exact typed confirmation phrase (e.g. "RESET sales,customer_accounting" or "RESET all").',
        )
        parser.add_argument(
            '--with-dependents',
            action='store_true',
            default=False,
            help='Automatically include dependent sections required by PROTECT foreign keys.',
        )
        parser.add_argument(
            '--allow-inconsistent',
            action='store_true',
            default=False,
            help='Explicitly acknowledge cross-section consistency warnings (e.g. vaults without collections).',
        )
        parser.add_argument(
            '--snapshot-dir',
            type=str,
            default=None,
            help='Optional directory to save pre-reset JSON snapshots (SalesReturnOrderItem, Visits, Agreements).',
        )
        parser.add_argument(
            '--backup-dir',
            type=str,
            default=None,
            help='Optional override directory for the automatic verified SQLite backup (default: backups/).',
        )

    def handle(self, *args, **options):
        service = WeaResetService()
        result = service.execute(
            options['sections'],
            apply=options['apply'],
            confirm=options['confirm'],
            with_dependents=options['with_dependents'],
            allow_inconsistent=options['allow_inconsistent'],
            snapshot_dir=options['snapshot_dir'],
            backup_dir=options['backup_dir'],
        )

        mode = result['mode']
        self.stdout.write(self.style.MIGRATE_HEADING(f"\n=== WEA DATA RESET ({mode}) ==="))
        self.stdout.write(f"Database Engine : {result['db_info']['engine']}")
        self.stdout.write(f"Database Path   : {result['db_info']['name']}")
        self.stdout.write(f"Sections (order): {', '.join(result['sections'])}")

        self.stdout.write("\n--- Affected Record Counts ---")
        for sec, counts in result['counts_by_section'].items():
            self.stdout.write(f"  [{sec}]")
            for model_label, cnt in counts.items():
                self.stdout.write(f"    {model_label:<46}: {cnt:,}")

        if result['preserved_contacts']:
            self.stdout.write(self.style.SUCCESS("\n--- Preserved Contacts (Protected from Deletion) ---"))
            for pc in result['preserved_contacts']:
                self.stdout.write(
                    f"  Contact #{pc['serial_num']} ({pc['name']}, code={pc['code'] or '-'}, id={pc['id']})"
                )

        self.stdout.write(f"\nDangling Notifications to clean: {result['dangling_notifications_count']:,}")

        if result['protected_blockers']:
            self.stdout.write(self.style.ERROR("\n--- PROTECT Foreign Key Blockers ---"))
            for b in result['protected_blockers']:
                self.stdout.write(f"  [BLOCKED] {b['message']}")

        if result['cascade_warnings']:
            self.stdout.write(self.style.WARNING("\n--- Implicit Cascade Warnings ---"))
            for w in result['cascade_warnings']:
                self.stdout.write(f"  [CASCADE] {w}")

        if result['consistency_warnings']:
            self.stdout.write(self.style.WARNING("\n--- Cross-Section Consistency Warnings ---"))
            for w in result['consistency_warnings']:
                self.stdout.write(f"  [WARN] {w}")

        if mode == 'DRY-RUN':
            self.stdout.write(self.style.SUCCESS(
                f"\nDRY-RUN complete (zero DB mutations). "
                f"To execute, re-run with: --apply --confirm \"{result['expected_confirm']}\""
            ))
            return

        binfo = result.get('backup_info', {})
        if not binfo.get('skipped'):
            self.stdout.write(self.style.SUCCESS(
                f"\nVerified SQLite backup: {binfo['backup_path']} "
                f"({binfo['backup_size_mb']} MB, SHA-256={binfo['backup_sha256'][:16]}...)"
            ))
        if result.get('snapshot_info'):
            self.stdout.write(self.style.SUCCESS(f"Pre-reset snapshots saved: {result['snapshot_info']}"))

        self.stdout.write("\n--- Post-Reset Verification Counts ---")
        for sec, counts in result['post_section_counts'].items():
            for model_label, cnt in counts.items():
                self.stdout.write(f"  [{sec}] {model_label:<42}: {cnt:,}")

        self.stdout.write(self.style.SUCCESS("\nReset completed atomically and logged to SecurityAuditLog."))

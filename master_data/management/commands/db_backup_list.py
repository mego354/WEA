from django.core.management.base import BaseCommand
from master_data.db_ops.backup import get_backup_dir, list_backups


class Command(BaseCommand):
    help = "List available database backups in the configured backup directory."

    def add_arguments(self, parser):
        parser.add_argument('--dir', dest='backup_dir', default=None, help='Override backup directory.')

    def handle(self, *args, **options):
        bdir = get_backup_dir(options['backup_dir'])
        items = list_backups(bdir)
        self.stdout.write(self.style.MIGRATE_HEADING(f"Backups in {bdir} ({len(items)} found):"))
        if not items:
            self.stdout.write("  (no backups found)")
            return
        for b in items:
            mb = b.size_bytes / (1024 * 1024)
            sha_flag = 'SHA256' if b.has_sha256 else 'no-sha'
            self.stdout.write(
                f"  {b.path.name:52s} {mb:7.2f} MB  [{b.engine}/{b.label}]  {b.timestamp:%Y-%m-%d %H:%M:%S}  ({sha_flag})"
            )

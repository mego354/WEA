from django.core.management.base import BaseCommand, CommandError
from master_data.db_ops.backup import execute_retention_cleanup, plan_retention_cleanup


class Command(BaseCommand):
    help = "Apply retention policy to prune old backups safely (defaults to dry-run preview)."

    def add_arguments(self, parser):
        parser.add_argument('--dir', dest='backup_dir', default=None, help='Override backup directory.')
        parser.add_argument('--keep-daily', type=int, default=7)
        parser.add_argument('--keep-weekly', type=int, default=4)
        parser.add_argument('--keep-monthly', type=int, default=3)
        parser.add_argument('--keep-pre-deploy', type=int, default=5)
        parser.add_argument('--min-release-days', type=int, default=30)
        parser.add_argument('--apply', action='store_true', help='Actually delete expired backups (default is dry-run).')
        parser.add_argument('--confirm', default='', help='Required for manual --apply: pass --confirm CLEAN')

    def handle(self, *args, **options):
        plan = plan_retention_cleanup(
            backup_dir=options['backup_dir'],
            keep_daily=options['keep_daily'],
            keep_weekly=options['keep_weekly'],
            keep_monthly=options['keep_monthly'],
            keep_pre_deploy=options['keep_pre_deploy'],
            min_release_days=options['min_release_days'],
        )
        keep_list = plan['keep']
        del_list = plan['delete']

        self.stdout.write(self.style.MIGRATE_HEADING("Backup Retention Plan"))
        self.stdout.write(f"  Keep   : {len(keep_list)} backup(s)")
        for b in keep_list:
            tags = ', '.join(plan['reasons'].get(b.path.name, []))
            self.stdout.write(f"    KEEP   {b.path.name} ({tags})")
        self.stdout.write(f"  Delete : {len(del_list)} backup(s)")
        for b in del_list:
            self.stdout.write(f"    DELETE {b.path.name}")

        if not options['apply']:
            self.stdout.write(self.style.WARNING("Dry-run complete. Re-run with --apply --confirm CLEAN to delete."))
            return

        if options['confirm'] != 'CLEAN':
            raise CommandError("Confirmation required: pass --confirm CLEAN alongside --apply.")
        if not del_list:
            self.stdout.write(self.style.SUCCESS("Nothing to delete."))
            return

        deleted = execute_retention_cleanup(plan)
        self.stdout.write(self.style.SUCCESS(f"Deleted {len(deleted)} expired backup(s). {len(keep_list)} retained."))

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


class Command(BaseCommand):
    help = "Inspect pending migrations and check for ungenerated model changes."

    def handle(self, *args, **options):
        self.stdout.write(self.style.MIGRATE_HEADING("Migration Check"))
        executor = MigrationExecutor(connection)
        plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if plan:
            self.stdout.write(self.style.WARNING(f"Pending migrations ({len(plan)}):"))
            for migration, backwards in plan:
                direction = 'REVERSE' if backwards else 'APPLY'
                self.stdout.write(f"  [{direction}] {migration.app_label}.{migration.name}")
        else:
            self.stdout.write(self.style.SUCCESS("All migrations are currently applied (0 pending)."))

        self.stdout.write("Checking for ungenerated model changes (makemigrations --check --dry-run)...")
        try:
            call_command('makemigrations', '--check', '--dry-run', stdout=self.stdout, stderr=self.stderr)
        except SystemExit as exc:
            if exc.code != 0:
                raise CommandError("Ungenerated model changes detected! Run makemigrations locally first.")

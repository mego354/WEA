from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from master_data.db_ops.backup import list_backups
from master_data.db_ops.safety import get_db_status_dict


class Command(BaseCommand):
    help = "Run pre-deployment production readiness checks (env, MySQL, security, backups)."

    def handle(self, *args, **options):
        errors = []
        warnings = []
        status = get_db_status_dict()

        self.stdout.write(self.style.MIGRATE_HEADING(f"Deployment Readiness Check [{status['django_env'].upper()}]"))
        if status['django_env'] != 'production':
            warnings.append(f"DJANGO_ENV is {status['django_env']!r} (expected 'production' on PythonAnywhere).")
        if status['vendor'] != 'mysql':
            errors.append(f"Database vendor is {status['vendor']!r} (expected 'mysql' in production).")
        if settings.SECRET_KEY.startswith('django-insecure-'):
            errors.append("DJANGO_SECRET_KEY is still using the insecure default value.")
        if '*' in settings.ALLOWED_HOSTS:
            errors.append("ALLOWED_HOSTS contains wildcard '*'.")
        if settings.DEBUG:
            warnings.append("DEBUG=True is currently enabled. Remember to set DEBUG=False before final hardening.")
        if not status['r2_enabled']:
            warnings.append("Cloudflare R2 is not enabled (media will use local filesystem).")

        backups = list_backups()
        if not backups:
            warnings.append(f"No backups found yet in {status['backup_dir']}. Run `python manage.py db_backup --label pre-deploy` before migrating.")
        else:
            self.stdout.write(f"  Latest backup : {backups[0].path.name} ({backups[0].timestamp:%Y-%m-%d %H:%M:%S})")

        for w in warnings:
            self.stdout.write(self.style.WARNING(f"  WARNING: {w}"))
        for e in errors:
            self.stderr.write(self.style.ERROR(f"  ERROR: {e}"))

        self.stdout.write("Running Django system check...")
        call_command('check', stdout=self.stdout, stderr=self.stderr)

        if errors:
            raise CommandError(f"Deployment check FAILED with {len(errors)} error(s).")
        self.stdout.write(self.style.SUCCESS("Deployment check PASSED."))

import json
from django.core.management.base import BaseCommand
from master_data.db_ops.safety import get_db_status_dict


class Command(BaseCommand):
    help = "Display current environment and database connection status without exposing passwords."

    def add_arguments(self, parser):
        parser.add_argument('--json', action='store_true', dest='as_json', help='Output status as JSON.')

    def handle(self, *args, **options):
        info = get_db_status_dict()
        if options['as_json']:
            self.stdout.write(json.dumps(info, indent=2))
            return

        env_tag = info['django_env'].upper()
        self.stdout.write(self.style.MIGRATE_HEADING(f"=== Commercial ERP/CRM Database Status [{env_tag}] ==="))
        self.stdout.write(f"Environment       : {info['django_env']} (DEBUG={info['debug']})")
        self.stdout.write(f"Engine            : {info['vendor']} ({info['backend']})")
        self.stdout.write(f"Host / Port       : {info['host']}:{info['port'] or '-'}")
        self.stdout.write(f"Database          : {info['database']}")
        self.stdout.write(f"User              : {info['user']} (password configured: {info['password_configured']})")
        self.stdout.write(f"Server Version    : {info['server_version']}")
        self.stdout.write(f"Charset/Collation : {info['charset']} / {info['collation'] or 'default'}")
        if info['sql_mode']:
            self.stdout.write(f"SQL Mode          : {info['sql_mode']}")
        self.stdout.write(f"Tables / Size     : {info['table_count']} tables / {info['size_mb']:.2f} MB")
        self.stdout.write(f"CONN_MAX_AGE      : {info['conn_max_age']}s")
        self.stdout.write(f"Backup Directory  : {info['backup_dir']}")
        self.stdout.write(f"Cloudflare R2     : {'ENABLED' if info['r2_enabled'] else 'LOCAL MEDIA'}")

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from master_data.db_ops.backup import list_backups
from master_data.db_ops.safety import get_db_status_dict
from notifications.fcm_provider import FCMProvider


class Command(BaseCommand):
    help = "Run pre-deployment production readiness checks (DB, migrations, optional FCM, media storage, security, backups)."

    def add_arguments(self, parser):
        parser.add_argument(
            '--allow-sqlite',
            action='store_true',
            default=False,
            help='Permit SQLite database vendor when testing production checks in an isolated test suite.',
        )

    def handle(self, *args, **options):
        from pathlib import Path
        from master_data.module_registry import is_module_enabled

        errors = []
        warnings = []
        allow_sqlite = bool(options.get('allow_sqlite', False))
        status = get_db_status_dict()
        is_prod = status['django_env'] == 'production'

        self.stdout.write(self.style.MIGRATE_HEADING(f"Deployment Readiness Check [{status['django_env'].upper()}]"))

        # 1. Environment & Database Connectivity
        if not is_prod:
            warnings.append(f"DJANGO_ENV is {status['django_env']!r} (expected 'production' in live deployments).")
        if not status.get('connected'):
            errors.append(f"Database connectivity check failed: {status.get('error') or 'unable to connect'}")
        if is_prod and status['vendor'] != 'mysql' and not allow_sqlite:
            errors.append(f"Database vendor is {status['vendor']!r} (expected 'mysql' in production).")

        # 2. Pending Migrations Check
        if status.get('connected'):
            try:
                executor = MigrationExecutor(connection)
                pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
                if pending:
                    errors.append(f"{len(pending)} pending unapplied migration(s) detected. Run `python manage.py migrate`.")
            except Exception as exc:
                errors.append(f"Failed to inspect migration state: {exc}")

        # 3. Core Security Settings
        if settings.SECRET_KEY.startswith('django-insecure-'):
            if is_prod or not settings.DEBUG:
                errors.append("DJANGO_SECRET_KEY is still using the insecure default value.")
            else:
                warnings.append("DJANGO_SECRET_KEY is using the local development default.")
        if '*' in settings.ALLOWED_HOSTS:
            if is_prod:
                errors.append("ALLOWED_HOSTS contains wildcard '*'.")
            else:
                warnings.append("ALLOWED_HOSTS contains wildcard '*' (dev only).")
        if is_prod and not getattr(settings, 'CSRF_TRUSTED_ORIGINS', None):
            errors.append("CSRF_TRUSTED_ORIGINS must be configured in production.")
        if settings.DEBUG:
            warnings.append("DEBUG=True is currently enabled. Remember to set DEBUG=False before final hardening.")

        # 4. Optional Firebase Cloud Messaging (FCM HTTP v1) Configuration & Dependency Validation
        push_enabled = bool(getattr(settings, 'ENABLE_PUSH_NOTIFICATIONS', False)) and is_module_enabled('push_notifications')
        if not push_enabled:
            self.stdout.write("  Firebase FCM  : DISABLED (ENABLE_PUSH_NOTIFICATIONS=False or push module disabled)")
            self.stdout.write("  Push Queue    : SKIPPED (push notifications disabled)")
        else:
            fcm_diag = FCMProvider.validate_configuration()
            self.stdout.write(
                f"  Firebase FCM  : {'CONFIGURED' if fcm_diag['fcm_configured'] else 'UNCONFIGURED'} "
                f"(project={fcm_diag['firebase_project_id'] or '-'}, source={fcm_diag['credentials_source']}, "
                f"google-auth={'ok' if fcm_diag['google_auth_available'] else 'MISSING'})"
            )
            if not fcm_diag['fcm_configured']:
                for fcm_err in fcm_diag['errors']:
                    if is_prod:
                        errors.append(f"Firebase FCM: {fcm_err}")
                    else:
                        warnings.append(f"Firebase FCM (optional locally): {fcm_err}")

            # 4b. Push Queue Health Check (read-only; emits warnings only when FCM is configured)
            if status.get('connected'):
                try:
                    from notifications.services import NotificationService
                    pq_health = NotificationService.get_push_queue_health(stale_minutes=15)
                    if pq_health['fcm_configured']:
                        pq_label = 'OK' if pq_health['is_healthy'] else 'DEGRADED'
                        self.stdout.write(
                            f"  Push Queue    : {pq_label} "
                            f"(pending={pq_health['pending_count']}, retrying={pq_health['retrying_count']}, "
                            f"stale_pending={pq_health['stale_pending_count']}, dead_letter_24h={pq_health['dead_letter_24h']})"
                        )
                        for pq_warn in pq_health['warnings']:
                            warnings.append(pq_warn)
                    else:
                        self.stdout.write("  Push Queue    : SKIPPED (FCM unconfigured)")
                except Exception as exc:
                    warnings.append(f"Push queue health check skipped: {exc}")

        # 5. Media Storage Validation (Portable: local_protected OR r2 / r2_strict / s3)
        default_backend = settings.STORAGES.get('default', {}).get('BACKEND', '')
        r2_enabled = bool(getattr(settings, 'R2_ENABLED', False))
        storage_mode = str(getattr(settings, 'MEDIA_STORAGE_MODE', 'local_dev' if not r2_enabled else 'r2_strict') or '').lower()
        self.stdout.write(
            f"  Media Storage : mode={storage_mode}, r2_enabled={r2_enabled}, backend={default_backend}"
        )
        if is_prod:
            if storage_mode == 'local_protected':
                media_root = Path(str(getattr(settings, 'MEDIA_ROOT', ''))).resolve()
                static_root = Path(str(getattr(settings, 'STATIC_ROOT', ''))).resolve()
                try:
                    media_root.mkdir(parents=True, exist_ok=True)
                    is_inside_static = (media_root == static_root) or (static_root in media_root.parents)
                    if is_inside_static:
                        errors.append(f"MEDIA_ROOT ({media_root}) must NOT be inside STATIC_ROOT ({static_root}).")
                    else:
                        self.stdout.write(f"  Local Media   : OK (protected mode, MEDIA_ROOT={media_root})")
                except OSError as exc:
                    errors.append(f"MEDIA_ROOT ({media_root}) is not writable: {exc}")
            elif storage_mode in ('r2', 'r2_strict', 's3'):
                if not r2_enabled or 'CloudflareR2Storage' not in default_backend:
                    errors.append(
                        f"Object storage is NOT active for MEDIA_STORAGE_MODE={storage_mode!r}. "
                        "Set CLOUDFLARE_R2_ACCESS_KEY, CLOUDFLARE_R2_SECRET_KEY, "
                        "CLOUDFLARE_R2_BUCKET_NAME, and CLOUDFLARE_R2_ENDPOINT_URL, "
                        "or set MEDIA_STORAGE_MODE=local_protected."
                    )
                else:
                    from django.core.files.storage import default_storage
                    check_fn = getattr(default_storage, 'check_connection', None)
                    if callable(check_fn):
                        try:
                            res = check_fn()
                            if isinstance(res, tuple) and len(res) >= 2:
                                r2_ok, r2_msg = bool(res[0]), str(res[1])
                            else:
                                r2_ok = bool(res)
                                r2_msg = f"bucket={getattr(default_storage, 'bucket_name', '') or 'ok'}"
                        except Exception as exc:
                            r2_ok, r2_msg = False, str(exc)
                        if r2_ok:
                            self.stdout.write(f"  R2 Health     : OK ({r2_msg})")
                        else:
                            errors.append(f"Object storage connectivity check FAILED: {r2_msg}")
            else:
                errors.append(f"MEDIA_STORAGE_MODE={storage_mode!r} is not allowed in production.")
        elif not r2_enabled and storage_mode != 'local_protected':
            warnings.append("Object storage is not enabled locally (using local dev media mode).")

        # 6. Backups
        backups = list_backups()
        if not backups:
            warnings.append(
                f"No backups found yet in {status['backup_dir']}. "
                "Run `python manage.py db_backup --label pre-deploy` before migrating."
            )
        else:
            self.stdout.write(f"  Latest backup : {backups[0].path.name} ({backups[0].timestamp:%Y-%m-%d %H:%M:%S})")

        # 7. Read-Only Host Configuration Integrity Checks (never mutates DB)
        if status.get('connected'):
            self._check_host_configuration_integrity(errors, warnings)

        for w in warnings:
            self.stdout.write(self.style.WARNING(f"  WARNING: {w}"))
        for e in errors:
            self.stderr.write(self.style.ERROR(f"  ERROR: {e}"))

        self.stdout.write("Running Django system check...")
        call_command('check', stdout=self.stdout, stderr=self.stderr)

        if errors:
            raise CommandError(f"Deployment check FAILED with {len(errors)} error(s).")
        self.stdout.write(self.style.SUCCESS("Deployment check PASSED."))

    def _check_host_configuration_integrity(self, errors, warnings):
        """
        Strictly read-only verification of permission catalog registration, canonical superadmin
        role availability, and core singleton settings records. Never creates or modifies rows.
        """
        from django.contrib.auth.models import Permission
        from accounts.models import Role
        from accounts.permission_registry import get_all_registered_permissions
        from master_data.models import (
            CompanyProfile,
            LocationSettings,
            PurchaseSettings,
            SalesSettings,
        )

        # A. Permission catalog integrity
        try:
            registered_codenames = sorted({p['codename'] for p in get_all_registered_permissions()})
            existing_codenames = set(
                Permission.objects.filter(codename__in=registered_codenames).values_list('codename', flat=True)
            )
            missing_codenames = [c for c in registered_codenames if c not in existing_codenames]
            if missing_codenames:
                preview = ', '.join(missing_codenames[:10])
                extra = f" (+{len(missing_codenames) - 10} more)" if len(missing_codenames) > 10 else ""
                errors.append(
                    f"Permission catalog out of sync: {len(missing_codenames)} registered permission(s) missing "
                    f"from auth_permission ({preview}{extra}). Run `python manage.py sync_permissions --no-audit`."
                )
            else:
                self.stdout.write(
                    f"  Permissions   : OK ({len(registered_codenames)} registered codenames verified)"
                )
        except Exception as exc:
            errors.append(f"Failed to verify permission catalog integrity: {exc}")

        # B. Canonical superadmin role integrity
        try:
            superadmin_role = Role.objects.filter(name=Role.ROLE_SUPERADMIN).first()
            if not superadmin_role:
                errors.append(
                    f"Canonical role '{Role.ROLE_SUPERADMIN}' is missing from accounts_role."
                )
            elif not superadmin_role.is_active:
                errors.append(
                    f"Canonical role '{Role.ROLE_SUPERADMIN}' exists but is INACTIVE (is_active=False)."
                )
            else:
                self.stdout.write(
                    f"  SuperAdmin    : OK (role={superadmin_role.name}, active=True)"
                )
        except Exception as exc:
            errors.append(f"Failed to verify canonical superadmin role: {exc}")

        # C. Core singleton settings integrity (strictly read-only; never calls get_or_create)
        from accounting.models import Account, AccountingSettings
        from master_data.module_registry import is_module_enabled

        singleton_specs = [('CompanyProfile', CompanyProfile)]
        if is_module_enabled('activities'):
            singleton_specs.append(('LocationSettings', LocationSettings))
        if is_module_enabled('sales'):
            singleton_specs.append(('SalesSettings', SalesSettings))
        if is_module_enabled('purchases'):
            singleton_specs.append(('PurchaseSettings', PurchaseSettings))
        if is_module_enabled('accounting'):
            singleton_specs.append(('AccountingSettings', AccountingSettings))

        missing_singletons = []
        for label, model_cls in singleton_specs:
            try:
                obj = model_cls.objects.filter(id=1).first()
                if obj is None:
                    missing_singletons.append(label)
            except Exception as exc:
                errors.append(f"Core singleton setting '{label}' is unreadable: {exc}")

        if missing_singletons:
            errors.append(
                f"Core singleton setting record(s) missing (id=1 not found): {', '.join(missing_singletons)}."
            )
        else:
            self.stdout.write(
                f"  Core Settings : OK ({', '.join(lbl for lbl, _ in singleton_specs)})"
            )

        # D. Chart of Accounts seeded check (strictly read-only; only when accounting enabled)
        if is_module_enabled('accounting'):
            try:
                coa_count = Account.objects.count()
                if coa_count == 0:
                    warnings.append("Accounting Chart of Accounts is empty (0 accounts).")
                else:
                    acc_cfg = AccountingSettings.objects.filter(id=1).first()
                    gl_mode = 'ON' if (acc_cfg and acc_cfg.auto_post_operational_entries) else 'OFF (safe default)'
                    self.stdout.write(
                        f"  Accounting COA: OK ({coa_count} accounts, auto_post_operational_entries={gl_mode})"
                    )
            except Exception as exc:
                errors.append(f"Failed to verify Accounting Chart of Accounts: {exc}")

        # E. Open Visit MySQL Sentinel Integrity (activities.0034 pre/post-migration audit)
        if is_module_enabled('activities'):
            try:
                from django.db.models import Count
                from activities.models import Visit

                dup_open_owners = (
                    Visit.objects.filter(status='started', ended_at__isnull=True, owner_id__isnull=False)
                    .values('owner_id')
                    .annotate(cnt=Count('id'))
                    .filter(cnt__gt=1)
                    .count()
                )
                unindexed_open_visits = Visit.objects.filter(
                    status='started',
                    ended_at__isnull=True,
                    owner_id__isnull=False,
                    active_open_owner_id__isnull=True,
                ).count()
                if dup_open_owners > 0 or unindexed_open_visits > 0:
                    warnings.append(
                        f"Open-visit sentinel anomaly detected: {dup_open_owners} owner(s) with >1 open visit, "
                        f"{unindexed_open_visits} open visit(s) with active_open_owner_id=NULL. "
                        "Resolve duplicate open visits before relying on MySQL unique sentinel enforcement."
                    )
                else:
                    self.stdout.write("  Open Visits   : OK (0 duplicate open owners, 0 unindexed open visits)")
            except Exception as exc:
                warnings.append(f"Open-visit sentinel check skipped: {exc}")

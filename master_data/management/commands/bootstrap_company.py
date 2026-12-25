"""
Idempotent single-company provisioning command (Stage 5 / P1-04).

Initializes a fresh commercial ERP/CRM installation after `python manage.py migrate`:
- Synchronizes registered permissions non-destructively
- Configures CompanyProfile (branding, currency, theme color, export prefix, country)
- Configures ModuleEntitlement package / custom module selection
- Applies a data-driven Industry Preset (account types, specialties, report groups, visit templates, rep label)
- Seeds core module singletons & DocumentSequence rows (only if absent)
- Seeds Chart of Accounts + current FiscalYear/FiscalPeriods when `accounting` is enabled
- Seeds HR defaults when `hr` is enabled
- Seeds Notification rules non-destructively
- Provisions an initial SuperAdmin user (reading password from an environment variable; never logged)
"""

from __future__ import annotations

import getpass
import io
import os
import re

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Role, UserSettings
from master_data.industry_presets import (
    DEFAULT_INDUSTRY_PRESET,
    INDUSTRY_PRESETS,
    apply_industry_preset,
)
from master_data.models import (
    CompanyProfile,
    DocumentSequence,
    LocationSettings,
    ModuleEntitlement,
    PurchaseSettings,
    SalesSettings,
)
from master_data.module_registry import (
    COMMERCIAL_PACKAGES,
    clear_module_entitlement_cache,
    get_package_modules,
    resolve_enabled_modules_with_dependencies,
)
from master_data.services import SettingsService

HEX_COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')

DEFAULT_SEQUENCES = [
    ('contact', '', '', 0, 1, 'تسلسل جهات الاتصال'),
    ('agreement', '', '', 0, 1, 'تسلسل الاتفاقيات'),
    ('sales_order', '', 'SO-', 5, 1, 'تسلسل أوامر البيع'),
    ('sales_return', '', 'SR-', 5, 1, 'تسلسل مرتجعات المبيعات'),
    ('purchase_order', '', 'PO-', 5, 1, 'تسلسل أوامر الشراء'),
    ('purchase_return', '', 'PR-', 5, 1, 'تسلسل مرتجعات المشتريات'),
    ('collection', '', 'COL-', 5, 1, 'تسلسل التحصيلات'),
    ('vendor_payment', '', 'VP-', 5, 1, 'تسلسل دفعات الموردين'),
    ('transfer_request', '', 'TR-', 5, 1, 'تسلسل تحويلات المخازن'),
]


class Command(BaseCommand):
    help = (
        "Idempotently bootstrap a standalone company installation "
        "(branding, module package, industry preset, sequences, COA/HR defaults, and initial SuperAdmin)."
    )

    def add_arguments(self, parser):
        parser.add_argument('--name', default='اسم الشركة', help='Company legal / display name.')
        parser.add_argument('--short-name', default='', help='Short brand label for sidebar/badges.')
        parser.add_argument('--tagline', default='نظام إدارة الموارد المؤسسي المتكامل', help='Login / system tagline.')
        parser.add_argument('--currency', default='EGP', help='ISO currency code (e.g. EGP, SAR, AED, USD).')
        parser.add_argument('--currency-symbol', default='ج.م', help='Display currency symbol (e.g. ج.م, ر.س, د.إ).')
        parser.add_argument('--primary-color', default='#0d9488', help='Brand primary hex color (#RRGGBB).')
        parser.add_argument('--export-prefix', default='ERP', help='Prefix for exported Excel/PDF filenames.')
        parser.add_argument('--country-code', default='EG', help='ISO 2-letter country code for geocoding (e.g. EG, SA).')
        parser.add_argument('--phone-country-code', default='+20', help='Default phone dial prefix (e.g. +20, +966).')
        parser.add_argument('--login-domain-suffix', default='', help='Optional login email domain suffix.')
        parser.add_argument(
            '--package',
            default='complete_erp',
            choices=sorted(COMMERCIAL_PACKAGES.keys()),
            help='Commercial module package to enable.',
        )
        parser.add_argument(
            '--modules',
            default='',
            help='Optional comma-separated module keys overriding --package (dependencies auto-resolved).',
        )
        parser.add_argument(
            '--preset',
            default=DEFAULT_INDUSTRY_PRESET,
            choices=sorted(INDUSTRY_PRESETS.keys()),
            help='Data-driven industry preset to seed classifications and templates.',
        )
        parser.add_argument('--admin-username', default='', help='Initial SuperAdmin username.')
        parser.add_argument('--admin-email', default='', help='Initial SuperAdmin email.')
        parser.add_argument('--admin-name', default='مدير النظام', help='Initial SuperAdmin full name.')
        parser.add_argument(
            '--admin-password-env',
            default='BOOTSTRAP_ADMIN_PASSWORD',
            help='Environment variable name containing the initial SuperAdmin password (never logged).',
        )
        parser.add_argument(
            '--non-interactive',
            action='store_true',
            default=False,
            help='Fail instead of prompting interactively when admin password env var is unset.',
        )

    def handle(self, *args, **options):
        company_name = (options['name'] or '').strip()
        if not company_name:
            raise CommandError("--name cannot be empty.")

        primary_color = (options['primary_color'] or '#0d9488').strip()
        if not HEX_COLOR_RE.match(primary_color):
            raise CommandError(f"Invalid --primary-color {primary_color!r}. Expected #RRGGBB.")

        package_key = options['package']
        raw_modules = (options['modules'] or '').strip()
        if raw_modules:
            requested = [m.strip() for m in raw_modules.split(',') if m.strip()]
            try:
                enabled_modules = resolve_enabled_modules_with_dependencies(requested)
            except ValueError as exc:
                raise CommandError(str(exc)) from exc
            active_package = 'custom'
        else:
            enabled_modules = get_package_modules(package_key)
            active_package = package_key

        preset_key = options['preset']
        admin_username = (options['admin_username'] or '').strip()
        admin_email = (options['admin_email'] or '').strip()
        admin_name = (options['admin_name'] or 'مدير النظام').strip()
        admin_password_env = (options['admin_password_env'] or 'BOOTSTRAP_ADMIN_PASSWORD').strip()
        non_interactive = bool(options['non_interactive'])

        User = get_user_model()
        admin_password = None
        should_create_admin = False
        if admin_username or admin_email:
            effective_username = admin_username or admin_email
            effective_email = admin_email or (effective_username if '@' in effective_username else f"{effective_username}@company.local")
            if not User.objects.filter(username__iexact=effective_username).exists():
                should_create_admin = True
                admin_password = os.environ.get(admin_password_env, '').strip()
                if not admin_password:
                    if non_interactive:
                        raise CommandError(
                            f"Initial SuperAdmin '{effective_username}' does not exist and environment variable "
                            f"{admin_password_env!r} is not set (--non-interactive)."
                        )
                    admin_password = getpass.getpass(f"Password for initial SuperAdmin ({effective_username}): ").strip()
                if len(admin_password) < 6:
                    raise CommandError("Initial SuperAdmin password must be at least 6 characters.")
        else:
            effective_username = ''
            effective_email = ''

        # 1. Sync registered permission catalog non-destructively
        call_command('sync_permissions', no_audit=True, stdout=io.StringIO())

        with transaction.atomic():
            # 2. Ensure canonical superadmin role exists (already seeded on fresh migrate; guard if absent)
            if not Role.objects.filter(name=Role.ROLE_SUPERADMIN).exists():
                from django.apps import apps as django_apps
                from accounts.management.commands.setup_permissions import bootstrap_permissions_for_migration
                bootstrap_permissions_for_migration(django_apps, None)

            # 3. Configure ModuleEntitlement singleton
            entitlement = ModuleEntitlement.get_settings()
            entitlement.apply_module_set(enabled_modules, package_key=active_package)
            clear_module_entitlement_cache()

            # 4. Configure CompanyProfile singleton
            profile = CompanyProfile.get_settings()
            profile.company_name = company_name
            profile.short_name = (options['short_name'] or '').strip() or company_name[:20]
            profile.tagline = (options['tagline'] or '').strip()
            profile.currency = (options['currency'] or 'EGP').strip().upper()[:10]
            profile.currency_symbol = (options['currency_symbol'] or 'ج.م').strip()[:16]
            profile.primary_color = primary_color.lower()
            profile.export_prefix = (options['export_prefix'] or 'ERP').strip()[:30] or 'ERP'
            profile.country_code = (options['country_code'] or 'EG').strip().upper()[:4] or 'EG'
            profile.phone_country_code = (options['phone_country_code'] or '+20').strip()[:8] or '+20'
            profile.login_domain_suffix = (options['login_domain_suffix'] or '').strip().lstrip('@')[:100]
            profile.save()

            # 5. Ensure core module settings singletons exist without overwriting existing rows
            UserSettings.objects.get_or_create(id=1)
            if 'activities' in enabled_modules:
                LocationSettings.objects.get_or_create(id=1)
            if 'sales' in enabled_modules:
                SalesSettings.objects.get_or_create(id=1)
            if 'purchases' in enabled_modules:
                PurchaseSettings.objects.get_or_create(id=1)

            # 6. Seed default DocumentSequence records idempotently
            seq_created = 0
            for doc_type, scope_key, prefix, padding, start_num, desc in DEFAULT_SEQUENCES:
                _, created = DocumentSequence.objects.get_or_create(
                    doc_type=doc_type,
                    scope_key=scope_key,
                    defaults={
                        'prefix': prefix,
                        'padding': padding,
                        'next_number': start_num,
                        'description': desc,
                    },
                )
                if created:
                    seq_created += 1

            # 7. Apply data-driven Industry Preset
            preset_summary = apply_industry_preset(
                preset_key,
                activities_enabled=('activities' in enabled_modules),
            )

            # 8. Seed Accounting COA & FiscalYear if accounting enabled
            coa_seeded = False
            if 'accounting' in enabled_modules:
                from accounting.posting_service import AccountingSeedService
                AccountingSeedService.ensure_chart_of_accounts()
                coa_seeded = True

            # 9. Seed HR defaults if hr enabled
            hr_seeded = False
            if 'hr' in enabled_modules:
                from hr.services import HRSeedService
                HRSeedService.ensure_defaults()
                hr_seeded = True

            # 10. Seed default notification rules non-destructively
            from notifications.services import NotificationService
            NotificationService.seed_default_rules(overwrite=False)

            # 11. Provision initial SuperAdmin user if requested and absent
            admin_status = 'skipped'
            if effective_username:
                sa_role = Role.objects.filter(name=Role.ROLE_SUPERADMIN).first()
                if should_create_admin:
                    User.objects.create_superuser(
                        username=effective_username,
                        email=effective_email,
                        password=admin_password,
                        name=admin_name,
                        role=sa_role,
                        is_active=True,
                    )
                    admin_status = f"created ({effective_username})"
                else:
                    admin_status = f"exists ({effective_username})"

        SettingsService.clear_cache()
        clear_module_entitlement_cache()

        self.stdout.write(self.style.SUCCESS("Company bootstrap completed successfully."))
        self.stdout.write(f"  Company       : {profile.company_name} ({profile.currency} / {profile.currency_symbol})")
        self.stdout.write(f"  Package       : {active_package} -> {', '.join(sorted(enabled_modules))}")
        self.stdout.write(
            f"  Industry      : {preset_key} (pharma_fields={preset_summary['enable_pharma_fields']}, "
            f"rep_label={preset_summary['rep_role_display_name']})"
        )
        self.stdout.write(
            f"  Seeded Data   : sequences+={seq_created}, coa={coa_seeded}, hr={hr_seeded}, "
            f"account_types+={preset_summary['account_types_created']}, "
            f"visit_templates+={preset_summary['visit_templates_created']}"
        )
        self.stdout.write(f"  SuperAdmin    : {admin_status}")

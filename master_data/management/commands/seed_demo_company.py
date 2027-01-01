"""
Idempotent Isolated Demo Environment Seeder (Phase 3 — DEMO_PREPARATION_SPEC.md).

Builds a rich, 100% synthetic 90-day commercial ERP/CRM dataset from scratch on a
clean isolated database + isolated demo media directory.

Safety Guards:
- Strictly refuses to run if `DJANGO_ENV == 'production'` or `settings.IS_PRODUCTION`
  or if the active DB name matches real production/local company DB markers.
- Refuses to seed a populated non-demo database (requires 0 Contacts & 0 SalesOrders
  unless CompanyProfile.email is already an approved fictional demo email).
- Guarantees 0 `NotificationDevice` rows (zero outbound FCM push risk).
"""

from __future__ import annotations

import io
import os
import random
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from master_data.demo_privacy import DEMO_ALLOWED_COMPANY_EMAILS, verify_demo_privacy

DEMO_MODES = {
    'general': {
        'company_name': 'شركة النخبة للتجارة والتوزيع',
        'short_name': 'النخبة',
        'tagline': 'نظام إدارة الموارد وعلاقات العملاء المتكامل',
        'email': 'info@nokhba-demo.example',
        'primary_color': '#0d9488',
        'export_prefix': 'NOKHBA',
        'preset': 'general_wholesale',
        'enable_pharma_fields': False,
        'categories': [
            ('CAT-01', 'الأجهزة المنزلية والكهربائية'),
            ('CAT-02', 'مستلزمات المكاتب والتجهيزات'),
            ('CAT-03', 'منتجات العناية والمنظفات'),
            ('CAT-04', 'العبوات والتغليف التجاري'),
        ],
        'account_types': ['تاجر جملة', 'سوبر ماركت', 'شركة تجارية', 'موزع معتمد'],
    },
    'pharma': {
        'company_name': 'ميديكال بلس للتوزيع والمستلزمات الطبية',
        'short_name': 'ميديكال بلس',
        'tagline': 'منصة التوزيع الطبي وإدارة المناديب الميدانيين',
        'email': 'info@medicalplus-demo.example',
        'primary_color': '#1d4ed8',
        'export_prefix': 'MEDPLUS',
        'preset': 'pharma_distribution',
        'enable_pharma_fields': True,
        'categories': [
            ('CAT-01', 'المستلزمات الطبية الاستهلاكية'),
            ('CAT-02', 'العناية الشخصية والجلدية'),
            ('CAT-03', 'المكملات الغذائية والفيتامينات'),
            ('CAT-04', 'أجهزة القياس والمتابعة المنزلية'),
        ],
        'account_types': ['صيدلية', 'عيادة', 'مستشفى خاص', 'مخزن توزيع طبي'],
    },
}


def _generate_demo_logo_png(path: Path, primary_color: str, short_code: str = "ERP") -> None:
    """Generate a crisp raster PNG logo compatible with both HTML templates and ReportLab PDFs."""
    h = (primary_color or '#0d9488').lstrip('#')
    try:
        rgb = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except Exception:
        rgb = (13, 148, 136)
    try:
        from PIL import Image, ImageDraw
        img = Image.new('RGBA', (240, 240), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([12, 12, 228, 228], radius=44, fill=rgb + (255,))
        draw.ellipse([52, 52, 188, 188], outline=(255, 255, 255, 220), width=8)
        draw.line([(86, 124), (112, 150), (160, 94)], fill=(255, 255, 255, 255), width=12)
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(path, format='PNG')
    except Exception:
        _generate_product_thumbnail_png(path, rgb, short_code)


def _generate_product_thumbnail_png(path: Path, bg_rgb: tuple, label_text: str) -> None:
    try:
        from PIL import Image, ImageDraw
        img = Image.new('RGB', (240, 180), color=bg_rgb)
        draw = ImageDraw.Draw(img)
        draw.rectangle([16, 16, 224, 164], outline=(255, 255, 255), width=3)
        draw.text((70, 82), label_text, fill=(255, 255, 255))
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(path, format='PNG')
    except Exception:
        # Safe minimal 1x1 PNG fallback if Pillow drawing fails
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
        )


class Command(BaseCommand):
    help = "Idempotently seed a 100% synthetic fictional 90-day demo ERP/CRM dataset on an isolated database."

    def add_arguments(self, parser):
        parser.add_argument(
            '--mode',
            choices=('general', 'pharma'),
            default='general',
            help='Demo company persona: general (default) or pharma.',
        )
        parser.add_argument(
            '--demo-password',
            default='',
            help='Demo-only password applied to all 12 fictional demo accounts (falls back to DEMO_PASSWORD env).',
        )
        parser.add_argument(
            '--verify-only',
            action='store_true',
            default=False,
            help='Run automated privacy verification without modifying database records.',
        )

    def _assert_safe_environment(self):
        env_name = os.environ.get('DJANGO_ENV', '').strip().lower()
        if env_name == 'production' or getattr(settings, 'IS_PRODUCTION', False):
            raise CommandError("BLOCKED: seed_demo_company MUST NEVER run when DJANGO_ENV=production.")

        db_name = str(settings.DATABASES.get('default', {}).get('NAME', '') or '')
        for forbidden_db in ('projecting', 'wea_local', '$wea'):
            if forbidden_db in db_name.lower():
                raise CommandError(
                    f"BLOCKED: Active database ({db_name!r}) matches a protected company database name."
                )

    def _run_quality_and_reconciliation_checks(self) -> list:
        """Read-only SYS-12 data quality, role mapping, notification, and GL reconciliation verifier."""
        from decimal import Decimal
        from accounting.reporting_service import FinancialReportingService
        from activities.models import Visit
        from django.contrib.auth import get_user_model
        from hr.models import PayrollEntry, PayrollRun
        from master_data.models import CompanyProfile
        from notifications.models import Notification
        from notifications.registry import NOTIFICATION_EVENTS_BY_CODE
        from sales.models import SalesOrder, SalesReturnOrder

        issues = []
        User = get_user_model()

        # 1. CompanyProfile phone & PNG logo
        prof = CompanyProfile.objects.filter(pk=1).first()
        if not prof or not (prof.phone or '').strip():
            issues.append("[PROFILE_PHONE] CompanyProfile.phone is empty.")
        if not prof or not str(getattr(prof, 'logo', '') or '').lower().endswith('.png'):
            issues.append(f"[PROFILE_LOGO] CompanyProfile.logo must be a ReportLab-compatible PNG (got {getattr(prof, 'logo', '')!r}).")

        # 2. Canonical demo persona role mappings
        expected_roles = {
            'admin@demo.local': ('superadmin',),
            'manager@demo.local': ('manager',),
            'accountant@demo.local': ('accountant',),
            'rep1@demo.local': ('rep', 'medical_rep'),
            'warehouse@demo.local': ('warehouse_keeper',),
            'hr@demo.local': ('hr_specialist',),
        }
        for uname, allowed_roles in expected_roles.items():
            u = User.objects.select_related('role').filter(username=uname, is_active=True).first()
            rname = (u.role.name if (u and u.role) else '')
            if not u or rname not in allowed_roles:
                issues.append(f"[DEMO_ROLE] {uname} mapped to {rname!r}, expected one of {allowed_roles}.")

        # 3. Fiscal invoice & credit note numbers + VAT presence
        missing_inv = SalesOrder.objects.filter(financial_posted=True).filter(invoice_number__isnull=True).count()
        if missing_inv:
            issues.append(f"[FISCAL_INV] {missing_inv} financially-posted SalesOrder(s) missing invoice_number.")
        missing_cn = SalesReturnOrder.objects.filter(financial_posted=True).filter(credit_note_number__isnull=True).count()
        if missing_cn:
            issues.append(f"[FISCAL_CN] {missing_cn} financially-posted SalesReturnOrder(s) missing credit_note_number.")
        if not SalesOrder.objects.filter(financial_posted=True, tax_amount__gt=Decimal('0.00')).exists():
            issues.append("[SALES_VAT] No financially-posted SalesOrder carries 14% VAT (tax_amount > 0).")

        # 4. Visits quality (duration, outcome eligibility, no hanging started visits)
        bad_dur = Visit.objects.filter(status='finished', duration__lte=0).count()
        if bad_dur:
            issues.append(f"[VISIT_DURATION] {bad_dur} finished Visit(s) have duration <= 0.")
        bad_outcome = Visit.objects.filter(status='finished', outcome_eligibility='unknown').count()
        if bad_outcome:
            issues.append(f"[VISIT_OUTCOME] {bad_outcome} finished Visit(s) have outcome_eligibility='unknown'.")
        open_started = Visit.objects.filter(status='started').count()
        if open_started:
            issues.append(f"[VISIT_OPEN] {open_started} Visit(s) left open in 'started' status.")

        # 5. Payroll run totals & fixed_allowances_amount
        zero_runs = PayrollRun.objects.filter(total_net__lte=Decimal('0.00')).count()
        if zero_runs:
            issues.append(f"[PAYROLL_TOTALS] {zero_runs} PayrollRun(s) have total_net <= 0.")
        missing_fixed = PayrollEntry.objects.filter(allowances__gt=Decimal('0.00'), fixed_allowances_amount__lte=Decimal('0.00')).count()
        if missing_fixed:
            issues.append(f"[PAYROLL_ALLOW] {missing_fixed} PayrollEntry row(s) missing fixed_allowances_amount.")

        # 6. Notifications quality (<= 4 unread, all event_codes valid & registered)
        unread_cnt = Notification.objects.filter(is_read=False).count()
        if unread_cnt > 4:
            issues.append(f"[NOTIF_UNREAD] Found {unread_cnt} unread notifications (max 4 allowed in clean demo).")
        invalid_codes = sorted({
            code for code in Notification.objects.values_list('event_code', flat=True).distinct()
            if code not in NOTIFICATION_EVENTS_BY_CODE
        })
        if invalid_codes:
            issues.append(f"[NOTIF_INVALID_CODE] Unregistered notification event_code(s): {invalid_codes}.")

        # 7. Trial Balance & AR/AP/Subledger reconciliation
        today_d = timezone.localdate()
        tb = FinancialReportingService.get_trial_balance(today_d - timedelta(days=365), today_d + timedelta(days=30))
        if not tb.get('is_balanced'):
            tb_totals = tb.get('totals') or {}
            issues.append(
                f"[TRIAL_BALANCE] Unbalanced Trial Balance: "
                f"Close DR={tb_totals.get('close_dr')} Close CR={tb_totals.get('close_cr')} "
                f"(Mov DR={tb_totals.get('mov_dr')} Mov CR={tb_totals.get('mov_cr')})."
            )
        rec_rows = FinancialReportingService.get_subledger_reconciliation()
        for row in rec_rows:
            if not row['is_matched']:
                issues.append(
                    f"[RECONCILIATION] {row['label']}: GL={row['gl_balance']} vs Subledger={row['subledger_balance']} (variance={row['variance']})."
                )
        return issues

    def handle(self, *args, **options):
        if options['verify_only']:
            report = verify_demo_privacy()
            quality_issues = self._run_quality_and_reconciliation_checks()
            all_issues = list(report['violations']) + quality_issues
            s = report['stats']
            passed = len(all_issues) == 0
            self.stdout.write(
                f"Demo Privacy & Quality Sign-Off: {'PASSED' if passed else 'FAILED'} | "
                f"Company={s['company_name']} ({s['company_email']}) | "
                f"Users={s['users_count']} | Contacts={s['contacts_count']} | "
                f"Employees={s['employees_count']} | FCM Devices={s['notification_devices_count']}"
            )
            if not passed:
                for v in all_issues:
                    self.stderr.write(f"  - {v}")
                raise CommandError(f"Demo verification failed with {len(all_issues)} violation(s).")
            return

        self._assert_safe_environment()

        mode_key = options['mode']
        mode_cfg = DEMO_MODES[mode_key]
        demo_password = (options.get('demo_password') or os.environ.get('DEMO_PASSWORD') or '').strip()
        if not demo_password:
            if getattr(settings, 'DEMO_MODE', False):
                raise CommandError(
                    "BLOCKED: DEMO_PASSWORD is required when seeding in DEMO_MODE=True. "
                    "Set DEMO_PASSWORD or pass --demo-password."
                )
            demo_password = 'LocalTestDemo!2026'

        from contacts.models import Contact
        from master_data.models import CompanyProfile
        from sales.models import SalesOrder

        existing_profile = CompanyProfile.objects.filter(pk=1).first()
        is_existing_demo = bool(
            existing_profile and (existing_profile.email or '').strip().lower() in DEMO_ALLOWED_COMPANY_EMAILS
        )
        has_business_data = Contact.objects.exists() or SalesOrder.objects.exists()

        if has_business_data and not is_existing_demo:
            raise CommandError(
                "BLOCKED: Database already contains non-demo business records "
                f"(CompanyProfile.email={getattr(existing_profile, 'email', '')!r}). "
                "Use a completely empty isolated database for seed_demo_company."
            )

        if has_business_data and is_existing_demo:
            self.stdout.write(
                f"Demo dataset already seeded for '{existing_profile.company_name}' ({existing_profile.email}). "
                "Running privacy verification (idempotent no-op)..."
            )
            self._run_privacy_assertion()
            return

        self._seed_fresh_demo(mode_key, mode_cfg, demo_password)
        self._run_privacy_assertion()

    def _run_privacy_assertion(self):
        from notifications.models import NotificationDevice
        NotificationDevice.objects.all().delete()
        report = verify_demo_privacy()
        quality_issues = self._run_quality_and_reconciliation_checks()
        all_issues = list(report['violations']) + quality_issues
        if all_issues:
            raise CommandError(f"Demo privacy/quality verification failed: {all_issues[:8]}")
        s = report['stats']
        self.stdout.write(
            self.style.SUCCESS(
                f"Demo Privacy & Quality Verification PASSED (0 violations) — "
                f"Company: {s['company_name']} | Users: {s['users_count']} | "
                f"Contacts: {s['contacts_count']} | Employees: {s['employees_count']} | "
                f"FCM Devices: {s['notification_devices_count']}"
            )
        )

    def _seed_fresh_demo(self, mode_key: str, mode_cfg: dict, demo_password: str):
        rng = random.Random(202607)
        today = timezone.localdate()
        User = get_user_model()

        # 1. Bootstrap company base via canonical command (sets Complete ERP package, preset, permissions, COA, HR defaults)
        os.environ.setdefault('DEMO_SEED_ADMIN_PW', demo_password)
        prev_pw = os.environ.get('DEMO_SEED_ADMIN_PW')
        os.environ['DEMO_SEED_ADMIN_PW'] = demo_password
        try:
            call_command(
                'bootstrap_company',
                name=mode_cfg['company_name'],
                short_name=mode_cfg['short_name'],
                tagline=mode_cfg['tagline'],
                currency='EGP',
                currency_symbol='ج.م',
                primary_color=mode_cfg['primary_color'],
                export_prefix=mode_cfg['export_prefix'],
                country_code='EG',
                phone_country_code='+20',
                package='complete_erp',
                preset=mode_cfg['preset'],
                admin_username='admin@demo.local',
                admin_email='admin@demo.local',
                admin_name='أحمد المنصور',
                admin_password_env='DEMO_SEED_ADMIN_PW',
                non_interactive=True,
                stdout=io.StringIO(),
            )
        finally:
            if prev_pw is None:
                os.environ.pop('DEMO_SEED_ADMIN_PW', None)
            else:
                os.environ['DEMO_SEED_ADMIN_PW'] = prev_pw

        from accounts.models import Role
        from accounting.models import Account, AccountingSettings, ExpenseVoucher
        from accounting.posting_service import AccountingPostingService, AccountingSeedService, FiscalPeriodService
        from accounting.services import ExpenseService
        from activities.models import (
            Agreement,
            AgreementType,
            PlannedVisitDay,
            PlannedVisitItem,
            Visit,
            VisitPlan,
            VisitTemplate,
            VisitTemplateQuestion,
        )
        from catalog.models import Product, ProductCategory
        from contacts.models import Contact, ContactAddress, ContactComment, ContactTodo
        from hr.attendance_service import AttendanceService
        from hr.models import (
            Administration,
            AttendanceExceptionRequest,
            AttendanceRecord,
            CompanyBranch,
            CompanyPolicyCategory,
            CompanyPolicyItem,
            Department,
            Employee,
            EmployeeAdjustment,
            EmployeeAdvance,
            EmployeeIncentiveAward,
            JobTitle,
            LeaveRequest,
            LeaveType,
            Meeting,
            PayrollEntry,
            PayrollRun,
            RoleSalesTargetRule,
            WorkSchedule,
        )
        from inventory.models import (
            InventoryLot,
            InventoryMemo,
            InventoryMemoItem,
            InventoryStock,
            ProductTransferRequest,
            ProductTransferRequestItem,
            Warehouse,
        )
        from master_data.models import (
            Area,
            CompanyProfile,
            ContactAccountType,
            ExpenseType,
            LocationSettings,
            SalesSettings,
        )
        from notifications.models import Notification, NotificationDevice
        from purchases.models import PurchaseOrder, PurchaseOrderItem, PurchaseReturnOrder, PurchaseReturnOrderItem
        from sales.models import Collection, CustomerAccount, CustomerTransaction, SalesOrder, SalesOrderItem, SalesReturnOrder, SalesReturnOrderItem
        from treasury.models import Vault, VaultTransaction, VendorAccount, VendorPayment, VendorTransaction

        # Ensure CompanyProfile fictional legal details & synthetic logo
        profile = CompanyProfile.get_settings()
        profile.company_name = mode_cfg['company_name']
        profile.short_name = mode_cfg['short_name']
        profile.tagline = mode_cfg['tagline']
        profile.commercial_registry = 'سجل تجاري 000000'
        profile.tax_id = '000-000-000'
        profile.phone = '01000000000'
        profile.address = 'القاهرة الجديدة — التجمع الخامس (بيانات تجريبية)'
        profile.email = mode_cfg['email']
        profile.enable_pharma_fields = mode_cfg['enable_pharma_fields']
        profile.use_batch_number = True
        profile.use_expiry_date = True

        media_root = Path(settings.MEDIA_ROOT)
        logo_rel = f"branding/demo_logo_{mode_key}.png"
        logo_path = media_root / logo_rel
        _generate_demo_logo_png(logo_path, mode_cfg['primary_color'], mode_cfg['export_prefix'])
        profile.logo = logo_rel
        profile.save()

        # Synthetic product thumbnails (4 category-coded PNGs)
        thumb_colors = [(13, 148, 136), (37, 99, 235), (217, 119, 6), (124, 58, 237)]
        thumb_rels = []
        for idx, rgb in enumerate(thumb_colors, start=1):
            rel = f"products/thumbnails/demo_cat_{idx}.png"
            _generate_product_thumbnail_png(media_root / rel, rgb, f"DEMO-{idx}")
            thumb_rels.append(rel)

        # Configure active classifications for selected mode
        for idx, at_name in enumerate(mode_cfg['account_types'], start=1):
            ContactAccountType.objects.get_or_create(
                name_normalized=at_name.strip().lower(),
                defaults={'name': at_name, 'is_active': True, 'display_order': idx},
            )

        # Configure Sales & Location Settings
        sales_cfg = SalesSettings.get_settings()
        sales_cfg.enforce_customer_credit_limit = 'warn'
        sales_cfg.save()
        loc_cfg = LocationSettings.get_settings()
        loc_cfg.tolerance = 300
        loc_cfg.save()

        # 2. Geographic Areas: 3 Governorates -> 9 Bricks
        geo_spec = [
            ('القاهرة', 'CAI', [('مدينة نصر', 'NSR', 30.0561, 31.3301), ('المعادي', 'MAD', 29.9602, 31.2569), ('التجمع الخامس', 'TAG', 30.0074, 31.4913)]),
            ('الجيزة', 'GIZ', [('الدقي', 'DOK', 30.0385, 31.2121), ('المهندسين', 'MOH', 30.0609, 31.2015), ('الشيخ زايد', 'ZAY', 30.0522, 30.9768)]),
            ('الإسكندرية', 'ALX', [('سموحة', 'SMH', 31.2156, 29.9553), ('سيدي جابر', 'SDG', 31.2202, 29.9422), ('محطة الرمل', 'RML', 31.2001, 29.9001)]),
        ]
        govs = []
        bricks = []
        brick_coords = {}
        for g_name, g_code, b_list in geo_spec:
            gov, _ = Area.objects.get_or_create(name=g_name, parent=None, defaults={'code': g_code})
            govs.append(gov)
            for b_name, b_code, lat, lng in b_list:
                br, _ = Area.objects.get_or_create(name=b_name, parent=gov, defaults={'code': b_code})
                bricks.append(br)
                brick_coords[br.id] = (Decimal(str(lat)), Decimal(str(lng)))

        # 3. Org Structure: 3 Branches, 3 Administrations, 6 Departments, 8 Job Titles
        branches_spec = [
            ('HQ-DEMO', 'المقر الرئيسي — القاهرة الجديدة', Decimal('30.0074000'), Decimal('31.4913000'), govs[0]),
            ('ALEX-01', 'فرع الإسكندرية — سموحة', Decimal('31.2156000'), Decimal('29.9553000'), govs[2]),
            ('DELTA-01', 'فرع الدلتا — المنصورة', Decimal('31.0409000'), Decimal('31.3785000'), govs[0]),
        ]
        branches = []
        for b_code, b_name, b_lat, b_lng, b_gov in branches_spec:
            br_obj, _ = CompanyBranch.objects.get_or_create(
                code=b_code,
                defaults={
                    'name': b_name,
                    'area': b_gov,
                    'latitude': b_lat,
                    'longitude': b_lng,
                    'gps_tolerance_meters': 250,
                    'is_active': True,
                },
            )
            branches.append(br_obj)
        profile.default_branch = branches[0]
        profile.save(update_fields=['default_branch'])

        admin_orgs = []
        for code, name in [('ADM-COMM', 'الإدارة التجارية'), ('ADM-FIN', 'الإدارة المالية والمخازن'), ('ADM-HR', 'الموارد البشرية والعمليات')]:
            obj, _ = Administration.objects.get_or_create(code=code, defaults={'name': name, 'is_active': True})
            admin_orgs.append(obj)

        dept_spec = [
            ('DEP-SALES', 'المبيعات الميدانية', admin_orgs[0]),
            ('DEP-KEY', 'حسابات كبار العملاء', admin_orgs[0]),
            ('DEP-FIN', 'الحسابات العامة والخزينة', admin_orgs[1]),
            ('DEP-WH', 'المخازن وسلاسل الإمداد', admin_orgs[1]),
            ('DEP-HR', 'الموارد البشرية وشؤون العاملين', admin_orgs[2]),
            ('DEP-OPS', 'العمليات الإدارية', admin_orgs[2]),
        ]
        depts = []
        for code, name, adm in dept_spec:
            obj, _ = Department.objects.get_or_create(code=code, defaults={'name': name, 'administration': adm, 'is_active': True})
            depts.append(obj)

        jt_spec = [
            ('JT-GM', 'المدير العام', depts[5]),
            ('JT-SM', 'مدير مبيعات منطقة', depts[0]),
            ('JT-CA', 'رئيس الحسابات', depts[2]),
            ('JT-AC', 'محاسب خزينة وموردين', depts[2]),
            ('JT-REP', 'مندوب مبيعات ميداني', depts[0]),
            ('JT-KREP', 'مندوب كبار العملاء', depts[1]),
            ('JT-WH', 'أمين مخزن رئيسي', depts[3]),
            ('JT-HR', 'أخصائي موارد بشرية', depts[4]),
        ]
        job_titles = []
        for code, name, dep in jt_spec:
            obj, _ = JobTitle.objects.get_or_create(title=name, defaults={'is_active': True})
            job_titles.append(obj)

        # 4. 12 Fictional Users (6 Roles) & 12 Linked Employees
        sa_role = Role.objects.get(name='superadmin')
        mgr_role = Role.objects.filter(name='manager').first() or sa_role
        acc_role = Role.objects.filter(name='accountant').first() or sa_role
        rep_role = Role.objects.filter(name__in=('rep', 'medical_rep')).first() or sa_role
        wh_role = Role.objects.filter(name='warehouse_keeper').first() or acc_role
        hr_role = Role.objects.filter(name='hr_specialist').first() or mgr_role

        admin_user = User.objects.get(username='admin@demo.local')
        admin_user.name = 'أحمد المنصور'
        admin_user.first_name = 'أحمد'
        admin_user.last_name = 'المنصور'
        admin_user.mobile = '01000001001'
        admin_user.save()

        staff_specs = [
            ('manager@demo.local', 'سارة', 'عبد الرحمن', mgr_role, [govs[0]], depts[0], job_titles[1], branches[0], Decimal('18000.00'), '01000001002'),
            ('manager2@demo.local', 'كريم', 'حسن', mgr_role, [govs[1], govs[2]], depts[0], job_titles[1], branches[1], Decimal('17500.00'), '01000001003'),
            ('accountant@demo.local', 'طارق', 'محمود', acc_role, govs, depts[2], job_titles[2], branches[0], Decimal('16000.00'), '01000001004'),
            ('accountant2@demo.local', 'ندى', 'سمير', acc_role, govs, depts[2], job_titles[3], branches[0], Decimal('12500.00'), '01000001005'),
            ('rep1@demo.local', 'عمر', 'خالد', rep_role, [bricks[0], bricks[1]], depts[0], job_titles[4], branches[0], Decimal('9500.00'), '01000001006'),
            ('rep2@demo.local', 'ياسمين', 'عادل', rep_role, [bricks[2]], depts[1], job_titles[5], branches[0], Decimal('10000.00'), '01000001007'),
            ('rep3@demo.local', 'مصطفى', 'نبيل', rep_role, [bricks[3], bricks[4]], depts[0], job_titles[4], branches[0], Decimal('9200.00'), '01000001008'),
            ('rep4@demo.local', 'مريم', 'شريف', rep_role, [bricks[5]], depts[0], job_titles[4], branches[2], Decimal('9000.00'), '01000001009'),
            ('rep5@demo.local', 'حسام', 'الدين', rep_role, [bricks[6], bricks[7], bricks[8]], depts[0], job_titles[4], branches[1], Decimal('9800.00'), '01000001010'),
            ('warehouse@demo.local', 'إبراهيم', 'فتحي', wh_role, govs, depts[3], job_titles[6], branches[0], Decimal('11000.00'), '01000001011'),
            ('hr@demo.local', 'دينا', 'يوسف', hr_role, govs, depts[4], job_titles[7], branches[0], Decimal('13000.00'), '01000001012'),
        ]

        users_by_email = {'admin@demo.local': admin_user}
        reps = []
        for uname, fn, ln, role_obj, assigned_areas, dep, jt, br, sal, ph in staff_specs:
            u, created = User.objects.get_or_create(
                username=uname,
                defaults={
                    'email': uname,
                    'name': f"{fn} {ln}",
                    'first_name': fn,
                    'last_name': ln,
                    'role': role_obj,
                    'mobile': ph,
                    'is_active': True,
                },
            )
            if created:
                u.set_password(demo_password)
                u.save()
            u.assigned_areas.set(assigned_areas)
            users_by_email[uname] = u
            if uname.startswith('rep'):
                reps.append(u)

        # Ensure 2 Work Schedules
        sched_std, _ = WorkSchedule.objects.get_or_create(
            name='الدوام الإداري القياسي (9 ص - 5 م)',
            defaults={
                'start_time': time(9, 0),
                'end_time': time(17, 0),
                'grace_minutes': 15,
                'is_active': True,
            },
        )
        sched_shift, _ = WorkSchedule.objects.get_or_create(
            name='وردية المخازن والميدان (8 ص - 4 م)',
            defaults={
                'start_time': time(8, 0),
                'end_time': time(16, 0),
                'grace_minutes': 20,
                'is_active': True,
            },
        )

        # Create 12 linked Employees
        employees = []
        emp_admin, _ = Employee.objects.get_or_create(
            employee_code='EMP-001',
            defaults={
                'full_name': 'أحمد المنصور',
                'user': admin_user,
                'department': depts[5],
                'job_title': job_titles[0],
                'assigned_branch': branches[0],
                'work_schedule': sched_std,
                'hiring_date': today - timedelta(days=540),
                'employment_status': 'active',
                'basic_salary': Decimal('28000.00'),
                'default_allowances': Decimal('3000.00'),
                'mobile': '01000001001',
                'national_id': '29001010100001',
            },
        )
        employees.append(emp_admin)
        for idx, (uname, fn, ln, _, _, dep, jt, br, sal, ph) in enumerate(staff_specs, start=2):
            u = users_by_email[uname]
            emp, _ = Employee.objects.get_or_create(
                employee_code=f"EMP-{idx:03d}",
                defaults={
                    'full_name': f"{fn} {ln}",
                    'user': u,
                    'department': dep,
                    'job_title': jt,
                    'assigned_branch': br,
                    'work_schedule': sched_shift if uname.startswith(('rep', 'warehouse')) else sched_std,
                    'hiring_date': today - timedelta(days=200 + idx * 15),
                    'employment_status': 'active',
                    'basic_salary': sal,
                    'default_allowances': Decimal('1000.00'),
                    'mobile': ph,
                    'national_id': f"295010101{idx:05d}",
                },
            )
            employees.append(emp)

        # 5. Catalog: 4 Categories, 20 Products (SKU-101..120)
        cats = []
        for c_code, c_name in mode_cfg['categories']:
            c, _ = ProductCategory.objects.get_or_create(code=c_code, defaults={'name': c_name})
            cats.append(c)

        product_names_general = [
            'طقم تجهيز مكتبي فاخر', 'جهاز تنقية هواء منزلي', 'وحدة إضاءة LED اقتصادية', 'منظم مستندات معدني',
            'غلاية مياه كهربائية ذكية', 'طابعة حرارية للفواتير', 'جهاز باركود لاسلكي', 'ميزان رقمي تجاري',
            'عبوة منظف متعدد الاستخدامات 5 لتر', 'مجموعة تعقيم وتطهير مكتبي', 'ورق طباعة عالي الجودة A4', 'كرتونة تغليف قياسية 50 قطعة',
            'شريط لاصق صناعي مقوى', 'صندوق حفظ بلاستيكي محكم', 'مروحة مكتب هادئة', 'محول طاقة متعدد المخارج',
            'حقيبة مستندات مقاومة للماء', 'موزع مياه ساخن وبارد', 'أداة تغليف حراري مدمجة', 'طقم أدوات صيانة مكتبية',
        ]
        product_names_pharma = [
            'جهاز قياس ضغط رقمي برو', 'جهاز قياس سكر الدم الذكي', 'مقياس حرارة بالأشعة تحت الحمراء', 'بخاخ مرطب طبي يومي',
            'كريم حماية وترطيب طبي', 'غسول لطيف للبشرة الحساسة', 'فيتامين د3 تركيز 1000 وحدة', 'أوميجا 3 كبسولات نقية',
            'مكمل زنك وفيتامين سي', 'ضمادات طبية معقمة (50 قطعة)', 'قفازات فحص نيتريل (100 قطعة)', 'كمامات طبية ثلاثية الطبقات',
            'محلول معقم لليدين 500 مل', 'شاش طبي معقم مقاس متوسط', 'لاصق طبي مضاد للحساسية', 'جهاز استنشاق بخار منزلي',
            'كمادات جل بارد وساخن', 'قطن طبي نقي 250 جم', 'حقيبة إسعافات أولية متكاملة', 'محلول ملحي معقم 500 مل',
        ]
        p_names = product_names_pharma if mode_key == 'pharma' else product_names_general
        products = []
        for i, p_name in enumerate(p_names):
            cat_idx = i % len(cats)
            cost = Decimal(str(45 + (i * 17) % 180)).quantize(Decimal('0.01'))
            price = (cost * Decimal('1.45')).quantize(Decimal('0.01'))
            # Apply Egyptian standard 14% VAT to taxable commercial items; keep 4 items 0% tax-exempt
            tax_pct = Decimal('14.00') if i < 16 else Decimal('0.00')
            prod, _ = Product.objects.get_or_create(
                sku_code=f"SKU-{101 + i}",
                defaults={
                    'name': p_name,
                    'category': cats[cat_idx],
                    'default_purchase_cost': cost,
                    'retail_price': price,
                    'tax_percentage': tax_pct,
                    'thumbnail': thumb_rels[cat_idx],
                    'is_active': True,
                },
            )
            products.append(prod)

        # 6. Warehouses (1 Main + 2 Branch + 5 Rep Warehouses) & Stock + FEFO Lots
        wh_main, _ = Warehouse.objects.get_or_create(code='WH-MAIN', defaults={'name': 'المخزن الرئيسي — القاهرة الجديدة', 'is_main': True, 'area': govs[0], 'is_active': True})
        wh_alex, _ = Warehouse.objects.get_or_create(code='WH-ALEX', defaults={'name': 'مخزن فرع الإسكندرية', 'is_main': False, 'area': govs[2], 'is_active': True})
        wh_delta, _ = Warehouse.objects.get_or_create(code='WH-DELTA', defaults={'name': 'مخزن فرع الدلتا', 'is_main': False, 'area': govs[1], 'is_active': True})
        rep_warehouses = []
        for idx, rep_u in enumerate(reps, start=1):
            rwh = Warehouse.objects.filter(assigned_user=rep_u).first()
            if not rwh:
                rwh, _ = Warehouse.objects.get_or_create(
                    code=f'WH-REP-{idx}',
                    defaults={'name': f'مخزن المندوب {rep_u.get_full_name()}', 'is_rep_warehouse': True, 'assigned_user': rep_u, 'is_active': True},
                )
            rep_warehouses.append(rwh)

        for p_idx, prod in enumerate(products):
            # 2 intentional low-stock items (qty <= 5) for demo alerts
            qty_main = Decimal('4.00') if p_idx in (18, 19) else Decimal(str(120 + p_idx * 10))
            st_main, _ = InventoryStock.objects.get_or_create(
                warehouse=wh_main, product=prod,
                defaults={'qty_on_hand': qty_main, 'product_cost': prod.default_purchase_cost},
            )
            InventoryLot.objects.get_or_create(
                stock=st_main, batch_number=f"LOT-{prod.sku_code}-A",
                defaults={'expiry_date': today + timedelta(days=90 + p_idx * 15), 'quantity': qty_main},
            )
            InventoryStock.objects.get_or_create(
                warehouse=wh_alex, product=prod,
                defaults={'qty_on_hand': Decimal('45.00'), 'product_cost': prod.default_purchase_cost},
            )
            InventoryStock.objects.get_or_create(
                warehouse=wh_delta, product=prod,
                defaults={'qty_on_hand': Decimal('35.00'), 'product_cost': prod.default_purchase_cost},
            )
            for rwh in rep_warehouses:
                InventoryStock.objects.get_or_create(
                    warehouse=rwh, product=prod,
                    defaults={'qty_on_hand': Decimal('15.00'), 'product_cost': prod.default_purchase_cost},
                )

        # 7. Vaults: 1 Central Cash + 2 Bank + 5 Rep Custody Vaults
        AccountingSeedService.ensure_chart_of_accounts()
        acc_cash = Account.objects.get(code='1110')
        acc_bank = Account.objects.get(code='1120')
        acc_custody = Account.objects.get(code='1130')

        v_cash, _ = Vault.objects.get_or_create(
            name='الخزنة الرئيسية النقدية',
            defaults={'vault_type': 'cash', 'current_balance': Decimal('185000.00'), 'gl_account': acc_cash, 'is_active': True},
        )
        v_bank1, _ = Vault.objects.get_or_create(
            name='حساب البنك التجاري التجريبي',
            defaults={
                'vault_type': 'bank', 'bank_name': 'البنك التجاري التجريبي',
                'account_number': '000011112222', 'iban': 'EG000000000000000000000000001',
                'current_balance': Decimal('420000.00'), 'gl_account': acc_bank, 'is_active': True,
            },
        )
        v_wallet, _ = Vault.objects.get_or_create(
            name='محفظة التحصيل الإلكترونية',
            defaults={'vault_type': 'wallet', 'bank_name': 'محفظة تجريبية', 'account_number': '01000009999', 'current_balance': Decimal('42500.00'), 'gl_account': acc_bank, 'is_active': True},
        )
        rep_vaults = []
        for rep_u in reps:
            rv = Vault.objects.filter(assigned_user=rep_u, is_rep_vault=True).first()
            if not rv:
                rv = Vault.objects.create(
                    name=f'عهدة تحصيل {rep_u.get_full_name()}',
                    vault_type='cash', is_rep_vault=True, assigned_user=rep_u,
                    current_balance=Decimal('12000.00'), gl_account=acc_custody, is_active=True,
                )
            rep_vaults.append(rv)

        # 8. Contacts: 45 Customers (32 active incl. 8 Gold VIP, 10 leads, 3 inactive) + 8 Suppliers
        first_prefixes = ['مؤسسة', 'شركة', 'مركز', 'مجموعة', 'متجر'] if mode_key == 'general' else ['صيدلية', 'عيادة', 'مركز طبي', 'مستشفى']
        biz_names = [
            'الأمل', 'النور', 'الرواد', 'الصفوة', 'الريادة', 'المستقبل', 'التقدم', 'الإخلاص',
            'الوفاء', 'السلام', 'الشفاء', 'البركة', 'المتحدة', 'العصرية', 'الذهبية', 'الماسية',
            'الشروق', 'الغد', 'الندى', 'النسيم', 'الأفق', 'القمة', 'الدار', 'البيان',
            'العالمية', 'الأولى', 'الحياة', 'اليسر', 'الإبداع', 'الثقة', 'الرائدة', 'المنارة',
            'الكرامة', 'الزهرة', 'الفتح', 'النيل', 'الدلتا', 'الشرق', 'الغرب', 'الوادي',
            'السعادة', 'الازدهار', 'الابتكار', 'التكامل', 'التميّز',
        ]
        customers_active = []
        customers_lead = []
        all_customers = []
        atypes = mode_cfg['account_types']
        for i in range(45):
            br = bricks[i % len(bricks)]
            lat_base, lng_base = brick_coords[br.id]
            lat = (lat_base + Decimal(str(round((i % 7 - 3) * 0.0018, 6)))).quantize(Decimal('0.0000001'))
            lng = (lng_base + Decimal(str(round((i % 5 - 2) * 0.0018, 6)))).quantize(Decimal('0.0000001'))
            if i < 32:
                status = 'customer'
                is_gold = (i < 8)
            elif i < 42:
                status = 'lead'
                is_gold = False
            else:
                status = 'inactive'
                is_gold = False

            c = Contact.objects.create(
                name=f"{first_prefixes[i % len(first_prefixes)]} {biz_names[i]} التجريبية",
                contact_type='organization',
                is_customer=True,
                is_supplier=False,
                status=status,
                is_gold=is_gold,
                account_type=atypes[i % len(atypes)],
                mobile=f"0101000{1000 + i}",
                email=f"client{i + 1}@demo-client.example",
                area=br.parent,
                brick=br,
                credit_limit=Decimal('50000.00') if is_gold else Decimal('20000.00'),
                created_by=reps[i % len(reps)],
            )
            ContactAddress.objects.create(
                contact=c, title='العنوان الرئيسي', is_main=True,
                street_address=f"شارع تجريبي رقم {i + 10} — {br.name}",
                area=br.parent, brick=br, sub_area=br.name,
                latitude=lat, longitude=lng,
            )
            if i < 12:
                ContactComment.objects.create(contact=c, author=reps[i % len(reps)], text='متابعة دورية ممتازة وطلب مستقر شهرياً.')
                ContactTodo.objects.create(contact=c, title='مراجعة عرض الأسعار وتحصيل الدفعة القادمة', due_date=today + timedelta(days=3), created_by=reps[i % len(reps)])
            all_customers.append(c)
            if status == 'customer':
                customers_active.append(c)
            elif status == 'lead':
                customers_lead.append(c)

        suppliers = []
        for s_idx in range(8):
            br = bricks[s_idx % len(bricks)]
            sup = Contact.objects.create(
                name=f"مورد التوريدات التجارية رقم {s_idx + 1} (تجريبي)",
                contact_type='organization',
                is_customer=False,
                is_supplier=True,
                status='customer',
                mobile=f"0102000{2000 + s_idx}",
                email=f"supplier{s_idx + 1}@demo-supplier.example",
                area=br.parent,
                brick=br,
                created_by=users_by_email['accountant@demo.local'],
            )
            ContactAddress.objects.create(
                contact=sup, title='مقر المورد', is_main=True,
                street_address=f"المنطقة الصناعية التجريبية — قطعة {s_idx + 1}",
                area=br.parent, brick=br, sub_area=br.name,
            )
            VendorAccount.get_or_create_for_supplier(sup)
            suppliers.append(sup)

        # 9. Enable Accounting GL Auto-Post & Prepare Opening Balance Reconciliation Tracker
        from django.db.models import F, Sum
        from activities.visit_outcome import sync_visit_outcome_fields
        from sales.services import SalesOrderService, SalesReturnOrderService

        acc_cfg = AccountingSettings.get_settings()
        acc_cfg.auto_post_operational_entries = True
        acc_cfg.cutover_date = today - timedelta(days=95)
        acc_cfg.require_expense_approval_above = Decimal('5000.00')
        acc_cfg.save()

        open_date = today - timedelta(days=92)
        FiscalPeriodService.ensure_fiscal_year(open_date.year)
        FiscalPeriodService.ensure_fiscal_year(today.year)

        # Capture exact initial vault balances & subledger inventory value before transactional GL postings
        init_cash_gl = v_cash.current_balance
        init_bank_gl = v_bank1.current_balance + v_wallet.current_balance
        init_custody_gl = sum((rv.current_balance for rv in rep_vaults), Decimal('0.00'))
        target_sub_inv = (
            InventoryStock.objects.aggregate(t=Sum(F('qty_on_hand') * F('product_cost')))['t']
            or Decimal('0.00')
        ).quantize(Decimal('0.01'))
        net_inv_gl_delta = Decimal('0.00')

        # 10. Manual Memos (8) & Inter-Warehouse Transfers (6)
        for m_i in range(8):
            memo = InventoryMemo.objects.create(
                memo_number=f"MEMO-DEMO-{m_i + 1:03d}",
                memo_type='inward' if m_i % 2 == 0 else 'outward',
                warehouse=wh_main,
                statement=f"إذن مخزني تجريبي رقم {m_i + 1}",
                status='applied',
                applied_at=timezone.now() - timedelta(days=m_i * 5),
                created_by=users_by_email['warehouse@demo.local'],
            )
            InventoryMemoItem.objects.create(
                memo=memo, product=products[m_i], quantity=Decimal('5.00'),
                unit_cost=products[m_i].default_purchase_cost,
            )
        for t_i in range(6):
            tr = ProductTransferRequest.objects.create(
                reference_number=f"TRF-DEMO-{t_i + 1:03d}",
                source_warehouse=wh_main,
                destination_warehouse=rep_warehouses[t_i % len(rep_warehouses)],
                status='completed',
                notes=f"تحويل مخزني تجريبي #{t_i + 1}",
                requesting_user=users_by_email['warehouse@demo.local'],
                approved_by=admin_user,
                executed_by=admin_user,
            )
            ProductTransferRequestItem.objects.create(
                request=tr,
                product=products[t_i],
                requested_quantity=Decimal('10.00'),
                approved_quantity=Decimal('10.00'),
                transferred_quantity=Decimal('10.00'),
            )

        # 11. Purchases: 14 Purchase Orders + 2 Purchase Returns + 10 Vendor Payments (100% AP + GL reconciled)
        pos = []
        po_returned_map = {}
        for p_i in range(14):
            sup = suppliers[p_i % len(suppliers)]
            po_date = today - timedelta(days=max(1, 85 - p_i * 6))
            st_val = 'settled' if p_i < 8 else ('picked' if p_i < 12 else 'pending')
            prod_a = products[p_i % len(products)]
            qty = Decimal(str(15 + (p_i % 4) * 5))
            po = PurchaseOrder.objects.create(
                order_number=f"PO-DEMO-{p_i + 1:04d}",
                supplier=sup,
                target_warehouse=wh_main,
                order_date=po_date,
                due_date=po_date + timedelta(days=30),
                status=st_val,
                stock_posted=(st_val in ('picked', 'settled')),
                financial_posted=(st_val in ('picked', 'settled')),
                invoiced_at=timezone.now() if st_val == 'settled' else None,
                created_by=users_by_email['accountant@demo.local'],
                approved_by=admin_user if st_val != 'pending' else None,
            )
            PurchaseOrderItem.objects.create(order=po, product=prod_a, quantity=qty, unit_price=prod_a.default_purchase_cost)
            po.recalculate_totals()
            po.refresh_from_db()
            total_val = po.grand_total
            if st_val in ('picked', 'settled'):
                va = VendorAccount.get_or_create_for_supplier(sup)
                va.current_balance += total_val
                va.last_transaction_date = po_date
                va.save()
                VendorTransaction.objects.create(
                    account=va, purchase_order=po, transaction_type='credit', reason='purchase',
                    credit=total_val, running_balance=va.current_balance,
                    transaction_date=po_date, description=f"فاتورة شراء {po.order_number}",
                    created_by=users_by_email['accountant@demo.local'],
                )
                AccountingPostingService.post_journal_entry(
                    entry_date=po_date,
                    description=f"إثبات فاتورة شراء {po.order_number} — {sup.name}",
                    lines_data=[
                        {'account': '1300', 'debit': total_val, 'credit': Decimal('0.00')},
                        {'account': '2100', 'debit': Decimal('0.00'), 'credit': total_val, 'contact': sup},
                    ],
                    user=users_by_email['accountant@demo.local'],
                    source_type='purchase_order',
                    source_model='purchaseorder',
                    source_id=po.pk,
                    source_event_key=f"demo:po:{po.pk}",
                    allow_control_account=True,
                )
                net_inv_gl_delta += total_val
            pos.append(po)

        for r_i in range(2):
            orig_po = pos[r_i]
            orig_it = orig_po.items.first()
            ret_val = (Decimal('2.00') * orig_it.unit_price).quantize(Decimal('0.01'))
            pr_date = min(today, orig_po.order_date + timedelta(days=3))
            pr = PurchaseReturnOrder.objects.create(
                order_number=f"PR-DEMO-{r_i + 1:04d}",
                purchase_order=orig_po,
                supplier=orig_po.supplier,
                warehouse=wh_main,
                order_date=pr_date,
                status='settled',
                stock_posted=True,
                financial_posted=True,
                created_by=users_by_email['accountant@demo.local'],
            )
            PurchaseReturnOrderItem.objects.create(
                return_order=pr, original_item=orig_it, product=orig_it.product,
                quantity=Decimal('2.00'), unit_price=orig_it.unit_price, total_price=ret_val,
            )
            pr.recalculate_totals()
            pr.refresh_from_db()
            ret_total = pr.grand_total
            po_returned_map[orig_po.pk] = po_returned_map.get(orig_po.pk, Decimal('0.00')) + ret_total

            va = VendorAccount.get_or_create_for_supplier(orig_po.supplier)
            va.current_balance -= ret_total
            va.last_transaction_date = pr_date
            va.save()
            VendorTransaction.objects.create(
                account=va, purchase_order=orig_po, transaction_type='debit', reason='purchase_return',
                debit=ret_total, running_balance=va.current_balance,
                transaction_date=pr_date, description=f"مرتجع مشتريات {pr.order_number}",
                created_by=users_by_email['accountant@demo.local'],
            )
            AccountingPostingService.post_journal_entry(
                entry_date=pr_date,
                description=f"إثبات مرتجع مشتريات {pr.order_number} — {orig_po.supplier.name}",
                lines_data=[
                    {'account': '2100', 'debit': ret_total, 'credit': Decimal('0.00'), 'contact': orig_po.supplier},
                    {'account': '1300', 'debit': Decimal('0.00'), 'credit': ret_total},
                ],
                user=users_by_email['accountant@demo.local'],
                source_type='purchase_return',
                source_model='purchasereturnorder',
                source_id=pr.pk,
                source_event_key=f"demo:pr:{pr.pk}",
                allow_control_account=True,
            )
            net_inv_gl_delta -= ret_total

        for vp_i in range(10):
            po = pos[vp_i]
            po_rem = max(Decimal('0.00'), po.grand_total - po_returned_map.get(po.pk, Decimal('0.00')))
            va = VendorAccount.get_or_create_for_supplier(po.supplier)
            amt = min((po_rem * Decimal('0.60')).quantize(Decimal('0.01')), va.current_balance)
            if amt <= Decimal('0.00'):
                continue
            vp_date = min(today, po.order_date + timedelta(days=5))
            vlt = v_bank1 if vp_i % 2 == 0 else v_cash
            vp = VendorPayment.objects.create(
                supplier=po.supplier, purchase_order=po, vault=vlt,
                amount=amt, payment_date=vp_date, payment_method='bank_transfer' if vlt == v_bank1 else 'cash',
                status='cleared', notes=f"سداد دفعة مورد لأمر {po.order_number}",
                created_by=users_by_email['accountant2@demo.local'],
            )
            va.current_balance -= amt
            va.last_transaction_date = vp_date
            va.save()
            VendorTransaction.objects.create(
                account=va, purchase_order=po, vendor_payment=vp, transaction_type='debit', reason='payment',
                debit=amt, running_balance=va.current_balance,
                transaction_date=vp_date, description=f"دفعة سداد مورد {po.order_number}",
                created_by=users_by_email['accountant2@demo.local'],
            )
            prev_b = vlt.current_balance
            vlt.current_balance -= amt
            vlt.save(update_fields=['current_balance'])
            VaultTransaction.objects.create(
                vault=vlt, transaction_type='outflow', amount=amt,
                previous_balance=prev_b, running_balance=vlt.current_balance,
                description=f"دفعة مورد {po.supplier.name}", reference_type='vendor_payment',
                created_by=users_by_email['accountant2@demo.local'],
            )
            AccountingPostingService.post_journal_entry(
                entry_date=vp_date,
                description=f"سداد مورد {po.supplier.name} — {po.order_number}",
                lines_data=[
                    {'account': '2100', 'debit': amt, 'credit': Decimal('0.00'), 'contact': po.supplier},
                    {'account': AccountingPostingService.get_vault_gl_account(vlt), 'debit': Decimal('0.00'), 'credit': amt, 'vault': vlt},
                ],
                user=users_by_email['accountant2@demo.local'],
                source_type='vendor_payment',
                source_model='vendorpayment',
                source_id=vp.pk,
                source_event_key=f"demo:vp:{vp.pk}",
                allow_control_account=True,
            )

        # 12. Sales: 65 Sales Orders (14% VAT + real INV-YYYY-XXXXX fiscal numbers, realistic newest orders)
        #     + 5 Sales Returns (real CN-YYYY-XXXXX credit notes + AR/GL) + 45 Collections + 2 Settlements
        sos = []
        posted_sos = []
        so_returned_map = {}
        for s_i in range(65):
            cust = customers_active[s_i % len(customers_active)]
            rep_u = reps[s_i % len(reps)]
            so_date = today - timedelta(days=max(0, 88 - int(s_i * 1.35)))
            # Place historical rejected/pending earlier so the NEWEST orders are realistic invoiced
            # orders spanning unpaid, partially paid, and fully paid states!
            if s_i < 3:
                st = 'rejected'
            elif s_i < 10:
                st = 'pending'
            elif s_i < 23:
                st = 'delivered'
            else:
                st = 'invoiced'
            prod = products[(s_i * 3) % len(products)]
            qty = Decimal(str(3 + (s_i % 6)))
            is_posted = st in ('delivered', 'invoiced')
            so = SalesOrder.objects.create(
                customer=cust,
                delivery_address=cust.main_address,
                source_warehouse=wh_main,
                order_date=so_date,
                due_date=so_date + timedelta(days=21),
                status=st,
                stock_posted=is_posted,
                financial_posted=is_posted,
                created_by=rep_u,
                approved_by=users_by_email['manager@demo.local'] if is_posted else None,
            )
            SalesOrderItem.objects.create(
                order=so,
                product=prod,
                quantity=qty,
                unit_price=prod.retail_price,
                tax_percentage=prod.tax_percentage,
            )
            so.recalculate_totals()
            so.refresh_from_db()
            if is_posted:
                SalesOrderService._assign_invoice_number_if_missing(so, invoice_date=so_date)
                so.save(update_fields=['invoice_number', 'invoice_date'])
                grand_val = so.grand_total
                tax_val = so.tax_amount
                net_rev = (grand_val - tax_val).quantize(Decimal('0.01'))

                ca = CustomerAccount.get_or_create_for_customer(cust)
                ca.current_balance += grand_val
                ca.last_transaction_date = so_date
                ca.save()
                CustomerTransaction.objects.create(
                    account=ca, sales_order=so, transaction_type='debit', reason='sales',
                    debit=grand_val, running_balance=ca.current_balance,
                    transaction_date=so_date,
                    description=f"فاتورة مبيعات {so.invoice_number} (أمر بيع #{so.order_number})",
                    created_by=rep_u,
                )
                cogs_val = (qty * prod.default_purchase_cost).quantize(Decimal('0.01'))
                so_gl_lines = [
                    {'account': '1200', 'debit': grand_val, 'credit': Decimal('0.00'), 'contact': cust},
                    {'account': '4100', 'debit': Decimal('0.00'), 'credit': net_rev, 'contact': cust},
                ]
                if tax_val > Decimal('0.00'):
                    so_gl_lines.append({'account': '2220', 'debit': Decimal('0.00'), 'credit': tax_val, 'contact': cust})
                so_gl_lines.extend([
                    {'account': '5100', 'debit': cogs_val, 'credit': Decimal('0.00')},
                    {'account': '1300', 'debit': Decimal('0.00'), 'credit': cogs_val},
                ])
                AccountingPostingService.post_journal_entry(
                    entry_date=so_date,
                    description=f"إثبات مبيعات وتكلفة {so.invoice_number} — {cust.name}",
                    lines_data=so_gl_lines,
                    user=rep_u,
                    source_type='sales_order',
                    source_model='salesorder',
                    source_id=so.pk,
                    source_event_key=f"demo:so:{so.pk}",
                    allow_control_account=True,
                )
                net_inv_gl_delta -= cogs_val
                posted_sos.append(so)
            sos.append(so)

        # 5 Sales Returns with real CN-YYYY-00001 fiscal credit notes + AR & GL reversals
        for sr_i in range(5):
            orig_so = posted_sos[sr_i]
            orig_it = orig_so.items.first()
            cond = 'damaged' if sr_i == 4 else 'resalable'
            sr_date = min(today, orig_so.order_date + timedelta(days=2))
            sr = SalesReturnOrder.objects.create(
                sales_order=orig_so,
                customer=orig_so.customer,
                target_warehouse=wh_main,
                order_date=sr_date,
                status='settled',
                stock_posted=True,
                financial_posted=True,
                created_by=orig_so.created_by,
            )
            SalesReturnOrderItem.objects.create(
                order=sr, original_item=orig_it, product=orig_it.product,
                condition=cond, quantity=Decimal('1.00'),
                unit_price=orig_it.unit_price,
                tax_percentage=orig_it.tax_percentage,
            )
            sr.recalculate_totals()
            sr.refresh_from_db()
            SalesReturnOrderService._assign_credit_note_number_if_missing(sr, cn_date=sr_date)
            sr.save(update_fields=['credit_note_number', 'credit_note_date'])
            ret_grand = sr.grand_total
            ret_tax = sr.tax_amount
            ret_net = (ret_grand - ret_tax).quantize(Decimal('0.01'))
            so_returned_map[orig_so.pk] = so_returned_map.get(orig_so.pk, Decimal('0.00')) + ret_grand

            ca = CustomerAccount.get_or_create_for_customer(orig_so.customer)
            ca.current_balance -= ret_grand
            ca.last_transaction_date = sr_date
            ca.save()
            CustomerTransaction.objects.create(
                account=ca, sales_return_order=sr, transaction_type='credit', reason='sales_return',
                credit=ret_grand, running_balance=ca.current_balance,
                transaction_date=sr_date,
                description=f"إشعار دائن {sr.credit_note_number} مرتجع مبيعات {sr.order_number} (أمر بيع #{orig_so.order_number})",
                created_by=orig_so.created_by,
            )
            ret_cogs = orig_it.product.default_purchase_cost.quantize(Decimal('0.01'))
            sr_gl_lines = [
                {'account': '4110', 'debit': ret_net, 'credit': Decimal('0.00'), 'contact': orig_so.customer},
            ]
            if ret_tax > Decimal('0.00'):
                sr_gl_lines.append({'account': '2220', 'debit': ret_tax, 'credit': Decimal('0.00'), 'contact': orig_so.customer})
            sr_gl_lines.append({'account': '1200', 'debit': Decimal('0.00'), 'credit': ret_grand, 'contact': orig_so.customer})
            if cond == 'resalable':
                sr_gl_lines.extend([
                    {'account': '1300', 'debit': ret_cogs, 'credit': Decimal('0.00')},
                    {'account': '5100', 'debit': Decimal('0.00'), 'credit': ret_cogs},
                ])
                net_inv_gl_delta += ret_cogs
            else:
                sr_gl_lines.extend([
                    {'account': '5300', 'debit': ret_cogs, 'credit': Decimal('0.00')},
                    {'account': '5100', 'debit': Decimal('0.00'), 'credit': ret_cogs},
                ])
            AccountingPostingService.post_journal_entry(
                entry_date=sr_date,
                description=f"إشعار دائن {sr.credit_note_number} مرتجع مبيعات — {orig_so.customer.name}",
                lines_data=sr_gl_lines,
                user=orig_so.created_by,
                source_type='sales_return',
                source_model='salesreturnorder',
                source_id=sr.pk,
                source_event_key=f"demo:sr:{sr.pk}",
                allow_control_account=True,
            )

        # Collections across posted Sales Orders:
        # - Older orders mostly collected (70%-100%)
        # - Newest 6 posted orders cleanly showcase ALL 3 live states:
        #   [-6, -5] fully paid (100%), [-4, -3] partially paid (50%), [-2, -1] invoiced/unpaid (0%)
        total_posted = len(posted_sos)
        for p_idx, so in enumerate(posted_sos):
            order_rem = max(Decimal('0.00'), so.grand_total - so_returned_map.get(so.pk, Decimal('0.00')))
            if order_rem <= Decimal('0.00'):
                continue
            if p_idx >= total_posted - 2:
                # Newest 2 orders: invoiced & unpaid (realistic remaining balance!)
                continue
            elif p_idx >= total_posted - 4:
                # Next 2 newest orders: partially paid (50%)
                ratio = Decimal('0.50')
                target_pay_status = 'partial'
            elif p_idx >= total_posted - 6:
                # Next 2 newest orders: fully paid (100%)
                ratio = Decimal('1.00')
                target_pay_status = 'paid'
            elif p_idx < 38:
                ratio = Decimal('1.00') if p_idx % 3 == 0 else Decimal('0.70')
                target_pay_status = 'paid' if ratio == Decimal('1.00') else 'partial'
            else:
                continue

            ca = CustomerAccount.get_or_create_for_customer(so.customer)
            amt = min((order_rem * ratio).quantize(Decimal('0.01')), order_rem, ca.current_balance)
            if amt <= Decimal('0.00'):
                continue
            c_date = min(today, so.order_date + timedelta(days=4))
            vlt = rep_vaults[p_idx % len(rep_vaults)] if p_idx % 3 == 0 else (v_cash if p_idx % 2 == 0 else v_bank1)
            col = Collection.objects.create(
                sales_order=so,
                customer=so.customer,
                vault=vlt,
                amount=amt,
                collection_date=c_date,
                payment_method='bank_transfer' if vlt == v_bank1 else 'cash',
                notes=f"تحصيل تجريبي لفاتورة {so.invoice_number or so.order_number}",
                created_by=so.created_by,
            )
            so.payment_status = target_pay_status
            so.save(update_fields=['payment_status'])

            ca.current_balance -= amt
            ca.last_transaction_date = c_date
            ca.save()
            CustomerTransaction.objects.create(
                account=ca, sales_order=so,
                transaction_type='credit', reason='collection',
                credit=amt, running_balance=ca.current_balance,
                transaction_date=c_date,
                description=f"تحصيل نقدي لفاتورة {so.invoice_number or so.order_number}",
                created_by=so.created_by,
            )
            prev_b = vlt.current_balance
            vlt.current_balance += amt
            vlt.save(update_fields=['current_balance'])
            VaultTransaction.objects.create(
                vault=vlt, transaction_type='inflow', amount=amt,
                previous_balance=prev_b, running_balance=vlt.current_balance,
                description=f"تحصيل من العميل {so.customer.name}", reference_type='collection',
                created_by=so.created_by,
            )
            AccountingPostingService.post_journal_entry(
                entry_date=c_date,
                description=f"تحصيل عميل {so.customer.name} — {so.invoice_number or so.order_number}",
                lines_data=[
                    {'account': AccountingPostingService.get_vault_gl_account(vlt), 'debit': amt, 'credit': Decimal('0.00'), 'vault': vlt},
                    {'account': '1200', 'debit': Decimal('0.00'), 'credit': amt, 'contact': so.customer},
                ],
                user=so.created_by,
                source_type='collection',
                source_model='collection',
                source_id=col.pk,
                source_event_key=f"demo:col:{col.pk}",
                allow_control_account=True,
            )

        # 2 non-cash customer settlements (with matching GL entries -> 0.00 AR variance!)
        settled_cnt = 0
        for cust in customers_active:
            if settled_cnt >= 2:
                break
            ca = CustomerAccount.get_or_create_for_customer(cust)
            if ca.current_balance < Decimal('150.00'):
                continue
            s_amt = Decimal('150.00')
            s_date = today - timedelta(days=5)
            ca.current_balance -= s_amt
            ca.save()
            CustomerTransaction.objects.create(
                account=ca, transaction_type='credit', reason='settlement',
                credit=s_amt, running_balance=ca.current_balance,
                transaction_date=s_date,
                description='خصم تسوية حساب غير نقدي',
                created_by=users_by_email['accountant@demo.local'],
            )
            AccountingPostingService.post_journal_entry(
                entry_date=s_date,
                description=f"تسوية غير نقدية لحساب العميل {cust.name}",
                lines_data=[
                    {'account': '4110', 'debit': s_amt, 'credit': Decimal('0.00'), 'contact': cust},
                    {'account': '1200', 'debit': Decimal('0.00'), 'credit': s_amt, 'contact': cust},
                ],
                user=users_by_email['accountant@demo.local'],
                source_type='customer_settlement',
                source_event_key=f"demo:cust_settle:{cust.pk}:{settled_cnt}",
                allow_control_account=True,
            )
            settled_cnt += 1

        VaultTransaction.objects.create(
            vault=v_wallet, transaction_type='settlement', amount=Decimal('500.00'),
            previous_balance=v_wallet.current_balance, running_balance=v_wallet.current_balance,
            description='تسوية مطابقة محفظة تجريبية', reference_type='vault_zero_balance',
            created_by=admin_user,
        )

        # 13. Field Activities: 2 Visit Templates, 18 Visit Plans, 120 Visits, 8 Agreements
        tpl_gen, _ = VisitTemplate.objects.get_or_create(
            name='زيارة متابعة مبيعات قياسية',
            defaults={'display_name_ar': 'زيارة متابعة مبيعات قياسية', 'active': True, 'enable_product_detailing': True},
        )
        tpl_key, _ = VisitTemplate.objects.get_or_create(
            name='زيارة كبار العملاء والاتفاقيات',
            defaults={'display_name_ar': 'زيارة كبار العملاء والاتفاقيات', 'active': True, 'enable_product_detailing': True},
        )
        for tpl in (tpl_gen, tpl_key):
            if not tpl.questions.filter(system_key='visit_outcome').exists():
                VisitTemplateQuestion.objects.create(
                    template=tpl, system_key='visit_outcome',
                    text_ar='نتيجة الزيارة', text_en='Visit Outcome',
                    question_type='single_choice',
                    options=[
                        {'value': 'successful', 'text_ar': 'زيارة ناجحة', 'text_en': 'Successful Visit'},
                        {'value': 'unsuccessful', 'text_ar': 'زيارة غير ناجحة', 'text_en': 'Unsuccessful Visit'},
                    ],
                    is_required=True, order=1,
                )
            for q_ord, q_txt in [
                (2, 'هل تم استعراض العروض والمنتجات الجديدة؟'),
                (3, 'مستوى رضا العميل عن التوريد'),
                (4, 'ملاحظات وتوصيات الزيارة'),
            ]:
                VisitTemplateQuestion.objects.get_or_create(
                    template=tpl, text_ar=q_txt,
                    defaults={'question_type': 'text', 'order': q_ord},
                )
        q_out_gen = tpl_gen.questions.get(system_key='visit_outcome')
        q_out_key = tpl_key.questions.get(system_key='visit_outcome')

        # 18 Visit Plans
        for vp_i in range(18):
            rep_u = reps[vp_i % len(reps)]
            p_date = today - timedelta(days=14 - vp_i)
            app_st = 'approved' if vp_i < 14 else 'pending'
            pday, _ = PlannedVisitDay.objects.get_or_create(assignee=rep_u, date=p_date, defaults={'created_by': rep_u})
            plan = VisitPlan.objects.create(
                plan_id=f"VP-DEMO-{vp_i + 1:03d}",
                comment=f"خطة عمل {rep_u.get_full_name()} — {p_date.isoformat()}",
                assignee=rep_u, date=p_date, created_by=rep_u,
                approval_status=app_st,
                approved_by=users_by_email['manager@demo.local'] if app_st == 'approved' else None,
            )
            cust = customers_active[vp_i % len(customers_active)]
            PlannedVisitItem.objects.create(
                plan_day=pday, plan=plan, contact=cust, template=tpl_gen, order=1,
                notes='زيارة مجدولة ضمن خطة التغطية',
            )

        # 120 Visits across 90 days:
        # - 98 counted successful finished (incl. 2 GPS-bypassed), 12 unsuccessful finished, 10 planned today
        # - ZERO visits left open in 'started' status so visitors can freely test creating/starting new visits!
        # - Realistic 35-min duration (2100s) + exact template question IDs + sync_visit_outcome_fields()
        for v_i in range(120):
            rep_u = reps[v_i % len(reps)]
            cust = customers_active[v_i % len(customers_active)]
            addr = cust.main_address
            chosen_tpl = tpl_gen if v_i % 3 else tpl_key
            q_out = q_out_gen if chosen_tpl.pk == tpl_gen.pk else q_out_key
            if v_i < 98:
                v_date = today - timedelta(days=1 + (v_i % 85))
                st, app_st = 'finished', 'approved'
                ans = {str(q_out.id): 'successful'}
                is_succ = True
                ver_st = 'force_bypassed' if v_i >= 96 else 'verified'
            elif v_i < 110:
                v_date = today - timedelta(days=2 + (v_i % 60))
                st, app_st = 'finished', 'approved'
                ans = {str(q_out.id): 'unsuccessful'}
                is_succ = False
                ver_st = 'verified'
            else:
                v_date = today
                st, app_st = 'planned', 'approved'
                ans = {}
                is_succ = False
                ver_st = 'unverified'

            started_dt = timezone.make_aware(datetime.combine(v_date, time(10, 0))) if st == 'finished' else None
            ended_dt = started_dt + timedelta(seconds=2100) if st == 'finished' else None
            dur_secs = 2100 if st == 'finished' else 0
            visit_obj = Visit(
                contact=cust,
                contact_address=addr,
                contact_address_title=addr.title if addr else '',
                contact_address_text=addr.street_address if addr else '',
                customer_latitude_snapshot=addr.latitude if addr else None,
                customer_longitude_snapshot=addr.longitude if addr else None,
                template=chosen_tpl,
                owner=rep_u,
                created_by=rep_u,
                date=v_date,
                status=st,
                approval_status=app_st,
                is_planned=(v_i % 2 == 0),
                is_successful=is_succ,
                questionnaire_answers=ans,
                started_at=started_dt,
                ended_at=ended_dt,
                duration=dur_secs,
                verification_status=ver_st,
                bypass_reason='اجتماع خارجي معتمد مع العميل' if ver_st == 'force_bypassed' else '',
            )
            sync_visit_outcome_fields(visit_obj)
            visit_obj.save()

        ag_type, _ = AgreementType.objects.get_or_create(name='اتفاقية توريد وخصم سنوي', defaults={'is_active': True})
        for a_i in range(8):
            Agreement.objects.create(
                title=f"اتفاقية شراكة تجارية #{a_i + 1}",
                description='اتفاقية توريد ربع سنوية بحوافز حجم مبيعات.',
                type=ag_type,
                amount=Decimal(str(5000 + a_i * 1500)),
                status='done' if a_i < 5 else 'new',
                customer=customers_active[a_i],
                date=today - timedelta(days=a_i * 8),
                created_by=reps[a_i % len(reps)],
                approved_by=admin_user,
            )

        # 14. Accounting Operating Expenses (28 vouchers across 6 ExpenseTypes: 26 posted, 2 pending approval)
        exp_types = list(ExpenseType.objects.filter(is_active=True, gl_account__isnull=False).order_by('display_order', 'id')[:6])
        for e_i in range(28):
            et = exp_types[e_i % len(exp_types)]
            e_date = today - timedelta(days=max(1, 80 - e_i * 2))
            is_pending = (e_i >= 26)
            amt = Decimal('6500.00') if is_pending else Decimal(str(650 + (e_i * 175) % 2400))
            ExpenseService.create_expense(
                expense_date=e_date,
                expense_type=et,
                amount=amt,
                description=f"مصروف {et.name} — مستند تجريبي #{e_i + 1}",
                user=users_by_email['accountant2@demo.local'] if is_pending else admin_user,
                payment_mode='paid_vault',
                vault=v_cash if e_i % 2 == 0 else v_bank1,
                area=govs[e_i % len(govs)],
            )

        # 15. HR: 60 Days Attendance, 2 Pending Exceptions, 14 Leaves, 4 Advances, 8 Adjustments, 2 Meetings, 3 Payroll Runs, Targets & Policies
        for d_off in range(1, 61):
            w_date = today - timedelta(days=d_off)
            if w_date.weekday() in (4, 5):
                continue
            for emp_i, emp in enumerate(employees):
                st = 'present'
                late_min = 0
                if (d_off + emp_i) % 19 == 0:
                    st = 'absent'
                elif (d_off + emp_i) % 9 == 0:
                    st = 'late'
                    late_min = 25
                cin = timezone.make_aware(datetime.combine(w_date, time(9, late_min))) if st != 'absent' else None
                cout = timezone.make_aware(datetime.combine(w_date, time(17, 0))) if st != 'absent' else None
                AttendanceRecord.objects.get_or_create(
                    employee=emp, work_date=w_date,
                    defaults={
                        'schedule': emp.work_schedule,
                        'assigned_branch_snapshot': emp.assigned_branch,
                        'status': st,
                        'check_in_at': cin,
                        'check_out_at': cout,
                        'late_minutes': late_min,
                        'worked_minutes': 480 - late_min if st != 'absent' else 0,
                    },
                )

        for ex_i in range(2):
            AttendanceExceptionRequest.objects.create(
                request_number=f"AEX-DEMO-{ex_i + 1:03d}",
                employee=employees[ex_i + 4],
                work_date=today - timedelta(days=ex_i + 1),
                action_type='check_in',
                attempted_at=timezone.now() - timedelta(days=ex_i + 1),
                failure_code='OUT_OF_RANGE',
                failure_message='خارج النطاق الجغرافي للفرع',
                employee_reason='زيارة ميدانية صباحية خارج نطاق الفرع',
                status='pending',
                created_by=employees[ex_i + 4].user,
            )

        leave_types = list(LeaveType.objects.filter(is_active=True)[:3])
        if leave_types:
            for l_i in range(14):
                emp = employees[l_i % len(employees)]
                l_start = today - timedelta(days=5 + l_i * 4)
                LeaveRequest.objects.create(
                    request_number=f"LR-DEMO-{l_i + 1:03d}",
                    employee=emp,
                    leave_type=leave_types[l_i % len(leave_types)],
                    start_date=l_start,
                    end_date=l_start + timedelta(days=1),
                    days_count=Decimal('2.0'),
                    status='approved' if l_i < 11 else 'pending',
                    reason='إجازة اعتيادية مجدولة',
                )

        # 4 Advances (3 vault_disbursement, 1 payroll_only)
        for adv_i in range(4):
            emp = employees[adv_i + 3]
            mode_adv = 'payroll_only' if adv_i == 3 else 'vault_disbursement'
            EmployeeAdvance.objects.create(
                advance_number=f"ADV-DEMO-{adv_i + 1:03d}",
                employee=emp,
                amount=Decimal('2000.00'),
                remaining_amount=Decimal('1500.00'),
                repaid_amount=Decimal('500.00'),
                installments_count=4,
                monthly_installment=Decimal('500.00'),
                start_year=today.year,
                start_month=today.month,
                payout_mode=mode_adv,
                status='partially_repaid' if adv_i < 2 else 'disbursed',
                advance_date=today - timedelta(days=30 - adv_i * 5),
                vault=v_cash if mode_adv == 'vault_disbursement' else None,
                reason='سلفة شخصية مقسطة على المرتب',
                created_by=users_by_email['hr@demo.local'],
            )

        # 8 Adjustments (reward, allowance, penalty)
        adj_types = ['reward', 'allowance', 'penalty', 'reward', 'allowance', 'penalty', 'reward', 'allowance']
        for adj_i, atype in enumerate(adj_types):
            EmployeeAdjustment.objects.create(
                adjustment_number=f"ADJ-DEMO-{adj_i + 1:03d}",
                employee=employees[(adj_i + 2) % len(employees)],
                adjustment_type=atype,
                amount=Decimal('500.00') if atype != 'penalty' else Decimal('200.00'),
                effective_date=today - timedelta(days=10 + adj_i * 3),
                status='approved',
                reason=f"تعديل راتب تجريبي ({atype})",
                created_by=users_by_email['hr@demo.local'],
            )

        # 2 Meetings
        for m_i in range(2):
            m_date = today - timedelta(days=7) if m_i == 0 else today
            Meeting.objects.create(
                meeting_number=f"MTG-DEMO-{m_i + 1:03d}",
                title='اجتماع مراجعة المبيعات الشهرية' if m_i == 0 else 'اجتماع التخطيط الأسبوعي للفريق',
                meeting_date=m_date,
                start_time=time(10, 0),
                end_time=time(11, 30),
                location_mode='branch',
                branch=branches[0],
                status='completed' if m_i == 0 else 'scheduled',
                organizer=admin_user,
                created_by=admin_user,
            )

        # 3 Payroll Runs (1 paid + 1 partially_paid + 1 draft for current month)
        unpaid_salaries_liability = Decimal('0.00')
        for offset, pr_status in ((2, 'paid'), (1, 'partially_paid'), (0, 'draft')):
            ref_d = (today.replace(day=1) - timedelta(days=offset * 28)).replace(day=1)
            next_m = (ref_d + timedelta(days=32)).replace(day=1) - timedelta(days=1)
            prun, created = PayrollRun.objects.get_or_create(
                year=ref_d.year, month=ref_d.month,
                defaults={
                    'run_code': f"PAY-{ref_d.year}-{ref_d.month:02d}",
                    'period_start': ref_d,
                    'period_end': next_m,
                    'status': pr_status,
                    'created_by': users_by_email['hr@demo.local'],
                    'approved_by': admin_user if pr_status in ('paid', 'partially_paid') else None,
                },
            )
            if created:
                from hr.payroll_service import PayrollService
                for e_idx, emp in enumerate(employees):
                    gross = emp.basic_salary + emp.default_allowances
                    net = gross - Decimal('400.00')
                    if pr_status == 'paid':
                        paid_val, p_stat = net, 'paid'
                    elif pr_status == 'partially_paid':
                        if e_idx < 6:
                            paid_val, p_stat = net, 'paid'
                        else:
                            paid_val, p_stat = Decimal('0.00'), 'unpaid'
                            unpaid_salaries_liability += net
                    else:
                        paid_val, p_stat = Decimal('0.00'), 'unpaid'
                    PayrollEntry.objects.create(
                        payroll_run=prun,
                        employee=emp,
                        basic_salary=emp.basic_salary,
                        allowances=emp.default_allowances,
                        fixed_allowances_amount=emp.default_allowances,
                        gross_earnings=gross,
                        insurance_deduction=Decimal('400.00'),
                        total_deductions=Decimal('400.00'),
                        net_salary=net,
                        paid_amount=paid_val,
                        payment_status=p_stat,
                    )
                PayrollService._refresh_run_totals(prun)

        if unpaid_salaries_liability > Decimal('0.00'):
            AccountingPostingService.post_journal_entry(
                entry_date=today - timedelta(days=2),
                description='استحقاق رواتب شهرية مستحقة الصرف (كشف مدفوع جزئياً)',
                lines_data=[
                    {'account': '6100', 'debit': unpaid_salaries_liability, 'credit': Decimal('0.00')},
                    {'account': '2200', 'debit': Decimal('0.00'), 'credit': unpaid_salaries_liability},
                ],
                user=admin_user,
                source_type='payroll_run',
                source_event_key='demo:payroll_accrual_partial',
                allow_control_account=True,
            )

        # Post balanced Opening Balance Journal Entry so ALL 6 subledger reconciliation rows match 0.00 EGP!
        opening_inv_gl = (target_sub_inv - net_inv_gl_delta).quantize(Decimal('0.01'))
        sub_adv_total = (
            EmployeeAdvance.objects.filter(
                payout_mode='vault_disbursement',
                status__in=('disbursed', 'partially_repaid'),
            ).aggregate(t=Sum('remaining_amount'))['t']
            or Decimal('0.00')
        ).quantize(Decimal('0.01'))
        opening_lines = [
            {'account': '1110', 'debit': init_cash_gl, 'credit': Decimal('0.00')},
            {'account': '1120', 'debit': init_bank_gl, 'credit': Decimal('0.00')},
            {'account': '1130', 'debit': init_custody_gl, 'credit': Decimal('0.00')},
        ]
        if opening_inv_gl >= Decimal('0.00'):
            opening_lines.append({'account': '1300', 'debit': opening_inv_gl, 'credit': Decimal('0.00')})
        else:
            opening_lines.append({'account': '1300', 'debit': Decimal('0.00'), 'credit': abs(opening_inv_gl)})
        if sub_adv_total > Decimal('0.00'):
            opening_lines.append({'account': '1400', 'debit': sub_adv_total, 'credit': Decimal('0.00')})
        total_open_dr = sum((l['debit'] for l in opening_lines), Decimal('0.00'))
        total_open_cr = sum((l['credit'] for l in opening_lines), Decimal('0.00'))
        equity_plug = (total_open_dr - total_open_cr).quantize(Decimal('0.01'))
        if equity_plug >= Decimal('0.00'):
            opening_lines.append({'account': '3100', 'debit': Decimal('0.00'), 'credit': equity_plug})
        else:
            opening_lines.append({'account': '3100', 'debit': abs(equity_plug), 'credit': Decimal('0.00')})

        AccountingPostingService.post_journal_entry(
            entry_date=open_date,
            description='قيد الأرصدة الافتتاحية التجريبي (رأس المال والأرصدة الأولية)',
            lines_data=opening_lines,
            user=admin_user,
            source_type='opening_balance',
            source_event_key='demo:opening_balance',
            allow_control_account=True,
        )

        # 2 Sales Target Rules + Incentive Award
        rule1, _ = RoleSalesTargetRule.objects.get_or_create(
            name='حافز تحقيق هدف المبيعات الشهري',
            defaults={
                'role': rep_role, 'metric_mode': 'order_value',
                'target_orders_value': Decimal('25000.00'),
                'incentive_calc_type': 'fixed_amount',
                'incentive_value': Decimal('1500.00'),
                'is_active': True,
            },
        )
        RoleSalesTargetRule.objects.get_or_create(
            name='حافز التميز في عدد الطلبات',
            defaults={
                'role': rep_role, 'metric_mode': 'order_count',
                'target_orders_count': 10,
                'incentive_calc_type': 'fixed_amount',
                'incentive_value': Decimal('800.00'),
                'is_active': True,
            },
        )
        EmployeeIncentiveAward.objects.get_or_create(
            award_number='INC-DEMO-001',
            defaults={
                'employee': employees[5],
                'target_rule': rule1,
                'period_start': today.replace(day=1),
                'period_end': today,
                'payroll_year': today.year,
                'payroll_month': today.month,
                'actual_gross_sales': Decimal('32000.00'),
                'actual_net_sales': Decimal('32000.00'),
                'actual_orders_count': 12,
                'incentive_amount': Decimal('1500.00'),
                'status': 'confirmed',
                'confirmed_by': admin_user,
            },
        )

        # 3 Company Policies
        pol_cat, _ = CompanyPolicyCategory.objects.get_or_create(title='لوائح العمل والحضور', defaults={'display_order': 1})
        for p_ord, (p_code, p_title, p_body) in enumerate([
            ('POL-01', 'سياسة الحضور والانصراف الجغرافي', 'يلتزم جميع الموظفين بتسجيل الحضور والانصراف داخل النطاق المحدد للفرع.'),
            ('POL-02', 'سياسة الإجازات السنوية والعارضة', 'تُقدم طلبات الإجازة الاعتيادية قبل موعدها بـ 48 ساعة على الأقل عبر النظام.'),
            ('POL-03', 'سياسة عهد التحصيلات الميدانية', 'تُورّد متحصلات المناديب إلى الخزنة الرئيسية أسبوعياً مع مطابقة الرصيد.'),
        ], start=1):
            CompanyPolicyItem.objects.get_or_create(
                code=p_code,
                defaults={'category': pol_cat, 'title': p_title, 'content': p_body, 'display_order': p_ord, 'created_by': admin_user},
            )

        # 16. Clean Synthetic In-App Notifications:
        # Clear any incidental signal notifications created during bulk seeding, then create
        # strictly registered notifications with <= 4 unread items (and strictly ZERO NotificationDevice rows).
        Notification.objects.all().delete()
        notif_samples = [
            ('sales.order_created', admin_user, 'فاتورة مبيعات جديدة', 'تم إصدار فاتورة مبيعات جديدة بضريبة قيمة مضافة 14% وترقيم ضريبي تسلسلي.', '/sales/', False),
            ('accounting.expense_pending', admin_user, 'مصروف تشغيلي بانتظار الاعتماد', 'يوجد سند مصروف تشغيلي يتجاوز حد الاعتماد المالي وبانتظار المراجعة.', '/finance/expenses/', False),
            ('inventory.low_stock_alert', users_by_email['warehouse@demo.local'], 'تنبيه انخفاض رصيد مخزون', 'انخفض رصيد أحد الأصناف بالمخزن الرئيسي دون الحد الأدنى المطلوب.', '/inventory/stock/', False),
            ('hr.leave_requested', users_by_email['hr@demo.local'], 'طلب إجازة جديد للمراجعة', 'تم تقديم طلب إجازة اعتيادية جديد وبانتظار الاعتماد.', '/hr/leaves/', False),
            ('activities.visit_created', users_by_email['manager@demo.local'], 'زيارة ميدانية مكتملة', 'تم إنهاء زيارة ميدانية بنجاح ضمن خطة التغطية الأسبوعية.', '/visits/', True),
            ('purchases.order_created', users_by_email['accountant@demo.local'], 'أمر شراء معتمد', 'تم توريد ومطابقة أمر الشراء مع رصيد المورد والأستاذ العام.', '/purchases/', True),
        ]
        for ev_key, recip, n_title, n_body, n_url, is_read_flag in notif_samples:
            Notification.objects.create(
                recipient=recip,
                actor=reps[0],
                event_code=ev_key,
                module=ev_key.split('.')[0],
                title=n_title,
                body=n_body,
                action_url=n_url,
                is_read=is_read_flag,
            )

        NotificationDevice.objects.all().delete()
        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded fictional demo company '{mode_cfg['company_name']}' (mode={mode_key}) successfully!"
            )
        )

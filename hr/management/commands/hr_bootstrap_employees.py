from datetime import time
from decimal import Decimal
import os
from statistics import median

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Role, User
from accounting.models import Account
from accounting.posting_service import AccountingSeedService
from hr.models import (
    Administration,
    CompanyBranch,
    Department,
    Employee,
    EmployeeWorkScheduleHistory,
    JobTitle,
    RoleSalaryDefault,
    WorkSchedule,
)
from hr.services import EmployeeService, HRSeedService
from master_data.db_ops.safety import is_production_env
from master_data.models import Area, CompanyProfile, ExpenseType

EXPENSE_TYPE_GL_BACKFILL = {
    'بدل انتقال وزيارات': '6400',
    'ضيافة وهدايا عينات': '6500',
}

STOP_ROW_MARKERS = {
    'total',
    'المجموع',
    'الإجمالي',
    'الاجمالى',
    'الإجمالى',
    'اجمالي',
    'إجمالي',
    'عدد العاملين المسجلين',
}

HEADER_ROW_MARKERS = {
    'اسم الموظف',
    'employee name',
    'الاسم',
}

# Standard company schedules (no PII, reusable across environments)
DEFAULT_WORK_SCHEDULES = [
    {
        'name': 'الدوام القياسي (09:00 - 17:00)',
        'start_time': time(9, 0),
        'end_time': time(17, 0),
        'working_days': [6, 0, 1, 2, 3],  # Sun - Thu
        'break_minutes': 30,
        'grace_minutes': 15,
        'early_departure_grace_minutes': 15,
        'min_half_day_hours': Decimal('4.00'),
        'standard_work_hours': Decimal('8.00'),
        'require_gps': False,
        'is_default': True,
        'is_active': True,
    },
    {
        'name': 'دوام المندوبين الميداني (09:00 - 17:00)',
        'start_time': time(9, 0),
        'end_time': time(17, 0),
        'working_days': [5, 6, 0, 1, 2, 3],  # Sat - Thu
        'break_minutes': 30,
        'grace_minutes': 30,
        'early_departure_grace_minutes': 15,
        'min_half_day_hours': Decimal('4.00'),
        'standard_work_hours': Decimal('8.00'),
        'require_gps': True,
        'is_default': False,
        'is_active': True,
    },
    {
        'name': 'دوام الفترة المسائية (14:00 - 22:00)',
        'start_time': time(14, 0),
        'end_time': time(22, 0),
        'working_days': [5, 6, 0, 1, 2, 3],  # Sat - Thu
        'break_minutes': 30,
        'grace_minutes': 15,
        'early_departure_grace_minutes': 15,
        'min_half_day_hours': Decimal('4.00'),
        'standard_work_hours': Decimal('8.00'),
        'require_gps': True,
        'is_default': False,
        'is_active': True,
    },
]

# Dynamic mapping of workbook job titles -> (administration_code, admin_name, dept_code, dept_name, is_field, canonical_role)
JOB_ORG_RULES = {
    'ceo': ('ORG-EXEC', 'الإدارة العليا', 'DEPT-EXEC', 'الإدارة التنفيذية', False, 'superadmin'),
    'office manager': ('ORG-ADMIN', 'الإدارة والشؤون المالية', 'DEPT-ADMIN', 'الشؤون الإدارية والمكتب', False, 'accountant'),
    'office assistant': ('ORG-ADMIN', 'الإدارة والشؤون المالية', 'DEPT-ADMIN', 'الشؤون الإدارية والمكتب', False, None),
    'district manager': ('ORG-COMM', 'العمليات التجارية والدعاية', 'DEPT-MED', 'الدعاية الطبية', True, 'manager'),
    'sales representative': ('ORG-COMM', 'العمليات التجارية والدعاية', 'DEPT-SALES', 'المبيعات التجارية', True, 'rep'),
    'medical representative': ('ORG-COMM', 'العمليات التجارية والدعاية', 'DEPT-MED', 'الدعاية الطبية', True, 'medical_rep'),
}


def _resolve_user_region_and_brick(user):
    """Derive primary governorate (region) and first brick from user's assigned_areas.
    Company-wide HQ roles (assigned to >3 distinct governorates) remain region=None, brick=None
    so regional AREA managers never inherit HQ executives/accountants into their regional scope.
    """
    if not user:
        return None, None
    areas = list(user.assigned_areas.select_related('parent').order_by('id'))
    distinct_roots = {
        (a.parent_id if a.parent_id is not None else a.id)
        for a in areas
        if not (a.parent.is_company_area if a.parent_id is not None else a.is_company_area)
    }
    if len(distinct_roots) > 3:
        return None, None
    bricks = [a for a in areas if a.parent_id is not None and not a.parent.is_company_area]
    if bricks:
        first_brick = bricks[0]
        return first_brick.parent, first_brick
    roots = [a for a in areas if a.parent_id is None and not a.is_company_area]
    if roots:
        return roots[0], None
    return None, None


def _parse_payout(pay_ref: str):
    """Parse payout reference column into (payout_method, payout_bank_name, payout_account_ref)."""
    ref = (pay_ref or '').strip()
    ref_l = ref.lower()
    if not ref:
        return 'cash', '', ''
    if 'bank' in ref_l or 'iban' in ref_l or 'adib' in ref_l or 'cib' in ref_l or 'nbe' in ref_l:
        return 'bank_transfer', '', ref
    if 'wallet' in ref_l:
        return 'wallet', '', ref
    if 'insta' in ref_l:
        return 'instapay', '', ref
    if 'cash' in ref_l:
        return 'cash', '', ref
    return 'instapay', '', ref


def _safe_dec(raw) -> Decimal:
    if raw is None or str(raw).strip() == '':
        return Decimal('0.00')
    try:
        return Decimal(str(raw).strip()).quantize(Decimal('0.01'))
    except Exception:
        return Decimal('0.00')


def _parse_month1_employee_rows(ws):
    """Parse ONLY the first monthly payroll table in the sheet (stopping at totals/summary row)."""
    rows = []
    seen_names = set()
    for r in range(6, ws.max_row + 1):
        c1_raw = ws.cell(r, 1).value
        c2_raw = ws.cell(r, 2).value
        c1_str = str(c1_raw or '').strip()
        c2_str = str(c2_raw or '').strip()

        # Stop cleanly at the end of Month 1 table (total / summary row in col 1 OR col 2)
        if c1_str.lower() in STOP_ROW_MARKERS or c2_str.lower() in STOP_ROW_MARKERS:
            break

        # Require a numeric row index in column 1 and a non-header employee name in column 2
        if not isinstance(c1_raw, (int, float)):
            continue
        if not c2_str or c2_str.lower() in HEADER_ROW_MARKERS:
            continue

        name_key = ' '.join(c2_str.lower().split())
        if name_key in seen_names:
            continue
        seen_names.add(name_key)

        job = str(ws.cell(r, 3).value or '').strip()
        rows.append({
            'name': c2_str,
            'name_key': name_key,
            'job': job,
            'job_key': job.lower(),
            'basic': _safe_dec(ws.cell(r, 4).value),
            'allowances': _safe_dec(ws.cell(r, 5).value),
            'mobile_ded': _safe_dec(ws.cell(r, 9).value),
            'ins_ded': _safe_dec(ws.cell(r, 10).value),
            'pay_ref': str(ws.cell(r, 17).value or '').strip(),
        })
    return rows


class Command(BaseCommand):
    help = (
        "Safely preview (dry-run by default) or bootstrap HR Company Branch, Work Schedules, "
        "Role Salary Defaults, and Employee profiles from an external Excel payroll workbook. "
        "Contains zero hardcoded employee PII, never prints salaries or account numbers, "
        "never overwrites existing records, and is guarded in production."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--workbook',
            required=True,
            help='Absolute or relative path to an external Excel payroll workbook (outside Git).',
        )
        parser.add_argument(
            '--sheet',
            default='',
            help='Worksheet name inside the workbook (defaults to the active/first sheet when omitted).',
        )
        parser.add_argument(
            '--branch-code',
            default='HQ-01',
            help='Code for the primary company branch (default: "HQ-01").',
        )
        parser.add_argument(
            '--branch-name',
            default='المقر الرئيسي',
            help='Display name for the primary company branch.',
        )
        parser.add_argument(
            '--branch-address',
            default='',
            help='Optional address for the primary company branch (falls back to CompanyProfile.address).',
        )
        parser.add_argument(
            '--branch-lat',
            default='30.044400',
            help='Latitude for the primary company branch (override via CLI for your office coordinates).',
        )
        parser.add_argument(
            '--branch-lng',
            default='31.235700',
            help='Longitude for the primary company branch (override via CLI for your office coordinates).',
        )
        parser.add_argument(
            '--branch-tolerance',
            type=int,
            default=200,
            help='GPS geofence tolerance in meters for the primary branch (default: 200).',
        )
        parser.add_argument(
            '--exclude-usernames',
            default='',
            help='Optional comma-separated usernames to exclude from automatic user matching.',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Actually create/link missing HR branch, schedules, role defaults, and employees (dry-run when omitted).',
        )
        parser.add_argument(
            '--confirm',
            default='',
            help='Required exact confirmation string with --apply: "IMPORT EMPLOYEES"',
        )
        parser.add_argument(
            '--allow-production',
            action='store_true',
            help='Explicit acknowledgement required if running --apply under DJANGO_ENV=production.',
        )

    def handle(self, *args, **options):
        if options['apply'] and is_production_env() and not options['allow_production']:
            raise CommandError(
                'SAFETY BLOCK: hr_bootstrap_employees --apply is blocked in production unless '
                '--allow-production is explicitly provided after a verified DB backup.'
            )

        wb_path = options['workbook']
        if not os.path.exists(wb_path):
            raise CommandError(f"Workbook not found: {wb_path}")

        import openpyxl
        wb = openpyxl.load_workbook(wb_path, data_only=True)
        sheet_name = (options.get('sheet') or '').strip()
        if sheet_name:
            if sheet_name not in wb.sheetnames:
                raise CommandError(f"Sheet '{sheet_name}' not found in workbook.")
            ws = wb[sheet_name]
        else:
            ws = wb.active
        rows = _parse_month1_employee_rows(ws)

        excluded_set = {
            u.strip().lower()
            for u in (options['exclude_usernames'] or '').split(',')
            if u.strip()
        }
        eligible_users = [
            u for u in User.objects.filter(is_active=True).order_by('id')
            if u.username.lower() not in excluded_set
        ]
        matched_user_ids = set()

        matched_plan = []
        existing_count = 0
        new_with_user = 0
        new_without_user = 0

        # Dynamically compute median salary package per canonical ERP role from workbook rows
        role_salary_buckets = {}
        for item in rows:
            rule = JOB_ORG_RULES.get(item['job_key'])
            canonical_role = rule[5] if rule else None
            if canonical_role and item['basic'] > Decimal('0.00'):
                role_salary_buckets.setdefault(canonical_role, []).append(item)

            matched_user = None
            tokens = item['name_key'].split()
            first_token = tokens[0] if tokens else ''
            second_token = tokens[1] if len(tokens) > 1 else ''
            for u in eligible_users:
                if u.id in matched_user_ids:
                    continue
                hay = f"{u.first_name} {u.name} {u.username}".lower()
                if first_token and first_token in hay and (not second_token or second_token[:4] in hay):
                    matched_user = u
                    break

            if matched_user:
                matched_user_ids.add(matched_user.id)

            existing_emp = (
                (Employee.objects.filter(user=matched_user).first() if matched_user else None)
                or Employee.objects.filter(full_name_en__iexact=item['name']).first()
                or Employee.objects.filter(full_name__iexact=item['name']).first()
            )
            if existing_emp:
                existing_count += 1
            elif matched_user:
                new_with_user += 1
            else:
                new_without_user += 1

            matched_plan.append((item, matched_user, existing_emp))

        branch_exists = CompanyBranch.objects.filter(code=options['branch_code']).exists()
        missing_schedules = [
            s['name'] for s in DEFAULT_WORK_SCHEDULES
            if not WorkSchedule.objects.filter(name=s['name']).exists()
        ]
        missing_role_defaults = [
            r_name for r_name in role_salary_buckets.keys()
            if Role.objects.filter(name=r_name).exists()
            and not RoleSalaryDefault.objects.filter(role__name=r_name).exists()
        ]

        self.stdout.write("\n=== HR Bootstrap Summary (PII-Redacted) ===")
        self.stdout.write(f"  Workbook Month-1 rows parsed: {len(rows)}")
        self.stdout.write(f"  Existing employees (skip):    {existing_count}")
        self.stdout.write(f"  New matched to ERP user:      {new_with_user}")
        self.stdout.write(f"  New without ERP login:        {new_without_user}")
        self.stdout.write(f"  Company Branch ({options['branch_code']}):     {'exists (skip)' if branch_exists else 'will create'}")
        self.stdout.write(f"  Work Schedules to create:     {len(missing_schedules)} / {len(DEFAULT_WORK_SCHEDULES)}")
        self.stdout.write(f"  Role Salary Defaults to seed: {len(missing_role_defaults)} ({', '.join(sorted(missing_role_defaults)) or 'none'})")

        if not options['apply']:
            self.stdout.write(self.style.SUCCESS(
                "\n[DRY-RUN COMPLETE] Zero records written. To apply, run:\n"
                '  python manage.py hr_bootstrap_employees --workbook <path> --apply --confirm "IMPORT EMPLOYEES"'
            ))
            return

        if (options['confirm'] or '').strip() != 'IMPORT EMPLOYEES':
            raise CommandError('Exact confirmation required: --confirm "IMPORT EMPLOYEES"')

        with transaction.atomic():
            HRSeedService.ensure_defaults()
            AccountingSeedService.ensure_chart_of_accounts()

            actor = User.objects.filter(is_superuser=True, is_active=True).first()

            # 1. Legacy ExpenseType GL Backfill
            linked_et_count = 0
            for et_name, coa_code in EXPENSE_TYPE_GL_BACKFILL.items():
                coa = Account.objects.filter(code=coa_code).first()
                if coa:
                    linked_et_count += ExpenseType.objects.filter(
                        name=et_name, gl_account__isnull=True
                    ).update(gl_account=coa)

            # 2. Company Branch (prefer active CompanyProfile.default_branch; else idempotent get_or_create by code)
            profile = CompanyProfile.objects.select_related('default_branch').first()
            branch_addr = (options.get('branch_address') or '').strip() or (getattr(profile, 'address', '') or '').strip()
            default_area = Area.objects.filter(parent__isnull=True, is_company_area=False).order_by('id').first()
            if profile and profile.default_branch_id and profile.default_branch and profile.default_branch.is_active:
                hq_branch = profile.default_branch
                branch_created = False
            else:
                hq_branch, branch_created = CompanyBranch.objects.get_or_create(
                    code=options['branch_code'],
                    defaults={
                        'name': options['branch_name'],
                        'area': default_area,
                        'address': branch_addr,
                        'latitude': Decimal(str(options['branch_lat'])),
                        'longitude': Decimal(str(options['branch_lng'])),
                        'gps_tolerance_meters': int(options['branch_tolerance']),
                        'is_active': True,
                    },
                )
                if profile and profile.default_branch_id is None and hq_branch.is_active:
                    profile.default_branch = hq_branch
                    profile.save(update_fields=['default_branch'])

            # 3. Work Schedules (idempotent get_or_create by name)
            schedules_by_name = {}
            schedules_created = 0
            for sched_def in DEFAULT_WORK_SCHEDULES:
                defaults = {k: v for k, v in sched_def.items() if k != 'name'}
                sched_obj, s_created = WorkSchedule.objects.get_or_create(
                    name=sched_def['name'],
                    defaults=defaults,
                )
                schedules_by_name[sched_def['name']] = sched_obj
                if s_created:
                    schedules_created += 1

            office_schedule = schedules_by_name['الدوام القياسي (09:00 - 17:00)']
            field_schedule = schedules_by_name['دوام المندوبين الميداني (09:00 - 17:00)']

            # 4. Role Salary Defaults (derived dynamically from workbook medians, never overwriting existing)
            role_defaults_created = 0
            for r_name, bucket in role_salary_buckets.items():
                role_obj = Role.objects.filter(name=r_name).first()
                if not role_obj or RoleSalaryDefault.objects.filter(role=role_obj).exists():
                    continue
                med_basic = Decimal(str(median([float(x['basic']) for x in bucket]))).quantize(Decimal('0.01'))
                med_allow = Decimal(str(median([float(x['allowances']) for x in bucket]))).quantize(Decimal('0.01'))
                med_mob = Decimal(str(median([float(x['mobile_ded']) for x in bucket]))).quantize(Decimal('0.01'))
                med_ins = Decimal(str(median([float(x['ins_ded']) for x in bucket]))).quantize(Decimal('0.01'))
                RoleSalaryDefault.objects.create(
                    role=role_obj,
                    default_basic_salary=med_basic,
                    default_allowances=med_allow,
                    default_mobile_deduction=med_mob,
                    default_insurance_deduction=med_ins,
                    updated_by=actor,
                )
                role_defaults_created += 1

            # 5. Employees (idempotent: skips existing, maps org/branch/schedule/salaries cleanly)
            created_count = 0
            skipped_count = 0
            today = timezone.localdate()

            for item, matched_user, existing_emp in matched_plan:
                if existing_emp:
                    skipped_count += 1
                    continue

                rule = JOB_ORG_RULES.get(
                    item['job_key'],
                    ('WEA-COMM', 'العمليات التجارية والدعاية', 'DEPT-MED', 'الدعاية الطبية', True, None),
                )
                adm_code, adm_name, dept_code, dept_name, is_field, canonical_role_name = rule

                adm_obj, _ = Administration.objects.get_or_create(
                    code=adm_code, defaults={'name': adm_name}
                )
                dept_obj, _ = Department.objects.get_or_create(
                    code=dept_code, defaults={'name': dept_name, 'administration': adm_obj}
                )

                job_obj = None
                if item['job']:
                    job_obj, _ = JobTitle.objects.get_or_create(
                        title=item['job'],
                        defaults={'title_en': item['job']},
                    )

                pm, bank_name, pay_ref = _parse_payout(item['pay_ref'])
                region, brick = _resolve_user_region_and_brick(matched_user)
                emp_role = (
                    matched_user.role
                    if (matched_user and matched_user.role_id)
                    else (Role.objects.filter(name=canonical_role_name).first() if canonical_role_name else None)
                )
                emp_schedule = field_schedule if is_field else office_schedule
                gps_mode = 'gps_capture_only' if is_field else 'branch_required'

                emp = EmployeeService.create_employee(
                    actor=actor,
                    full_name=item['name'],
                    full_name_en=item['name'],
                    user=matched_user,
                    role=emp_role,
                    administration=adm_obj,
                    department=dept_obj,
                    job_title=job_obj,
                    region=region,
                    brick=brick,
                    assigned_branch=hq_branch,
                    work_schedule=emp_schedule,
                    attendance_gps_mode=gps_mode,
                    basic_salary=item['basic'],
                    default_allowances=item['allowances'],
                    default_mobile_deduction=item['mobile_ded'],
                    default_insurance_deduction=item['ins_ded'],
                    payout_method=pm,
                    payout_bank_name=bank_name,
                    payout_account_ref=pay_ref,
                )
                EmployeeWorkScheduleHistory.objects.get_or_create(
                    employee=emp,
                    schedule=emp_schedule,
                    effective_from=emp.hiring_date or today,
                    defaults={
                        'reason': 'التعيين الأولي',
                        'assigned_by': actor,
                    },
                )
                created_count += 1

        self.stdout.write(self.style.SUCCESS(
            f"\n[APPLIED] Branch created={branch_created}, Schedules created={schedules_created}, "
            f"RoleSalaryDefaults created={role_defaults_created}, Employees created={created_count}, "
            f"skipped={skipped_count}, legacy ExpenseType GL links={linked_et_count}."
        ))

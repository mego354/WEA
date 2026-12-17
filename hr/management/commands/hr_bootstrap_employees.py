from decimal import Decimal
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import User
from accounting.models import Account
from accounting.posting_service import AccountingSeedService
from hr.models import Administration, Department, Employee, JobTitle
from hr.services import EmployeeService, HRSeedService
from master_data.db_ops.safety import is_production_env
from master_data.models import ExpenseType

EXPENSE_TYPE_GL_BACKFILL = {
    'بدل انتقال وزيارات': '6400',
    'ضيافة وهدايا عينات': '6500',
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


class Command(BaseCommand):
    help = (
        "Safely preview (dry-run by default) or bootstrap HR Employee profiles from an external "
        "Excel payroll workbook. Contains zero hardcoded employee PII, never prints salaries or "
        "account numbers, never overwrites existing employees, and is guarded in production."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--workbook',
            required=True,
            help='Absolute or relative path to an external Excel payroll workbook (outside Git).',
        )
        parser.add_argument(
            '--sheet',
            default='مرتبات 2027',
            help='Worksheet name inside the workbook (default: "مرتبات 2027").',
        )
        parser.add_argument(
            '--exclude-usernames',
            default='',
            help='Optional comma-separated usernames to exclude from automatic user matching.',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Actually create/link missing Employee profiles (dry-run when omitted).',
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
        sheet_name = options['sheet']
        if sheet_name not in wb.sheetnames:
            raise CommandError(f"Sheet '{sheet_name}' not found in workbook.")

        ws = wb[sheet_name]
        rows = []
        for r in range(6, ws.max_row + 1):
            name = ws.cell(r, 2).value
            if not name or not str(name).strip():
                continue
            name_str = str(name).strip()
            if name_str.lower() in {'total', 'المجموع', 'الإجمالي', 'الاجمالى'}:
                break
            job = str(ws.cell(r, 3).value or '').strip()
            basic = Decimal(str(ws.cell(r, 4).value or '0'))
            allowances = Decimal(str(ws.cell(r, 5).value or '0'))
            mobile_ded = Decimal(str(ws.cell(r, 9).value or '0'))
            ins_ded = Decimal(str(ws.cell(r, 10).value or '0'))
            pay_ref = str(ws.cell(r, 17).value or '').strip()
            rows.append({
                'name': name_str,
                'name_key': name_str.lower(),
                'job': job,
                'basic': basic,
                'allowances': allowances,
                'mobile_ded': mobile_ded,
                'ins_ded': ins_ded,
                'pay_ref': pay_ref,
            })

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

        for item in rows:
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

        self.stdout.write("\n=== HR Employee Bootstrap Summary (PII-Redacted) ===")
        self.stdout.write(f"  Workbook rows parsed:       {len(rows)}")
        self.stdout.write(f"  Existing employees (skip):  {existing_count}")
        self.stdout.write(f"  New matched to ERP user:    {new_with_user}")
        self.stdout.write(f"  New without ERP login:      {new_without_user}")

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

            linked_et_count = 0
            for et_name, coa_code in EXPENSE_TYPE_GL_BACKFILL.items():
                coa = Account.objects.filter(code=coa_code).first()
                if coa:
                    linked_et_count += ExpenseType.objects.filter(
                        name=et_name, gl_account__isnull=True
                    ).update(gl_account=coa)

            default_admin, _ = Administration.objects.get_or_create(
                code='WEA-COMM', defaults={'name': 'العمليات التجارية والدعاية'}
            )
            default_dept, _ = Department.objects.get_or_create(
                code='DEPT-MED', defaults={'name': 'الدعاية الطبية', 'administration': default_admin}
            )

            actor = User.objects.filter(is_superuser=True, is_active=True).first()
            created_count = 0
            skipped_count = 0

            for item, matched_user, existing_emp in matched_plan:
                if existing_emp:
                    skipped_count += 1
                    continue

                job_obj = None
                if item['job']:
                    job_obj, _ = JobTitle.objects.get_or_create(
                        title=item['job'],
                        defaults={'title_en': item['job']},
                    )
                pm, bank_name, pay_ref = _parse_payout(item['pay_ref'])
                region, brick = _resolve_user_region_and_brick(matched_user)

                EmployeeService.create_employee(
                    actor=actor,
                    full_name=item['name'],
                    full_name_en=item['name'],
                    user=matched_user,
                    administration=default_admin,
                    department=default_dept,
                    job_title=job_obj,
                    region=region,
                    brick=brick,
                    basic_salary=item['basic'],
                    default_allowances=item['allowances'],
                    default_mobile_deduction=item['mobile_ded'],
                    default_insurance_deduction=item['ins_ded'],
                    payout_method=pm,
                    payout_bank_name=bank_name,
                    payout_account_ref=pay_ref,
                )
                created_count += 1

        self.stdout.write(self.style.SUCCESS(
            f"\n[APPLIED] Created {created_count} Employee profile(s), skipped {skipped_count} existing, "
            f"mapped {linked_et_count} legacy ExpenseType GL link(s)."
        ))

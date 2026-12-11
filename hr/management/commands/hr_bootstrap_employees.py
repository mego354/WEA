from decimal import Decimal
import os

from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from hr.models import Administration, Department, Employee, JobTitle
from hr.services import EmployeeService, HRSeedService

EXCLUDED_SYSTEM_USERNAMES = {
    'mahmoudmegahd010000@gmail.com',
    'test@bricks-rep.com',
    'historical_archive@wea.com',
}


class Command(BaseCommand):
    help = (
        "Safely preview (dry-run by default) or bootstrap HR Employee profiles from "
        "the 2027 payroll workbook (__حسابات WEA 2027_.xlsx) linked to existing active ERP Users. "
        "Excludes technical-support, test, and archive Users."
    )

    def add_arguments(self, parser):
        parser.add_argument('--workbook', default='__حسابات WEA 2027_.xlsx', help='Path to Excel payroll workbook.')
        parser.add_argument('--apply', action='store_true', help='Actually create/link Employee profiles.')
        parser.add_argument('--confirm', default='', help='Required exact confirmation string: "IMPORT EMPLOYEES"')

    def handle(self, *args, **options):
        wb_path = options['workbook']
        if not os.path.exists(wb_path):
            raise CommandError(f"Workbook not found: {wb_path}")

        import openpyxl
        wb = openpyxl.load_workbook(wb_path, data_only=True)
        if 'مرتبات 2027' not in wb.sheetnames:
            raise CommandError("Sheet 'مرتبات 2027' not found in workbook.")

        ws = wb['مرتبات 2027']
        rows = []
        for r in range(6, 26):
            name = ws.cell(r, 2).value
            if not name or not str(name).strip():
                continue
            job = str(ws.cell(r, 3).value or '').strip()
            basic = Decimal(str(ws.cell(r, 4).value or '0'))
            mobile_ded = Decimal(str(ws.cell(r, 9).value or '0'))
            ins_ded = Decimal(str(ws.cell(r, 10).value or '0'))
            pay_ref = str(ws.cell(r, 17).value or '').strip()
            rows.append({
                'name': str(name).strip(),
                'job': job,
                'basic': basic,
                'mobile_ded': mobile_ded,
                'ins_ded': ins_ded,
                'pay_ref': pay_ref,
            })

        active_users = list(
            User.objects.filter(is_active=True).exclude(username__in=EXCLUDED_SYSTEM_USERNAMES)
        )

        self.stdout.write(f"\n=== HR Employee Bootstrap Preview ({len(rows)} workbook rows) ===")
        matched_plan = []
        for item in rows:
            first_token = item['name'].split()[0].lower()
            second_token = item['name'].split()[1].lower() if len(item['name'].split()) > 1 else ''
            matched_user = None
            for u in active_users:
                uname_l = f"{u.name} {u.username}".lower()
                if first_token in uname_l and (not second_token or second_token[:4] in uname_l):
                    matched_user = u
                    break
            already_exists = Employee.objects.filter(full_name_en__iexact=item['name']).exists() or (
                matched_user and Employee.objects.filter(user=matched_user).exists()
            )
            status_tag = "EXISTS (SKIP)" if already_exists else ("MATCHED USER" if matched_user else "NO LOGIN USER")
            self.stdout.write(
                f"  - {item['name']:24s} | {item['job']:22s} | Basic={item['basic']:>8,.0f} | {status_tag}"
                + (f" -> {matched_user.username}" if matched_user else "")
            )
            matched_plan.append((item, matched_user, already_exists))

        if not options['apply']:
            self.stdout.write(self.style.SUCCESS(
                "\n[DRY-RUN COMPLETE] Zero records written. To apply, run:\n"
                "  python manage.py hr_bootstrap_employees --apply --confirm \"IMPORT EMPLOYEES\""
            ))
            return

        if (options['confirm'] or '').strip() != 'IMPORT EMPLOYEES':
            raise CommandError('Exact confirmation required: --confirm "IMPORT EMPLOYEES"')

        HRSeedService.ensure_defaults()
        admin_org, _ = Administration.objects.get_or_create(code='WEA-GEN', defaults={'name': 'الإدارة العامة'})
        dept_default, _ = Department.objects.get_or_create(
            code='WEA-OPS', defaults={'name': 'العمليات والمبيعات', 'administration': admin_org}
        )
        actor = User.objects.filter(is_superuser=True, is_active=True).first()
        created_count = 0

        for item, matched_user, already_exists in matched_plan:
            if already_exists:
                continue
            job_obj = None
            if item['job']:
                job_obj, _ = JobTitle.objects.get_or_create(title=item['job'], defaults={'title_en': item['job']})
            pay_ref_l = item['pay_ref'].lower()
            if 'adib' in pay_ref_l:
                pm = 'bank_transfer'
            elif 'wallet' in pay_ref_l:
                pm = 'wallet'
            elif 'cash' in pay_ref_l:
                pm = 'cash'
            else:
                pm = 'instapay'
            EmployeeService.create_employee(
                actor=actor,
                full_name=item['name'],
                full_name_en=item['name'],
                user=matched_user,
                administration=admin_org,
                department=dept_default,
                job_title=job_obj,
                basic_salary=item['basic'],
                default_mobile_deduction=item['mobile_ded'],
                default_insurance_deduction=item['ins_ded'],
                payout_method=pm,
                payout_account_ref=item['pay_ref'],
            )
            created_count += 1

        self.stdout.write(self.style.SUCCESS(f"\n[APPLIED] Created {created_count} Employee profile(s) idempotently."))

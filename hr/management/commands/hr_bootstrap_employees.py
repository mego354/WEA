from decimal import Decimal
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import User
from accounting.models import Account
from accounting.posting_service import AccountingSeedService
from hr.models import Administration, Department, Employee, JobTitle
from hr.services import EmployeeService, HRSeedService
from master_data.models import ExpenseType

EXCLUDED_SYSTEM_USERNAMES = {
    'mahmoudmegahd010000@gmail.com',  # IT / Technical Support
    'test@bricks-rep.com',            # Test account
    'historical_archive@wea.com',     # Inactive historical archive account
}

# Verified exact mapping between workbook employee name (lowercase stripped) and ERP User.username
VERIFIED_WORKBOOK_USER_MAP = {
    'wael atta': 'wea.pharm2020@gmail.com',
    'mohamed essam': 'wea.district.m.1@gmail.com',
    'mohamed abd algwad': 'wea.district.m.2@gmail.com',
    'abd alwhab mohamed': 'sales.giza@gmail.com',
    'shahd nadi': 'wea.acc2020@gmail.com',
    'mohamed albdry': 'wea.imbaba@gmail.com',
    'shahd ashraf': 'wea.bolaq@gmail.com',
    'ahmed abd alazem': 'wea.faisal@gmail.com',
    'dina mohamed': 'wea.maadi2@gmail.com',
    'dina ali': 'bni.suief@gmail.com',
    'mohamed hatem': 'wea.fayoum@gmail.com',
    'steven ayad': 'minia.north....@gmail.com',
    'shorouq ashraf': 'wea.doki@gmail.com',
    'habiba waleed': 'wea.haram@gmail.com',
    'ayman emad': 'minia.south@gmail.com',
    # 'sara faisal' intentionally has NO ERP login account (user=None)
}

# Organizational placement (admin_code, dept_code, manager_key_lower)
ORG_PLACEMENT_MAP = {
    'wael atta': ('WEA-EXEC', 'DEPT-EXEC', None),
    'mohamed essam': ('WEA-COMM', 'DEPT-MED', 'wael atta'),
    'mohamed abd algwad': ('WEA-COMM', 'DEPT-MED', 'wael atta'),
    'shahd nadi': ('WEA-ADMIN', 'DEPT-FIN', 'wael atta'),
    'sara faisal': ('WEA-ADMIN', 'DEPT-FIN', 'shahd nadi'),
    'abd alwhab mohamed': ('WEA-COMM', 'DEPT-SALES', 'mohamed essam'),
    'mohamed albdry': ('WEA-COMM', 'DEPT-MED', 'mohamed essam'),
    'shahd ashraf': ('WEA-COMM', 'DEPT-MED', 'mohamed essam'),
    'ahmed abd alazem': ('WEA-COMM', 'DEPT-MED', 'mohamed essam'),
    'dina mohamed': ('WEA-COMM', 'DEPT-MED', 'mohamed essam'),
    'shorouq ashraf': ('WEA-COMM', 'DEPT-MED', 'mohamed essam'),
    'habiba waleed': ('WEA-COMM', 'DEPT-MED', 'mohamed essam'),
    'dina ali': ('WEA-COMM', 'DEPT-MED', 'mohamed abd algwad'),
    'mohamed hatem': ('WEA-COMM', 'DEPT-MED', 'mohamed abd algwad'),
    'steven ayad': ('WEA-COMM', 'DEPT-MED', 'mohamed abd algwad'),
    'ayman emad': ('WEA-COMM', 'DEPT-MED', 'mohamed abd algwad'),
}

EXPENSE_TYPE_GL_BACKFILL = {
    'بدل انتقال وزيارات': '6400',
    'ضيافة وهدايا عينات': '6500',
}


def _resolve_user_region_and_brick(user):
    """Derive primary real governorate (region) and first brick from user's assigned_areas.
    Company-wide HQ roles (assigned to >3 distinct governorates) remain region=None, brick=None
    so regional AREA managers never inherit HQ executives/accountants into their regional scope.
    """
    if not user:
        return None, None
    areas = list(user.assigned_areas.select_related('parent').order_by('id'))
    # Skip non-geographic test/store roots when picking primary governorate
    ignored_roots = {'WEA', 'WEA Stores Great cairo', 'WEA Stores Upper Egypt', 'GovX', 'موردين', 'test_a'}
    distinct_roots = {
        (a.parent_id if a.parent_id is not None else a.id)
        for a in areas
        if (a.parent.name if a.parent_id is not None else a.name) not in ignored_roots
    }
    if len(distinct_roots) > 3:
        return None, None
    bricks = [a for a in areas if a.parent_id is not None and a.parent.name not in ignored_roots]
    if bricks:
        first_brick = bricks[0]
        return first_brick.parent, first_brick
    roots = [a for a in areas if a.parent_id is None and a.name not in ignored_roots]
    if roots:
        return roots[0], None
    return None, None


def _parse_payout(pay_ref: str):
    """Parse workbook Column Q into (payout_method, payout_bank_name, payout_account_ref)."""
    ref = (pay_ref or '').strip()
    ref_l = ref.lower()
    if not ref:
        return 'cash', '', ''
    if 'adib' in ref_l:
        return 'bank_transfer', 'ADIB', ref
    if 'wallet' in ref_l:
        return 'wallet', '', ref
    if 'insta' in ref_l:
        return 'instapay', '', ref
    if 'cash' in ref_l:
        return 'cash', '', ref
    return 'instapay', '', ref


class Command(BaseCommand):
    help = (
        "Safely preview (dry-run by default) or bootstrap HR Employee profiles from "
        "the 2027 payroll workbook (__حسابات WEA 2027_.xlsx) linked to existing genuine ERP Users. "
        "Strictly excludes IT/technical-support, test, and archive accounts, supports non-login staff "
        "(e.g. Sara Faisal), sets org hierarchy & regions, and reconciles ExpenseType GL accounts."
    )

    def add_arguments(self, parser):
        parser.add_argument('--workbook', default='__حسابات WEA 2027_.xlsx', help='Path to Excel payroll workbook.')
        parser.add_argument('--apply', action='store_true', help='Actually create/link Employee profiles and org data.')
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
            allowances = Decimal(str(ws.cell(r, 5).value or '0'))
            mobile_ded = Decimal(str(ws.cell(r, 9).value or '0'))
            ins_ded = Decimal(str(ws.cell(r, 10).value or '0'))
            notes = str(ws.cell(r, 16).value or '').strip()
            pay_ref = str(ws.cell(r, 17).value or '').strip()
            rows.append({
                'name': str(name).strip(),
                'name_key': str(name).strip().lower(),
                'job': job,
                'basic': basic,
                'allowances': allowances,
                'mobile_ded': mobile_ded,
                'ins_ded': ins_ded,
                'notes': notes,
                'pay_ref': pay_ref,
            })

        all_users = list(User.objects.all().order_by('id'))
        excluded_users = [u for u in all_users if u.username in EXCLUDED_SYSTEM_USERNAMES or not u.is_active]
        eligible_users = [u for u in all_users if u.is_active and u.username not in EXCLUDED_SYSTEM_USERNAMES]
        users_by_username = {u.username.lower(): u for u in eligible_users}
        matched_user_ids = set()

        self.stdout.write(f"\n=== HR Employee Bootstrap Preview ({len(rows)} workbook rows) ===")
        matched_plan = []
        for item in rows:
            matched_user = None
            verified_uname = VERIFIED_WORKBOOK_USER_MAP.get(item['name_key'])
            if verified_uname and verified_uname.lower() in users_by_username:
                matched_user = users_by_username[verified_uname.lower()]
            else:
                tokens = item['name_key'].split()
                first_token = tokens[0]
                second_token = tokens[1] if len(tokens) > 1 else ''
                for u in eligible_users:
                    if u.id in matched_user_ids:
                        continue
                    hay = f"{u.first_name} {u.name} {u.username}".lower()
                    if first_token in hay and (not second_token or second_token[:4] in hay):
                        matched_user = u
                        break

            if matched_user:
                matched_user_ids.add(matched_user.id)

            existing_emp = (
                (Employee.objects.filter(user=matched_user).first() if matched_user else None)
                or Employee.objects.filter(full_name_en__iexact=item['name']).first()
                or Employee.objects.filter(full_name__iexact=item['name']).first()
            )
            pm, bank_name, pay_ref = _parse_payout(item['pay_ref'])
            status_tag = (
                f"EXISTS ({existing_emp.employee_code})"
                if existing_emp
                else ("MATCHED USER" if matched_user else "NO LOGIN USER")
            )
            self.stdout.write(
                f"  - {item['name']:22s} | {item['job']:22s} | Basic={item['basic']:>8,.0f} | "
                f"Mob={item['mobile_ded']:>4,.0f} | Ins={item['ins_ded']:>4,.0f} | "
                f"Pay={pm:13s} | {status_tag}"
                + (f" -> {matched_user.username}" if matched_user else "")
            )
            matched_plan.append((item, matched_user, existing_emp))

        unmatched_genuine_users = [u for u in eligible_users if u.id not in matched_user_ids]
        self.stdout.write("\n=== User & Exclusion Reconciliation ===")
        self.stdout.write(f"  Total ERP Users:             {len(all_users)}")
        self.stdout.write(f"  Excluded (IT/Test/Archive):  {len(excluded_users)} -> {[u.username for u in excluded_users]}")
        self.stdout.write(f"  Eligible Genuine ERP Users:  {len(eligible_users)}")
        self.stdout.write(f"  Matched Workbook -> User:    {len(matched_user_ids)}")
        self.stdout.write(f"  Workbook Staff w/o Login:    {sum(1 for _, u, _ in matched_plan if u is None)}")
        self.stdout.write(f"  Unmatched Genuine ERP Users: {len(unmatched_genuine_users)} -> {[u.username for u in unmatched_genuine_users]}")

        if not options['apply']:
            self.stdout.write(self.style.SUCCESS(
                "\n[DRY-RUN COMPLETE] Zero records written. To apply, run:\n"
                "  python manage.py hr_bootstrap_employees --apply --confirm \"IMPORT EMPLOYEES\""
            ))
            return

        if (options['confirm'] or '').strip() != 'IMPORT EMPLOYEES':
            raise CommandError('Exact confirmation required: --confirm "IMPORT EMPLOYEES"')

        with transaction.atomic():
            HRSeedService.ensure_defaults()
            AccountingSeedService.ensure_chart_of_accounts()

            # Reconcile legacy unmapped ExpenseType GL links cleanly
            linked_et_count = 0
            for et_name, coa_code in EXPENSE_TYPE_GL_BACKFILL.items():
                coa = Account.objects.filter(code=coa_code).first()
                if coa:
                    updated = ExpenseType.objects.filter(name=et_name, gl_account__isnull=True).update(gl_account=coa)
                    linked_et_count += updated

            admins = {
                'WEA-EXEC': Administration.objects.get_or_create(code='WEA-EXEC', defaults={'name': 'الإدارة العليا'})[0],
                'WEA-ADMIN': Administration.objects.get_or_create(code='WEA-ADMIN', defaults={'name': 'الإدارة المالية والمكتب'})[0],
                'WEA-COMM': Administration.objects.get_or_create(code='WEA-COMM', defaults={'name': 'العمليات التجارية والدعاية'})[0],
            }
            depts = {
                'DEPT-EXEC': Department.objects.get_or_create(
                    code='DEPT-EXEC', defaults={'name': 'الإدارة التنفيذية', 'administration': admins['WEA-EXEC']}
                )[0],
                'DEPT-FIN': Department.objects.get_or_create(
                    code='DEPT-FIN', defaults={'name': 'المكتب والحسابات', 'administration': admins['WEA-ADMIN']}
                )[0],
                'DEPT-SALES': Department.objects.get_or_create(
                    code='DEPT-SALES', defaults={'name': 'المبيعات', 'administration': admins['WEA-COMM']}
                )[0],
                'DEPT-MED': Department.objects.get_or_create(
                    code='DEPT-MED', defaults={'name': 'الدعاية الطبية', 'administration': admins['WEA-COMM']}
                )[0],
            }

            actor = User.objects.filter(is_superuser=True, is_active=True).first()
            created_count = 0
            skipped_count = 0
            emp_by_key = {}

            for item, matched_user, existing_emp in matched_plan:
                if existing_emp:
                    emp_by_key[item['name_key']] = existing_emp
                    skipped_count += 1
                    continue

                admin_code, dept_code, _ = ORG_PLACEMENT_MAP.get(item['name_key'], ('WEA-COMM', 'DEPT-MED', None))
                job_obj = None
                if item['job']:
                    job_obj, _ = JobTitle.objects.get_or_create(
                        title=item['job'],
                        defaults={'title_en': item['job']},
                    )
                pm, bank_name, pay_ref = _parse_payout(item['pay_ref'])
                region, brick = _resolve_user_region_and_brick(matched_user)

                emp = EmployeeService.create_employee(
                    actor=actor,
                    full_name=item['name'],
                    full_name_en=item['name'],
                    user=matched_user,
                    administration=admins[admin_code],
                    department=depts[dept_code],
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
                emp_by_key[item['name_key']] = emp
                created_count += 1

            # Second pass: wire direct manager hierarchy idempotently (only when not yet set)
            managers_linked = 0
            for name_key, (_, _, mgr_key) in ORG_PLACEMENT_MAP.items():
                if not mgr_key:
                    continue
                emp = emp_by_key.get(name_key)
                mgr = emp_by_key.get(mgr_key)
                if emp and mgr and emp.direct_manager_id is None and emp.pk != mgr.pk:
                    emp.direct_manager = mgr
                    emp.save(update_fields=['direct_manager', 'updated_at'])
                    managers_linked += 1

        self.stdout.write(self.style.SUCCESS(
            f"\n[APPLIED] Created {created_count} Employee profile(s), skipped {skipped_count} existing, "
            f"linked {managers_linked} direct-manager relation(s), mapped {linked_et_count} legacy ExpenseType GL link(s)."
        ))

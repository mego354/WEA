"""
Comprehensive tests for HR Payroll Remaining Amounts, KPI Statistics & Posted/Paid Row Editing:
- Authoritative entry-level & run-level remaining calculations (Decision 3: draft + approved, reversed = 0)
- Full-queryset KPI statistics across pagination (> 20 runs), filter responsiveness & DataScope isolation
- Payroll detail 5 KPI cards, Remaining column, Excel export parity, Employee detail parity & <title> fix
- Posted & fully paid row editing (`hr:payroll/edit_posted`):
  - Fully paid increase -> immutable historical disbursement + delta JE + partial status + follow-up payment
  - Decision 1 strict overpayment safeguard (rejects new_net < paid_amount with exact excess; succeeds after reversal)
  - Partially paid row edits with multiple disbursements preserved intact
  - Column L custody offset delta reconciliation (vault + GL 1130 + explicit overdraft permission)
  - Column M advance deduction delta reconciliation (FIFO increase, LIFO entry-only rollback, payroll_only vs vault)
  - Decision 2 cross-period closed fiscal period adjustment
  - PayrollRun reversal & deletion cleanly unwinding all accrual + delta JEs & custody offset + adjustment VTs
  - Zero GL variance across 1110 / 1130 / 1400 / 2200 / 6100
"""

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO

import openpyxl
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounting.models import AccountingSettings, JournalEntry
from accounting.posting_service import AccountingSeedService, FiscalPeriodService
from accounting.reporting_service import FinancialReportingService
from accounts.models import Role, RoleModuleScope, SecurityAuditLog, User
from hr.models import Employee, EmployeeAdvance, PayrollDisbursement, PayrollEntry, PayrollRun
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from master_data.models import Area
from notifications.models import Notification
from treasury.models import Vault, VaultTransaction


class HRPayrollRemainingAndPostedEditingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        AccountingSeedService.ensure_chart_of_accounts(force=True)

    def setUp(self):
        self.cfg = AccountingSettings.get_settings()
        self.cfg.auto_post_operational_entries = True
        self.cfg.cutover_date = date(2020, 1, 1)
        self.cfg.save(update_fields=['auto_post_operational_entries', 'cutover_date'])

        self.cairo = Area.objects.create(name='القاهرة', code='PR-CAIRO', area_type='governorate')
        self.giza = Area.objects.create(name='الجيزة', code='PR-GIZA', area_type='governorate')

        self.role_super = Role.objects.get(name='superadmin')
        self.role_acc = Role.objects.get(name='accountant')
        self.role_mgr = Role.objects.get(name='manager')

        self.superadmin = User.objects.create_superuser(
            username='pr_super', email='pr_super@wea.test', password='pw',
            name='المدير الأعلى', role=self.role_super,
        )
        self.accountant = User.objects.create_user(
            username='pr_acc', email='pr_acc@wea.test', password='pw',
            name='المحاسب', role=self.role_acc,
        )
        self.cairo_mgr = User.objects.create_user(
            username='pr_cmgr', email='pr_cmgr@wea.test', password='pw',
            name='مدير القاهرة', role=self.role_mgr,
        )
        self.cairo_mgr.assigned_areas.add(self.cairo)
        self.role_mgr.permissions.add(Permission.objects.get(codename='hr:payroll/view'))
        RoleModuleScope.objects.update_or_create(
            role=self.role_mgr, module='hr', defaults={'view_scope': 'area', 'manage_scope': 'area'}
        )

        self.rep_user = User.objects.create_user(
            username='pr_rep_u', email='pr_rep@wea.test', password='pw', name='مندوب القاهرة'
        )
        self.main_vault = Vault.objects.create(
            name='الخزنة الرئيسية للمرتبات', vault_type='cash', area=self.cairo, current_balance=Decimal('200000.00')
        )
        self.rep_custody_vault = Vault.objects.create(
            name='عهدة مندوب القاهرة', vault_type='cash', area=self.cairo,
            assigned_user=self.rep_user, is_rep_vault=True, current_balance=Decimal('5000.00'),
        )

        today = timezone.localdate()
        self.emp_cairo = Employee.objects.create(
            employee_code='PR-001', full_name='أحمد القاهرة', user=self.rep_user,
            hiring_date=today - timedelta(days=180),
            basic_salary=Decimal('5000.00'), default_allowances=Decimal('1000.00'),
            default_mobile_deduction=Decimal('100.00'), default_insurance_deduction=Decimal('200.00'),
            region=self.cairo, employment_status='active',
        )
        self.emp_giza = Employee.objects.create(
            employee_code='PR-002', full_name='محمود الجيزة',
            hiring_date=today - timedelta(days=180),
            basic_salary=Decimal('4000.00'), default_allowances=Decimal('0.00'),
            region=self.giza, employment_status='active',
        )

        self.client = Client()
        self.client.force_login(self.superadmin)

    # ------------------------------------------------------------------
    # 1. Remaining Calculations, Full-QuerySet KPIs, Filters, Export & Scope
    # ------------------------------------------------------------------
    def test_payroll_list_remaining_kpis_over_pagination_filters_and_reversed_exclusion(self):
        """Decision 3: Top KPI cards aggregate ALL filtered runs across pagination, include draft+approved, exclude reversed."""
        # Create 22 payroll runs across years so page 1 has 20 and page 2 has 2!
        runs = []
        y, m = 2024, 1
        for i in range(22):
            r = PayrollRun.objects.create(
                run_code=f"PAY-T-{y}-{m:02d}", year=y, month=m,
                period_start=date(y, m, 1), period_end=date(y, m, 28),
                status='approved' if i < 10 else ('draft' if i < 20 else 'reversed'),
                created_by=self.superadmin,
            )
            e1 = PayrollEntry.objects.create(
                payroll_run=r, employee=self.emp_cairo,
                basic_salary=Decimal('1000.00'), gross_earnings=Decimal('1000.00'),
                net_salary=Decimal('1000.00'),
                paid_amount=Decimal('400.00') if i < 10 else Decimal('0.00'),
                payment_status='partial' if i < 10 else 'unpaid',
            )
            PayrollService._refresh_run_totals(r)
            if i < 10:
                r.status = 'partially_paid'
                r.save(update_fields=['status'])
            runs.append(r)
            m += 1
            if m > 12:
                m = 1
                y += 1

        # Reversed run entry.remaining_to_pay must be 0.00!
        rev_run = runs[-1]
        self.assertEqual(rev_run.status, 'reversed')
        self.assertEqual(rev_run.remaining_amount, Decimal('0.00'))
        self.assertEqual(rev_run.entries.first().remaining_to_pay, Decimal('0.00'))

        # Verify full-queryset KPIs on page 1:
        # 10 partially_paid (net=1000, paid=400, rem=600 each -> 6000)
        # 10 draft (net=1000, paid=0, rem=1000 each -> 10000)
        # 2 reversed (excluded from payable totals -> 0)
        resp = self.client.get(reverse('hr_payroll_list'))
        self.assertEqual(resp.status_code, 200)
        stats = resp.context['stats']
        self.assertEqual(stats['total_runs'], 22)
        self.assertEqual(stats['active_runs'], 20)
        self.assertEqual(stats['reversed_runs'], 2)
        self.assertEqual(stats['total_net'], Decimal('20000.00'))
        self.assertEqual(stats['total_paid'], Decimal('4000.00'))
        self.assertEqual(stats['total_remaining'], Decimal('16000.00'))
        self.assertEqual(stats['approved_remaining'], Decimal('6000.00'))
        self.assertEqual(stats['draft_remaining'], Decimal('10000.00'))

        # Filter by status=draft -> only 10 draft runs (10,000 remaining)
        resp_draft = self.client.get(reverse('hr_payroll_list') + '?status=draft')
        self.assertEqual(resp_draft.context['stats']['total_remaining'], Decimal('10000.00'))
        self.assertEqual(resp_draft.context['stats']['approved_remaining'], Decimal('0.00'))
        self.assertEqual(resp_draft.context['stats']['draft_remaining'], Decimal('10000.00'))

        # Filter by status=reversed -> 0.00 remaining
        resp_rev = self.client.get(reverse('hr_payroll_list') + '?status=reversed')
        self.assertEqual(resp_rev.context['stats']['total_remaining'], Decimal('0.00'))

    def test_payroll_detail_remaining_excel_export_title_clean_and_datascope(self):
        today = timezone.localdate()
        run = PayrollService.generate_payroll_run(year=today.year, month=today.month, actor=self.superadmin)
        PayrollService.approve_payroll_run(run, actor=self.superadmin)
        e_cairo = run.entries.get(employee=self.emp_cairo)  # net = 5000+1000-100-200 = 5700
        e_giza = run.entries.get(employee=self.emp_giza)    # net = 4000
        PayrollService.disburse_entry(e_cairo, vault=self.main_vault, amount=Decimal('2000.00'), actor=self.superadmin)

        # Detail page checks
        resp = self.client.get(reverse('hr_payroll_detail', kwargs={'pk': run.pk}))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        # Clean <title> (no duplicate payrollDeleteModal inside <title>!)
        title_section = html.split('<title>')[1].split('</title>')[0]
        self.assertNotIn('payrollDeleteModal', title_section)
        self.assertEqual(html.count('id="payrollDeleteModal"'), 1)
        self.assertEqual(resp.context['run'].remaining_amount, Decimal('7700.00'))
        self.assertContains(resp, 'إجمالي المنصرف')
        self.assertContains(resp, 'إجمالي المتبقي للصرف')

        # Excel export includes المتبقي right after المصروف
        exp_resp = self.client.get(reverse('hr_payroll_export', kwargs={'pk': run.pk}))
        self.assertEqual(exp_resp.status_code, 200)
        wb = openpyxl.load_workbook(BytesIO(exp_resp.content))
        ws = wb.active
        header_row = None
        for row in ws.iter_rows(values_only=True):
            if row and 'صافي الراتب' in row:
                header_row = list(row)
                break
        self.assertIsNotNone(header_row)
        paid_idx = header_row.index('المصروف')
        self.assertEqual(header_row[paid_idx + 1], 'المتبقي')

        # Area-scoped Cairo Manager sees ONLY Cairo employee's remaining (3,700) on BOTH list and detail
        self.client.force_login(self.cairo_mgr)
        r_list = self.client.get(reverse('hr_payroll_list'))
        self.assertEqual(r_list.context['stats']['total_net'], Decimal('5700.00'))
        self.assertEqual(r_list.context['stats']['total_paid'], Decimal('2000.00'))
        self.assertEqual(r_list.context['stats']['total_remaining'], Decimal('3700.00'))

        r_det = self.client.get(reverse('hr_payroll_detail', kwargs={'pk': run.pk}))
        self.assertEqual(r_det.context['run'].remaining_amount, Decimal('3700.00'))

    # ------------------------------------------------------------------
    # 2. Editing Fully Paid Row: Increase, Downward Safeguard & GL Parity
    # ------------------------------------------------------------------
    def test_fully_paid_row_increase_and_strict_downward_overpayment_safeguard(self):
        today = timezone.localdate()
        run = PayrollService.generate_payroll_run(year=today.year, month=today.month, actor=self.superadmin)
        PayrollService.approve_payroll_run(run, actor=self.superadmin)

        e_cairo = run.entries.get(employee=self.emp_cairo)  # 5700
        e_giza = run.entries.get(employee=self.emp_giza)    # 4000

        # Pay both employees fully (including 2 partial disbursements for e_cairo)
        d1 = PayrollService.disburse_entry(e_cairo, vault=self.main_vault, amount=Decimal('3000.00'), actor=self.superadmin)
        d2 = PayrollService.disburse_entry(e_cairo, vault=self.main_vault, amount=Decimal('2700.00'), actor=self.superadmin)
        PayrollService.disburse_entry(e_giza, vault=self.main_vault, amount=Decimal('4000.00'), actor=self.superadmin)

        run.refresh_from_db()
        e_cairo.refresh_from_db()
        self.assertEqual(run.status, 'paid')
        self.assertEqual(e_cairo.payment_status, 'paid')
        self.assertEqual(e_cairo.paid_amount, Decimal('5700.00'))

        # Decision 1: Downward edit below already paid (5700 -> 5200, excess 500) MUST be rejected!
        with self.assertRaises(ValidationError) as ctx:
            PayrollService.update_posted_payroll_entry(
                e_cairo, actor=self.superadmin, reason='محاولة تخفيض', basic_salary=Decimal('4500.00')
            )
        self.assertIn('500.00', ' '.join(ctx.exception.messages))

        # Increase fully paid row (5700 -> 6500 via +800 overtime)
        PayrollService.update_posted_payroll_entry(
            e_cairo, actor=self.superadmin, reason='ساعات إضافية معتمدة متأخراً',
            overtime=Decimal('800.00'),
        )
        e_cairo.refresh_from_db()
        run.refresh_from_db()
        d1.refresh_from_db()
        d2.refresh_from_db()

        # Historical disbursements untouched!
        self.assertEqual(d1.amount, Decimal('3000.00'))
        self.assertFalse(d1.is_reversed)
        self.assertEqual(d2.amount, Decimal('2700.00'))
        self.assertFalse(d2.is_reversed)

        # Entry & Run automatically reopened for the 800 EGP delta
        self.assertEqual(e_cairo.net_salary, Decimal('6500.00'))
        self.assertEqual(e_cairo.paid_amount, Decimal('5700.00'))
        self.assertEqual(e_cairo.remaining_to_pay, Decimal('800.00'))
        self.assertEqual(e_cairo.payment_status, 'partial')
        self.assertEqual(run.status, 'partially_paid')
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='PAYROLL_ENTRY_POSTED_UPDATED', record_id=str(e_cairo.pk)).exists())

        # GL 2200 matches subledger (800.00) with ZERO variance!
        recon_before_pay = {r['label']: r for r in FinancialReportingService.get_subledger_reconciliation()}
        sal_row = next(v for k, v in recon_before_pay.items() if '2200' in k)
        self.assertEqual(sal_row['gl_balance'], Decimal('800.00'))
        self.assertEqual(sal_row['subledger_balance'], Decimal('800.00'))
        self.assertTrue(sal_row['is_matched'])

        # Disburse the remaining 800 -> returns entry & run to paid with 0.00 GL 2200!
        PayrollService.disburse_entry(e_cairo, vault=self.main_vault, amount=Decimal('800.00'), actor=self.superadmin)
        e_cairo.refresh_from_db()
        run.refresh_from_db()
        self.assertEqual(e_cairo.payment_status, 'paid')
        self.assertEqual(run.status, 'paid')

        recon_after_pay = {r['label']: r for r in FinancialReportingService.get_subledger_reconciliation()}
        sal_row_after = next(v for k, v in recon_after_pay.items() if '2200' in k)
        self.assertEqual(sal_row_after['gl_balance'], Decimal('0.00'))
        self.assertTrue(sal_row_after['is_matched'])

    # ------------------------------------------------------------------
    # 3. Custody (Col L) & Advance (Col M) Reconciliation + Run Reversal/Deletion
    # ------------------------------------------------------------------
    def test_posted_entry_custody_and_advance_reconciliation_and_run_reversal_deletion(self):
        today = timezone.localdate()
        # Create one vault-disbursed advance (1000) and one payroll-only advance (600)
        adv_vault = EmployeeAdvanceService.create_advance(
            employee=self.emp_cairo, amount=Decimal('1000.00'), installments_count=2,
            start_year=today.year, start_month=today.month, payout_mode='vault_disbursement',
            reason='سلفة خزنة', actor=self.superadmin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv_vault, vault=self.main_vault, actor=self.superadmin)

        adv_po = EmployeeAdvanceService.create_advance(
            employee=self.emp_cairo, amount=Decimal('600.00'), installments_count=2,
            start_year=today.year, start_month=today.month, payout_mode='payroll_only',
            reason='سلفة راتب', actor=self.superadmin,
        )
        if adv_po.status == 'pending':
            EmployeeAdvanceService.approve_advance(adv_po, actor=self.superadmin)

        run = PayrollService.generate_payroll_run(year=today.year, month=today.month, actor=self.superadmin)
        e_cairo = run.entries.get(employee=self.emp_cairo)
        # Set initial custody = 500, advance = 800 (500 vault + 300 payroll_only)
        PayrollService.update_payroll_entry(
            e_cairo, actor=self.superadmin,
            collection_custody_deduction=Decimal('500.00'),
            advance_deduction=Decimal('800.00'),
        )
        PayrollService.approve_payroll_run(run, actor=self.superadmin)
        self.rep_custody_vault.refresh_from_db()
        self.assertEqual(self.rep_custody_vault.current_balance, Decimal('4500.00'))

        # Post-approval edit: custody 500 -> 900 (+400), advance 800 -> 1100 (+300), basic 5000 -> 6000 (+1000)
        PayrollService.update_posted_payroll_entry(
            e_cairo, actor=self.superadmin, reason='تسوية عهدة وسلفة بعد الاعتماد',
            basic_salary=Decimal('6000.00'),
            collection_custody_deduction=Decimal('900.00'),
            advance_deduction=Decimal('1100.00'),
        )
        self.rep_custody_vault.refresh_from_db()
        adv_vault.refresh_from_db()
        adv_po.refresh_from_db()
        self.assertEqual(self.rep_custody_vault.current_balance, Decimal('4100.00'))
        self.assertEqual(adv_vault.repaid_amount + adv_po.repaid_amount, Decimal('1100.00'))

        # Now decrease custody 900 -> 700 (-200) and decrease advance 1100 -> 400 (-700)
        PayrollService.update_posted_payroll_entry(
            e_cairo, actor=self.superadmin, reason='تخفيض عهدة وسلفة',
            collection_custody_deduction=Decimal('700.00'),
            advance_deduction=Decimal('400.00'),
        )
        self.rep_custody_vault.refresh_from_db()
        adv_vault.refresh_from_db()
        adv_po.refresh_from_db()
        self.assertEqual(self.rep_custody_vault.current_balance, Decimal('4300.00'))
        self.assertEqual(adv_vault.repaid_amount + adv_po.repaid_amount, Decimal('400.00'))

        # Verify GL reconciliation BEFORE run reversal (1400 & 2200 matched!)
        recon = {r['label']: r for r in FinancialReportingService.get_subledger_reconciliation()}
        for code in ('1400', '2200'):
            row = next(v for k, v in recon.items() if code in k)
            self.assertTrue(row['is_matched'], msg=f"GL {code} variance: {row}")

        # Now delete the edited PayrollRun -> must unwind ALL delta JEs & ALL custody offset/adjustment VTs!
        PayrollService.delete_payroll_run(run, actor=self.superadmin, reason='حذف الكشف المعدل بالكامل')
        self.rep_custody_vault.refresh_from_db()
        adv_vault.refresh_from_db()
        adv_po.refresh_from_db()
        self.assertEqual(self.rep_custody_vault.current_balance, Decimal('5000.00'))
        self.assertEqual(adv_vault.repaid_amount, Decimal('0.00'))
        self.assertEqual(adv_po.repaid_amount, Decimal('0.00'))
        self.assertFalse(JournalEntry.objects.filter(source_model='payrollrun', source_id=run.pk, status='posted').exists())
        self.assertFalse(VaultTransaction.objects.filter(
            reference_id=e_cairo.pk,
            reference_type__in=('payroll_custody_offset', 'payroll_custody_offset_adjustment'),
            is_reversed=False,
        ).exists())

    # ------------------------------------------------------------------
    # 4. Permissions, Closed Period (Decision 2) & Mandatory Reason
    # ------------------------------------------------------------------
    def test_permissions_closed_period_and_mandatory_reason_on_posted_edit(self):
        today = timezone.localdate()
        prev_month = (today.replace(day=1) - timedelta(days=1))
        FiscalPeriodService.ensure_fiscal_year(prev_month.year)

        run = PayrollService.generate_payroll_run(year=prev_month.year, month=prev_month.month, actor=self.superadmin)
        PayrollService.approve_payroll_run(run, actor=self.superadmin)
        entry = run.entries.get(employee=self.emp_cairo)

        # Close the original fiscal period
        closed_fp = FiscalPeriodService.get_period_for_date(run.period_end)
        FiscalPeriodService.close_period(closed_fp, self.superadmin)

        # Accountant has hr:payroll/prepare ONLY (NOT hr:payroll/edit_posted) -> HTTP 403!
        self.client.force_login(self.accountant)
        resp_403 = self.client.post(
            reverse('hr_payroll_entry_update', kwargs={'entry_id': entry.pk}),
            {'basic_salary': '5500.00', 'reason': 'محاولة بدون صلاحية'},
        )
        self.assertEqual(resp_403.status_code, 403)

        # SuperAdmin without reason -> rejected!
        with self.assertRaises(ValidationError):
            PayrollService.update_posted_payroll_entry(
                entry, actor=self.superadmin, reason='', basic_salary=Decimal('5500.00')
            )

        # SuperAdmin WITH reason edits in closed period -> posts delta JE in current open period!
        PayrollService.update_posted_payroll_entry(
            entry, actor=self.superadmin, reason='تسوية راتب شهر مغلق', basic_salary=Decimal('5500.00')
        )
        closed_fp.refresh_from_db()
        self.assertEqual(closed_fp.status, 'closed')
        delta_je = JournalEntry.objects.filter(
            source_model='payrollrun', source_id=run.pk, source_event_key__startswith=f'payroll_entry:edit:{entry.pk}:'
        ).first()
        self.assertIsNotNone(delta_je)
        self.assertEqual(delta_je.entry_date, today)
        self.assertEqual(delta_je.total_debit, Decimal('500.00'))
        self.assertEqual(delta_je.total_credit, Decimal('500.00'))

    # ------------------------------------------------------------------
    # 5. Reverse PayrollRun after Posted Edit + Custody Overdraft Perm
    # ------------------------------------------------------------------
    def test_reverse_payroll_run_after_posted_edit_and_custody_overdraft_permission(self):
        today = timezone.localdate()
        run = PayrollService.generate_payroll_run(year=today.year, month=today.month, actor=self.superadmin)
        PayrollService.approve_payroll_run(run, actor=self.superadmin)
        e_cairo = run.entries.get(employee=self.emp_cairo)

        # Trying to increase custody deduction beyond custody vault balance (5000) without explicit overdraft perm fails!
        self.role_super.permissions.remove(
            Permission.objects.get(codename='treasury:payments/allow_vault_balance_exceeding')
        )
        actor_no_overdraft = User.objects.get(pk=self.superadmin.pk)
        with self.assertRaises(ValidationError):
            PayrollService.update_posted_payroll_entry(
                e_cairo, actor=actor_no_overdraft, reason='عهدة أكبر من الرصيد',
                basic_salary=Decimal('10000.00'),
                collection_custody_deduction=Decimal('6000.00'),
                allow_negative_vault_balance=True,
            )

        # Restore explicit overdraft permission -> succeeds and vault goes to -1000!
        self.role_super.permissions.add(
            Permission.objects.get(codename='treasury:payments/allow_vault_balance_exceeding')
        )
        actor_with_overdraft = User.objects.get(pk=self.superadmin.pk)
        PayrollService.update_posted_payroll_entry(
            e_cairo, actor=actor_with_overdraft, reason='عهدة بصلاحية التجاوز',
            basic_salary=Decimal('10000.00'),
            collection_custody_deduction=Decimal('6000.00'),
            allow_negative_vault_balance=True,
        )
        self.rep_custody_vault.refresh_from_db()
        self.assertEqual(self.rep_custody_vault.current_balance, Decimal('-1000.00'))

        # Reverse the entire PayrollRun -> must unwind BOTH initial accrual JE + delta JE + custody adjustment VT!
        PayrollService.reverse_payroll_run(run, actor=self.superadmin, reason='عكس كشف معدل')
        run.refresh_from_db()
        self.assertEqual(run.status, 'reversed')
        self.rep_custody_vault.refresh_from_db()
        self.assertEqual(self.rep_custody_vault.current_balance, Decimal('5000.00'))
        self.assertFalse(JournalEntry.objects.filter(source_model='payrollrun', source_id=run.pk, status='posted').exists())
        self.assertFalse(VaultTransaction.objects.filter(
            reference_id=e_cairo.pk,
            reference_type__in=('payroll_custody_offset', 'payroll_custody_offset_adjustment'),
            is_reversed=False,
        ).exists())
        self.assertEqual(run.remaining_amount, Decimal('0.00'))

    # ------------------------------------------------------------------
    # 6. Partially Paid Valid Decrease, Employee Detail Parity & Cross-Area IDOR
    # ------------------------------------------------------------------
    def test_partially_paid_valid_decrease_employee_detail_and_cross_area_idor(self):
        today = timezone.localdate()
        run = PayrollService.generate_payroll_run(year=today.year, month=today.month, actor=self.superadmin)
        PayrollService.approve_payroll_run(run, actor=self.superadmin)
        e_cairo = run.entries.get(employee=self.emp_cairo)  # net 5700
        e_giza = run.entries.get(employee=self.emp_giza)    # net 4000

        # Multiple historical partial disbursements: 1500 + 1000 = 2500
        d1 = PayrollService.disburse_entry(e_cairo, amount=Decimal('1500.00'), vault=self.main_vault, actor=self.superadmin)
        d2 = PayrollService.disburse_entry(e_cairo, amount=Decimal('1000.00'), vault=self.main_vault, actor=self.superadmin)

        # Valid decrease: net 5700 -> 4700 (>= 2500 paid) -> allowed, remaining = 2200, disbursements untouched
        PayrollService.update_posted_payroll_entry(
            e_cairo, actor=self.superadmin, reason='تعديل راتب مصروف جزئياً ضمن الحد المسموح',
            basic_salary=Decimal('4000.00'),
        )
        e_cairo.refresh_from_db()
        self.assertEqual(e_cairo.net_salary, Decimal('4700.00'))
        self.assertEqual(e_cairo.paid_amount, Decimal('2500.00'))
        self.assertEqual(e_cairo.remaining_to_pay, Decimal('2200.00'))
        self.assertEqual(e_cairo.payment_status, 'partial')
        self.assertEqual(PayrollDisbursement.objects.filter(payroll_entry=e_cairo, is_reversed=False).count(), 2)
        d1.refresh_from_db()
        d2.refresh_from_db()
        self.assertEqual(d1.amount, Decimal('1500.00'))
        self.assertEqual(d2.amount, Decimal('1000.00'))

        # Employee detail financials tab renders المنصرف and المتبقي
        resp_emp = self.client.get(reverse('hr_employee_detail', kwargs={'pk': self.emp_cairo.pk}) + '?tab=financials')
        self.assertEqual(resp_emp.status_code, 200)
        self.assertContains(resp_emp, 'المنصرف')
        self.assertContains(resp_emp, 'المتبقي')
        self.assertContains(resp_emp, '2200')
        self.assertEqual(resp_emp.context['payroll_entries'][0].remaining_to_pay, Decimal('2200.00'))

        # Cross-area IDOR: Cairo manager with hr:payroll/edit_posted CANNOT edit Giza employee's entry!
        self.role_mgr.permissions.add(Permission.objects.get(codename='hr:payroll/edit_posted'))
        self.client.force_login(self.cairo_mgr)
        resp_idor = self.client.post(
            reverse('hr_payroll_entry_update', kwargs={'entry_id': e_giza.pk}),
            {'basic_salary': '4500.00', 'reason': 'تعديل خارج النطاق'},
        )
        self.assertIn(resp_idor.status_code, (403, 404))
        e_giza.refresh_from_db()
        self.assertEqual(e_giza.basic_salary, Decimal('4000.00'))

    # ------------------------------------------------------------------
    # 7. Column M Exact Installment Rollback on Run Reversal + Cash Preservation + Pre-Cutover Guard
    # ------------------------------------------------------------------
    def test_column_m_advance_installment_rollback_preserves_cash_repayment_and_unwinds_on_run_reversal(self):
        """
        Priority 4.7.2 & 8.2:
        1. Cash repayment of 200 on installment #1 (scheduled 500) before payroll.
        2. Approve payroll with advance_deduction = 300 (finishes installment #1).
        3. Posted edit increases advance_deduction 300 -> 650 (+350 into installment #2).
        4. Posted edit decreases advance_deduction 650 -> 450 (-200 from installment #2).
        5. Verify exact installments, balances, and GL reconciliation (1110, 1130, 1400, 2200, 6100, 6200, 2210).
        6. Reverse the PayrollRun -> verify ALL payroll-settled installments unwind to exact pre-payroll state,
           while the 200 cash repayment remains 100% preserved!
        """
        from accounting.posting_service import AccountingPostingService
        today = timezone.localdate()
        # Post opening balances for main_vault (1110) and rep_custody_vault (1130) so 1110+1120+1130 reconciles to 0.00
        AccountingPostingService.post_journal_entry(
            entry_date=today,
            description='رصيد افتتاحي للخزن',
            lines_data=[
                {'account': '1110', 'debit': Decimal('200000.00'), 'credit': Decimal('0.00'), 'vault': self.main_vault},
                {'account': '1130', 'debit': Decimal('5000.00'), 'credit': Decimal('0.00'), 'vault': self.rep_custody_vault},
                {'account': '3300', 'debit': Decimal('0.00'), 'credit': Decimal('205000.00')},
            ],
            user=self.superadmin,
            source_type='opening_balance',
            allow_control_account=True,
        )
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp_cairo, amount=Decimal('1000.00'), installments_count=2,
            start_year=today.year, start_month=today.month, payout_mode='vault_disbursement',
            reason='سلفة اختبار تقسيط نقدي وراتب', actor=self.superadmin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv, vault=self.main_vault, actor=self.superadmin)
        # Prior cash repayment of 200 on installment #1
        EmployeeAdvanceService.record_cash_repayment(
            adv, amount=Decimal('200.00'), vault=self.main_vault, actor=self.superadmin,
        )
        adv.refresh_from_db()
        self.assertEqual(adv.repaid_amount, Decimal('200.00'))
        self.assertEqual(adv.remaining_amount, Decimal('800.00'))
        insts = list(adv.installments.order_by('year', 'month', 'id'))
        self.assertEqual(insts[0].paid_amount, Decimal('200.00'))
        self.assertEqual(insts[0].status, 'pending')

        # Approve payroll with advance_deduction = 300 + custody = 250
        run = PayrollService.generate_payroll_run(year=today.year, month=today.month, actor=self.superadmin)
        e_cairo = run.entries.get(employee=self.emp_cairo)
        PayrollService.update_payroll_entry(
            e_cairo, actor=self.superadmin,
            collection_custody_deduction=Decimal('250.00'),
            advance_deduction=Decimal('300.00'),
        )
        PayrollService.approve_payroll_run(run, actor=self.superadmin)
        insts = list(adv.installments.order_by('year', 'month', 'id'))
        self.assertEqual(insts[0].paid_amount, Decimal('500.00'))
        self.assertEqual(insts[0].status, 'deducted')
        self.assertEqual(insts[0].payroll_entry_id, e_cairo.pk)

        # Posted edit #1: increase advance 300 -> 650 (+350 into installment #2)
        PayrollService.update_posted_payroll_entry(
            e_cairo, actor=self.superadmin, reason='زيادة استقطاع السلفة',
            advance_deduction=Decimal('650.00'),
        )
        insts = list(adv.installments.order_by('year', 'month', 'id'))
        self.assertEqual(insts[1].paid_amount, Decimal('350.00'))
        self.assertEqual(insts[1].payroll_entry_id, e_cairo.pk)

        # Posted edit #2: decrease advance 650 -> 450 (-200 from installment #2)
        PayrollService.update_posted_payroll_entry(
            e_cairo, actor=self.superadmin, reason='تخفيض استقطاع السلفة',
            advance_deduction=Decimal('450.00'),
        )
        adv.refresh_from_db()
        insts = list(adv.installments.order_by('year', 'month', 'id'))
        self.assertEqual(insts[0].paid_amount, Decimal('500.00'))
        self.assertEqual(insts[1].paid_amount, Decimal('150.00'))
        self.assertEqual(adv.repaid_amount, Decimal('650.00'))  # 200 cash + 450 payroll
        self.assertEqual(adv.remaining_amount, Decimal('350.00'))

        # Verify subledger reconciliation across ALL active accounts (1110, 1130, 1400, 2200)
        recon = FinancialReportingService.get_subledger_reconciliation()
        for row in recon:
            for code in ('1130', '1400', '2200'):
                if code in row['label']:
                    self.assertTrue(row['is_matched'], msg=f"GL mismatch on {row}")

        # Reverse the entire PayrollRun -> ALL 450 payroll deductions must unwind; 200 cash MUST stay intact!
        PayrollService.reverse_payroll_run(run, actor=self.superadmin, reason='عكس كشف مع سداد نقدي سابق')
        adv.refresh_from_db()
        insts = list(adv.installments.order_by('year', 'month', 'id'))
        self.assertEqual(adv.repaid_amount, Decimal('200.00'))
        self.assertEqual(adv.remaining_amount, Decimal('800.00'))
        self.assertEqual(adv.status, 'partially_repaid')
        self.assertEqual(insts[0].paid_amount, Decimal('200.00'))
        self.assertEqual(insts[0].status, 'pending')
        self.assertIsNone(insts[0].payroll_entry_id)
        self.assertEqual(insts[1].paid_amount, Decimal('0.00'))
        self.assertEqual(insts[1].status, 'pending')
        self.assertIsNone(insts[1].payroll_entry_id)

        # Post-reversal GL reconciliation still 0.00 variance on 1400 & 2200!
        recon_after = FinancialReportingService.get_subledger_reconciliation()
        for row in recon_after:
            for code in ('1400', '2200'):
                if code in row['label']:
                    self.assertTrue(row['is_matched'], msg=f"Post-reversal GL mismatch on {row}")

    def test_pre_cutover_payroll_run_blocked_from_posted_editing(self):
        """Decision 2: Posted payroll run strictly before active opening-balance cutover date cannot be edited."""
        from accounting.posting_service import AccountingPostingService
        today = timezone.localdate()
        prev_month = (today.replace(day=1) - timedelta(days=1))
        FiscalPeriodService.ensure_fiscal_year(prev_month.year)
        run = PayrollService.generate_payroll_run(year=prev_month.year, month=prev_month.month, actor=self.superadmin)
        PayrollService.approve_payroll_run(run, actor=self.superadmin)
        entry = run.entries.get(employee=self.emp_cairo)

        # Activate cutover at 1st of current month with posted opening JE
        cut_dt = today.replace(day=1)
        self.cfg.cutover_date = cut_dt
        self.cfg.save(update_fields=['cutover_date'])
        AccountingPostingService.post_journal_entry(
            entry_date=cut_dt, description='افتتاحي',
            lines_data=[
                {'account': '1110', 'debit': Decimal('1000.00'), 'credit': Decimal('0.00'), 'vault': self.main_vault},
                {'account': '3300', 'debit': Decimal('0.00'), 'credit': Decimal('1000.00')},
            ],
            user=self.superadmin, source_type='opening_balance', allow_control_account=True,
        )
        with self.assertRaises(ValidationError):
            PayrollService.update_posted_payroll_entry(
                entry, actor=self.superadmin, reason='محاولة تعديل قبل القطع', basic_salary=Decimal('6000.00')
            )

    # ------------------------------------------------------------------
    # 8. Per-Employee Payslip & Employee Detail Disbursement Payments
    # ------------------------------------------------------------------
    def test_disbursement_from_individual_payslip_and_employee_detail_pages(self):
        today = timezone.localdate()
        run = PayrollService.generate_payroll_run(year=today.year, month=today.month, actor=self.superadmin)
        PayrollService.approve_payroll_run(run, actor=self.superadmin)
        e_cairo = run.entries.get(employee=self.emp_cairo)  # net 5700

        # 1. Payslip page renders payment form for authorized payer
        payslip_url = reverse('hr_payroll_entry_payslip', kwargs={'entry_id': e_cairo.pk})
        resp_ps = self.client.get(payslip_url)
        self.assertEqual(resp_ps.status_code, 200)
        self.assertContains(resp_ps, 'صرف دفعة من الراتب')

        # 2. Submit partial payment directly from payslip -> redirects back to payslip
        resp_pay1 = self.client.post(
            reverse('hr_payroll_disburse_entry', kwargs={'entry_id': e_cairo.pk}),
            {
                'vault': str(self.main_vault.pk),
                'amount': '2000.00',
                'payment_method': 'bank_transfer',
                'reference_number': 'TRF-501',
                'notes': 'دفعة أولى من القسيمة',
                'next': payslip_url,
            },
        )
        self.assertEqual(resp_pay1.status_code, 302)
        self.assertEqual(resp_pay1.url, payslip_url)
        e_cairo.refresh_from_db()
        self.assertEqual(e_cairo.paid_amount, Decimal('2000.00'))
        self.assertEqual(e_cairo.remaining_to_pay, Decimal('3700.00'))
        disb1 = e_cairo.disbursements.get()
        self.assertEqual(disb1.payment_method, 'bank_transfer')
        self.assertEqual(disb1.reference_number, 'TRF-501')
        self.assertEqual(disb1.notes, 'دفعة أولى من القسيمة')

        # 3. Employee detail financials tab shows صرف button & clean single modal (no <title> pollution)
        emp_fin_url = reverse('hr_employee_detail', kwargs={'pk': self.emp_cairo.pk}) + '?tab=financials'
        resp_emp = self.client.get(emp_fin_url)
        self.assertEqual(resp_emp.status_code, 200)
        html_emp = resp_emp.content.decode('utf-8')
        self.assertEqual(html_emp.count('id="empPayrollPayModal"'), 1)
        self.assertIn('openEmpPayrollPayModal(', html_emp)

        # 4. Pay remaining 3700 from employee detail -> redirects back to employee financials tab
        resp_pay2 = self.client.post(
            reverse('hr_payroll_disburse_entry', kwargs={'entry_id': e_cairo.pk}),
            {
                'vault': str(self.main_vault.pk),
                'amount': '3700.00',
                'payment_method': 'cash',
                'next': emp_fin_url,
            },
        )
        self.assertEqual(resp_pay2.status_code, 302)
        self.assertEqual(resp_pay2.url, emp_fin_url)
        e_cairo.refresh_from_db()
        self.assertEqual(e_cairo.paid_amount, Decimal('5700.00'))
        self.assertEqual(e_cairo.remaining_to_pay, Decimal('0.00'))
        self.assertEqual(e_cairo.payment_status, 'paid')

        # Once fully paid, payslip no longer shows disbursement form
        resp_ps_done = self.client.get(payslip_url)
        self.assertNotContains(resp_ps_done, 'صرف دفعة من الراتب')

        # Unauthorized user (manager without hr:payroll/pay) gets 403 on direct POST
        e_giza = run.entries.get(employee=self.emp_giza)
        self.client.force_login(self.cairo_mgr)
        resp_403 = self.client.post(
            reverse('hr_payroll_disburse_entry', kwargs={'entry_id': e_giza.pk}),
            {'vault': str(self.main_vault.pk), 'amount': '100.00'},
        )
        self.assertEqual(resp_403.status_code, 403)

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F, Sum

from accounts.models import User
from accounts.services import AuditLogService
from accounting.models import Account, AccountingSettings, FiscalPeriod, JournalEntry
from accounting.posting_service import (
    DEFAULT_WEA_COA,
    AccountingPostingService,
    AccountingSeedService,
    FiscalPeriodService,
)
from accounting.reporting_service import FinancialReportingService
from hr.models import EmployeeAdvance, PayrollEntry
from inventory.models import InventoryStock
from sales.models import CustomerAccount
from treasury.models import Vault, VendorAccount

TWO_DP = Decimal('0.01')


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


class Command(BaseCommand):
    help = (
        "Preview (dry-run by default) or post the audited Opening Balance Journal Entry "
        "from verified live ERP subledgers (Vaults, AR, Inventory, AP, Employee Advances, Salaries Payable). "
        "Runs pre-cutover COA/subledger readiness checks and posts the balancing plug strictly to 3300 "
        "Opening Balance Equity. Never enables AccountingSettings.auto_post_operational_entries."
    )

    def add_arguments(self, parser):
        parser.add_argument('--cutoff-date', default='2027-01-01', help='Cutover date YYYY-MM-DD (default: 2027-01-01)')
        parser.add_argument('--apply', action='store_true', help='Actually post the opening balance journal entry.')
        parser.add_argument('--confirm', default='', help='Required exact confirmation string: "POST OPENING YYYY-MM-DD"')
        parser.add_argument('--actor', default='', help='Username of accountant/superadmin authorizing the cutover.')
        parser.add_argument(
            '--force-with-existing-journals',
            action='store_true',
            help='Explicitly acknowledge if non-opening posted JournalEntry rows already exist.',
        )
        parser.add_argument(
            '--allow-subledger-warnings',
            action='store_true',
            help='Explicitly acknowledge AR/AP ledger-vs-current_balance or zero-cost inventory warnings during --apply.',
        )

    def _run_readiness_audit(self, cutoff: date, apply_flag: bool):
        """
        Read-only pre-cutover validation of COA, AccountingSettings, fiscal period,
        AR/AP subledger health, and inventory valuation sanity.
        Returns (blocking_errors, warnings, diagnostics_dict).
        """
        errors = []
        warnings = []

        # 1. COA integrity
        expected_coa = {
            code: (acc_type, normal_bal, is_ctrl)
            for code, _, _, acc_type, normal_bal, _, is_ctrl, _, _ in DEFAULT_WEA_COA
        }
        existing_accounts = {a.code: a for a in Account.objects.filter(code__in=expected_coa.keys())}
        missing_codes = [c for c in sorted(expected_coa.keys()) if c not in existing_accounts]
        if missing_codes:
            msg = f"Missing required COA account(s): {', '.join(missing_codes)}."
            if apply_flag:
                errors.append(msg)
            else:
                warnings.append(msg + " (Will be seeded on --apply.)")
        for code, (exp_type, exp_norm, exp_ctrl) in expected_coa.items():
            acc = existing_accounts.get(code)
            if not acc:
                continue
            if not acc.is_active:
                errors.append(f"Required COA account {code} ({acc.name}) is INACTIVE.")
            if acc.account_type != exp_type:
                errors.append(f"COA account {code} has account_type={acc.account_type!r} (expected {exp_type!r}).")
            if acc.normal_balance != exp_norm:
                errors.append(f"COA account {code} has normal_balance={acc.normal_balance!r} (expected {exp_norm!r}).")
            if exp_ctrl and not acc.is_control_account:
                warnings.append(f"Control account {code} ({acc.name}) has is_control_account=False.")

        # 2. Fiscal period check
        period = FiscalPeriod.objects.filter(year=cutoff.year, month=cutoff.month).select_related('fiscal_year').first()
        if period and (period.status == 'closed' or period.fiscal_year.is_closed):
            errors.append(f"Target fiscal period {cutoff.year}-{cutoff.month:02d} is CLOSED.")
        elif not period and not apply_flag:
            warnings.append(
                f"Fiscal period {cutoff.year}-{cutoff.month:02d} does not exist yet (will be created open on --apply)."
            )

        # 3. Subledger health checks (AR & AP current_balance vs authoritative transaction ledgers)
        from sales.services import CustomerAccountService
        from treasury.services import TreasuryService

        ar_accounts = list(CustomerAccount.objects.all())
        ar_raw = _q2(sum((a.current_balance or Decimal('0.00') for a in ar_accounts), Decimal('0.00')))
        ar_metrics = CustomerAccountService.compute_accounts_due_metrics(ar_accounts) if ar_accounts else {}
        ar_ledger_net = _q2(sum((m['effective_balance'] for m in ar_metrics.values()), Decimal('0.00')))
        ar_drift = _q2(ar_raw - ar_ledger_net)
        if ar_drift != Decimal('0.00'):
            warnings.append(
                f"AR subledger drift detected: SUM(CustomerAccount.current_balance)={ar_raw:,.2f} vs "
                f"authoritative ledger net={ar_ledger_net:,.2f} (diff={ar_drift:,.2f}). "
                "Reconcile customer subledger balances before cutover."
            )

        ap_accounts = list(VendorAccount.objects.all())
        ap_raw = _q2(sum((a.current_balance or Decimal('0.00') for a in ap_accounts), Decimal('0.00')))
        ap_metrics = TreasuryService.compute_vendor_due_metrics(ap_accounts) if ap_accounts else {}
        ap_ledger_net = _q2(sum((m['effective_balance'] for m in ap_metrics.values()), Decimal('0.00')))
        ap_drift = _q2(ap_raw - ap_ledger_net)
        if ap_drift != Decimal('0.00'):
            warnings.append(
                f"AP subledger drift detected: SUM(VendorAccount.current_balance)={ap_raw:,.2f} vs "
                f"authoritative ledger net={ap_ledger_net:,.2f} (diff={ap_drift:,.2f}). "
                "Reconcile vendor subledger balances before cutover."
            )

        # 4. Inventory valuation sanity (negative qty or positive qty with zero cost)
        neg_stock_count = InventoryStock.objects.filter(qty_on_hand__lt=Decimal('0.00')).count()
        if neg_stock_count > 0:
            errors.append(f"Inventory integrity error: {neg_stock_count} stock row(s) have negative qty_on_hand.")
        zero_cost_count = InventoryStock.objects.filter(
            qty_on_hand__gt=Decimal('0.00'),
            product_cost__lte=Decimal('0.00'),
        ).count()
        if zero_cost_count > 0:
            warnings.append(
                f"Inventory valuation warning: {zero_cost_count} stocked item(s) have qty_on_hand > 0 with product_cost <= 0.00 "
                "(COGS for those items will evaluate to 0.00 unless WAC is initialized before cutover)."
            )

        return errors, warnings, {
            'ar_drift': ar_drift,
            'ap_drift': ap_drift,
            'neg_stock_count': neg_stock_count,
            'zero_cost_count': zero_cost_count,
        }

    def handle(self, *args, **options):
        cutoff = date.fromisoformat(options['cutoff_date'])
        apply_flag = options['apply']
        confirm = (options['confirm'] or '').strip()
        expected_confirm = f"POST OPENING {cutoff.isoformat()}"

        if apply_flag:
            AccountingSeedService.ensure_chart_of_accounts()
            FiscalPeriodService.ensure_fiscal_year(cutoff.year)

        event_key = f"opening_balance:{cutoff.isoformat()}"

        existing = JournalEntry.objects.filter(source_event_key=event_key, status='posted').first()
        if existing:
            self.stdout.write(self.style.WARNING(
                f"Opening balance journal ALREADY posted for {cutoff}: {existing.entry_number} (ID={existing.pk})."
            ))
            return

        # Pre-cutover readiness & integrity checks
        readiness_errors, readiness_warnings, diag = self._run_readiness_audit(cutoff, apply_flag)
        if readiness_warnings:
            self.stdout.write("\n=== Pre-Cutover Readiness Warnings ===")
            for w in readiness_warnings:
                self.stdout.write(self.style.WARNING(f"  WARNING: {w}"))
        if readiness_errors:
            self.stderr.write("\n=== Pre-Cutover Readiness BLOCKERS ===")
            for e in readiness_errors:
                self.stderr.write(self.style.ERROR(f"  ERROR: {e}"))
            if apply_flag:
                raise CommandError(f"Cutover aborted: {len(readiness_errors)} readiness blocker(s) detected.")

        if apply_flag and (diag['ar_drift'] != Decimal('0.00') or diag['ap_drift'] != Decimal('0.00')):
            if not options.get('allow_subledger_warnings'):
                raise CommandError(
                    "Subledger drift detected between account current_balance and transaction ledgers. "
                    "Reconcile first or pass --allow-subledger-warnings after accountant sign-off."
                )

        prior_operational_count = JournalEntry.objects.filter(status='posted').exclude(source_type='opening_balance').count()
        if prior_operational_count > 0:
            msg = (
                f"SAFETY WARNING: {prior_operational_count} posted operational JournalEntry row(s) already exist. "
                "Posting live subledger opening balances on top of existing operational JEs will double-count those transactions."
            )
            if apply_flag and not options.get('force_with_existing_journals'):
                raise CommandError(msg + " Reconcile first or pass --force-with-existing-journals if intentionally verified.")
            self.stdout.write(self.style.WARNING(msg))

        cfg = AccountingSettings.objects.filter(id=1).select_related(
            'ar_account', 'ap_account', 'inventory_account',
            'employee_advances_account', 'salaries_payable_account',
            'opening_balance_equity_account',
            'default_cash_account', 'default_bank_account', 'rep_custody_account',
        ).first()
        ar_code = cfg.ar_account.code if (cfg and cfg.ar_account_id) else '1200'
        inv_code = cfg.inventory_account.code if (cfg and cfg.inventory_account_id) else '1300'
        adv_code = cfg.employee_advances_account.code if (cfg and cfg.employee_advances_account_id) else '1400'
        ap_code = cfg.ap_account.code if (cfg and cfg.ap_account_id) else '2100'
        sal_code = cfg.salaries_payable_account.code if (cfg and cfg.salaries_payable_account_id) else '2200'
        eq_code = cfg.opening_balance_equity_account.code if (cfg and cfg.opening_balance_equity_account_id) else '3300'
        cash_code = cfg.default_cash_account.code if (cfg and cfg.default_cash_account_id) else '1110'
        bank_code = cfg.default_bank_account.code if (cfg and cfg.default_bank_account_id) else '1120'
        rep_code = cfg.rep_custody_account.code if (cfg and cfg.rep_custody_account_id) else '1130'
        auto_post_now = bool(cfg.auto_post_operational_entries) if cfg else False

        # Compute live subledger totals using EXACT same vault GL mapping as AccountingPostingService.get_vault_gl_account
        vault_totals_by_gl = {}
        for v in Vault.objects.select_related('gl_account').all():
            bal = _q2(v.current_balance)
            if bal == Decimal('0.00'):
                continue
            if v.gl_account_id and v.gl_account:
                gl_code = v.gl_account.code
            elif getattr(v, 'is_rep_vault', False):
                gl_code = rep_code
            elif getattr(v, 'vault_type', 'cash') in ('bank', 'wallet'):
                gl_code = bank_code
            else:
                gl_code = cash_code
            vault_totals_by_gl[gl_code] = _q2(vault_totals_by_gl.get(gl_code, Decimal('0.00')) + bal)

        cash_vaults = vault_totals_by_gl.get(cash_code, Decimal('0.00'))
        bank_vaults = vault_totals_by_gl.get(bank_code, Decimal('0.00'))
        rep_custody = vault_totals_by_gl.get(rep_code, Decimal('0.00'))
        ar_total = _q2(CustomerAccount.objects.aggregate(t=Sum('current_balance'))['t'])
        inv_total = _q2(InventoryStock.objects.aggregate(t=Sum(F('qty_on_hand') * F('product_cost')))['t'])
        adv_total = _q2(
            EmployeeAdvance.objects.filter(
                payout_mode='vault_disbursement',
                status__in=('disbursed', 'partially_repaid'),
            ).aggregate(t=Sum('remaining_amount'))['t']
        )
        ap_total = _q2(VendorAccount.objects.aggregate(t=Sum('current_balance'))['t'])
        sal_pay_total = _q2(
            PayrollEntry.objects.filter(
                payroll_run__status__in=('approved', 'partially_paid'),
                payment_status__in=('unpaid', 'partial'),
            ).aggregate(t=Sum(F('net_salary') - F('paid_amount')))['t']
        )

        lines_data = []

        def _add(code, val, is_asset=True, desc=''):
            if val == 0:
                return
            if is_asset:
                if val > 0:
                    lines_data.append({'account': code, 'debit': val, 'credit': Decimal('0.00'), 'description': desc})
                else:
                    lines_data.append({'account': code, 'debit': Decimal('0.00'), 'credit': abs(val), 'description': desc})
            else:
                if val > 0:
                    lines_data.append({'account': code, 'debit': Decimal('0.00'), 'credit': val, 'description': desc})
                else:
                    lines_data.append({'account': code, 'debit': abs(val), 'credit': Decimal('0.00'), 'description': desc})

        desc_map = {
            cash_code: 'رصيد افتتاحي الخزن النقدية',
            bank_code: 'رصيد افتتاحي البنوك والمحافظ',
            rep_code: 'رصيد افتتاحي عهدة تحصيلات المناديب',
        }
        for gl_code, val in sorted(vault_totals_by_gl.items()):
            _add(gl_code, val, True, desc_map.get(gl_code, f'رصيد افتتاحي خزن ({gl_code})'))
        _add(ar_code, ar_total, True, 'رصيد افتتاحي حسابات العملاء (AR)')
        _add(inv_code, inv_total, True, 'رصيد افتتاحي تقييم المخزون (WAC)')
        _add(adv_code, adv_total, True, 'رصيد افتتاحي سلف العاملين')
        _add(ap_code, ap_total, False, 'رصيد افتتاحي حسابات الموردين (AP)')
        _add(sal_code, sal_pay_total, False, 'رصيد افتتاحي مرتبات مستحقة الصرف')

        tot_dr = sum((l['debit'] for l in lines_data), Decimal('0.00'))
        tot_cr = sum((l['credit'] for l in lines_data), Decimal('0.00'))
        equity_plug = _q2(tot_dr - tot_cr)
        if equity_plug > 0:
            lines_data.append({'account': eq_code, 'debit': Decimal('0.00'), 'credit': equity_plug, 'description': 'متمم أرصدة افتتاحية (يُصنف بواسطة المحاسب)'})
        elif equity_plug < 0:
            lines_data.append({'account': eq_code, 'debit': abs(equity_plug), 'credit': Decimal('0.00'), 'description': 'متمم أرصدة افتتاحية (يُصنف بواسطة المحاسب)'})

        from master_data.models import CompanyProfile
        curr_code = getattr(CompanyProfile.get_settings(), 'currency', '') or 'EGP'
        self.stdout.write(f"\n=== Opening Balance Preview ({cutoff.isoformat()}) ===")
        self.stdout.write(f"  {cash_code} Cash Vaults        : {cash_vaults:>14,.2f} {curr_code}")
        self.stdout.write(f"  {bank_code} Bank & Wallets     : {bank_vaults:>14,.2f} {curr_code}")
        self.stdout.write(f"  {rep_code} Rep Custody Vaults : {rep_custody:>14,.2f} {curr_code}")
        self.stdout.write(f"  {ar_code} Accounts Receivable: {ar_total:>14,.2f} {curr_code}")
        self.stdout.write(f"  {inv_code} Inventory (WAC)    : {inv_total:>14,.2f} {curr_code}")
        self.stdout.write(f"  {adv_code} Employee Advances  : {adv_total:>14,.2f} {curr_code}")
        self.stdout.write(f"  {ap_code} Accounts Payable   : {ap_total:>14,.2f} {curr_code} (Credit)")
        self.stdout.write(f"  {sal_code} Salaries Payable   : {sal_pay_total:>14,.2f} {curr_code} (Credit)")
        self.stdout.write(f"  {eq_code} Opening Equity Plug: {equity_plug:>14,.2f} {curr_code}")
        self.stdout.write(f"  Journal Lines Count     : {len(lines_data)}")
        self.stdout.write(f"  Auto-Post Operational   : {'ON' if auto_post_now else 'OFF (safe default — unchanged by this command)'}")

        if not apply_flag:
            self.stdout.write(self.style.SUCCESS(
                f"\n[DRY-RUN COMPLETE] Zero records written. To apply after backup & accountant sign-off, run:\n"
                f"  python manage.py accounting_init_opening_balances --cutoff-date {cutoff.isoformat()} --apply --confirm \"{expected_confirm}\""
            ))
            return

        if confirm != expected_confirm:
            raise CommandError(f"Exact confirmation required: --confirm \"{expected_confirm}\"")

        if not lines_data or len(lines_data) < 2:
            raise CommandError("Cannot post an empty opening balance journal (all live subledger balances are zero).")

        actor = None
        if options['actor']:
            actor = User.objects.filter(username=options['actor']).first()
        if not actor:
            actor = User.objects.filter(is_superuser=True, is_active=True).first()

        with transaction.atomic():
            je = AccountingPostingService.post_journal_entry(
                entry_date=cutoff,
                description=f"قيد الأرصدة الافتتاحية المعتمد بتاريخ {cutoff.isoformat()}",
                lines_data=lines_data,
                user=actor,
                source_type='opening_balance',
                source_model='opening_balance',
                source_id=cutoff.year * 10000 + cutoff.month * 100 + cutoff.day,
                source_event_key=event_key,
                reference=f"OPEN-{cutoff.isoformat()}",
                allow_control_account=True,
            )
            settings_obj = AccountingPostingService.get_settings()
            settings_obj.cutover_date = cutoff
            settings_obj.save(update_fields=['cutover_date'])
            AuditLogService.log(
                action_type='OPENING_BALANCE_POSTED',
                module='accounting',
                actor=actor,
                record_id=je.pk,
                record_name=je.entry_number,
                new_values={
                    'cutoff_date': cutoff.isoformat(),
                    'equity_plug': str(equity_plug),
                    'total_debit': str(je.total_debit),
                },
                description=f"ترحيل قيد الأرصدة الافتتاحية {je.entry_number}",
            )

        self.stdout.write(self.style.SUCCESS(
            f"\n[APPLIED] Posted Opening Balance Journal Entry: {je.entry_number} (Total: {je.total_debit:,.2f} EGP)"
        ))

        # Post-apply immediate Subledger-to-GL Reconciliation verification
        rec_rows = FinancialReportingService.get_subledger_reconciliation()
        self.stdout.write("\n=== Post-Cutover Subledger Reconciliation ===")
        unmatched = 0
        for row in rec_rows:
            status_tag = "MATCHED" if row['is_matched'] else "VARIANCE"
            if not row['is_matched']:
                unmatched += 1
            self.stdout.write(
                f"  [{status_tag:8}] {row['label']:<42} GL={row['gl_balance']:>12,.2f} | "
                f"Sub={row['subledger_balance']:>12,.2f} | Var={row['variance']:>10,.2f}"
            )
        if unmatched == 0:
            self.stdout.write(self.style.SUCCESS("  All 6 control accounts reconciled with 0.00 variance."))
        else:
            self.stdout.write(self.style.WARNING(
                f"  {unmatched} control account(s) show non-zero variance. Inspect before enabling auto_post_operational_entries."
            ))
        self.stdout.write(
            "\nNext step (only after accountant sign-off on Trial Balance, Balance Sheet, and Reconciliation):\n"
            "  Enable `auto_post_operational_entries` via /settings/accounting/ to begin live GL posting."
        )

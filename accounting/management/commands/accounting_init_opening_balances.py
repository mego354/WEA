from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F, Sum

from accounts.models import User
from accounts.services import AuditLogService
from accounting.models import Account, AccountingSettings, JournalEntry
from accounting.posting_service import AccountingPostingService, AccountingSeedService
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
        "from verified live ERP subledgers (Vaults, AR, Inventory, AP, Employee Advances). "
        "Balancing plug posts strictly to 3300 Opening Balance Equity."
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

    def handle(self, *args, **options):
        cutoff = date.fromisoformat(options['cutoff_date'])
        apply_flag = options['apply']
        confirm = (options['confirm'] or '').strip()
        expected_confirm = f"POST OPENING {cutoff.isoformat()}"

        if apply_flag:
            AccountingSeedService.ensure_chart_of_accounts()
        event_key = f"opening_balance:{cutoff.isoformat()}"

        existing = JournalEntry.objects.filter(source_event_key=event_key, status='posted').first()
        if existing:
            self.stdout.write(self.style.WARNING(
                f"Opening balance journal ALREADY posted for {cutoff}: {existing.entry_number} (ID={existing.pk})."
            ))
            return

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
        ).first()
        ar_code = cfg.ar_account.code if (cfg and cfg.ar_account_id) else '1200'
        inv_code = cfg.inventory_account.code if (cfg and cfg.inventory_account_id) else '1300'
        adv_code = cfg.employee_advances_account.code if (cfg and cfg.employee_advances_account_id) else '1400'
        ap_code = cfg.ap_account.code if (cfg and cfg.ap_account_id) else '2100'
        sal_code = cfg.salaries_payable_account.code if (cfg and cfg.salaries_payable_account_id) else '2200'
        eq_code = cfg.opening_balance_equity_account.code if (cfg and cfg.opening_balance_equity_account_id) else '3300'

        # Compute live subledger totals honoring custom Vault.gl_account overrides & non-zero inactive vaults
        vault_totals_by_gl = {}
        for v in Vault.objects.select_related('gl_account').all():
            bal = _q2(v.current_balance)
            if bal == Decimal('0.00'):
                continue
            if v.gl_account_id and v.gl_account:
                gl_code = v.gl_account.code
            elif v.assigned_user_id:
                gl_code = '1130'
            elif getattr(v, 'vault_type', 'cash') in ('bank', 'wallet'):
                gl_code = '1120'
            else:
                gl_code = '1110'
            vault_totals_by_gl[gl_code] = _q2(vault_totals_by_gl.get(gl_code, Decimal('0.00')) + bal)

        cash_vaults = vault_totals_by_gl.get('1110', Decimal('0.00'))
        bank_vaults = vault_totals_by_gl.get('1120', Decimal('0.00'))
        rep_custody = vault_totals_by_gl.get('1130', Decimal('0.00'))
        ar_total = _q2(CustomerAccount.objects.aggregate(t=Sum('current_balance'))['t'])
        inv_total = _q2(InventoryStock.objects.aggregate(t=Sum(F('qty_on_hand') * F('product_cost')))['t'])
        adv_total = _q2(EmployeeAdvance.objects.filter(status__in=('disbursed', 'partially_repaid')).aggregate(t=Sum('remaining_amount'))['t'])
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

        for gl_code, val in sorted(vault_totals_by_gl.items()):
            desc_map = {
                '1110': 'رصيد افتتاحي الخزن النقدية',
                '1120': 'رصيد افتتاحي البنوك والمحافظ',
                '1130': 'رصيد افتتاحي عهدة تحصيلات المناديب',
            }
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

        self.stdout.write(f"\n=== WEA Opening Balance Preview ({cutoff.isoformat()}) ===")
        self.stdout.write(f"  1110 Cash Vaults        : {cash_vaults:>14,.2f} EGP")
        self.stdout.write(f"  1120 Bank & Wallets     : {bank_vaults:>14,.2f} EGP")
        self.stdout.write(f"  1130 Rep Custody Vaults : {rep_custody:>14,.2f} EGP")
        self.stdout.write(f"  {ar_code} Accounts Receivable: {ar_total:>14,.2f} EGP")
        self.stdout.write(f"  {inv_code} Inventory (WAC)    : {inv_total:>14,.2f} EGP")
        self.stdout.write(f"  {adv_code} Employee Advances  : {adv_total:>14,.2f} EGP")
        self.stdout.write(f"  {ap_code} Accounts Payable   : {ap_total:>14,.2f} EGP (Credit)")
        self.stdout.write(f"  {sal_code} Salaries Payable   : {sal_pay_total:>14,.2f} EGP (Credit)")
        self.stdout.write(f"  {eq_code} Opening Equity Plug: {equity_plug:>14,.2f} EGP")
        self.stdout.write(f"  Journal Lines Count     : {len(lines_data)}")

        if not apply_flag:
            self.stdout.write(self.style.SUCCESS(
                f"\n[DRY-RUN COMPLETE] Zero records written. To apply after accountant sign-off, run:\n"
                f"  python manage.py accounting_init_opening_balances --cutoff-date {cutoff.isoformat()} --apply --confirm \"{expected_confirm}\""
            ))
            return

        if confirm != expected_confirm:
            raise CommandError(f"Exact confirmation required: --confirm \"{expected_confirm}\"")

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
                new_values={'cutoff_date': cutoff.isoformat(), 'equity_plug': str(equity_plug)},
                description=f"ترحيل قيد الأرصدة الافتتاحية {je.entry_number}",
            )
        self.stdout.write(self.style.SUCCESS(f"\n[APPLIED] Posted Opening Balance Journal Entry: {je.entry_number} (Total: {je.total_debit:,.2f} EGP)"))

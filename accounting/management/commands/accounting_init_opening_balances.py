from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, Sum

from accounts.models import User
from accounts.services import AuditLogService
from accounting.models import JournalEntry
from accounting.posting_service import AccountingPostingService, AccountingSeedService
from hr.models import EmployeeAdvance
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

    def handle(self, *args, **options):
        cutoff = date.fromisoformat(options['cutoff_date'])
        apply_flag = options['apply']
        confirm = (options['confirm'] or '').strip()
        expected_confirm = f"POST OPENING {cutoff.isoformat()}"

        AccountingSeedService.ensure_chart_of_accounts()
        event_key = f"opening_balance:{cutoff.isoformat()}"

        existing = JournalEntry.objects.filter(source_event_key=event_key).first()
        if existing:
            self.stdout.write(self.style.WARNING(
                f"Opening balance journal ALREADY posted for {cutoff}: {existing.entry_number} (ID={existing.pk})."
            ))
            return

        # Compute live subledger totals
        cash_vaults = _q2(Vault.objects.filter(is_active=True, is_rep_vault=False, vault_type='cash').aggregate(t=Sum('current_balance'))['t'])
        bank_vaults = _q2(Vault.objects.filter(is_active=True, is_rep_vault=False, vault_type__in=('bank', 'wallet')).aggregate(t=Sum('current_balance'))['t'])
        rep_custody = _q2(Vault.objects.filter(is_active=True, is_rep_vault=True).aggregate(t=Sum('current_balance'))['t'])
        ar_total = _q2(CustomerAccount.objects.aggregate(t=Sum('current_balance'))['t'])
        inv_total = _q2(InventoryStock.objects.aggregate(t=Sum(F('qty_on_hand') * F('product_cost')))['t'])
        adv_total = _q2(EmployeeAdvance.objects.filter(status__in=('disbursed', 'partially_repaid')).aggregate(t=Sum('remaining_amount'))['t'])
        ap_total = _q2(VendorAccount.objects.aggregate(t=Sum('current_balance'))['t'])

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

        _add('1110', cash_vaults, True, 'رصيد افتتاحي الخزن النقدية')
        _add('1120', bank_vaults, True, 'رصيد افتتاحي البنوك والمحافظ')
        _add('1130', rep_custody, True, 'رصيد افتتاحي عهدة تحصيلات المناديب')
        _add('1200', ar_total, True, 'رصيد افتتاحي حسابات العملاء (AR)')
        _add('1300', inv_total, True, 'رصيد افتتاحي تقييم المخزون (WAC)')
        _add('1400', adv_total, True, 'رصيد افتتاحي سلف العاملين')
        _add('2100', ap_total, False, 'رصيد افتتاحي حسابات الموردين (AP)')

        tot_dr = sum((l['debit'] for l in lines_data), Decimal('0.00'))
        tot_cr = sum((l['credit'] for l in lines_data), Decimal('0.00'))
        equity_plug = _q2(tot_dr - tot_cr)
        if equity_plug > 0:
            lines_data.append({'account': '3300', 'debit': Decimal('0.00'), 'credit': equity_plug, 'description': 'متمم أرصدة افتتاحية (يُصنف بواسطة المحاسب)'})
        elif equity_plug < 0:
            lines_data.append({'account': '3300', 'debit': abs(equity_plug), 'credit': Decimal('0.00'), 'description': 'متمم أرصدة افتتاحية (يُصنف بواسطة المحاسب)'})

        self.stdout.write(f"\n=== WEA Opening Balance Preview ({cutoff.isoformat()}) ===")
        self.stdout.write(f"  1110 Cash Vaults        : {cash_vaults:>14,.2f} EGP")
        self.stdout.write(f"  1120 Bank & Wallets     : {bank_vaults:>14,.2f} EGP")
        self.stdout.write(f"  1130 Rep Custody Vaults : {rep_custody:>14,.2f} EGP")
        self.stdout.write(f"  1200 Accounts Receivable: {ar_total:>14,.2f} EGP")
        self.stdout.write(f"  1300 Inventory (WAC)    : {inv_total:>14,.2f} EGP")
        self.stdout.write(f"  1400 Employee Advances  : {adv_total:>14,.2f} EGP")
        self.stdout.write(f"  2100 Accounts Payable   : {ap_total:>14,.2f} EGP (Credit)")
        self.stdout.write(f"  3300 Opening Equity Plug: {equity_plug:>14,.2f} EGP")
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

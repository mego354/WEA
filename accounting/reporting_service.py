"""
SQL-Aggregated Financial Statements & Subledger Reconciliation Engine for WEA Pharma ERP.
Produces:
- Trial Balance (ميزان المراجعة)
- Monthly & Annual Detailed Income Statement / P&L (الأرباح والخسائر الشهري والسنوي — replacing تفصيلي ايرادات ومصروفات 2027)
- Balance Sheet (الميزانية العمومية)
- Direct Cash Flow Statement (قائمة التدفقات النقدية)
- Automated Subledger-to-GL Reconciliation (مطابقة الأستاذ المساعد بالأستاذ العام)
"""

import calendar
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import F, Q, Sum
from django.db.models.functions import ExtractMonth
from django.utils import timezone

from accounting.models import Account, JournalEntry, JournalEntryLine
from accounting.posting_service import AccountingPostingService, AccountingSeedService
from hr.models import EmployeeAdvance, PayrollEntry
from inventory.models import InventoryStock
from sales.models import CustomerAccount
from treasury.models import Vault, VendorAccount, VendorTransaction

TWO_DP = Decimal('0.01')


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


MONTH_NAMES_AR = {
    1: 'يناير', 2: 'فبراير', 3: 'مارس', 4: 'أبريل', 5: 'مايو', 6: 'يونيو',
    7: 'يوليو', 8: 'أغسطس', 9: 'سبتمبر', 10: 'أكتوبر', 11: 'نوفمبر', 12: 'ديسمبر',
}


POSTED_STATUSES = ('posted', 'reversed')


class FinancialReportingService:
    @classmethod
    def get_trial_balance(cls, start_date: date, end_date: date) -> dict:
        AccountingSeedService.ensure_chart_of_accounts()
        # Include inactive accounts if they have historical opening/period movements so Trial Balance always balances
        accounts = list(Account.objects.all().order_by('code'))

        open_rows = (
            JournalEntryLine.objects.filter(
                journal_entry__status__in=POSTED_STATUSES,
                journal_entry__entry_date__lt=start_date,
            )
            .values('account_id')
            .annotate(dr=Sum('debit'), cr=Sum('credit'))
        )
        open_map = {r['account_id']: (_q2(r['dr']), _q2(r['cr'])) for r in open_rows}

        mov_rows = (
            JournalEntryLine.objects.filter(
                journal_entry__status__in=POSTED_STATUSES,
                journal_entry__entry_date__gte=start_date,
                journal_entry__entry_date__lte=end_date,
            )
            .values('account_id')
            .annotate(dr=Sum('debit'), cr=Sum('credit'))
        )
        mov_map = {r['account_id']: (_q2(r['dr']), _q2(r['cr'])) for r in mov_rows}

        rows = []
        tot_open_dr = tot_open_cr = tot_mov_dr = tot_mov_cr = tot_close_dr = tot_close_cr = Decimal('0.00')

        for acc in accounts:
            o_dr, o_cr = open_map.get(acc.id, (Decimal('0.00'), Decimal('0.00')))
            m_dr, m_cr = mov_map.get(acc.id, (Decimal('0.00'), Decimal('0.00')))
            if o_dr == 0 and o_cr == 0 and m_dr == 0 and m_cr == 0:
                continue
            o_net = o_dr - o_cr
            open_dr = o_net if o_net > 0 else Decimal('0.00')
            open_cr = abs(o_net) if o_net < 0 else Decimal('0.00')

            c_net = (o_dr + m_dr) - (o_cr + m_cr)
            close_dr = c_net if c_net > 0 else Decimal('0.00')
            close_cr = abs(c_net) if c_net < 0 else Decimal('0.00')

            tot_open_dr += open_dr
            tot_open_cr += open_cr
            tot_mov_dr += m_dr
            tot_mov_cr += m_cr
            tot_close_dr += close_dr
            tot_close_cr += close_cr

            rows.append({
                'account': acc,
                'open_dr': open_dr, 'open_cr': open_cr,
                'mov_dr': m_dr, 'mov_cr': m_cr,
                'close_dr': close_dr, 'close_cr': close_cr,
            })

        return {
            'start_date': start_date,
            'end_date': end_date,
            'rows': rows,
            'totals': {
                'open_dr': tot_open_dr, 'open_cr': tot_open_cr,
                'mov_dr': tot_mov_dr, 'mov_cr': tot_mov_cr,
                'close_dr': tot_close_dr, 'close_cr': tot_close_cr,
            },
            'is_balanced': (tot_close_dr == tot_close_cr) and (tot_mov_dr == tot_mov_cr),
        }

    @classmethod
    def get_monthly_pnl(cls, year: int) -> dict:
        """
        Accrual Monthly & Annual P&L (Approved Q1 & Q2):
        - Net Revenue = Sales Revenue (4100) - Sales Returns (4110) + Other Revenues (4200)
        - Gross Profit = Net Revenue - COGS (5100)
        - Operating & Manufacturing Expenses broken down across all WEA workbook categories (5200, 5300, 6100..6800)
        """
        AccountingSeedService.ensure_chart_of_accounts()
        agg = (
            JournalEntryLine.objects.filter(
                journal_entry__status__in=POSTED_STATUSES,
                journal_entry__entry_date__year=year,
                account__account_type__in=('revenue', 'expense'),
            )
            .annotate(m=ExtractMonth('journal_entry__entry_date'))
            .values('m', 'account__code', 'account__account_type')
            .annotate(dr=Sum('debit'), cr=Sum('credit'))
        )
        # Map (month, code) -> (dr, cr) and preserve custom accounts so P&L reconciles 100% with Balance Sheet
        data = {}
        custom_rev_by_m = {m: Decimal('0.00') for m in range(1, 13)}
        custom_exp_by_m = {m: Decimal('0.00') for m in range(1, 13)}
        standard_expense_codes = {'6100', '6200', '6250', '6300', '5200', '6400', '6500', '6600', '6700', '5300', '6800'}
        for r in agg:
            m_num = r['m']
            code = r['account__code']
            dr_v, cr_v = _q2(r['dr']), _q2(r['cr'])
            data[(m_num, code)] = (dr_v, cr_v)
            if r['account__account_type'] == 'revenue' and code not in ('4100', '4110', '4200'):
                custom_rev_by_m[m_num] += _q2(cr_v - dr_v)
            elif r['account__account_type'] == 'expense' and code != '5100' and code not in standard_expense_codes:
                custom_exp_by_m[m_num] += _q2(dr_v - cr_v)

        def _cr_net(m, code):
            dr, cr = data.get((m, code), (Decimal('0.00'), Decimal('0.00')))
            return _q2(cr - dr)

        def _dr_net(m, code):
            dr, cr = data.get((m, code), (Decimal('0.00'), Decimal('0.00')))
            return _q2(dr - cr)

        # Exact 9 workbook categories (Cols E, G, I, K, M, O, Q, S, U) + inventory adjustments, settlements & other
        workbook_categories = [
            ('6100', 'مرتبات وحوافز', 'Salaries & Incentives'),
            ('6200', 'مصروفات إدارية', 'Administrative Expenses'),
            ('6250', 'مصروفات مكتبية', 'Office Expenses'),
            ('6300', 'الحسابات والضرائب', 'Taxes & Accountant'),
            ('5200', 'تكاليف تصنيع', 'Manufacturing Costs'),
            ('6400', 'نقل وتوزيع', 'Transportation & Distribution'),
            ('6700', 'رسوم تسجيل وترخيص', 'Regulatory Fees'),
            ('6500', 'مصروفات الدعاية', 'Promotional Expenses'),
            ('6600', 'مصروفات التسويق', 'Marketing Expenses'),
            ('5300', 'تسويات مخزنية', 'Inventory Adjustments'),
            ('6800', 'تسويات حسابات', 'Account Settlements'),
            ('OTHER', 'مصروفات أخرى', 'Other Expenses'),
        ]
        expense_codes = ['6100', '6200', '6250', '6300', '5200', '6400', '6700', '6500', '6600', '5300', '6800']
        months_rows = []
        ytd = {
            'sales_revenue': Decimal('0.00'),
            'sales_returns': Decimal('0.00'),
            'other_revenue': Decimal('0.00'),
            'net_revenue': Decimal('0.00'),
            'cogs': Decimal('0.00'),
            'gross_profit': Decimal('0.00'),
            'expenses_by_code': {c: Decimal('0.00') for c in expense_codes},
            'expense_pcts': {c: Decimal('0.00') for c in expense_codes},
            'other_expenses': Decimal('0.00'),
            'total_expenses': Decimal('0.00'),
            'expense_to_revenue_pct': Decimal('0.00'),
            'net_profit': Decimal('0.00'),
        }

        for m in range(1, 13):
            last_day = calendar.monthrange(year, m)[1]
            sales_rev = _cr_net(m, '4100')
            sales_ret = _dr_net(m, '4110')
            other_rev = _q2(_cr_net(m, '4200') + custom_rev_by_m[m])
            net_rev = _q2(sales_rev - sales_ret + other_rev)
            cogs = _dr_net(m, '5100')
            gross_profit = _q2(net_rev - cogs)

            exp_map = {c: _dr_net(m, c) for c in expense_codes}
            other_exp = _q2(custom_exp_by_m[m])
            total_exp = _q2(sum(exp_map.values(), Decimal('0.00')) + other_exp)
            exp_pcts = {
                c: (_q2((exp_map[c] / total_exp) * Decimal('100')) if total_exp > 0 else Decimal('0.00'))
                for c in expense_codes
            }
            exp_to_rev_pct = _q2((total_exp / net_rev) * Decimal('100')) if net_rev > 0 else Decimal('0.00')
            net_profit = _q2(gross_profit - total_exp)
            margin_pct = _q2((net_profit / net_rev) * Decimal('100')) if net_rev > 0 else Decimal('0.00')

            months_rows.append({
                'month': m,
                'month_name': MONTH_NAMES_AR[m],
                'start_date': date(year, m, 1),
                'end_date': date(year, m, last_day),
                'sales_revenue': sales_rev,
                'sales_returns': sales_ret,
                'other_revenue': other_rev,
                'net_revenue': net_rev,
                'cogs': cogs,
                'gross_profit': gross_profit,
                'expenses': exp_map,
                'expense_pcts': exp_pcts,
                'other_expenses': other_exp,
                'total_expenses': total_exp,
                'expense_to_revenue_pct': exp_to_rev_pct,
                'net_profit': net_profit,
                'margin_pct': margin_pct,
                'category_cells': [
                    {
                        'code': c,
                        'amount': other_exp if c == 'OTHER' else exp_map[c],
                        'pct': (
                            _q2((other_exp / total_exp) * Decimal('100'))
                            if (c == 'OTHER' and total_exp > 0)
                            else (Decimal('0.00') if c == 'OTHER' else exp_pcts[c])
                        ),
                    }
                    for c, _, _ in workbook_categories
                ],
            })

            ytd['sales_revenue'] += sales_rev
            ytd['sales_returns'] += sales_ret
            ytd['other_revenue'] += other_rev
            ytd['net_revenue'] += net_rev
            ytd['cogs'] += cogs
            ytd['gross_profit'] += gross_profit
            for c in expense_codes:
                ytd['expenses_by_code'][c] += exp_map[c]
            ytd['other_expenses'] += other_exp
            ytd['total_expenses'] += total_exp
            ytd['net_profit'] += net_profit

        for c in expense_codes:
            ytd['expense_pcts'][c] = (
                _q2((ytd['expenses_by_code'][c] / ytd['total_expenses']) * Decimal('100'))
                if ytd['total_expenses'] > 0 else Decimal('0.00')
            )
        ytd['expense_to_revenue_pct'] = (
            _q2((ytd['total_expenses'] / ytd['net_revenue']) * Decimal('100'))
            if ytd['net_revenue'] > 0 else Decimal('0.00')
        )
        ytd['margin_pct'] = _q2((ytd['net_profit'] / ytd['net_revenue']) * Decimal('100')) if ytd['net_revenue'] > 0 else Decimal('0.00')
        ytd['category_cells'] = [
            {
                'code': c,
                'amount': ytd['other_expenses'] if c == 'OTHER' else ytd['expenses_by_code'][c],
                'pct': (
                    _q2((ytd['other_expenses'] / ytd['total_expenses']) * Decimal('100'))
                    if (c == 'OTHER' and ytd['total_expenses'] > 0)
                    else (Decimal('0.00') if c == 'OTHER' else ytd['expense_pcts'][c])
                ),
            }
            for c, _, _ in workbook_categories
        ]
        return {
            'year': year,
            'workbook_categories': workbook_categories,
            'months': months_rows,
            'ytd': ytd,
        }

    @classmethod
    def get_balance_sheet(cls, as_of_date: date) -> dict:
        AccountingSeedService.ensure_chart_of_accounts()
        agg = (
            JournalEntryLine.objects.filter(
                journal_entry__status__in=POSTED_STATUSES,
                journal_entry__entry_date__lte=as_of_date,
            )
            .values('account_id', 'account__code', 'account__name', 'account__account_type', 'account__normal_balance')
            .annotate(dr=Sum('debit'), cr=Sum('credit'))
            .order_by('account__code')
        )

        assets, liabilities, equity = [], [], []
        tot_assets = tot_liab = tot_equity = Decimal('0.00')
        net_income = Decimal('0.00')

        for r in agg:
            dr = _q2(r['dr'])
            cr = _q2(r['cr'])
            atype = r['account__account_type']
            if atype == 'asset':
                bal = _q2(dr - cr)
                if bal != 0:
                    assets.append({'code': r['account__code'], 'name': r['account__name'], 'balance': bal})
                    tot_assets += bal
            elif atype == 'liability':
                bal = _q2(cr - dr)
                if bal != 0:
                    liabilities.append({'code': r['account__code'], 'name': r['account__name'], 'balance': bal})
                    tot_liab += bal
            elif atype == 'equity':
                bal = _q2(cr - dr)
                if bal != 0:
                    equity.append({'code': r['account__code'], 'name': r['account__name'], 'balance': bal})
                    tot_equity += bal
            elif atype == 'revenue':
                net_income += _q2(cr - dr)
            elif atype == 'expense':
                net_income -= _q2(dr - cr)

        tot_equity_with_ni = _q2(tot_equity + net_income)
        tot_liab_and_equity = _q2(tot_liab + tot_equity_with_ni)
        return {
            'as_of_date': as_of_date,
            'assets': assets,
            'liabilities': liabilities,
            'equity': equity,
            'current_net_income': net_income,
            'total_assets': tot_assets,
            'total_liabilities': tot_liab,
            'total_equity': tot_equity_with_ni,
            'total_liabilities_and_equity': tot_liab_and_equity,
            'is_balanced': (tot_assets == tot_liab_and_equity),
        }

    @classmethod
    def _get_cash_account_ids(cls) -> set:
        ids = set(
            Account.objects.filter(
                Q(code__in=('1110', '1120', '1130')) | Q(parent__code='1100')
            ).values_list('id', flat=True)
        )
        vault_gl_ids = set(
            Vault.objects.filter(gl_account_id__isnull=False).values_list('gl_account_id', flat=True)
        )
        return ids | vault_gl_ids

    @classmethod
    def get_cash_flow(cls, start_date: date, end_date: date) -> dict:
        AccountingSeedService.ensure_chart_of_accounts()
        cash_ids = cls._get_cash_account_ids()
        open_agg = (
            JournalEntryLine.objects.filter(
                journal_entry__status__in=POSTED_STATUSES,
                journal_entry__entry_date__lt=start_date,
                account_id__in=cash_ids,
            ).aggregate(dr=Sum('debit'), cr=Sum('credit'))
        )
        opening_cash = _q2((open_agg['dr'] or 0) - (open_agg['cr'] or 0))

        period_lines = (
            JournalEntryLine.objects.filter(
                journal_entry__status__in=POSTED_STATUSES,
                journal_entry__entry_date__gte=start_date,
                journal_entry__entry_date__lte=end_date,
                account_id__in=cash_ids,
            )
            .exclude(journal_entry__source_type='vault_transfer')
            .values('journal_entry__source_type')
            .annotate(inflow=Sum('debit'), outflow=Sum('credit'))
        )
        source_label_map = dict(JournalEntry.SOURCE_TYPES)
        inflows = Decimal('0.00')
        outflows = Decimal('0.00')
        breakdown = []
        for r in period_lines:
            inf = _q2(r['inflow'])
            out = _q2(r['outflow'])
            inflows += inf
            outflows += out
            st = r['journal_entry__source_type']
            breakdown.append({
                'source_type': st,
                'source_label': source_label_map.get(st, st),
                'inflow': inf,
                'outflow': out,
                'net': _q2(inf - out),
            })

        net_change = _q2(inflows - outflows)
        closing_cash = _q2(opening_cash + net_change)
        return {
            'start_date': start_date,
            'end_date': end_date,
            'opening_cash': opening_cash,
            'total_inflows': inflows,
            'total_outflows': outflows,
            'net_change': net_change,
            'closing_cash': closing_cash,
            'breakdown': breakdown,
        }

    @classmethod
    def get_subledger_reconciliation(cls) -> list:
        """
        Live comparison between GL Control Accounts and authoritative ERP subledgers.
        Surfaces every variance explicitly (never silently masks discrepancies).
        """
        AccountingSeedService.ensure_chart_of_accounts()
        gl_rows = (
            JournalEntryLine.objects.filter(journal_entry__status__in=POSTED_STATUSES)
            .values('account__code')
            .annotate(dr=Sum('debit'), cr=Sum('credit'))
        )
        gl_map = {r['account__code']: (_q2(r['dr']), _q2(r['cr'])) for r in gl_rows}

        def _gl_dr(code):
            dr, cr = gl_map.get(code, (Decimal('0.00'), Decimal('0.00')))
            return _q2(dr - cr)

        def _gl_cr(code):
            dr, cr = gl_map.get(code, (Decimal('0.00'), Decimal('0.00')))
            return _q2(cr - dr)

        cfg = AccountingPostingService.get_settings()
        sub_ar = _q2(CustomerAccount.objects.aggregate(t=Sum('current_balance'))['t'])
        sub_ap = _q2(VendorAccount.objects.aggregate(t=Sum('current_balance'))['t'])
        # Include all vaults with non-zero balances (consistent with opening balance cutover & GL)
        sub_vaults = _q2(Vault.objects.aggregate(t=Sum('current_balance'))['t'])
        sub_inv = _q2(
            InventoryStock.objects.aggregate(t=Sum(F('qty_on_hand') * F('product_cost')))['t']
        )
        sub_adv = _q2(
            EmployeeAdvance.objects.filter(status__in=('disbursed', 'partially_repaid')).aggregate(t=Sum('remaining_amount'))['t']
        )
        sub_sal_pay = _q2(
            PayrollEntry.objects.filter(
                payroll_run__status__in=('approved', 'partially_paid'),
                payment_status__in=('unpaid', 'partial'),
            ).aggregate(t=Sum(F('net_salary') - F('paid_amount')))['t']
        )

        ar_code = cfg.ar_account.code if cfg.ar_account_id else '1200'
        ap_code = cfg.ap_account.code if cfg.ap_account_id else '2100'
        inv_code = cfg.inventory_account.code if cfg.inventory_account_id else '1300'
        adv_code = cfg.employee_advances_account.code if cfg.employee_advances_account_id else '1400'
        sal_code = cfg.salaries_payable_account.code if cfg.salaries_payable_account_id else '2200'

        gl_ar = _gl_dr(ar_code)
        gl_ap = _gl_cr(ap_code)
        cash_ids = cls._get_cash_account_ids()
        cash_agg = JournalEntryLine.objects.filter(
            journal_entry__status__in=POSTED_STATUSES,
            account_id__in=cash_ids,
        ).aggregate(dr=Sum('debit'), cr=Sum('credit'))
        gl_vaults = _q2((cash_agg['dr'] or 0) - (cash_agg['cr'] or 0))
        gl_inv = _gl_dr(inv_code)
        gl_adv = _gl_dr(adv_code)
        gl_sal_pay = _gl_cr(sal_code)

        items = [
            (f'العملاء (AR — {ar_code})', gl_ar, sub_ar),
            (f'الموردون (AP — {ap_code})', gl_ap, sub_ap),
            ('الخزن والبنوك والعهد (1110+1120+1130)', gl_vaults, sub_vaults),
            (f'المخزون السلعي ({inv_code})', gl_inv, sub_inv),
            (f'سلف العاملين ({adv_code})', gl_adv, sub_adv),
            (f'مرتبات مستحقة الصرف ({sal_code})', gl_sal_pay, sub_sal_pay),
        ]
        return [
            {
                'label': label,
                'gl_balance': gl_b,
                'subledger_balance': sub_b,
                'variance': _q2(gl_b - sub_b),
                'is_matched': (_q2(gl_b - sub_b) == Decimal('0.00')),
            }
            for label, gl_b, sub_b in items
        ]

    @classmethod
    def get_account_ledger(cls, account: Account, start_date: date = None, end_date: date = None, search: str = '') -> dict:
        """Chronological General Ledger statement for a single COA Account with opening & running balances."""
        base_qs = JournalEntryLine.objects.filter(
            account=account,
            journal_entry__status__in=POSTED_STATUSES,
        ).select_related('journal_entry', 'contact', 'vault', 'area')

        opening_balance = Decimal('0.00')
        if start_date:
            open_agg = base_qs.filter(journal_entry__entry_date__lt=start_date).aggregate(
                dr=Sum('debit'), cr=Sum('credit')
            )
            o_dr, o_cr = _q2(open_agg['dr']), _q2(open_agg['cr'])
            opening_balance = _q2(o_dr - o_cr) if account.normal_balance == 'debit' else _q2(o_cr - o_dr)

        period_qs = base_qs
        if start_date:
            period_qs = period_qs.filter(journal_entry__entry_date__gte=start_date)
        if end_date:
            period_qs = period_qs.filter(journal_entry__entry_date__lte=end_date)
        if search:
            period_qs = period_qs.filter(
                Q(journal_entry__entry_number__icontains=search)
                | Q(journal_entry__reference__icontains=search)
                | Q(description__icontains=search)
                | Q(journal_entry__description__icontains=search)
            )
        period_qs = period_qs.order_by('journal_entry__entry_date', 'journal_entry_id', 'line_order', 'id')

        running = opening_balance
        total_dr = Decimal('0.00')
        total_cr = Decimal('0.00')
        rows = []
        for line in period_qs:
            dr = _q2(line.debit)
            cr = _q2(line.credit)
            total_dr += dr
            total_cr += cr
            if account.normal_balance == 'debit':
                running = _q2(running + dr - cr)
            else:
                running = _q2(running + cr - dr)
            rows.append({
                'line': line,
                'entry': line.journal_entry,
                'date': line.journal_entry.entry_date,
                'debit': dr,
                'credit': cr,
                'running_balance': running,
            })

        return {
            'account': account,
            'start_date': start_date,
            'end_date': end_date,
            'opening_balance': opening_balance,
            'total_debit': total_dr,
            'total_credit': total_cr,
            'closing_balance': running,
            'rows': rows,
        }

    @classmethod
    def get_supplier_statement(cls, supplier, start_date: date = None, end_date: date = None, reason: str = '', search: str = '') -> dict:
        """
        Chronological Supplier Account Statement matching workbook 'حسابات موردين',
        backed directly by the authoritative treasury.VendorAccount + VendorTransaction subledger.
        """
        account = VendorAccount.objects.filter(supplier=supplier).first()
        if not account:
            return {
                'supplier': supplier,
                'account': None,
                'opening_balance': Decimal('0.00'),
                'total_credit': Decimal('0.00'),
                'total_debit': Decimal('0.00'),
                'closing_balance': Decimal('0.00'),
                'current_balance': Decimal('0.00'),
                'rows': [],
            }

        base_qs = VendorTransaction.objects.filter(account=account).select_related('purchase_order', 'created_by')
        opening_balance = Decimal('0.00')
        if start_date:
            open_agg = base_qs.filter(transaction_date__lt=start_date).aggregate(
                cr=Sum('credit'), dr=Sum('debit')
            )
            opening_balance = _q2(_q2(open_agg['cr']) - _q2(open_agg['dr']))

        tx_qs = base_qs
        if start_date:
            tx_qs = tx_qs.filter(transaction_date__gte=start_date)
        if end_date:
            tx_qs = tx_qs.filter(transaction_date__lte=end_date)
        if reason:
            tx_qs = tx_qs.filter(reason=reason)
        if search:
            tx_qs = tx_qs.filter(
                Q(description__icontains=search)
                | Q(notes__icontains=search)
                | Q(purchase_order__order_number__icontains=search)
            )
        tx_qs = tx_qs.order_by('transaction_date', 'id')

        running = opening_balance
        tot_cr = Decimal('0.00')
        tot_dr = Decimal('0.00')
        rows = []
        for tx in tx_qs:
            cr = _q2(tx.credit)
            dr = _q2(tx.debit)
            tot_cr += cr
            tot_dr += dr
            running = _q2(running + cr - dr)
            rows.append({
                'tx': tx,
                'date': tx.transaction_date,
                'doc_type': tx.get_reason_display(),
                'credit': cr,
                'debit': dr,
                'running_balance': running,
            })

        return {
            'supplier': supplier,
            'account': account,
            'opening_balance': opening_balance,
            'total_credit': tot_cr,
            'total_debit': tot_dr,
            'closing_balance': running,
            'current_balance': _q2(account.current_balance),
            'rows': rows,
        }

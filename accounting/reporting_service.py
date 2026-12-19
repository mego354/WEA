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
    def get_pnl_expense_categories(cls):
        """Authoritative active ExpenseType categories from Settings (`home/settings/accounting/?tab=categories`)."""
        from master_data.models import ExpenseType
        return list(
            ExpenseType.objects.filter(is_active=True)
            .select_related('gl_account')
            .order_by('display_order', 'id')
        )

    @classmethod
    def get_monthly_pnl(cls, year: int, category_ids=None) -> dict:
        """
        Strictly GL-driven Accrual Monthly & Annual P&L:
        - Net Revenue = Sales Revenue (4100) - Sales Returns (4110) + Other Revenues (4200 + custom revenues)
        - Gross Profit = Net Revenue - COGS (5100)
        - Operating & Manufacturing Expenses are grouped dynamically by active `master_data.ExpenseType`
          categories configured in `/settings/accounting/`.
        - ExpenseVoucher / VendorBill journal entries (and their reversals) attribute to their exact
          `expense_type_id` when active. Other direct GL expense lines attribute to an active `ExpenseType`
          only when mapped unambiguously to a unique active category; otherwise they are reported in a
          trailing `غير مصنف / قيود أخرى` column shown ONLY when non-zero.
        - Never injects operational Sales revenue/returns/COGS when `auto_post_operational_entries=False`.
        """
        from accounting.models import ExpenseVoucher, VendorBill
        from master_data.models import ExpenseType
        from sales.models import SalesOrder

        AccountingSeedService.ensure_chart_of_accounts()
        cfg = AccountingPostingService.get_settings()
        auto_post_enabled = bool(cfg.auto_post_operational_entries)
        cutover_date = cfg.cutover_date
        is_pre_cutover_year = bool(cutover_date and year < cutover_date.year)
        auto_post_notice = (
            ""
            if auto_post_enabled
            else (
                "تنبيه: الترحيل الآلي لقيود العمليات التشغيلية غير مفعل حالياً في إعدادات المحاسبة؛ "
                "وبالتالي فإن إيرادات المبيعات ومرتجعاتها وتكلفة البضاعة المباعة (COGS) غير مرحّلة تلقائياً "
                "إلى الأستاذ العام ولا تظهر ضمن قائمة الأرباح والخسائر هذه حتى يتم تفعيل الترحيل أو تسجيل قيودها."
            )
        )

        # Active Settings-configured expense categories (sole source of P&L expense columns)
        active_ets = cls.get_pnl_expense_categories()
        active_et_by_id = {et.id: et for et in active_ets}
        valid_filter_ids = None
        if category_ids:
            parsed_ids = [int(cid) for cid in category_ids if str(cid).isdigit() and int(cid) in active_et_by_id]
            if parsed_ids:
                valid_filter_ids = set(parsed_ids)

        # Map gl_account_id -> unique active ExpenseType key (only when unambiguous: count == 1)
        gl_to_et_ids = {}
        for et in active_ets:
            if et.gl_account_id:
                gl_to_et_ids.setdefault(et.gl_account_id, []).append(et.id)
        unique_gl_to_key = {
            gl_id: f"et_{et_ids[0]}"
            for gl_id, et_ids in gl_to_et_ids.items()
            if len(et_ids) == 1
        }

        sales_rev_code = cfg.sales_revenue_account.code if cfg.sales_revenue_account_id else '4100'
        sales_ret_code = cfg.sales_returns_account.code if cfg.sales_returns_account_id else '4110'
        other_rev_code = cfg.other_revenue_account.code if cfg.other_revenue_account_id else '4200'
        cogs_code = cfg.cogs_account.code if cfg.cogs_account_id else '5100'
        known_rev_codes = {sales_rev_code, sales_ret_code, other_rev_code}

        # 1. Revenue & COGS lines aggregated by month & account code
        rev_cogs_agg = (
            JournalEntryLine.objects.filter(
                journal_entry__status__in=POSTED_STATUSES,
                journal_entry__entry_date__year=year,
            )
            .filter(Q(account__account_type='revenue') | Q(account__code=cogs_code))
            .annotate(m=ExtractMonth('journal_entry__entry_date'))
            .values('m', 'account__code', 'account__account_type')
            .annotate(dr=Sum('debit'), cr=Sum('credit'))
        )
        rev_cogs_data = {}
        custom_rev_by_m = {m: Decimal('0.00') for m in range(1, 13)}
        for r in rev_cogs_agg:
            m_num = r['m']
            code = r['account__code']
            dr_v, cr_v = _q2(r['dr']), _q2(r['cr'])
            rev_cogs_data[(m_num, code)] = (dr_v, cr_v)
            if r['account__account_type'] == 'revenue' and code not in known_rev_codes:
                custom_rev_by_m[m_num] += _q2(cr_v - dr_v)

        def _cr_net(m, code):
            dr, cr = rev_cogs_data.get((m, code), (Decimal('0.00'), Decimal('0.00')))
            return _q2(cr - dr)

        def _dr_net(m, code):
            dr, cr = rev_cogs_data.get((m, code), (Decimal('0.00'), Decimal('0.00')))
            return _q2(dr - cr)

        # 2. All GL expense lines (excluding COGS) attributed cleanly with zero double-counting
        exp_lines_agg = list(
            JournalEntryLine.objects.filter(
                journal_entry__status__in=POSTED_STATUSES,
                journal_entry__entry_date__year=year,
                account__account_type='expense',
            )
            .exclude(account__code=cogs_code)
            .annotate(m=ExtractMonth('journal_entry__entry_date'))
            .values(
                'm',
                'account_id',
                'journal_entry__source_type',
                'journal_entry__source_id',
                'journal_entry__reversed_entry__source_type',
                'journal_entry__reversed_entry__source_id',
            )
            .annotate(dr=Sum('debit'), cr=Sum('credit'))
        )

        # Bulk-resolve ExpenseVoucher & VendorBill -> expense_type_id (O(1) queries)
        ev_ids = set()
        vb_ids = set()
        for r in exp_lines_agg:
            st = r['journal_entry__source_type']
            sid = r['journal_entry__source_id']
            if st == 'reversal' and r['journal_entry__reversed_entry__source_type']:
                st = r['journal_entry__reversed_entry__source_type']
                sid = r['journal_entry__reversed_entry__source_id']
            if st == 'expense_voucher' and sid:
                ev_ids.add(sid)
            elif st == 'vendor_bill' and sid:
                vb_ids.add(sid)

        ev_type_map = (
            dict(ExpenseVoucher.objects.filter(pk__in=ev_ids).values_list('id', 'expense_type_id'))
            if ev_ids else {}
        )
        vb_type_map = (
            dict(VendorBill.objects.filter(pk__in=vb_ids).values_list('id', 'expense_type_id'))
            if vb_ids else {}
        )

        et_keys = [f"et_{et.id}" for et in active_ets]
        exp_by_m = {m: {k: Decimal('0.00') for k in et_keys} for m in range(1, 13)}
        unmapped_by_m = {m: Decimal('0.00') for m in range(1, 13)}

        for r in exp_lines_agg:
            m_num = r['m']
            net_exp = _q2(_q2(r['dr']) - _q2(r['cr']))
            if net_exp == Decimal('0.00'):
                continue

            st = r['journal_entry__source_type']
            sid = r['journal_entry__source_id']
            if st == 'reversal' and r['journal_entry__reversed_entry__source_type']:
                st = r['journal_entry__reversed_entry__source_type']
                sid = r['journal_entry__reversed_entry__source_id']

            target_key = None
            if st == 'expense_voucher' and sid in ev_type_map:
                et_id = ev_type_map[sid]
                if et_id in active_et_by_id:
                    target_key = f"et_{et_id}"
            elif st == 'vendor_bill' and sid in vb_type_map:
                et_id = vb_type_map[sid]
                if et_id in active_et_by_id:
                    target_key = f"et_{et_id}"
            else:
                target_key = unique_gl_to_key.get(r['account_id'])

            if target_key and target_key in exp_by_m[m_num]:
                exp_by_m[m_num][target_key] = _q2(exp_by_m[m_num][target_key] + net_exp)
            else:
                unmapped_by_m[m_num] = _q2(unmapped_by_m[m_num] + net_exp)

        has_unmapped = any(unmapped_by_m[m] != Decimal('0.00') for m in range(1, 13))

        if valid_filter_ids is not None:
            workbook_categories = [
                (f"et_{et.id}", et.name, et.name_en or et.name)
                for et in active_ets
                if et.id in valid_filter_ids
            ]
        else:
            workbook_categories = [
                (f"et_{et.id}", et.name, et.name_en or et.name)
                for et in active_ets
            ]
            if has_unmapped:
                workbook_categories.append(('UNMAPPED', 'غير مصنف / قيود أخرى', 'Unclassified / Other GL Entries'))

        category_keys = [c for c, _, _ in workbook_categories]
        months_rows = []
        ytd = {
            'sales_revenue': Decimal('0.00'),
            'sales_returns': Decimal('0.00'),
            'other_revenue': Decimal('0.00'),
            'net_revenue': Decimal('0.00'),
            'cogs': Decimal('0.00'),
            'gross_profit': Decimal('0.00'),
            'expenses_by_code': {c: Decimal('0.00') for c in category_keys},
            'expense_pcts': {c: Decimal('0.00') for c in category_keys},
            'other_expenses': Decimal('0.00'),
            'total_expenses': Decimal('0.00'),
            'selected_categories_total': Decimal('0.00'),
            'expense_to_revenue_pct': Decimal('0.00'),
            'net_profit': Decimal('0.00'),
        }

        for m in range(1, 13):
            last_day = calendar.monthrange(year, m)[1]
            sales_rev = _cr_net(m, sales_rev_code)
            sales_ret = _dr_net(m, sales_ret_code)
            other_rev = _q2(_cr_net(m, other_rev_code) + custom_rev_by_m[m])
            net_rev = _q2(sales_rev - sales_ret + other_rev)
            cogs = _dr_net(m, cogs_code)
            gross_profit = _q2(net_rev - cogs)
            gross_margin_pct = _q2((gross_profit / net_rev) * Decimal('100')) if net_rev > 0 else Decimal('0.00')

            exp_map = dict(exp_by_m[m])
            other_exp = _q2(unmapped_by_m[m])
            if has_unmapped:
                exp_map['UNMAPPED'] = other_exp
            total_exp = _q2(sum(exp_by_m[m].values(), Decimal('0.00')) + other_exp)
            selected_cat_total = _q2(sum((exp_map.get(c, Decimal('0.00')) for c in category_keys), Decimal('0.00')))
            exp_pcts = {
                c: (_q2((exp_map.get(c, Decimal('0.00')) / total_exp) * Decimal('100')) if total_exp > 0 else Decimal('0.00'))
                for c in category_keys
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
                'gross_margin_pct': gross_margin_pct,
                'expenses': exp_map,
                'expense_pcts': exp_pcts,
                'other_expenses': other_exp,
                'total_expenses': total_exp,
                'selected_categories_total': selected_cat_total,
                'expense_to_revenue_pct': exp_to_rev_pct,
                'net_profit': net_profit,
                'margin_pct': margin_pct,
                'category_cells': [
                    {
                        'code': c,
                        'amount': exp_map.get(c, Decimal('0.00')),
                        'pct': exp_pcts[c],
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
            for c in category_keys:
                ytd['expenses_by_code'][c] += exp_map.get(c, Decimal('0.00'))
            ytd['other_expenses'] += other_exp
            ytd['total_expenses'] += total_exp
            ytd['selected_categories_total'] += selected_cat_total
            ytd['net_profit'] += net_profit

        for c in category_keys:
            ytd['expense_pcts'][c] = (
                _q2((ytd['expenses_by_code'][c] / ytd['total_expenses']) * Decimal('100'))
                if ytd['total_expenses'] > 0 else Decimal('0.00')
            )
        ytd['gross_margin_pct'] = (
            _q2((ytd['gross_profit'] / ytd['net_revenue']) * Decimal('100'))
            if ytd['net_revenue'] > 0 else Decimal('0.00')
        )
        ytd['expense_to_revenue_pct'] = (
            _q2((ytd['total_expenses'] / ytd['net_revenue']) * Decimal('100'))
            if ytd['net_revenue'] > 0 else Decimal('0.00')
        )
        ytd['margin_pct'] = _q2((ytd['net_profit'] / ytd['net_revenue']) * Decimal('100')) if ytd['net_revenue'] > 0 else Decimal('0.00')
        ytd['category_cells'] = [
            {
                'code': c,
                'label': ar_lbl,
                'amount': ytd['expenses_by_code'][c],
                'pct': ytd['expense_pcts'][c],
            }
            for c, ar_lbl, _ in workbook_categories
        ]
        pre_cutover_notice = ""
        if auto_post_enabled and ytd['sales_revenue'] == Decimal('0.00'):
            has_posted_sales_je = JournalEntry.objects.filter(
                status='posted',
                source_type='sales_order',
                entry_date__year=year,
            ).exists()
            if not has_posted_sales_je:
                has_operational_sales = SalesOrder.objects.filter(
                    order_date__year=year,
                ).filter(
                    Q(status__in=('delivered', 'invoiced')) | Q(financial_posted=True)
                ).exists()
                if is_pre_cutover_year and has_operational_sales:
                    pre_cutover_notice = (
                        f"ملاحظة: السنة المالية {year} تسبق تاريخ بدء المحاسبة الرسمي ({cutover_date.isoformat()})؛ "
                        f"أوامر البيع التاريخية لهذه السنة غير مرحّلة في الأستاذ العام وتبقى ضمن تقارير المبيعات التشغيلية فقط. "
                        f"تبدأ إيرادات المبيعات وتكلفة البضاعة المباعة بالظهور تلقائياً في قائمة الأرباح والخسائر اعتباراً من {cutover_date.isoformat()}."
                    )
                elif is_pre_cutover_year:
                    pre_cutover_notice = (
                        f"ملاحظة: السنة المالية {year} تسبق تاريخ بدء المحاسبة الرسمي ({cutover_date.isoformat()})؛ "
                        f"وبالتالي لا تحتوي على قيود مبيعات مرحّلة في الأستاذ العام. "
                        f"تبدأ إيرادات المبيعات وتكلفة البضاعة المباعة بالظهور تلقائياً اعتباراً من {cutover_date.isoformat()}."
                    )
                elif has_operational_sales:
                    pre_cutover_notice = (
                        f"ملاحظة: توجد أوامر بيع مسجّلة في عام {year} لم تُرحّل بعد إلى الأستاذ العام "
                        f"(أُنشئت قبل تفعيل الترحيل الآلي)؛ لذلك تظهر إيرادات المبيعات وتكلفة البضاعة المباعة بقيمة 0.00 "
                        f"لأن هذه القائمة مستخرجة حصرياً من قيود الأستاذ العام المرحلة."
                    )

        effective_notice = auto_post_notice or pre_cutover_notice

        return {
            'year': year,
            'account_codes': {
                'sales_revenue': sales_rev_code,
                'sales_returns': sales_ret_code,
                'other_revenue': other_rev_code,
                'cogs': cogs_code,
            },
            'workbook_categories': workbook_categories,
            'has_unmapped': has_unmapped,
            'auto_post_operational_entries': auto_post_enabled,
            'auto_post_notice': auto_post_notice,
            'cutover_date': cutover_date,
            'is_pre_cutover_year': is_pre_cutover_year,
            'pre_cutover_notice': pre_cutover_notice,
            'effective_notice': effective_notice,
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

        # Exclude same-period reversed + reversal JE pairs so edits/reversals never inflate gross inflows/outflows
        # while preserving cross-period reversals so closing_cash always reconciles with Balance Sheet cash.
        same_period_reversals = list(
            JournalEntry.objects.filter(
                status='posted',
                source_type='reversal',
                reversed_entry__isnull=False,
                entry_date__gte=start_date,
                entry_date__lte=end_date,
                reversed_entry__entry_date__gte=start_date,
                reversed_entry__entry_date__lte=end_date,
            ).values_list('id', 'reversed_entry_id')
        )
        excluded_je_ids = set()
        for rev_id, orig_id in same_period_reversals:
            excluded_je_ids.add(rev_id)
            excluded_je_ids.add(orig_id)

        period_qs = (
            JournalEntryLine.objects.filter(
                journal_entry__status__in=POSTED_STATUSES,
                journal_entry__entry_date__gte=start_date,
                journal_entry__entry_date__lte=end_date,
                account_id__in=cash_ids,
            )
            .exclude(journal_entry__source_type='vault_transfer')
        )
        if excluded_je_ids:
            period_qs = period_qs.exclude(journal_entry_id__in=excluded_je_ids)

        period_lines = (
            period_qs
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
            open_agg = (
                base_qs.filter(transaction_date__lt=start_date)
                .exclude(is_reversed=True, reversal_transaction__isnull=True)
                .aggregate(cr=Sum('credit'), dr=Sum('debit'))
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
        tx_list = list(tx_qs.order_by('transaction_date', 'id'))
        period_tx_ids = {tx.id for tx in tx_list}

        # Identify reversed transactions and same-window reversal pairs so cancelled pairs
        # remain visible for audit without inflating active credit/debit totals.
        excluded_from_totals_ids = set()
        for tx in tx_list:
            if tx.is_reversed:
                if tx.reversal_transaction_id is None:
                    excluded_from_totals_ids.add(tx.id)
                elif tx.reversal_transaction_id in period_tx_ids:
                    excluded_from_totals_ids.add(tx.id)
                    excluded_from_totals_ids.add(tx.reversal_transaction_id)

        running = opening_balance
        tot_cr = Decimal('0.00')
        tot_dr = Decimal('0.00')
        rows = []
        for tx in tx_list:
            cr = _q2(tx.credit)
            dr = _q2(tx.debit)
            if tx.id not in excluded_from_totals_ids:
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
                'is_excluded_reversal': tx.id in excluded_from_totals_ids,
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

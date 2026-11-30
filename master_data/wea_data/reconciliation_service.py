"""
Three-way financial & operational reconciliation service for WEA Pharma ERP.

Compares:
1. Original Bricks reference totals (configurable via `--expected` JSON, defaults to
   the owner-provided Bricks benchmark figures — never forced by altering formulas).
2. Excel source files in `wea data/`.
3. Imported Django database (`CustomerAccount`/`CustomerTransaction`, `VendorAccount`/`VendorTransaction`,
   `SalesOrder`/`SalesReturnOrder`/`Collection`, `PurchaseOrder`/`PurchaseReturnOrder`/`VendorPayment`).

Detects and reports:
- Debit/credit/net/debt/positive/negative balance comparisons.
- Per-account mismatches where `account.current_balance != ledger_net` (distinguishing
  documented approved exceptions like W0047 from unexplained discrepancies).
- Broken running-balance chains.
- Order/return/payment vs ledger count & amount discrepancies.
"""
import json
import os
from collections import defaultdict
from decimal import Decimal

from django.conf import settings
from django.db.models import Count, Sum
from django.utils import timezone

from master_data.wea_data.constants import (
    APPROVED_CUSTOMER_BALANCE_OVERRIDES,
    DEFAULT_BRICKS_EXPECTED_TOTALS,
)
from master_data.wea_data.utils import (
    clean_str,
    iter_xlsx_rows,
    parse_dec,
    resolve_data_file,
    write_csv_report,
    write_json_report,
)
from purchases.models import PurchaseOrder, PurchaseReturnOrder
from sales.models import (
    Collection,
    CustomerAccount,
    CustomerTransaction,
    SalesOrder,
    SalesReturnOrder,
)
from treasury.models import VendorAccount, VendorPayment, VendorTransaction

ZERO = Decimal('0.00')


def _q(val) -> Decimal:
    if val is None:
        return ZERO
    return Decimal(str(val)).quantize(Decimal('0.01'))


class WeaReconciliationService:
    """Computes three-way financial reconciliation and internal ledger integrity checks."""

    def __init__(self, data_dir: str = None, expected_path: str = None):
        self.data_dir = data_dir or os.path.join(settings.BASE_DIR, 'wea data')
        self.expected = self._load_expected(expected_path)

    @staticmethod
    def _load_expected(expected_path: str = None) -> dict:
        if expected_path and os.path.exists(expected_path):
            with open(expected_path, 'r', encoding='utf-8') as f:
                raw = json.load(f)
            out = {}
            for side in ('customers', 'vendors'):
                s_data = raw.get(side, {})
                out[side] = {
                    'total_debt': _q(s_data.get('total_debt', 0)),
                    'total_credit': _q(s_data.get('total_credit', 0)),
                    'total_debit': _q(s_data.get('total_debit', 0)),
                }
            return out
        return {
            side: {k: _q(v) for k, v in vals.items()}
            for side, vals in DEFAULT_BRICKS_EXPECTED_TOTALS.items()
        }

    # ------------------------------------------------------------------
    # EXCEL SOURCE AGGREGATION (READ-ONLY STREAMING)
    # ------------------------------------------------------------------
    def _compute_excel_customers(self) -> dict:
        ct1 = resolve_data_file(self.data_dir, 'customers-transactions1.xlsx', 'customer transactions 1.xlsx')
        ct2 = resolve_data_file(self.data_dir, 'customers-transactions2.xlsx', 'customer transactions 2.xlsx')
        so_path = resolve_data_file(self.data_dir, 'sales-orders.xlsx', 'sales orders.xlsx')
        sr_path = resolve_data_file(self.data_dir, 'sales-orders-return.xlsx', 'sales return orders.xlsx')
        col_path = resolve_data_file(self.data_dir, 'collections.xlsx')

        seen_tx = set()
        total_debit = ZERO
        total_credit = ZERO
        per_acct = defaultdict(lambda: ZERO)
        reason_counts = defaultdict(int)
        tx_count = 0

        for fpath in (ct1, ct2):
            if not fpath:
                continue
            for _, row in iter_xlsx_rows(fpath):
                uid = clean_str(row.get('المعرف'))
                if uid and uid in seen_tx:
                    continue
                if uid:
                    seen_tx.add(uid)
                d = parse_dec(row.get('مدين'))
                c = parse_dec(row.get('دائن'))
                total_debit += d
                total_credit += c
                acct = clean_str(row.get('الحساب - الاسم'))
                per_acct[acct] += (d - c)
                reason_counts[clean_str(row.get('السبب')).lower()] += 1
                tx_count += 1

        net = (total_debit - total_credit).quantize(Decimal('0.01'))
        pos_sum = sum((v for v in per_acct.values() if v > ZERO), ZERO).quantize(Decimal('0.01'))
        neg_sum = sum((v for v in per_acct.values() if v < ZERO), ZERO).quantize(Decimal('0.01'))

        so_ids = set()
        if so_path:
            for _, row in iter_xlsx_rows(so_path):
                oid = clean_str(row.get('المعرف') or row.get('مسلسل'))
                if oid:
                    so_ids.add(oid)
        sr_ids = set()
        if sr_path:
            for _, row in iter_xlsx_rows(sr_path):
                rid = clean_str(row.get('المعرف') or row.get('مسلسل'))
                if rid:
                    sr_ids.add(rid)
        sr_count = len(sr_ids)
        col_count, col_sum = 0, ZERO
        if col_path:
            for _, row in iter_xlsx_rows(col_path):
                col_count += 1
                col_sum += parse_dec(row.get('الكمية'))

        return {
            'total_debit': total_debit.quantize(Decimal('0.01')),
            'total_credit': total_credit.quantize(Decimal('0.01')),
            'net_balance': net,
            'total_debt': net,
            'positive_balances': pos_sum,
            'negative_balances': neg_sum,
            'accounts_count': len(per_acct),
            'transactions_count': tx_count,
            'sales_orders_count': len(so_ids),
            'sales_ledger_count': reason_counts.get('sales', 0),
            'sales_returns_count': sr_count,
            'returns_ledger_count': reason_counts.get('returns', 0) + reason_counts.get('sales_return', 0),
            'collections_count': col_count,
            'collections_sum': col_sum.quantize(Decimal('0.01')),
            'payments_ledger_count': reason_counts.get('payments', 0) + reason_counts.get('collection', 0),
        }

    def _compute_excel_vendors(self) -> dict:
        vt_path = resolve_data_file(self.data_dir, 'vendor-transactions.xlsx', 'vendor transactions.xlsx')
        po_path = resolve_data_file(self.data_dir, 'purchase-orders.xlsx', 'purchases orders.xlsx')
        pr_path = resolve_data_file(self.data_dir, 'purchase-orders-return.xlsx', 'purchses return.xlsx', 'purchases return.xlsx')
        vp_path = resolve_data_file(self.data_dir, 'vendor-payments.xlsx', 'vendor payments.xlsx')

        seen_tx = set()
        total_debit = ZERO
        total_credit = ZERO
        per_acct = defaultdict(lambda: ZERO)
        reason_counts = defaultdict(int)
        tx_count = 0

        if vt_path:
            for _, row in iter_xlsx_rows(vt_path):
                uid = clean_str(row.get('المعرف'))
                if uid and uid in seen_tx:
                    continue
                if uid:
                    seen_tx.add(uid)
                c = parse_dec(row.get('دائن'))
                d = parse_dec(row.get('مدين'))
                total_credit += c
                total_debit += d
                acct = clean_str(row.get('الحساب - الاسم'))
                per_acct[acct] += (c - d)
                reason_counts[clean_str(row.get('السبب')).lower()] += 1
                tx_count += 1

        net = (total_credit - total_debit).quantize(Decimal('0.01'))
        pos_sum = sum((v for v in per_acct.values() if v > ZERO), ZERO).quantize(Decimal('0.01'))
        neg_sum = sum((v for v in per_acct.values() if v < ZERO), ZERO).quantize(Decimal('0.01'))

        po_ids = set()
        if po_path:
            for _, row in iter_xlsx_rows(po_path):
                oid = clean_str(row.get('المعرف') or row.get('مسلسل'))
                if oid:
                    po_ids.add(oid)
        pr_ids = set()
        if pr_path:
            for _, row in iter_xlsx_rows(pr_path):
                rid = clean_str(row.get('المعرف') or row.get('مسلسل'))
                if rid:
                    pr_ids.add(rid)
        pr_count = len(pr_ids)
        vp_count, vp_sum = 0, ZERO
        if vp_path:
            for _, row in iter_xlsx_rows(vp_path):
                vp_count += 1
                vp_sum += parse_dec(row.get('الكمية'))

        return {
            'total_debit': total_debit.quantize(Decimal('0.01')),
            'total_credit': total_credit.quantize(Decimal('0.01')),
            'net_payable': net,
            'total_debt': net,
            'positive_balances': pos_sum,
            'negative_balances': neg_sum,
            'accounts_count': len(per_acct),
            'transactions_count': tx_count,
            'purchase_orders_count': len(po_ids),
            'purchase_ledger_count': reason_counts.get('purchase', 0) + reason_counts.get('purchases', 0),
            'purchase_returns_count': pr_count,
            'returns_ledger_count': reason_counts.get('purchase_returns', 0) + reason_counts.get('returns', 0),
            'vendor_payments_count': vp_count,
            'vendor_payments_sum': vp_sum.quantize(Decimal('0.01')),
            'payments_ledger_count': reason_counts.get('purchase_payments', 0) + reason_counts.get('payments', 0),
        }

    # ------------------------------------------------------------------
    # DATABASE AGGREGATION & INTERNAL INTEGRITY CHECKS
    # ------------------------------------------------------------------
    def _compute_db_customers(self) -> dict:
        tx_agg = CustomerTransaction.objects.filter(is_reversed=False).aggregate(
            total_debit=Sum('debit'),
            total_credit=Sum('credit'),
            cnt=Count('id'),
        )
        total_debit = _q(tx_agg['total_debit'])
        total_credit = _q(tx_agg['total_credit'])
        net = (total_debit - total_credit).quantize(Decimal('0.01'))

        acct_agg = CustomerAccount.objects.aggregate(
            total_bal=Sum('current_balance'),
            cnt=Count('id'),
        )
        pos_bal = _q(CustomerAccount.objects.filter(current_balance__gt=ZERO).aggregate(s=Sum('current_balance'))['s'])
        neg_bal = _q(CustomerAccount.objects.filter(current_balance__lt=ZERO).aggregate(s=Sum('current_balance'))['s'])

        # Per-account ledger vs stored current_balance check + running_balance chain check
        ledger_by_acc = {
            row['account_id']: _q(row['d']) - _q(row['c'])
            for row in CustomerTransaction.objects.filter(is_reversed=False)
            .values('account_id')
            .annotate(d=Sum('debit'), c=Sum('credit'))
        }
        account_discrepancies = []
        approved_exceptions = []
        for acc in CustomerAccount.objects.select_related('customer').only(
            'id', 'current_balance', 'customer__serial_num', 'customer__code', 'customer__name'
        ):
            l_net = ledger_by_acc.get(acc.id, ZERO)
            diff = (acc.current_balance - l_net).quantize(Decimal('0.01'))
            if diff != ZERO:
                code = clean_str(acc.customer.code).upper()
                entry = {
                    'side': 'customers',
                    'serial_num': acc.customer.serial_num,
                    'code': code,
                    'name': acc.customer.name,
                    'stored_balance': str(acc.current_balance),
                    'ledger_net': str(l_net),
                    'difference': str(diff),
                }
                if code in APPROVED_CUSTOMER_BALANCE_OVERRIDES and acc.current_balance == APPROVED_CUSTOMER_BALANCE_OVERRIDES[code]:
                    entry['classification'] = 'approved_exception'
                    approved_exceptions.append(entry)
                else:
                    entry['classification'] = 'unexplained_discrepancy'
                    account_discrepancies.append(entry)

        # Running balance chain verification (ordered by serial asc)
        broken_chains = 0
        running_check = defaultdict(lambda: ZERO)
        for tx in CustomerTransaction.objects.filter(is_reversed=False).order_by('serial').values(
            'account_id', 'debit', 'credit', 'running_balance'
        ):
            aid = tx['account_id']
            running_check[aid] = (running_check[aid] + _q(tx['debit']) - _q(tx['credit'])).quantize(Decimal('0.01'))
            if running_check[aid] != _q(tx['running_balance']):
                broken_chains += 1

        col_agg = Collection.objects.filter(is_reversed=False).aggregate(cnt=Count('id'), s=Sum('amount'))
        return {
            'total_debit': total_debit,
            'total_credit': total_credit,
            'net_balance': net,
            'total_debt': _q(acct_agg['total_bal']),
            'positive_balances': pos_bal,
            'negative_balances': neg_bal,
            'accounts_count': acct_agg['cnt'] or 0,
            'transactions_count': tx_agg['cnt'] or 0,
            'sales_orders_count': SalesOrder.objects.count(),
            'sales_returns_count': SalesReturnOrder.objects.count(),
            'collections_count': col_agg['cnt'] or 0,
            'collections_sum': _q(col_agg['s']),
            'account_discrepancies': account_discrepancies,
            'approved_exceptions': approved_exceptions,
            'broken_running_balance_rows': broken_chains,
        }

    def _compute_db_vendors(self) -> dict:
        tx_agg = VendorTransaction.objects.filter(is_reversed=False).aggregate(
            total_credit=Sum('credit'),
            total_debit=Sum('debit'),
            cnt=Count('id'),
        )
        total_credit = _q(tx_agg['total_credit'])
        total_debit = _q(tx_agg['total_debit'])
        net = (total_credit - total_debit).quantize(Decimal('0.01'))

        acct_agg = VendorAccount.objects.aggregate(
            total_bal=Sum('current_balance'),
            cnt=Count('id'),
        )
        pos_bal = _q(VendorAccount.objects.filter(current_balance__gt=ZERO).aggregate(s=Sum('current_balance'))['s'])
        neg_bal = _q(VendorAccount.objects.filter(current_balance__lt=ZERO).aggregate(s=Sum('current_balance'))['s'])

        ledger_by_acc = {
            row['account_id']: _q(row['c']) - _q(row['d'])
            for row in VendorTransaction.objects.filter(is_reversed=False)
            .values('account_id')
            .annotate(c=Sum('credit'), d=Sum('debit'))
        }
        account_discrepancies = []
        for acc in VendorAccount.objects.select_related('supplier').only(
            'id', 'current_balance', 'supplier__serial_num', 'supplier__code', 'supplier__name'
        ):
            l_net = ledger_by_acc.get(acc.id, ZERO)
            diff = (acc.current_balance - l_net).quantize(Decimal('0.01'))
            if diff != ZERO:
                account_discrepancies.append({
                    'side': 'vendors',
                    'serial_num': acc.supplier.serial_num,
                    'code': clean_str(acc.supplier.code),
                    'name': acc.supplier.name,
                    'stored_balance': str(acc.current_balance),
                    'ledger_net': str(l_net),
                    'difference': str(diff),
                    'classification': 'unexplained_discrepancy',
                })

        broken_chains = 0
        running_check = defaultdict(lambda: ZERO)
        for tx in VendorTransaction.objects.filter(is_reversed=False).order_by('serial').values(
            'account_id', 'credit', 'debit', 'running_balance'
        ):
            aid = tx['account_id']
            running_check[aid] = (running_check[aid] + _q(tx['credit']) - _q(tx['debit'])).quantize(Decimal('0.01'))
            if running_check[aid] != _q(tx['running_balance']):
                broken_chains += 1

        vp_agg = VendorPayment.objects.filter(is_reversed=False).aggregate(cnt=Count('id'), s=Sum('amount'))
        orphan_vp_count = VendorPayment.objects.filter(is_reversed=False, debit_transaction__isnull=True).count()
        return {
            'total_debit': total_debit,
            'total_credit': total_credit,
            'net_payable': net,
            'total_debt': _q(acct_agg['total_bal']),
            'positive_balances': pos_bal,
            'negative_balances': neg_bal,
            'accounts_count': acct_agg['cnt'] or 0,
            'transactions_count': tx_agg['cnt'] or 0,
            'purchase_orders_count': PurchaseOrder.objects.count(),
            'purchase_returns_count': PurchaseReturnOrder.objects.count(),
            'vendor_payments_count': vp_agg['cnt'] or 0,
            'vendor_payments_sum': _q(vp_agg['s']),
            'orphan_payments_count': orphan_vp_count,
            'account_discrepancies': account_discrepancies,
            'approved_exceptions': [],
            'broken_running_balance_rows': broken_chains,
        }

    def run(
        self,
        *,
        side: str = 'all',
        report_dir: str = None,
        strict_expected: bool = False,
    ) -> dict:
        sides = ['customers', 'vendors'] if side == 'all' else [side]
        rows = []
        details = {}
        all_discrepancies = []
        critical_failures = []

        if 'customers' in sides:
            xl = self._compute_excel_customers()
            db = self._compute_db_customers()
            exp = self.expected['customers']
            exp_net = (exp['total_debit'] - exp['total_credit']).quantize(Decimal('0.01'))

            cust_metrics = [
                ('Customers: إجمالي المدين (Total Debit)', exp['total_debit'], xl['total_debit'], db['total_debit'], True),
                ('Customers: إجمالي الدائن (Total Credit)', exp['total_credit'], xl['total_credit'], db['total_credit'], True),
                ('Customers: Net Balance (Debit - Credit)', exp_net, xl['net_balance'], db['net_balance'], True),
                ('Customers: إجمالي المديونية (Account Balances)', exp['total_debt'], xl['total_debt'], db['total_debt'], False),
                ('Customers: Positive Account Balances', None, xl['positive_balances'], db['positive_balances'], False),
                ('Customers: Negative Account Balances', None, xl['negative_balances'], db['negative_balances'], False),
            ]
            for label, e_val, x_val, d_val, check_xl in cust_metrics:
                diff_xl = (d_val - x_val).quantize(Decimal('0.01'))
                diff_exp = (d_val - e_val).quantize(Decimal('0.01')) if e_val is not None else None
                rows.append({
                    'metric': label,
                    'bricks_expected': str(e_val) if e_val is not None else '-',
                    'excel_source': str(x_val),
                    'imported_db': str(d_val),
                    'diff_db_vs_excel': str(diff_xl),
                    'diff_db_vs_expected': str(diff_exp) if diff_exp is not None else '-',
                    'excel_match': diff_xl == ZERO,
                })
                if check_xl and diff_xl != ZERO:
                    critical_failures.append(f"{label}: DB ({d_val}) != Excel ({x_val}), diff={diff_xl}")
                if strict_expected and diff_exp is not None and diff_exp != ZERO:
                    critical_failures.append(f"{label}: DB ({d_val}) != Bricks Expected ({e_val}), diff={diff_exp}")

            if db['account_discrepancies']:
                critical_failures.append(
                    f"Customers: {len(db['account_discrepancies'])} account(s) have unexplained stored_balance != ledger_net."
                )
            all_discrepancies.extend(db['account_discrepancies'])
            all_discrepancies.extend(db['approved_exceptions'])
            details['customers'] = {'expected': exp, 'excel': xl, 'db': db}

        if 'vendors' in sides:
            xl = self._compute_excel_vendors()
            db = self._compute_db_vendors()
            exp = self.expected['vendors']
            exp_net = (exp['total_credit'] - exp['total_debit']).quantize(Decimal('0.01'))

            vend_metrics = [
                ('Vendors: إجمالي الدائن (Total Credit)', exp['total_credit'], xl['total_credit'], db['total_credit'], True),
                ('Vendors: إجمالي المدين (Total Debit)', exp['total_debit'], xl['total_debit'], db['total_debit'], True),
                ('Vendors: Net Payable (Credit - Debit)', exp_net, xl['net_payable'], db['net_payable'], True),
                ('Vendors: إجمالي المديونية (Account Balances)', exp['total_debt'], xl['total_debt'], db['total_debt'], True),
                ('Vendors: Positive Account Balances', None, xl['positive_balances'], db['positive_balances'], False),
                ('Vendors: Negative Account Balances', None, xl['negative_balances'], db['negative_balances'], False),
            ]
            for label, e_val, x_val, d_val, check_xl in vend_metrics:
                diff_xl = (d_val - x_val).quantize(Decimal('0.01'))
                diff_exp = (d_val - e_val).quantize(Decimal('0.01')) if e_val is not None else None
                rows.append({
                    'metric': label,
                    'bricks_expected': str(e_val) if e_val is not None else '-',
                    'excel_source': str(x_val),
                    'imported_db': str(d_val),
                    'diff_db_vs_excel': str(diff_xl),
                    'diff_db_vs_expected': str(diff_exp) if diff_exp is not None else '-',
                    'excel_match': diff_xl == ZERO,
                })
                if check_xl and diff_xl != ZERO:
                    critical_failures.append(f"{label}: DB ({d_val}) != Excel ({x_val}), diff={diff_xl}")
                if strict_expected and diff_exp is not None and diff_exp != ZERO:
                    critical_failures.append(f"{label}: DB ({d_val}) != Bricks Expected ({e_val}), diff={diff_exp}")

            if db['account_discrepancies']:
                critical_failures.append(
                    f"Vendors: {len(db['account_discrepancies'])} account(s) have unexplained stored_balance != ledger_net."
                )
            all_discrepancies.extend(db['account_discrepancies'])
            details['vendors'] = {'expected': exp, 'excel': xl, 'db': db}

        report_files = {}
        if report_dir:
            ts = timezone.localtime().strftime('%Y%m%d_%H%M%S')
            out_dir = os.path.join(report_dir, f'reconcile_{side}_{ts}')
            report_files['summary_json'] = write_json_report(
                os.path.join(out_dir, 'reconciliation.json'),
                {
                    'side': side,
                    'passed': len(critical_failures) == 0,
                    'critical_failures': critical_failures,
                    'comparison_table': rows,
                    'details': details,
                },
            )
            report_files['comparison_csv'] = write_csv_report(
                os.path.join(out_dir, 'reconciliation.csv'),
                ['metric', 'bricks_expected', 'excel_source', 'imported_db', 'diff_db_vs_excel', 'diff_db_vs_expected', 'excel_match'],
                rows,
            )
            if all_discrepancies:
                report_files['discrepancies_csv'] = write_csv_report(
                    os.path.join(out_dir, 'account_discrepancies.csv'),
                    ['side', 'serial_num', 'code', 'name', 'stored_balance', 'ledger_net', 'difference', 'classification'],
                    all_discrepancies,
                )

        return {
            'side': side,
            'passed': len(critical_failures) == 0,
            'critical_failures': critical_failures,
            'comparison_table': rows,
            'details': details,
            'account_discrepancies': all_discrepancies,
            'report_files': report_files,
        }

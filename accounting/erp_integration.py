"""
Automated Double-Entry General Ledger Integration Bridge for Commercial ERP/CRM.

Called inside the same @transaction.atomic() blocks as existing operational subledger mutations
in sales, purchases, treasury, and inventory (manual standalone memos only).
Enforces:
- Approved Q1: Perpetual inventory + WAC-based COGS + damaged return shrinkage
- Approved Q2: Accrual net sales revenue (4100 - 4110), collections hit AR (1200)
- Balanced, immutable, idempotent JournalEntry creation with net-delta edits & reversals
"""

from decimal import Decimal, ROUND_HALF_UP
from django.utils import timezone

from accounting.models import JournalEntry
from accounting.posting_service import AccountingPostingService

TWO_DP = Decimal('0.01')


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _auto_post_enabled(entry_date=None) -> bool:
    from master_data.module_registry import is_module_enabled
    if not is_module_enabled('accounting'):
        return False
    return AccountingPostingService.should_auto_post_operational(entry_date=entry_date)


class ERPAccountingBridge:
    # ------------------------------------------------------------------
    # SALES ORDERS & COGS
    # ------------------------------------------------------------------
    @classmethod
    def on_sales_order_financial_posted(cls, order, user):
        post_date = order.order_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        grand = _q2(order.grand_total)
        if grand <= 0:
            return None
        tax = _q2(order.tax_amount)
        net_rev = _q2(grand - tax)
        cfg = AccountingPostingService.get_settings()
        lines = [
            {'account': cfg.ar_account or '1200', 'debit': grand, 'credit': Decimal('0.00'), 'contact': order.customer, 'area': getattr(order.customer, 'area', None)},
        ]
        if net_rev > 0:
            lines.append({'account': cfg.sales_revenue_account or '4100', 'debit': Decimal('0.00'), 'credit': net_rev, 'contact': order.customer, 'area': getattr(order.customer, 'area', None)})
        if tax > 0:
            lines.append({'account': cfg.tax_payable_account or '2220', 'debit': Decimal('0.00'), 'credit': tax, 'contact': order.customer})
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"إيراد مبيعات أمر بيع {order.order_number} - {order.customer.name}",
            lines_data=lines,
            user=user,
            source_type='sales_order',
            source_model='salesorder',
            source_id=order.pk,
            source_event_key=f"so:fin:post:{order.pk}",
            reference=order.order_number,
            allow_control_account=True,
        )

    @classmethod
    def on_sales_order_stock_posted(cls, order, total_cogs, user):
        post_date = order.order_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        cogs = _q2(total_cogs)
        if cogs <= 0:
            return None
        cfg = AccountingPostingService.get_settings()
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"تكلفة بضاعة مباعة (COGS) أمر بيع {order.order_number}",
            lines_data=[
                {'account': cfg.cogs_account or '5100', 'debit': cogs, 'credit': Decimal('0.00'), 'contact': order.customer, 'area': getattr(order.customer, 'area', None)},
                {'account': cfg.inventory_account or '1300', 'debit': Decimal('0.00'), 'credit': cogs, 'contact': order.customer},
            ],
            user=user,
            source_type='sales_order',
            source_model='salesorder',
            source_id=order.pk,
            source_event_key=f"so:cogs:post:{order.pk}",
            reference=order.order_number,
            allow_control_account=True,
        )

    @classmethod
    def on_sales_order_financial_delta(cls, order, delta_grand, delta_tax, user):
        orig_date = order.order_date or timezone.localdate()
        if not _auto_post_enabled(orig_date):
            return None
        d_grand = _q2(delta_grand)
        d_tax = _q2(delta_tax)
        d_rev = _q2(d_grand - d_tax)
        if d_grand == 0 and d_tax == 0:
            return None
        cfg = AccountingPostingService.get_settings()
        lines = []
        if d_grand > 0:
            lines.append({'account': cfg.ar_account or '1200', 'debit': d_grand, 'credit': Decimal('0.00'), 'contact': order.customer})
        elif d_grand < 0:
            lines.append({'account': cfg.ar_account or '1200', 'debit': Decimal('0.00'), 'credit': abs(d_grand), 'contact': order.customer})
        if d_rev > 0:
            lines.append({'account': cfg.sales_revenue_account or '4100', 'debit': Decimal('0.00'), 'credit': d_rev, 'contact': order.customer})
        elif d_rev < 0:
            lines.append({'account': cfg.sales_revenue_account or '4100', 'debit': abs(d_rev), 'credit': Decimal('0.00'), 'contact': order.customer})
        if d_tax > 0:
            lines.append({'account': cfg.tax_payable_account or '2220', 'debit': Decimal('0.00'), 'credit': d_tax, 'contact': order.customer})
        elif d_tax < 0:
            lines.append({'account': cfg.tax_payable_account or '2220', 'debit': abs(d_tax), 'credit': Decimal('0.00'), 'contact': order.customer})
        if len(lines) < 2:
            return None
        from uuid import uuid4
        post_date = AccountingPostingService.resolve_open_posting_date(orig_date)
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"قيد فرق تعديل أمر بيع {order.order_number}",
            lines_data=lines,
            user=user,
            source_type='sales_order',
            source_model='salesorder',
            source_id=order.pk,
            source_event_key=f"so:fin:delta:{order.pk}:{uuid4().hex[:10]}",
            reference=order.order_number,
            allow_control_account=True,
        )

    @classmethod
    def on_sales_order_stock_delta(cls, order, delta_cogs, user):
        orig_date = order.order_date or timezone.localdate()
        if not _auto_post_enabled(orig_date):
            return None
        d_cogs = _q2(delta_cogs)
        if d_cogs == 0:
            return None
        cfg = AccountingPostingService.get_settings()
        if d_cogs > 0:
            lines = [
                {'account': cfg.cogs_account or '5100', 'debit': d_cogs, 'credit': Decimal('0.00'), 'contact': order.customer},
                {'account': cfg.inventory_account or '1300', 'debit': Decimal('0.00'), 'credit': d_cogs, 'contact': order.customer},
            ]
        else:
            amt = abs(d_cogs)
            lines = [
                {'account': cfg.inventory_account or '1300', 'debit': amt, 'credit': Decimal('0.00'), 'contact': order.customer},
                {'account': cfg.cogs_account or '5100', 'debit': Decimal('0.00'), 'credit': amt, 'contact': order.customer},
            ]
        from uuid import uuid4
        post_date = AccountingPostingService.resolve_open_posting_date(orig_date)
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"قيد فرق تكلفة بضاعة مباعة (تعديل) أمر بيع {order.order_number}",
            lines_data=lines,
            user=user,
            source_type='sales_order',
            source_model='salesorder',
            source_id=order.pk,
            source_event_key=f"so:cogs:delta:{order.pk}:{uuid4().hex[:10]}",
            reference=order.order_number,
            allow_control_account=True,
        )

    @classmethod
    def reverse_source_journals(cls, source_model: str, source_id: int, user, reason: str = '', reversal_date=None):
        jes = list(
            JournalEntry.objects.select_for_update()
            .filter(source_model=source_model, source_id=source_id, status='posted')
            .order_by('id')
        )
        reversed_list = []
        for je in jes:
            reversed_list.append(
                AccountingPostingService.reverse_journal_entry(
                    je, user=user, reason=reason, reversal_date=reversal_date
                )
            )
        return reversed_list

    @classmethod
    def reverse_journal_by_event_key(cls, source_event_key: str, user, reason: str = '', reversal_date=None):
        jes = list(
            JournalEntry.objects.select_for_update()
            .filter(source_event_key=source_event_key, status='posted')
            .order_by('id')
        )
        reversed_list = []
        for je in jes:
            reversed_list.append(
                AccountingPostingService.reverse_journal_entry(
                    je, user=user, reason=reason, reversal_date=reversal_date
                )
            )
        return reversed_list

    @classmethod
    def reverse_journals_by_event_prefix(cls, source_model: str, source_id: int, prefix: str, user, reason: str = '', reversal_date=None):
        jes = list(
            JournalEntry.objects.select_for_update()
            .filter(
                source_model=source_model,
                source_id=source_id,
                source_event_key__startswith=prefix,
                status='posted',
            )
            .order_by('id')
        )
        reversed_list = []
        for je in jes:
            reversed_list.append(
                AccountingPostingService.reverse_journal_entry(
                    je, user=user, reason=reason, reversal_date=reversal_date
                )
            )
        return reversed_list

    # ------------------------------------------------------------------
    # SALES RETURNS
    # ------------------------------------------------------------------
    @classmethod
    def on_sales_return_financial_posted(cls, ret, user):
        post_date = ret.order_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        grand = _q2(ret.grand_total)
        if grand <= 0:
            return None
        tax = _q2(ret.tax_amount)
        net_ret = _q2(grand - tax)
        cfg = AccountingPostingService.get_settings()
        lines = []
        if net_ret > 0:
            lines.append({'account': cfg.sales_returns_account or '4110', 'debit': net_ret, 'credit': Decimal('0.00'), 'contact': ret.customer})
        if tax > 0:
            lines.append({'account': cfg.tax_payable_account or '2220', 'debit': tax, 'credit': Decimal('0.00'), 'contact': ret.customer})
        lines.append({'account': cfg.ar_account or '1200', 'debit': Decimal('0.00'), 'credit': grand, 'contact': ret.customer})
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"مرتجع مبيعات {ret.order_number} - {ret.customer.name}",
            lines_data=lines,
            user=user,
            source_type='sales_return',
            source_model='salesreturnorder',
            source_id=ret.pk,
            source_event_key=f"sret:fin:post:{ret.pk}",
            reference=ret.order_number,
            allow_control_account=True,
        )

    @classmethod
    def on_sales_return_stock_posted(cls, ret, resalable_cogs, damaged_cogs, user):
        post_date = ret.order_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        r_cogs = _q2(resalable_cogs)
        d_cogs = _q2(damaged_cogs)
        tot = _q2(r_cogs + d_cogs)
        if tot <= 0:
            return None
        cfg = AccountingPostingService.get_settings()
        lines = []
        if r_cogs > 0:
            lines.append({'account': cfg.inventory_account or '1300', 'debit': r_cogs, 'credit': Decimal('0.00'), 'contact': ret.customer})
        if d_cogs > 0:
            lines.append({'account': cfg.inventory_adjustment_account or '5300', 'debit': d_cogs, 'credit': Decimal('0.00'), 'contact': ret.customer})
        lines.append({'account': cfg.cogs_account or '5100', 'debit': Decimal('0.00'), 'credit': tot, 'contact': ret.customer})
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"أثر مخزني وتكلفة مرتجع مبيعات {ret.order_number}",
            lines_data=lines,
            user=user,
            source_type='sales_return',
            source_model='salesreturnorder',
            source_id=ret.pk,
            source_event_key=f"sret:cogs:post:{ret.pk}",
            reference=ret.order_number,
            allow_control_account=True,
        )

    # ------------------------------------------------------------------
    # COLLECTIONS & CUSTOMER SETTLEMENTS
    # ------------------------------------------------------------------
    @classmethod
    def on_collection_created(cls, collection, user):
        post_date = collection.collection_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        amt = _q2(collection.amount)
        if amt <= 0:
            return None
        cfg = AccountingPostingService.get_settings()
        vault_gl = AccountingPostingService.get_vault_gl_account(collection.vault)
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"سند تحصيل عميل #{collection.serial_num} - {collection.customer.name}",
            lines_data=[
                {'account': vault_gl, 'debit': amt, 'credit': Decimal('0.00'), 'vault': collection.vault, 'contact': collection.customer},
                {'account': cfg.ar_account or '1200', 'debit': Decimal('0.00'), 'credit': amt, 'contact': collection.customer},
            ],
            user=user,
            source_type='collection',
            source_model='collection',
            source_id=collection.pk,
            source_event_key=f"collection:post:{collection.pk}",
            reference=f"COL-{collection.serial_num}",
            allow_control_account=True,
        )

    @classmethod
    def on_collection_updated(cls, collection, old_amount, old_vault, user):
        orig_date = collection.collection_date or timezone.localdate()
        if not _auto_post_enabled(orig_date):
            return None
        old_amt = _q2(old_amount)
        new_amt = _q2(collection.amount)
        cfg = AccountingPostingService.get_settings()
        ar_gl = cfg.ar_account or '1200'
        old_gl = AccountingPostingService.get_vault_gl_account(old_vault)
        new_gl = AccountingPostingService.get_vault_gl_account(collection.vault)

        if old_vault.pk == collection.vault_id:
            delta = _q2(new_amt - old_amt)
            if delta == 0:
                return None
            if delta > 0:
                lines = [
                    {'account': new_gl, 'debit': delta, 'credit': Decimal('0.00'), 'vault': collection.vault, 'contact': collection.customer},
                    {'account': ar_gl, 'debit': Decimal('0.00'), 'credit': delta, 'contact': collection.customer},
                ]
            else:
                lines = [
                    {'account': ar_gl, 'debit': abs(delta), 'credit': Decimal('0.00'), 'contact': collection.customer},
                    {'account': new_gl, 'debit': Decimal('0.00'), 'credit': abs(delta), 'vault': collection.vault, 'contact': collection.customer},
                ]
        else:
            # Vault changed: credit old vault for old_amt, debit new vault for new_amt, diff to AR
            lines = [
                {'account': new_gl, 'debit': new_amt, 'credit': Decimal('0.00'), 'vault': collection.vault, 'contact': collection.customer},
                {'account': old_gl, 'debit': Decimal('0.00'), 'credit': old_amt, 'vault': old_vault, 'contact': collection.customer},
            ]
            diff = _q2(new_amt - old_amt)
            if diff > 0:
                lines.append({'account': ar_gl, 'debit': Decimal('0.00'), 'credit': diff, 'contact': collection.customer})
            elif diff < 0:
                lines.append({'account': ar_gl, 'debit': abs(diff), 'credit': Decimal('0.00'), 'contact': collection.customer})

        from uuid import uuid4
        post_date = AccountingPostingService.resolve_open_posting_date(orig_date)
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"تعديل سند تحصيل #{collection.serial_num} - {collection.customer.name}",
            lines_data=lines,
            user=user,
            source_type='collection',
            source_model='collection',
            source_id=collection.pk,
            source_event_key=f"collection:edit:{collection.pk}:{uuid4().hex[:10]}",
            reference=f"COL-{collection.serial_num}",
            allow_control_account=True,
        )

    @classmethod
    def on_customer_settlement(cls, tx, user):
        post_date = tx.transaction_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        cfg = AccountingPostingService.get_settings()
        ar_gl = cfg.ar_account or '1200'
        set_gl = cfg.settlement_expense_account or '6800'
        if tx.credit > 0:
            amt = _q2(tx.credit)
            lines = [
                {'account': set_gl, 'debit': amt, 'credit': Decimal('0.00'), 'contact': tx.account.customer},
                {'account': ar_gl, 'debit': Decimal('0.00'), 'credit': amt, 'contact': tx.account.customer},
            ]
        elif tx.debit > 0:
            amt = _q2(tx.debit)
            lines = [
                {'account': ar_gl, 'debit': amt, 'credit': Decimal('0.00'), 'contact': tx.account.customer},
                {'account': set_gl, 'debit': Decimal('0.00'), 'credit': amt, 'contact': tx.account.customer},
            ]
        else:
            return None
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"تسوية غير نقدية لحساب عميل ({tx.account.customer.name}) - #{tx.serial}",
            lines_data=lines,
            user=user,
            source_type='customer_settlement',
            source_model='customertransaction',
            source_id=tx.pk,
            source_event_key=f"cust_settle:{tx.pk}",
            reference=f"CT-{tx.serial}",
            allow_control_account=True,
        )

    # ------------------------------------------------------------------
    # PURCHASE ORDERS & RETURNS
    # ------------------------------------------------------------------
    @classmethod
    def on_purchase_order_financial_posted(cls, po, user):
        post_date = po.order_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        grand = _q2(po.grand_total)
        if grand <= 0:
            return None
        tax = _q2(po.tax_amount)
        inv_amt = _q2(grand - tax)
        cfg = AccountingPostingService.get_settings()
        lines = []
        if inv_amt > 0:
            lines.append({'account': cfg.inventory_account or '1300', 'debit': inv_amt, 'credit': Decimal('0.00'), 'contact': po.supplier})
        if tax > 0:
            lines.append({'account': cfg.tax_payable_account or '2220', 'debit': tax, 'credit': Decimal('0.00'), 'contact': po.supplier})
        lines.append({'account': cfg.ap_account or '2100', 'debit': Decimal('0.00'), 'credit': grand, 'contact': po.supplier})
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"مشتريات مخزنية أمر شراء {po.order_number} - {po.supplier.name}",
            lines_data=lines,
            user=user,
            source_type='purchase_order',
            source_model='purchaseorder',
            source_id=po.pk,
            source_event_key=f"po:fin:post:{po.pk}",
            reference=po.order_number,
            allow_control_account=True,
        )

    @classmethod
    def on_purchase_order_financial_delta(cls, po, delta_grand, delta_tax, user, inventory_delta=None):
        orig_date = po.order_date or timezone.localdate()
        if not _auto_post_enabled(orig_date):
            return None
        d_grand = _q2(delta_grand)
        d_tax = _q2(delta_tax)
        d_inv_expected = _q2(d_grand - d_tax)
        if d_grand == 0 and d_tax == 0 and (inventory_delta is None or _q2(inventory_delta) == 0):
            return None
        d_inv = _q2(inventory_delta) if inventory_delta is not None else d_inv_expected
        d_var = _q2(d_inv_expected - d_inv)
        cfg = AccountingPostingService.get_settings()
        lines = []
        if d_inv > 0:
            lines.append({'account': cfg.inventory_account or '1300', 'debit': d_inv, 'credit': Decimal('0.00'), 'contact': po.supplier})
        elif d_inv < 0:
            lines.append({'account': cfg.inventory_account or '1300', 'debit': Decimal('0.00'), 'credit': abs(d_inv), 'contact': po.supplier})
        if d_var > 0:
            lines.append({'account': cfg.inventory_adjustment_account or '5300', 'debit': d_var, 'credit': Decimal('0.00'), 'contact': po.supplier})
        elif d_var < 0:
            lines.append({'account': cfg.inventory_adjustment_account or '5300', 'debit': Decimal('0.00'), 'credit': abs(d_var), 'contact': po.supplier})
        if d_tax > 0:
            lines.append({'account': cfg.tax_payable_account or '2220', 'debit': d_tax, 'credit': Decimal('0.00'), 'contact': po.supplier})
        elif d_tax < 0:
            lines.append({'account': cfg.tax_payable_account or '2220', 'debit': Decimal('0.00'), 'credit': abs(d_tax), 'contact': po.supplier})
        if d_grand > 0:
            lines.append({'account': cfg.ap_account or '2100', 'debit': Decimal('0.00'), 'credit': d_grand, 'contact': po.supplier})
        elif d_grand < 0:
            lines.append({'account': cfg.ap_account or '2100', 'debit': abs(d_grand), 'credit': Decimal('0.00'), 'contact': po.supplier})
        if len(lines) < 2:
            return None
        from uuid import uuid4
        post_date = AccountingPostingService.resolve_open_posting_date(orig_date)
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"قيد فرق تعديل أمر شراء {po.order_number}",
            lines_data=lines,
            user=user,
            source_type='purchase_order',
            source_model='purchaseorder',
            source_id=po.pk,
            source_event_key=f"po:fin:delta:{po.pk}:{uuid4().hex[:10]}",
            reference=po.order_number,
            allow_control_account=True,
        )

    @classmethod
    def on_purchase_return_financial_posted(cls, pret, user, stock_cost_value=None):
        post_date = pret.order_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        grand = _q2(pret.grand_total)
        if grand <= 0:
            return None
        tax = _q2(pret.tax_amount)
        inv_expected = _q2(grand - tax)
        inv_credit = _q2(stock_cost_value) if (stock_cost_value is not None and _q2(stock_cost_value) >= 0) else inv_expected
        variance = _q2(inv_expected - inv_credit)
        cfg = AccountingPostingService.get_settings()
        lines = [
            {'account': cfg.ap_account or '2100', 'debit': grand, 'credit': Decimal('0.00'), 'contact': pret.supplier},
        ]
        if inv_credit > 0:
            lines.append({'account': cfg.inventory_account or '1300', 'debit': Decimal('0.00'), 'credit': inv_credit, 'contact': pret.supplier})
        if tax > 0:
            lines.append({'account': cfg.tax_payable_account or '2220', 'debit': Decimal('0.00'), 'credit': tax, 'contact': pret.supplier})
        if variance > 0:
            lines.append({'account': cfg.inventory_adjustment_account or '5300', 'debit': Decimal('0.00'), 'credit': variance, 'contact': pret.supplier})
        elif variance < 0:
            lines.append({'account': cfg.inventory_adjustment_account or '5300', 'debit': abs(variance), 'credit': Decimal('0.00'), 'contact': pret.supplier})
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"مرتجع مشتريات {pret.order_number} - {pret.supplier.name}",
            lines_data=lines,
            user=user,
            source_type='purchase_return',
            source_model='purchasereturnorder',
            source_id=pret.pk,
            source_event_key=f"pret:fin:post:{pret.pk}",
            reference=pret.order_number,
            allow_control_account=True,
        )

    # ------------------------------------------------------------------
    # VENDOR PAYMENTS, TREASURY TRANSFERS & SETTLEMENTS
    # ------------------------------------------------------------------
    @classmethod
    def on_vendor_payment_created(cls, vp, user):
        post_date = vp.payment_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        amt = _q2(vp.amount)
        if amt <= 0:
            return None
        cfg = AccountingPostingService.get_settings()
        vault_gl = AccountingPostingService.get_vault_gl_account(vp.vault)
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"سند صرف مورد #{vp.serial_num} - {vp.supplier.name}",
            lines_data=[
                {'account': cfg.ap_account or '2100', 'debit': amt, 'credit': Decimal('0.00'), 'contact': vp.supplier},
                {'account': vault_gl, 'debit': Decimal('0.00'), 'credit': amt, 'vault': vp.vault, 'contact': vp.supplier},
            ],
            user=user,
            source_type='vendor_payment',
            source_model='vendorpayment',
            source_id=vp.pk,
            source_event_key=f"vp:post:{vp.pk}",
            reference=f"VP-{vp.serial_num}",
            allow_control_account=True,
        )

    @classmethod
    def on_vendor_payment_updated(cls, vp, old_amount, old_vault, user):
        orig_date = vp.payment_date or timezone.localdate()
        if not _auto_post_enabled(orig_date):
            return None
        old_amt = _q2(old_amount)
        new_amt = _q2(vp.amount)
        cfg = AccountingPostingService.get_settings()
        ap_gl = cfg.ap_account or '2100'
        old_gl = AccountingPostingService.get_vault_gl_account(old_vault)
        new_gl = AccountingPostingService.get_vault_gl_account(vp.vault)

        if old_vault.pk == vp.vault_id:
            delta = _q2(new_amt - old_amt)
            if delta == 0:
                return None
            if delta > 0:
                lines = [
                    {'account': ap_gl, 'debit': delta, 'credit': Decimal('0.00'), 'contact': vp.supplier},
                    {'account': new_gl, 'debit': Decimal('0.00'), 'credit': delta, 'vault': vp.vault, 'contact': vp.supplier},
                ]
            else:
                lines = [
                    {'account': new_gl, 'debit': abs(delta), 'credit': Decimal('0.00'), 'vault': vp.vault, 'contact': vp.supplier},
                    {'account': ap_gl, 'debit': Decimal('0.00'), 'credit': abs(delta), 'contact': vp.supplier},
                ]
        else:
            # Vault changed: debit old vault for old_amt, credit new vault for new_amt, diff to AP
            lines = [
                {'account': old_gl, 'debit': old_amt, 'credit': Decimal('0.00'), 'vault': old_vault, 'contact': vp.supplier},
                {'account': new_gl, 'debit': Decimal('0.00'), 'credit': new_amt, 'vault': vp.vault, 'contact': vp.supplier},
            ]
            diff = _q2(new_amt - old_amt)
            if diff > 0:
                lines.append({'account': ap_gl, 'debit': diff, 'credit': Decimal('0.00'), 'contact': vp.supplier})
            elif diff < 0:
                lines.append({'account': ap_gl, 'debit': Decimal('0.00'), 'credit': abs(diff), 'contact': vp.supplier})

        from uuid import uuid4
        post_date = AccountingPostingService.resolve_open_posting_date(orig_date)
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"تعديل سند صرف مورد #{vp.serial_num} - {vp.supplier.name}",
            lines_data=lines,
            user=user,
            source_type='vendor_payment',
            source_model='vendorpayment',
            source_id=vp.pk,
            source_event_key=f"vp:edit:{vp.pk}:{uuid4().hex[:10]}",
            reference=f"VP-{vp.serial_num}",
            allow_control_account=True,
        )

    @classmethod
    def on_vendor_settlement(cls, tx, user):
        post_date = tx.transaction_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        cfg = AccountingPostingService.get_settings()
        ap_gl = cfg.ap_account or '2100'
        set_gl = cfg.settlement_expense_account or '6800'
        if tx.debit > 0:
            amt = _q2(tx.debit)
            lines = [
                {'account': ap_gl, 'debit': amt, 'credit': Decimal('0.00'), 'contact': tx.account.supplier},
                {'account': set_gl, 'debit': Decimal('0.00'), 'credit': amt, 'contact': tx.account.supplier},
            ]
        elif tx.credit > 0:
            amt = _q2(tx.credit)
            lines = [
                {'account': set_gl, 'debit': amt, 'credit': Decimal('0.00'), 'contact': tx.account.supplier},
                {'account': ap_gl, 'debit': Decimal('0.00'), 'credit': amt, 'contact': tx.account.supplier},
            ]
        else:
            return None
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"تسوية غير نقدية لحساب مورد ({tx.account.supplier.name}) - #{tx.serial}",
            lines_data=lines,
            user=user,
            source_type='vendor_settlement',
            source_model='vendortransaction',
            source_id=tx.pk,
            source_event_key=f"vend_settle:{tx.pk}",
            reference=f"VT-{tx.serial}",
            allow_control_account=True,
        )

    @classmethod
    def on_vault_transfer(cls, src_vault, dst_vault, amount, user, ref_id=None, entry_date=None):
        post_date = entry_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        amt = _q2(amount)
        if amt <= 0:
            return None
        src_gl = AccountingPostingService.get_vault_gl_account(src_vault)
        dst_gl = AccountingPostingService.get_vault_gl_account(dst_vault)
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"تحويل نقدي من ({src_vault.name}) إلى ({dst_vault.name})",
            lines_data=[
                {'account': dst_gl, 'debit': amt, 'credit': Decimal('0.00'), 'vault': dst_vault},
                {'account': src_gl, 'debit': Decimal('0.00'), 'credit': amt, 'vault': src_vault},
            ],
            user=user,
            source_type='vault_transfer',
            source_model='vaulttransaction',
            source_id=ref_id,
            source_event_key=f"vtransfer:{ref_id}" if ref_id else None,
            allow_control_account=True,
        )

    @classmethod
    def on_vault_manual_tx(cls, vtx, user, entry_date=None):
        post_date = entry_date or getattr(vtx, 'transaction_date', None) or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        amt = _q2(vtx.amount)
        if amt <= 0:
            return None
        cfg = AccountingPostingService.get_settings()
        vault_gl = AccountingPostingService.get_vault_gl_account(vtx.vault)
        if vtx.reference_type == 'opening_balance':
            contra = cfg.opening_balance_equity_account or '3300'
        else:
            # Manual cash deposits/withdrawals are balance-sheet Owner Current / Drawings (3400),
            # NEVER P&L revenue (4200) or operating expense (6800). Genuine other revenue uses
            # RevenueVoucher and genuine operating expenses use ExpenseVoucher.
            contra = cfg.owner_drawings_account or '3400'

        if vtx.transaction_type == 'inflow':
            lines = [
                {'account': vault_gl, 'debit': amt, 'credit': Decimal('0.00'), 'vault': vtx.vault},
                {'account': contra, 'debit': Decimal('0.00'), 'credit': amt},
            ]
        else:
            lines = [
                {'account': contra, 'debit': amt, 'credit': Decimal('0.00')},
                {'account': vault_gl, 'debit': Decimal('0.00'), 'credit': amt, 'vault': vtx.vault},
            ]
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"حركة خزنة ({vtx.vault.name}): {vtx.description[:120]}",
            lines_data=lines,
            user=user,
            source_type='vault_manual',
            source_model='vaulttransaction',
            source_id=vtx.pk,
            source_event_key=f"vtx:manual:{vtx.pk}",
            allow_control_account=True,
        )

    @classmethod
    def on_vault_zero_settlement(cls, vtx, user, entry_date=None):
        post_date = entry_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        prev = _q2(vtx.previous_balance or 0)
        if prev == 0:
            return None
        cfg = AccountingPostingService.get_settings()
        vault_gl = AccountingPostingService.get_vault_gl_account(vtx.vault)
        set_gl = cfg.settlement_expense_account or '6800'
        amt = abs(prev)
        if prev > 0:
            # Clearing positive balance to 0 -> CR Vault, DR Settlement
            lines = [
                {'account': set_gl, 'debit': amt, 'credit': Decimal('0.00')},
                {'account': vault_gl, 'debit': Decimal('0.00'), 'credit': amt, 'vault': vtx.vault},
            ]
        else:
            # Clearing negative deficit to 0 -> DR Vault, CR Settlement
            lines = [
                {'account': vault_gl, 'debit': amt, 'credit': Decimal('0.00'), 'vault': vtx.vault},
                {'account': set_gl, 'debit': Decimal('0.00'), 'credit': amt},
            ]
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"تسوية تصفير رصيد خزنة ({vtx.vault.name})",
            lines_data=lines,
            user=user,
            source_type='vault_settlement',
            source_model='vaulttransaction',
            source_id=vtx.pk,
            source_event_key=f"vtx:settle:{vtx.pk}",
            allow_control_account=True,
        )

    # ------------------------------------------------------------------
    # MANUAL STANDALONE INVENTORY MEMOS ONLY
    # ------------------------------------------------------------------
    @classmethod
    def on_manual_inventory_memo(cls, memo, total_value, user, entry_date=None):
        post_date = entry_date or timezone.localdate()
        if not _auto_post_enabled(post_date):
            return None
        if memo.is_system_generated:
            return None
        val = _q2(total_value)
        if val <= 0:
            return None
        cfg = AccountingPostingService.get_settings()
        inv_gl = cfg.inventory_account or '1300'
        adj_gl = cfg.inventory_adjustment_account or '5300'
        if memo.memo_type == 'inward':
            lines = [
                {'account': inv_gl, 'debit': val, 'credit': Decimal('0.00')},
                {'account': adj_gl, 'debit': Decimal('0.00'), 'credit': val},
            ]
        else:
            lines = [
                {'account': adj_gl, 'debit': val, 'credit': Decimal('0.00')},
                {'account': inv_gl, 'debit': Decimal('0.00'), 'credit': val},
            ]
        return AccountingPostingService.post_journal_entry(
            entry_date=post_date,
            description=f"إذن مخزني يدوي {memo.memo_number} ({memo.get_memo_type_display()})",
            lines_data=lines,
            user=user,
            source_type='inventory_memo',
            source_model='inventorymemo',
            source_id=memo.pk,
            source_event_key=f"invmemo:post:{memo.pk}",
            reference=memo.memo_number,
            allow_control_account=True,
        )

    @classmethod
    def on_manual_inventory_memo_updated(cls, memo, new_total_value, user, entry_date=None):
        post_date = entry_date or timezone.localdate()
        if memo.is_system_generated or not _auto_post_enabled(post_date):
            return None
        cls.reverse_source_journals('inventorymemo', memo.pk, user, reason=f"تعديل إذن مخزني يدوي {memo.memo_number}")
        return cls.on_manual_inventory_memo(memo, new_total_value, user, entry_date=post_date)

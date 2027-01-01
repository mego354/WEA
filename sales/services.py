import re
from master_data.formatting import get_currency_symbol as _curr
from datetime import date as _date, datetime as _datetime
from decimal import Decimal
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.core.exceptions import ValidationError


def _coerce_local_date(val):
    if val is None or val == '':
        return timezone.localdate()
    if isinstance(val, _datetime):
        return timezone.localtime(val).date() if timezone.is_aware(val) else val.date()
    if isinstance(val, _date):
        return val
    if isinstance(val, str):
        parsed = parse_date(val.strip()[:10])
        if parsed is not None:
            return parsed
    return timezone.localdate()

from .models import SalesOrder, SalesOrderItem, CustomerAccount, CustomerTransaction, Collection, SalesReturnOrder, SalesReturnOrderItem
from contacts.models import Contact, ContactAddress
from catalog.models import Product
from inventory.models import Warehouse, InventoryStock, InventoryLot, InventoryMemo, InventoryMemoItem
from treasury.models import Vault, VaultTransaction
from master_data.validation_utils import parse_positive_integer_quantity


def _build_order_token_regex(order_number: str, serial_num=None):
    tokens = []
    if order_number:
        clean = str(order_number).strip()
        tokens.append(re.escape(clean))
        if clean.startswith('#'):
            tokens.append(re.escape(clean.lstrip('#')))
    if serial_num is not None and str(serial_num).strip():
        s = str(serial_num).strip()
        if re.escape(s) not in tokens:
            tokens.append(re.escape(f"#{s}"))
    if not tokens:
        return None
    return re.compile(r'(^|[^\dA-Za-z])(' + '|'.join(tokens) + r')($|[^\dA-Za-z])')


def find_existing_sales_order_transaction(order: SalesOrder, account: CustomerAccount = None):
    """Finds an already-posted, non-reversed CustomerTransaction(reason='sales') matching this SalesOrder."""
    qs_base = CustomerTransaction.objects.filter(reason='sales', is_reversed=False)
    if account is not None:
        qs_base = qs_base.filter(account=account)
    # 1. Explicit FK lookup (primary mechanism for all new postings)
    by_fk = qs_base.filter(sales_order_id=order.pk).order_by('id').first()
    if by_fk:
        return by_fk
    # 2. Bounded legacy fallback for historical rows without FK
    if account is None:
        account = CustomerAccount.objects.filter(customer=order.customer).first()
    if not account:
        return None
    pat = _build_order_token_regex(order.order_number, order.serial_num)
    if not pat:
        return None
    raw_key = (order.order_number or '').lstrip('#').strip()
    qs = CustomerTransaction.objects.filter(account=account, reason='sales', is_reversed=False, sales_order__isnull=True)
    if raw_key:
        qs = qs.filter(description__icontains=raw_key)
    for tx in qs.order_by('id'):
        if pat.search(tx.description or ''):
            return tx
    return None


def find_existing_sales_return_transaction(return_order, account: CustomerAccount = None):
    """Finds an already-posted, non-reversed CustomerTransaction(reason='sales_return') matching this SalesReturnOrder."""
    qs_base = CustomerTransaction.objects.filter(reason='sales_return', is_reversed=False)
    if account is not None:
        qs_base = qs_base.filter(account=account)
    # 1. Explicit FK lookup (primary mechanism for all new postings)
    by_fk = qs_base.filter(sales_return_order_id=return_order.pk).order_by('id').first()
    if by_fk:
        return by_fk
    # 2. Bounded legacy fallback for historical rows without FK
    if account is None:
        account = CustomerAccount.objects.filter(customer=return_order.customer).first()
    if not account:
        return None
    pat = _build_order_token_regex(return_order.order_number, return_order.serial_num)
    if not pat:
        return None
    raw_key = (return_order.order_number or '').lstrip('#').strip()
    qs = CustomerTransaction.objects.filter(account=account, reason='sales_return', is_reversed=False, sales_return_order__isnull=True)
    if raw_key:
        qs = qs.filter(description__icontains=raw_key)
    for tx in qs.order_by('id'):
        if pat.search(tx.description or ''):
            return tx
    return None


class CustomerAccountService:
    """Service layer for safe non-cash customer account adjustments (e.g., تصفير الحساب)."""

    @staticmethod
    def recalculate_account_ledger(account: CustomerAccount):
        """
        Recomputes chronological running_balance across all CustomerTransactions of `account`
        (ordered by serial, id) and syncs `account.current_balance` to the exact cumulative
        Sum(debit) - Sum(credit) whenever transactions exist.
        """
        txs = list(
            CustomerTransaction.objects.filter(account=account)
            .order_by('serial', 'id')
            .only('id', 'debit', 'credit', 'running_balance')
        )
        if not txs:
            return account.current_balance

        running = Decimal('0.00')
        to_update = []
        for tx in txs:
            running += (tx.debit or Decimal('0.00')) - (tx.credit or Decimal('0.00'))
            if tx.running_balance != running:
                tx.running_balance = running
                to_update.append(tx)
        if to_update:
            CustomerTransaction.objects.bulk_update(to_update, ['running_balance'])
        if account.current_balance != running:
            account.current_balance = running
            account.save(update_fields=['current_balance', 'updated_at'])
        return running

    @staticmethod
    def compute_accounts_due_metrics(accounts, today=None, legacy_credit_deltas=None):
        """
        Authoritative bulk calculation of `effective_balance`, `overdue_balance` (المديونية المتأخرة),
        and `due_this_month_balance` (واجب السداد الشهر الحالي) for one or more CustomerAccounts
        (accepts either CustomerAccount instances or lightweight dicts with id/customer_id/balances).
        Executes O(1) indexed set-based queries (chunked for large datasets, zero N+1, and skips
        order/collection/return queries entirely for zero/credit-balance accounts).
        """
        import calendar
        from datetime import date as _date
        from django.db.models import Count, Q, Sum

        acc_list = list(accounts)
        if not acc_list:
            return {}

        zero = Decimal('0.00')
        ref_date = today or timezone.localdate()
        last_day = calendar.monthrange(ref_date.year, ref_date.month)[1]
        month_end = _date(ref_date.year, ref_date.month, last_day)
        legacy_credit_deltas = legacy_credit_deltas or {}
        CHUNK_SIZE = 500

        norm_accs = []
        for a in acc_list:
            if isinstance(a, dict):
                norm_accs.append((
                    a['id'],
                    a['customer_id'],
                    a.get('current_balance') or zero,
                    a.get('overdue_balance') or zero,
                    a.get('due_this_month_balance') or zero,
                ))
            else:
                norm_accs.append((
                    a.id,
                    a.customer_id,
                    a.current_balance or zero,
                    a.overdue_balance or zero,
                    a.due_this_month_balance or zero,
                ))

        account_ids = [row[0] for row in norm_accs]

        # Query 1: Authoritative ledger balance per account (chunked for MySQL IN efficiency)
        ledger_map = {}
        for i in range(0, len(account_ids), CHUNK_SIZE):
            chunk = account_ids[i:i + CHUNK_SIZE]
            for row in (
                CustomerTransaction.objects.filter(account_id__in=chunk)
                .values('account_id')
                .annotate(
                    tx_cnt=Count('id'),
                    debit_sum=Sum('debit'),
                    credit_sum=Sum('credit'),
                )
            ):
                if row['tx_cnt']:
                    ledger_map[row['account_id']] = (row['debit_sum'] or zero) - (row['credit_sum'] or zero)

        # Short-circuit accounts with effective_balance <= 0 before querying orders/collections/returns
        result = {}
        positive_accs = []
        positive_customer_ids = []
        for aid, cid, curr_bal, stored_ovd, stored_due_m in norm_accs:
            eff_bal = (ledger_map[aid] if aid in ledger_map else curr_bal).quantize(Decimal('0.01'))
            if eff_bal <= zero:
                result[aid] = {
                    'effective_balance': eff_bal,
                    'overdue_balance': zero,
                    'due_this_month_balance': zero,
                }
            else:
                positive_accs.append((aid, cid, eff_bal, stored_ovd, stored_due_m))
                positive_customer_ids.append(cid)

        if not positive_accs:
            return result

        # Query 2, 3, 4 ONLY for customers with positive effective_balance (chunked by customer_id)
        dated_orders = []
        paid_by_order = {}
        ret_by_order = {}
        elig_ret_q = SalesOrder.eligible_return_q()

        for i in range(0, len(positive_customer_ids), CHUNK_SIZE):
            c_chunk = positive_customer_ids[i:i + CHUNK_SIZE]
            chunk_orders = list(
                SalesOrder.objects.filter(
                    Q(financial_posted=True) | Q(status__in=['delivered', 'invoiced']),
                    customer_id__in=c_chunk,
                    due_date__isnull=False,
                    grand_total__gt=zero,
                )
                .exclude(status__in=['cancelled', 'rejected'])
                .values('id', 'customer_id', 'grand_total', 'due_date')
                .order_by('due_date', 'id')
            )
            if not chunk_orders:
                continue
            dated_orders.extend(chunk_orders)

            for oid, total in (
                Collection.objects.filter(
                    customer_id__in=c_chunk,
                    sales_order_id__isnull=False,
                    is_reversed=False,
                )
                .values('sales_order_id')
                .annotate(total=Sum('amount'))
                .values_list('sales_order_id', 'total')
            ):
                paid_by_order[oid] = total or zero

            for oid, total in (
                SalesReturnOrder.objects.filter(
                    elig_ret_q,
                    customer_id__in=c_chunk,
                    sales_order_id__isnull=False,
                )
                .values('sales_order_id')
                .annotate(total=Sum('grand_total'))
                .values_list('sales_order_id', 'total')
            ):
                ret_by_order[oid] = total or zero

        orders_by_customer = {}
        for o in dated_orders:
            paid = paid_by_order.get(o['id']) or zero
            ret = ret_by_order.get(o['id']) or zero
            rem = max(zero, (o['grand_total'] or zero) - paid - ret)
            if rem > zero:
                orders_by_customer.setdefault(o['customer_id'], []).append({
                    'id': o['id'],
                    'due_date': o['due_date'],
                    'remaining': rem,
                })

        for aid, cid, eff_bal, stored_ovd_raw, stored_due_m_raw in positive_accs:
            cust_orders = orders_by_customer.get(cid, [])
            total_dated_rem = sum((o['remaining'] for o in cust_orders), zero)

            if total_dated_rem > zero:
                unalloc_credit = max(zero, total_dated_rem - eff_bal)
                order_overdue = zero
                order_due_month = zero
                for o in cust_orders:
                    rem = o['remaining']
                    if unalloc_credit > zero:
                        applied = min(rem, unalloc_credit)
                        rem -= applied
                        unalloc_credit -= applied
                    if rem <= zero:
                        continue
                    if o['due_date'] < ref_date:
                        order_overdue += rem
                    elif ref_date <= o['due_date'] <= month_end:
                        order_due_month += rem
                legacy_unbacked = max(zero, eff_bal - total_dated_rem)
            else:
                order_overdue = zero
                order_due_month = zero
                legacy_unbacked = eff_bal

            stored_overdue = max(zero, stored_ovd_raw)
            stored_due_month = max(zero, stored_due_m_raw)
            credit_delta = max(zero, Decimal(str(legacy_credit_deltas.get(aid, zero) or zero)))

            if legacy_unbacked > zero:
                if total_dated_rem > zero:
                    base_legacy_overdue = max(zero, stored_overdue - order_overdue)
                    base_legacy_due_month = max(zero, stored_due_month - order_due_month)
                else:
                    base_legacy_overdue = stored_overdue
                    base_legacy_due_month = stored_due_month

                if credit_delta > zero:
                    deduct_overdue = min(base_legacy_overdue, credit_delta)
                    base_legacy_overdue -= deduct_overdue
                    rem_delta = credit_delta - deduct_overdue
                    if rem_delta > zero:
                        base_legacy_due_month = max(zero, base_legacy_due_month - rem_delta)

                legacy_overdue = min(legacy_unbacked, base_legacy_overdue)
                legacy_due_month = min(max(zero, legacy_unbacked - legacy_overdue), base_legacy_due_month)
            else:
                legacy_overdue = zero
                legacy_due_month = zero

            final_overdue = min(eff_bal, order_overdue + legacy_overdue).quantize(Decimal('0.01'))
            final_due_month = min(max(zero, eff_bal - final_overdue), order_due_month + legacy_due_month).quantize(Decimal('0.01'))

            result[aid] = {
                'effective_balance': eff_bal,
                'overdue_balance': final_overdue,
                'due_this_month_balance': final_due_month,
            }
        return result

    @classmethod
    def sync_account_due_balances(cls, account: CustomerAccount, today=None, legacy_credit_delta=Decimal('0.00')):
        """
        Synchronizes `account.overdue_balance` and `account.due_this_month_balance` in-place
        using `compute_accounts_due_metrics`.
        """
        metrics = cls.compute_accounts_due_metrics(
            [account],
            today=today,
            legacy_credit_deltas={account.id: legacy_credit_delta} if legacy_credit_delta else None,
        ).get(account.id)
        if not metrics:
            return account
        new_overdue = metrics['overdue_balance']
        new_due_month = metrics['due_this_month_balance']
        update_fields = []
        if account.overdue_balance != new_overdue:
            account.overdue_balance = new_overdue
            update_fields.append('overdue_balance')
        if account.due_this_month_balance != new_due_month:
            account.due_this_month_balance = new_due_month
            update_fields.append('due_this_month_balance')
        if update_fields:
            update_fields.append('updated_at')
            account.save(update_fields=update_fields)
        return account

    @classmethod
    @transaction.atomic
    def zero_balance(cls, customer: Contact, user, reason_note: str = '', adjustment_date=None, request=None):
        """
        Zeros a customer's account balance via a non-cash accounting adjustment transaction.
        STRICT INVARIANTS:
        - Does NOT touch any Vault or create VaultTransaction / Collection records.
        - Does NOT modify any individual SalesOrder.payment_status.
        - Preserves full CustomerTransaction history and statements.
        - Writes SecurityAuditLog and emits notification on commit.
        """
        clean_reason = (reason_note or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى إدخال سبب تصفير الحساب للتوثيق المحاسبي.")

        account = CustomerAccount.get_or_create_for_customer(customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
        previous_balance = account.current_balance or Decimal('0.00')
        if previous_balance == Decimal('0.00'):
            raise ValidationError("رصيد حساب العميل صفر بالفعل ولا يحتاج إلى تصفير.")

        tx_date = adjustment_date or timezone.now().date()
        if previous_balance > Decimal('0.00'):
            tx_type = 'credit'
            debit_amt = Decimal('0.00')
            credit_amt = previous_balance
        else:
            tx_type = 'debit'
            debit_amt = abs(previous_balance)
            credit_amt = Decimal('0.00')

        tx = CustomerTransaction.objects.create(
            account=account,
            transaction_type=tx_type,
            reason='adjustment',
            transaction_date=tx_date,
            debit=debit_amt,
            credit=credit_amt,
            running_balance=Decimal('0.00'),
            description=f"تصفير رصيد الحساب (تسوية غير نقدية) - {clean_reason}"[:255],
            created_by=user,
        )

        account.current_balance = Decimal('0.00')
        account.overdue_balance = Decimal('0.00')
        account.due_this_month_balance = Decimal('0.00')
        account.last_transaction_date = tx_date
        account.save(update_fields=['current_balance', 'overdue_balance', 'due_this_month_balance', 'last_transaction_date', 'updated_at'])

        from accounts.services import AuditLogService
        AuditLogService.log(
            action='update',
            action_type='CUSTOMER_BALANCE_ZEROED',
            module='sales',
            actor=user,
            record_id=account.id,
            record_name=f"حساب العميل: {customer.name}",
            description=(
                f"تصفير رصيد حساب العميل {customer.name} من {previous_balance:,.2f} {_curr()} إلى 0.00 {_curr()} "
                f"(قيد تسوية #{tx.serial} - بدون تأثير على الخزن) - السبب: {clean_reason}"
            ),
            previous_values={'current_balance': str(previous_balance)},
            new_values={'current_balance': '0.00', 'transaction_serial': tx.serial, 'reason': clean_reason},
            reason=clean_reason,
            request=request,
        )

        try:
            from notifications.services import NotificationService
            from django.urls import reverse
            NotificationService.emit(
                event_code='sales.customer_balance_zeroed',
                target_obj=account,
                actor=user,
                title=f"تصفير رصيد حساب العميل {customer.name}",
                body=f"تم تصفير الرصيد من {previous_balance:,.2f} {_curr()} إلى 0.00 {_curr()} (تسوية غير نقدية) - {clean_reason}",
                action_url=f"{reverse('customer_transactions_list')}?customer_id={customer.id}",
                dedupe_key=f"sales.customer_balance_zeroed:{tx.serial}",
            )
        except Exception:
            pass

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_customer_settlement(tx, user)

        return tx, previous_balance

    @classmethod
    @transaction.atomic
    def record_settlement(
        cls,
        customer: Contact,
        amount: Decimal,
        direction: str,
        user,
        reason_note: str,
        settlement_date=None,
        reference: str = '',
        request=None,
    ):
        """
        Records a non-cash customer account settlement / adjustment.
        STRICT INVARIANTS:
        - Affects CustomerAccount.current_balance ONLY via CustomerTransaction(reason='settlement').
        - direction='credit' reduces customer debt (current_balance -= amount).
        - direction='debit' increases customer debt (current_balance += amount).
        - Strictly ZERO Vault / VaultTransaction / Collection / Inventory impact.
        - Never modifies SalesOrder.payment_status or original orders/collections.
        - Writes SecurityAuditLog.
        """
        amount = Decimal(str(amount or '0.00')).quantize(Decimal('0.01'))
        if amount <= Decimal('0.00'):
            raise ValidationError("مبلغ التسوية يجب أن يكون أكبر من الصفر.")

        if direction not in ('credit', 'debit'):
            raise ValidationError("نوع التسوية يجب أن يكون دائن (تخفيض رصيد) أو مدين (زيادة رصيد).")

        clean_reason = (reason_note or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى إدخال سبب التسوية للتوثيق المحاسبي.")

        clean_ref = (reference or '').strip()
        account = CustomerAccount.get_or_create_for_customer(customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
        previous_balance = account.current_balance or Decimal('0.00')

        if direction == 'credit':
            debit_amt = Decimal('0.00')
            credit_amt = amount
            new_balance = previous_balance - amount
        else:
            debit_amt = amount
            credit_amt = Decimal('0.00')
            new_balance = previous_balance + amount

        tx_date = settlement_date or timezone.now().date()
        ref_part = f" [مرجع: {clean_ref}]" if clean_ref else ""
        desc = f"تسوية حساب عميل (غير نقدية){ref_part} - {clean_reason}"[:255]

        tx = CustomerTransaction.objects.create(
            account=account,
            transaction_type=direction,
            reason='settlement',
            transaction_date=tx_date,
            debit=debit_amt,
            credit=credit_amt,
            running_balance=new_balance,
            description=desc,
            created_by=user,
        )

        account.current_balance = new_balance
        account.last_transaction_date = tx_date
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        cls.sync_account_due_balances(
            account,
            legacy_credit_delta=amount if direction == 'credit' else Decimal('0.00'),
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action='create',
            action_type='CUSTOMER_SETTLEMENT_CREATED',
            module='sales',
            actor=user,
            record_id=tx.id,
            record_name=f"تسوية حساب عميل #{tx.serial} ({customer.name})",
            description=(
                f"تسجيل تسوية حساب غير نقدية للعميل {customer.name} ({'دائن / تخفيض' if direction == 'credit' else 'مدين / زيادة'}) "
                f"بمبلغ {amount:,.2f} {_curr()} — الرصيد من {previous_balance:,.2f} إلى {new_balance:,.2f} {_curr()} (بدون تأثير على الخزن) - {clean_reason}"
            ),
            previous_values={'current_balance': str(previous_balance)},
            new_values={
                'current_balance': str(new_balance),
                'transaction_serial': tx.serial,
                'direction': direction,
                'amount': str(amount),
                'reference': clean_ref,
                'reason': clean_reason,
            },
            reason=clean_reason,
            request=request,
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_customer_settlement(tx, user)

        return tx, previous_balance

    @classmethod
    @transaction.atomic
    def reverse_settlement(cls, tx_id, user, reason_note: str = '', request=None):
        """
        Reverses a non-cash customer settlement/adjustment transaction by posting an exact opposing entry.
        ZERO vault impact. Prevents double reversal.
        """
        tx = CustomerTransaction.objects.select_for_update().select_related('account__customer').get(pk=tx_id)
        if tx.reason not in ('settlement', 'adjustment'):
            raise ValidationError("يمكن عكس قيود التسويات والتعديلات الحسابية فقط.")
        if tx.is_reversed:
            raise ValidationError(f"قيد التسوية #{tx.serial} معكوس بالفعل.")

        account = CustomerAccount.objects.select_for_update().get(pk=tx.account_id)
        previous_balance = account.current_balance or Decimal('0.00')
        amount = tx.credit if tx.transaction_type == 'credit' else tx.debit
        opp_type = 'debit' if tx.transaction_type == 'credit' else 'credit'
        if opp_type == 'debit':
            debit_amt, credit_amt = amount, Decimal('0.00')
            new_balance = previous_balance + amount
        else:
            debit_amt, credit_amt = Decimal('0.00'), amount
            new_balance = previous_balance - amount

        clean_reason = (reason_note or '').strip() or 'عكس قيد تسوية'
        tx_date = timezone.now().date()
        rev_tx = CustomerTransaction.objects.create(
            account=account,
            transaction_type=opp_type,
            reason='settlement',
            transaction_date=tx_date,
            debit=debit_amt,
            credit=credit_amt,
            running_balance=new_balance,
            description=f"عكس تسوية #{tx.serial} - {clean_reason}"[:255],
            created_by=user,
        )

        tx.is_reversed = True
        tx.reversal_transaction = rev_tx
        tx.save(update_fields=['is_reversed', 'reversal_transaction'])

        account.current_balance = new_balance
        account.last_transaction_date = tx_date
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        cls.sync_account_due_balances(
            account,
            legacy_credit_delta=amount if opp_type == 'credit' else Decimal('0.00'),
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action='update',
            action_type='CUSTOMER_SETTLEMENT_REVERSED',
            module='sales',
            actor=user,
            record_id=tx.id,
            record_name=f"عكس تسوية عميل #{tx.serial}",
            description=(
                f"عكس تسوية حساب العميل {account.customer.name} #{tx.serial} بمبلغ {amount:,.2f} {_curr()} "
                f"(قيد العكس #{rev_tx.serial} — بدون تأثير على الخزن)"
            ),
            previous_values={'current_balance': str(previous_balance), 'is_reversed': False},
            new_values={'current_balance': str(new_balance), 'is_reversed': True, 'reversal_serial': rev_tx.serial},
            reason=clean_reason,
            request=request,
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('customertransaction', tx.pk, user, reason=clean_reason)

        return rev_tx


def has_historical_sales_activity(customer) -> bool:
    """Returns True if `customer` has any non-cancelled SalesOrder, non-zero CustomerAccount balance, or CustomerTransaction."""
    if not customer or not getattr(customer, 'pk', None):
        return False
    return (
        SalesOrder.objects.filter(customer_id=customer.pk).exclude(status='cancelled').exists()
        or CustomerAccount.objects.filter(customer_id=customer.pk).exclude(current_balance=Decimal('0.00')).exists()
        or CustomerTransaction.objects.filter(account__customer_id=customer.pk).exists()
    )


def validate_sales_customer_eligibility(customer, *, allow_existing_customer_id=None, allow_historical_lead=False, sales_order=None):
    """
    Enforces Customer-only eligibility across Sales workflows while preserving
    legitimate historical Lead workflows:
    - Always requires `customer` with `is_customer=True` and `status != 'inactive'`.
    - New Sales Orders strictly require `status == 'customer'`.
    - Editing an existing Sales Order allows keeping its current `lead` customer
      (`customer.pk == allow_existing_customer_id`), while rejecting switching to
      any other `lead` or `inactive` contact.
    - Collections (`allow_historical_lead=True`) allow `status == 'customer'`,
      and allow `status == 'lead'` when settling a linked `sales_order` or an
      existing historical order/account balance/ledger.
    """
    if not customer or not getattr(customer, 'is_customer', False):
        raise ValidationError("جهة الاتصال المحددة غير مصنفة كعميل.")
    if customer.status == 'inactive':
        raise ValidationError("لا يمكن إجراء عمليات بيع أو تحصيل لعميل غير نشط.")
    if customer.status == 'customer':
        return
    if allow_existing_customer_id is not None and customer.pk == allow_existing_customer_id:
        return
    if allow_historical_lead and customer.status == 'lead':
        if sales_order is not None and sales_order.customer_id == customer.pk:
            return
        if has_historical_sales_activity(customer):
            return
    raise ValidationError("يمكن اختيار العملاء المعتمدين فقط (حالة: عميل). لا يمكن اختيار عميل محتمل (Lead) لهذه العملية.")


class SalesOrderService:

    @classmethod
    def _check_customer_credit_limit(cls, customer, order_delta: Decimal, sales_settings=None):
        """
        Enforces `SalesSettings.enforce_customer_credit_limit` ('off' | 'warn' | 'block')
        against the customer's locked `CustomerAccount` balance + `order_delta`.
        Returns an optional warning string in 'warn' mode, or raises ValidationError in 'block' mode.
        """
        from master_data.models import SalesSettings
        cfg = sales_settings or SalesSettings.get_settings()
        mode = str(getattr(cfg, 'enforce_customer_credit_limit', 'off') or 'off').strip().lower()
        if mode not in ('warn', 'block'):
            return None
        delta = Decimal(str(order_delta or 0)).quantize(Decimal('0.01'))
        if delta <= Decimal('0.00'):
            return None

        acc = CustomerAccount.get_or_create_for_customer(customer)
        acc = CustomerAccount.objects.select_for_update().get(pk=acc.pk)
        credit_limit = Decimal(str(acc.credit_limit or 0))
        if credit_limit <= Decimal('0.00'):
            credit_limit = Decimal(str(getattr(customer, 'credit_limit', 0) or 0))
        if credit_limit <= Decimal('0.00'):
            return None

        current_bal = Decimal(str(acc.current_balance or 0))
        projected = (current_bal + delta).quantize(Decimal('0.01'))
        if projected <= credit_limit:
            return None

        msg = (
            f"تجاوز الحد الائتماني للعميل '{customer.name}': "
            f"الرصيد الحالي {current_bal:,.2f} {_curr()} + قيمة الأمر {delta:,.2f} {_curr()} "
            f"= {projected:,.2f} {_curr()} يتجاوز الحد المعتمد ({credit_limit:,.2f} {_curr()})."
        )
        if mode == 'block':
            raise ValidationError(msg)
        return msg

    @classmethod
    @transaction.atomic
    def create_order(cls, customer, source_warehouse, order_date, items_data, user, delivery_address=None, delivery_date=None, due_date=None, custom_discount_percentage=Decimal('0.00'), shipping_fees=Decimal('0.00'), notes='', validate_stock=True, custom_discount_amount=None, custom_discount_mode='percentage'):
        """
        Creates a new SalesOrder with line items, stock validation, and discount/grand_total computation.
        """
        validate_sales_customer_eligibility(customer)
        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في أمر البيع.")

        # Ensure customer account exists
        CustomerAccount.get_or_create_for_customer(customer)

        # Resolve and validate source warehouse
        from accounts.services import is_representative, get_representative_warehouse
        from accounts.permissions import can_user_access_object
        rep_wh = get_representative_warehouse(user) if is_representative(user) else None
        if rep_wh and source_warehouse and source_warehouse.pk != rep_wh.pk and not (user.is_superuser or getattr(user, 'is_super_admin', False)):
            raise ValidationError(f"غير مصرح للمندوب بإجراء مبيعات من مخزن آخر ({source_warehouse.name}). يجب استخدام مخزن العهدة الخاص بك ({rep_wh.name}).")
        if not source_warehouse:
            if rep_wh:
                source_warehouse = rep_wh
            else:
                raise ValidationError("يرجى تحديد المخزن.")
        elif not can_user_access_object(user, source_warehouse, 'operate'):
            raise ValidationError(f"غير مصرح للمندوب بإجراء مبيعات من مخزن آخر ({source_warehouse.name}).")

        if not source_warehouse.is_active:
            raise ValidationError(f"مخزن الصرف المحدد ({source_warehouse.name}) غير نشط حالياً.")

        disc_mode = 'amount' if str(custom_discount_mode or '').strip().lower() == 'amount' else 'percentage'
        custom_disc_pct = Decimal(str(custom_discount_percentage or '0.00'))
        custom_disc_amt = Decimal(str(custom_discount_amount or '0.00')) if custom_discount_amount is not None else Decimal('0.00')
        if disc_mode == 'amount':
            if custom_disc_amt < Decimal('0.00'):
                raise ValidationError("قيمة الخصم الإضافي على أمر البيع يجب أن تكون قيمة موجبة أو صفر.")
            custom_disc_pct = Decimal('0.00')
        else:
            if custom_disc_pct < Decimal('0.00') or custom_disc_pct > Decimal('100.00'):
                raise ValidationError("نسبة الخصم الإضافي على أمر البيع يجب أن تكون بين 0% و 100%.")
            custom_disc_amt = Decimal('0.00')

        shipping = Decimal(str(shipping_fees or '0.00'))
        if shipping < Decimal('0.00'):
            raise ValidationError("مصاريف الشحن / التوصيل يجب أن تكون قيمة موجبة أو صفر.")

        # Pre-validate line items values and aggregated stock availability (prevents duplicate-line oversell)
        qty_by_product = {}
        prod_map = {}
        est_after_items_disc = Decimal('0.00')
        for item in items_data:
            product = item['product']
            qty = parse_positive_integer_quantity(item.get('quantity'), item_label=product.name)
            price = Decimal(str(item.get('unit_price', 0)))
            disc = Decimal(str(item.get('discount_percentage', 0)))

            if price < Decimal('0.00'):
                raise ValidationError(f"سعر البيع للصنف '{product.name}' لا يمكن أن يكون سالباً.")
            if disc < Decimal('0.00') or disc > Decimal('100.00'):
                raise ValidationError(f"نسبة الخصم للصنف '{product.name}' يجب أن تكون بين 0% و 100%.")

            line_sub = (qty * price).quantize(Decimal('0.01'))
            line_disc = (line_sub * (disc / Decimal('100.0'))).quantize(Decimal('0.01')) if disc > Decimal('0.00') else Decimal('0.00')
            est_after_items_disc += max(Decimal('0.00'), line_sub - line_disc)

            qty_by_product[product.id] = qty_by_product.get(product.id, Decimal('0.00')) + qty
            prod_map[product.id] = product

        if disc_mode == 'amount' and custom_disc_amt > est_after_items_disc:
            raise ValidationError(
                f"قيمة الخصم الإضافي ({custom_disc_amt:,.2f} {_curr()}) لا يمكن أن تتجاوز صافي قيمة الأصناف ({est_after_items_disc:,.2f} {_curr()})."
            )

        if validate_stock:
            for prod_id in sorted(qty_by_product.keys()):
                product = prod_map[prod_id]
                total_qty = qty_by_product[prod_id]
                stock, _ = InventoryStock.objects.select_for_update().get_or_create(
                    warehouse=source_warehouse,
                    product=product,
                    defaults={'qty_on_hand': Decimal('0.00'), 'qty_reserved': Decimal('0.00'), 'product_cost': product.default_purchase_cost}
                )
                qty_avail = stock.qty_available
                if qty_avail < total_qty:
                    raise ValidationError(
                        f"الرصيد المتاح من الصنف '{product.name}' في {source_warehouse.name} ({qty_avail:,.0f}) غير كافٍ للكمية المطلوبة ({total_qty:,.0f})."
                    )

        from master_data.models import SalesSettings
        from accounts.permissions import has_perm_or_admin
        sales_settings = SalesSettings.get_settings()
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        is_approver = is_super or has_perm_or_admin(user, 'sales:orders/approve')
        require_mgr = bool(getattr(sales_settings, 'require_manager_approval', False))
        apply_stock_sub = bool(getattr(sales_settings, 'apply_stock_on_submission', False))
        apply_fin_sub = bool(getattr(sales_settings, 'apply_financial_on_submission', False))
        needs_approval = require_mgr and not is_approver

        policy_snapshot = {
            'require_manager_approval': require_mgr,
            'apply_stock_on_submission': apply_stock_sub,
            'apply_financial_on_submission': apply_fin_sub,
        }

        order = SalesOrder(
            customer=customer,
            source_warehouse=source_warehouse,
            delivery_address=delivery_address,
            order_date=_coerce_local_date(order_date),
            delivery_date=delivery_date,
            due_date=due_date,
            custom_discount_percentage=custom_disc_pct,
            custom_discount_amount=custom_disc_amt,
            shipping_fees=shipping,
            status='pending' if needs_approval else 'invoiced',
            approved_by=None if needs_approval else user,
            approved_at=None if needs_approval else timezone.now(),
            posting_policy_snapshot=policy_snapshot,
            notes=notes,
            created_by=user
        )
        order.save()

        for item in items_data:
            product = item['product']
            qty = Decimal(str(item['quantity']))
            price = Decimal(str(item['unit_price']))
            disc = Decimal(str(item.get('discount_percentage', 0)))
            tax_pct = Decimal(str(item.get('tax_percentage', 0)))
            if tax_pct < Decimal('0.00') or tax_pct > Decimal('100.00'):
                raise ValidationError(f"نسبة الضريبة للصنف '{product.name}' يجب أن تكون بين 0% و 100%.")

            SalesOrderItem.objects.create(
                order=order,
                product=product,
                quantity=qty,
                unit_price=price,
                discount_percentage=disc,
                tax_percentage=tax_pct,
            )

        order.recalculate_totals(prefer_amount=(disc_mode == 'amount'))

        credit_warning = cls._check_customer_credit_limit(customer, order.grand_total, sales_settings=sales_settings)
        if credit_warning:
            order._credit_limit_warning = credit_warning

        if not needs_approval:
            cls._post_order_stock_and_ledger(order, user)
        else:
            if apply_stock_sub:
                cls._post_stock(order, user)
            if apply_fin_sub:
                cls._post_financials(order, user)

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='sales_order',
            sales_order=order,
            action='submitted',
            actor=user,
            status_before='',
            status_after=order.status,
            reason=notes or ('إنشاء أمر بيع بانتظار اعتماد الإدارة' if needs_approval else 'إنشاء وتنفيذ أمر البيع تلقائياً')
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_ORDER_CREATED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order.order_number}",
            description=f"إنشاء وتنفيذ أمر بيع رقم {order.order_number} للعميل {customer.name} بقيمة {order.grand_total}",
            new_values={
                'order_number': order.order_number,
                'customer': customer.name,
                'subtotal': str(order.subtotal),
                'items_discount_total': str(order.items_discount_total),
                'custom_discount_percentage': str(order.custom_discount_percentage),
                'shipping_fees': str(order.shipping_fees),
                'grand_total': str(order.grand_total),
                'status': order.status,
                'items_count': len(items_data),
                'due_date': str(order.due_date) if order.due_date else None,
            }
        )

        return order

    @classmethod
    @transaction.atomic
    def update_order(
        cls,
        order,
        customer,
        source_warehouse,
        order_date,
        items_data,
        user,
        delivery_address=None,
        delivery_date=None,
        due_date=None,
        custom_discount_percentage=Decimal('0.00'),
        shipping_fees=Decimal('0.00'),
        notes='',
        validate_stock=True,
        custom_discount_amount=None,
        custom_discount_mode='percentage',
    ):
        """
        Updates a sales order in ANY non-cancelled status with:
        - Order-aware net-delta stock & reservation reconciliation (canonical locking)
        - Net-delta customer ledger reconciliation (zero duplicate invoice transactions)
        - Item ID preservation & returnable-qty protection
        - Linked collection protection (customer immutable; collectible total >= total_paid)
        - Structured ApprovalAuditLog & SecurityAuditLog diff recording
        """
        order = SalesOrder.objects.select_for_update().get(pk=order.pk)

        if order.status == 'cancelled':
            raise ValidationError("لا يمكن تعديل أمر بيع ملغى.")

        validate_sales_customer_eligibility(customer, allow_existing_customer_id=order.customer_id)

        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في أمر البيع.")

        # Resolve and validate source warehouse
        from accounts.services import is_representative, get_representative_warehouse
        from accounts.permissions import can_user_access_object
        from inventory.services import InventoryMemoService

        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        rep_wh = get_representative_warehouse(user) if is_representative(user) else None
        if rep_wh and source_warehouse and source_warehouse.pk != rep_wh.pk and not is_super:
            raise ValidationError(
                f"غير مصرح للمندوب بإجراء مبيعات من مخزن آخر ({source_warehouse.name}). يجب استخدام مخزن العهدة الخاص بك ({rep_wh.name})."
            )
        if not source_warehouse:
            if rep_wh:
                source_warehouse = rep_wh
            else:
                raise ValidationError("يرجى تحديد المخزن.")
        elif not can_user_access_object(user, source_warehouse, 'operate'):
            raise ValidationError(f"غير مصرح لك بإجراء مبيعات من المخزن ({source_warehouse.name}).")

        if not source_warehouse.is_active:
            raise ValidationError(f"مخزن الصرف المحدد ({source_warehouse.name}) غير نشط حالياً.")

        disc_mode = 'amount' if str(custom_discount_mode or '').strip().lower() == 'amount' else 'percentage'
        custom_disc_pct = Decimal(str(custom_discount_percentage or '0.00'))
        custom_disc_amt = Decimal(str(custom_discount_amount or '0.00')) if custom_discount_amount is not None else Decimal('0.00')
        if disc_mode == 'amount':
            if custom_disc_amt < Decimal('0.00'):
                raise ValidationError("قيمة الخصم الإضافي على أمر البيع يجب أن تكون قيمة موجبة أو صفر.")
            custom_disc_pct = Decimal('0.00')
        else:
            if custom_disc_pct < Decimal('0.00') or custom_disc_pct > Decimal('100.00'):
                raise ValidationError("نسبة الخصم الإضافي على أمر البيع يجب أن تكون بين 0% و 100%.")
            custom_disc_amt = Decimal('0.00')

        shipping = Decimal(str(shipping_fees or '0.00'))
        if shipping < Decimal('0.00'):
            raise ValidationError("مصاريف الشحن / التوصيل يجب أن تكون قيمة موجبة أو صفر.")

        # Decision 1: Linked collections / returns guards
        active_collections_qs = order.collections.all()
        if hasattr(Collection, 'is_reversed'):
            active_collections_qs = active_collections_qs.filter(is_reversed=False)
        has_collections = active_collections_qs.exists()
        active_returns_qs = order.return_orders.exclude(status__in=['cancelled', 'rejected'])
        has_returns = active_returns_qs.exists()

        if (has_collections or has_returns) and customer.pk != order.customer_id:
            raise ValidationError("لا يمكن تغيير العميل لأمر بيع مرتبط بتحصيلات أو مرتجعات مسجلة.")

        # Pre-validate & normalize line items and aggregate quantities per product
        normalized_items = []
        new_qty_by_prod = {}
        product_map = {}
        est_after_items_disc = Decimal('0.00')
        for item in items_data:
            product = item['product']
            qty = parse_positive_integer_quantity(item.get('quantity'), item_label=product.name)
            price = Decimal(str(item.get('unit_price', 0)))
            disc = Decimal(str(item.get('discount_percentage', 0)))
            tax_pct = Decimal(str(item.get('tax_percentage', 0)))

            if price < Decimal('0.00'):
                raise ValidationError(f"سعر البيع للصنف '{product.name}' لا يمكن أن يكون سالباً.")
            if disc < Decimal('0.00') or disc > Decimal('100.00'):
                raise ValidationError(f"نسبة الخصم للصنف '{product.name}' يجب أن تكون بين 0% و 100%.")
            if tax_pct < Decimal('0.00') or tax_pct > Decimal('100.00'):
                raise ValidationError(f"نسبة الضريبة للصنف '{product.name}' يجب أن تكون بين 0% و 100%.")

            line_sub = (qty * price).quantize(Decimal('0.01'))
            line_disc = (line_sub * (disc / Decimal('100.0'))).quantize(Decimal('0.01')) if disc > Decimal('0.00') else Decimal('0.00')
            est_after_items_disc += max(Decimal('0.00'), line_sub - line_disc)

            product_map[product.id] = product
            new_qty_by_prod[product.id] = new_qty_by_prod.get(product.id, Decimal('0.00')) + qty
            normalized_items.append({
                'product': product,
                'quantity': qty,
                'unit_price': price,
                'discount_percentage': disc,
                'tax_percentage': tax_pct,
            })

        if disc_mode == 'amount' and custom_disc_amt > est_after_items_disc:
            raise ValidationError(
                f"قيمة الخصم الإضافي ({custom_disc_amt:,.2f} {_curr()}) لا يمكن أن تتجاوز صافي قيمة الأصناف ({est_after_items_disc:,.2f} {_curr()})."
            )

        # Check already-returned quantities per product (cannot reduce below returned qty)
        if has_returns:
            returned_by_prod = {}
            for ri in SalesReturnOrderItem.objects.filter(
                order__in=active_returns_qs
            ).select_related('product'):
                returned_by_prod[ri.product_id] = returned_by_prod.get(ri.product_id, Decimal('0.00')) + ri.quantity
                product_map.setdefault(ri.product_id, ri.product)
            for pid, ret_qty in returned_by_prod.items():
                if new_qty_by_prod.get(pid, Decimal('0.00')) < ret_qty:
                    raise ValidationError(
                        f"لا يمكن تقليل كمية الصنف '{product_map[pid].name}' إلى أقل من الكمية المرتجعة بالفعل ({ret_qty:,.0f})."
                    )

        old_items = list(order.items.select_related('product'))
        old_qty_by_prod = {}
        old_price_by_prod = {}
        old_disc_by_prod = {}
        for oi in old_items:
            product_map.setdefault(oi.product_id, oi.product)
            old_qty_by_prod[oi.product_id] = old_qty_by_prod.get(oi.product_id, Decimal('0.00')) + oi.quantity
            old_price_by_prod[oi.product_id] = oi.unit_price
            old_disc_by_prod[oi.product_id] = oi.discount_percentage

        old_wh = order.source_warehouse
        old_customer = order.customer
        old_order_date = _coerce_local_date(order.order_date) if order.order_date else None
        old_grand_total = order.grand_total
        old_tax_amount = order.tax_amount
        old_custom_disc = order.custom_discount_percentage
        old_shipping = order.shipping_fees
        old_notes = order.notes or ''
        was_stocked = bool(order.stock_posted or order.memo_id) or order.status in ('delivered', 'invoiced')
        was_reserved = (order.status == 'preparing' and not was_stocked)
        was_invoiced = bool(order.financial_posted) or (order.status == 'invoiced') or (find_existing_sales_order_transaction(order) is not None)

        # Compute deterministic net stock deltas & lock all affected (warehouse_id, product_id) rows
        stock_pairs = set()
        for pid in new_qty_by_prod.keys():
            stock_pairs.add((source_warehouse.id, pid))
        if (was_stocked or was_reserved) and old_wh:
            for pid in old_qty_by_prod.keys():
                stock_pairs.add((old_wh.id, pid))
        stocks_map = InventoryMemoService.lock_stocks_canonical(stock_pairs, product_map=product_map)

        # Compute net stock deltas for stocked orders (or reservation deltas for preparing orders)
        # Positive delta = stock returning to warehouse; Negative delta = additional stock needed
        net_stock_deltas = {}
        if was_stocked and old_wh:
            for pid, q in old_qty_by_prod.items():
                net_stock_deltas[(old_wh.id, pid)] = net_stock_deltas.get((old_wh.id, pid), Decimal('0.00')) + q
            for pid, q in new_qty_by_prod.items():
                net_stock_deltas[(source_warehouse.id, pid)] = net_stock_deltas.get((source_warehouse.id, pid), Decimal('0.00')) - q
        elif was_reserved and old_wh:
            for pid, q in old_qty_by_prod.items():
                net_stock_deltas[(old_wh.id, pid)] = net_stock_deltas.get((old_wh.id, pid), Decimal('0.00')) + q
            for pid, q in new_qty_by_prod.items():
                net_stock_deltas[(source_warehouse.id, pid)] = net_stock_deltas.get((source_warehouse.id, pid), Decimal('0.00')) - q

        # Authoritative order-aware stock validation
        if validate_stock or was_stocked or was_reserved:
            if was_stocked or was_reserved:
                for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
                    if delta < Decimal('0.00'):
                        needed_additional = abs(delta)
                        st = stocks_map[(wh_id, pid)]
                        if st.qty_available < needed_additional:
                            own_qty = old_qty_by_prod.get(pid, Decimal('0.00')) if (old_wh and wh_id == old_wh.id) else Decimal('0.00')
                            eff_avail = st.qty_available + own_qty
                            req_total = new_qty_by_prod.get(pid, needed_additional)
                            raise ValidationError(
                                f"الرصيد المتاح من الصنف '{product_map[pid].name}' في {source_warehouse.name} "
                                f"({eff_avail:,.0f}) غير كافٍ للكمية المطلوبة ({req_total:,.0f})."
                            )
            else:
                for pid, total_qty in sorted(new_qty_by_prod.items()):
                    st = stocks_map[(source_warehouse.id, pid)]
                    if st.qty_available < total_qty:
                        raise ValidationError(
                            f"الرصيد المتاح من الصنف '{product_map[pid].name}' في {source_warehouse.name} "
                            f"({st.qty_available:,.0f}) غير كافٍ للكمية المطلوبة ({total_qty:,.0f})."
                        )

        previous_values = {
            'customer': old_customer.name if old_customer else '',
            'source_warehouse': old_wh.name if old_wh else '',
            'subtotal': str(order.subtotal),
            'items_discount_total': str(order.items_discount_total),
            'custom_discount_percentage': str(old_custom_disc),
            'shipping_fees': str(old_shipping),
            'tax_amount': str(old_tax_amount),
            'grand_total': str(old_grand_total),
            'due_date': str(order.due_date) if order.due_date else None,
            'notes': old_notes,
            'items_count': len(old_items),
        }

        order.customer = customer
        order.source_warehouse = source_warehouse
        order.order_date = _coerce_local_date(order_date) if order_date else order.order_date
        order.delivery_date = delivery_date
        order.due_date = due_date
        if delivery_address is not None:
            order.delivery_address = delivery_address
        order.custom_discount_percentage = custom_disc_pct
        order.custom_discount_amount = custom_disc_amt
        order.shipping_fees = shipping
        order.notes = notes
        order.save(update_fields=[
            'customer', 'source_warehouse', 'order_date', 'delivery_date',
            'due_date', 'delivery_address', 'custom_discount_percentage',
            'custom_discount_amount', 'shipping_fees', 'notes', 'updated_at'
        ])

        # Preserve existing SalesOrderItem IDs by product where possible (protects return FKs)
        existing_by_prod = {}
        for oi in old_items:
            existing_by_prod.setdefault(oi.product_id, []).append(oi)

        kept_item_ids = []
        for item in normalized_items:
            pid = item['product'].id
            reuse_list = existing_by_prod.get(pid)
            if reuse_list:
                obj = reuse_list.pop(0)
                obj.quantity = item['quantity']
                obj.unit_price = item['unit_price']
                obj.discount_percentage = item['discount_percentage']
                obj.discount_amount = Decimal('0.00')
                obj.tax_percentage = item['tax_percentage']
                obj.save()
                kept_item_ids.append(obj.id)
            else:
                obj = SalesOrderItem.objects.create(
                    order=order,
                    product=item['product'],
                    quantity=item['quantity'],
                    unit_price=item['unit_price'],
                    discount_percentage=item['discount_percentage'],
                    tax_percentage=item['tax_percentage'],
                )
                kept_item_ids.append(obj.id)
        order.items.exclude(id__in=kept_item_ids).delete()

        order.recalculate_totals(prefer_amount=(disc_mode == 'amount'))

        credit_delta = (
            (order.grand_total - old_grand_total)
            if (was_invoiced and old_customer.id == customer.id)
            else order.grand_total
        )
        credit_warning = cls._check_customer_credit_limit(customer, credit_delta)
        if credit_warning:
            order._credit_limit_warning = credit_warning

        # Decision 1: Validate new collectible total >= already collected amount
        if has_collections:
            total_paid = active_collections_qs.aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
            total_returned = active_returns_qs.filter(
                status__in=['settled', 'delivered', 'approved']
            ).aggregate(s=Sum('grand_total'))['s'] or Decimal('0.00')
            net_collectible = max(Decimal('0.00'), order.grand_total - total_returned)
            if net_collectible < total_paid:
                raise ValidationError(
                    f"لا يمكن تقليل صافي قيمة الطلب ({net_collectible:,.2f} {_curr()} بعد المرتجعات) "
                    f"عن إجمالي التحصيلات المسجلة عليه بالفعل ({total_paid:,.2f} {_curr()})."
                )

        # Apply net-delta stock / reservation reconciliation
        if was_stocked and old_wh:
            from inventory.services import InventoryLotService

            # 1. Restore previously deducted FEFO lot slices from existing memo before rebuilding
            if order.memo:
                old_memo_by_prod = {}
                for mi in order.memo.items.all():
                    old_memo_by_prod.setdefault(mi.product_id, []).append(mi)
                for pid, mi_list in sorted(old_memo_by_prod.items()):
                    old_st = stocks_map.get((old_wh.id, pid))
                    if old_st is None:
                        old_st = InventoryStock.objects.select_for_update().filter(
                            warehouse_id=old_wh.id, product_id=pid
                        ).first()
                    if old_st is not None:
                        InventoryLotService.restore_fefo_lots(old_st, mi_list)

            # 2. Apply net-delta qty_on_hand changes (WAC untouched)
            delta_cogs = Decimal('0.00')
            for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
                if delta == Decimal('0.00'):
                    continue
                st = stocks_map[(wh_id, pid)]
                unit_wac = st.product_cost if (st.product_cost and st.product_cost > 0) else st.product.default_purchase_cost
                delta_cogs += (-delta) * (unit_wac or Decimal('0.00'))
                st.qty_on_hand = max(Decimal('0.00'), st.qty_on_hand + delta)
                st.save(update_fields=['qty_on_hand', 'updated_at'])

            # 3. Re-allocate FEFO lots for updated order quantities on target source_warehouse
            new_items_list = list(order.items.select_related('product'))
            new_agg_qty = {}
            new_prod_map = {}
            for itm in new_items_list:
                new_prod_map[itm.product_id] = itm.product
                new_agg_qty[itm.product_id] = new_agg_qty.get(itm.product_id, Decimal('0.00')) + itm.quantity

            new_lot_slices_by_prod = {}
            for pid, req_q in sorted(new_agg_qty.items()):
                st = stocks_map[(source_warehouse.id, pid)]
                new_lot_slices_by_prod[pid] = InventoryLotService.allocate_fefo_lots(st, req_q)

            if old_order_date != order.order_date:
                from accounting.erp_integration import ERPAccountingBridge
                total_new_cogs = Decimal('0.00')
                for itm in new_items_list:
                    st = stocks_map[(source_warehouse.id, itm.product_id)]
                    u_wac = st.product_cost if (st.product_cost and st.product_cost > 0) else itm.product.default_purchase_cost
                    total_new_cogs += itm.quantity * (u_wac or Decimal('0.00'))
                ERPAccountingBridge.reverse_journals_by_event_prefix(
                    'salesorder', order.pk, 'so:cogs:', user,
                    reason=f"تحديث تاريخ أمر بيع {order.order_number} من {old_order_date} إلى {order.order_date}",
                )
                ERPAccountingBridge.on_sales_order_stock_posted(order, total_new_cogs, user)
            elif delta_cogs != Decimal('0.00'):
                from accounting.erp_integration import ERPAccountingBridge
                ERPAccountingBridge.on_sales_order_stock_delta(order, delta_cogs, user)

            if order.memo:
                order.memo.warehouse = source_warehouse
                order.memo.statement = f"صرف أمر بيع رقم {order.order_number} للعميل {customer.name}"
                order.memo.save(update_fields=['warehouse', 'statement'])
                order.memo.items.all().delete()
                for pid, slices in sorted(new_lot_slices_by_prod.items()):
                    prod_obj = new_prod_map[pid]
                    st = stocks_map[(source_warehouse.id, pid)]
                    u_wac = (st.product_cost if (st.product_cost and st.product_cost > 0) else prod_obj.default_purchase_cost) or Decimal('0.00')
                    for sl in slices:
                        InventoryMemoItem.objects.create(
                            memo=order.memo,
                            product=prod_obj,
                            quantity=sl['quantity'],
                            unit_cost=u_wac,
                            batch_number=sl['batch_number'],
                            expiry_date=sl['expiry_date'],
                        )
        elif was_reserved and old_wh:
            for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
                if delta == Decimal('0.00'):
                    continue
                st = stocks_map[(wh_id, pid)]
                # delta < 0 means more qty reserved; delta > 0 means release reserved
                st.qty_reserved = max(Decimal('0.00'), st.qty_reserved - delta)
                st.save(update_fields=['qty_reserved', 'updated_at'])

        # Apply net-delta financial ledger reconciliation when invoiced
        if was_invoiced:
            from django.db.models import Max as _Max
            effective_tx_date = _coerce_local_date(order.order_date)
            if old_customer.id != customer.id:
                old_acc = CustomerAccount.get_or_create_for_customer(old_customer)
                new_acc = CustomerAccount.get_or_create_for_customer(customer)
                acc_ids = sorted([old_acc.pk, new_acc.pk])
                locked_accs = {a.pk: a for a in CustomerAccount.objects.select_for_update().filter(pk__in=acc_ids).order_by('pk')}
                old_acc = locked_accs[old_acc.pk]
                new_acc = locked_accs[new_acc.pk]

                old_acc.current_balance -= old_grand_total
                old_acc.save(update_fields=['current_balance', 'updated_at'])

                new_acc.current_balance += order.grand_total
                if not new_acc.last_transaction_date or effective_tx_date > new_acc.last_transaction_date:
                    new_acc.last_transaction_date = effective_tx_date
                new_acc.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

                tx = find_existing_sales_order_transaction(order, account=old_acc)
                if tx:
                    tx.account = new_acc
                    tx.debit = order.grand_total
                    if order.order_date:
                        tx.transaction_date = order.order_date
                    if order.due_date is not None:
                        tx.due_date = order.due_date
                    tx.running_balance = new_acc.current_balance
                    tx.save(update_fields=['account', 'debit', 'transaction_date', 'due_date', 'running_balance'])
                    CustomerAccountService.recalculate_account_ledger(old_acc)
                    CustomerAccountService.recalculate_account_ledger(new_acc)
                    old_acc.last_transaction_date = old_acc.transactions.aggregate(m=_Max('transaction_date'))['m']
                    old_acc.save(update_fields=['last_transaction_date', 'updated_at'])
                    new_acc.last_transaction_date = new_acc.transactions.aggregate(m=_Max('transaction_date'))['m'] or effective_tx_date
                    new_acc.save(update_fields=['last_transaction_date', 'updated_at'])
                CustomerAccountService.sync_account_due_balances(old_acc)
                CustomerAccountService.sync_account_due_balances(new_acc)
            else:
                account = CustomerAccount.get_or_create_for_customer(customer)
                account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
                ledger_delta = order.grand_total - old_grand_total
                if ledger_delta != Decimal('0.00'):
                    account.current_balance += ledger_delta
                    account.save(update_fields=['current_balance', 'updated_at'])
                tx = find_existing_sales_order_transaction(order, account=account)
                if tx:
                    tx.debit = order.grand_total
                    if old_order_date != order.order_date and order.order_date:
                        tx.transaction_date = order.order_date
                    if order.due_date is not None:
                        tx.due_date = order.due_date
                    tx.running_balance = account.current_balance
                    tx.save(update_fields=['debit', 'transaction_date', 'due_date', 'running_balance'])
                    CustomerAccountService.recalculate_account_ledger(account)
                    max_tx_date = account.transactions.aggregate(m=_Max('transaction_date'))['m']
                    if max_tx_date != account.last_transaction_date:
                        account.last_transaction_date = max_tx_date
                        account.save(update_fields=['last_transaction_date', 'updated_at'])
                CustomerAccountService.sync_account_due_balances(account)

            if old_customer.id != customer.id or old_order_date != order.order_date:
                from accounting.erp_integration import ERPAccountingBridge
                reason_txt = (
                    f"إعادة تصنيف عميل أمر بيع {order.order_number}"
                    if old_customer.id != customer.id
                    else f"تحديث تاريخ أمر بيع {order.order_number} من {old_order_date} إلى {order.order_date}"
                )
                ERPAccountingBridge.reverse_journals_by_event_prefix(
                    'salesorder', order.pk, 'so:fin:', user,
                    reason=reason_txt,
                )
                ERPAccountingBridge.on_sales_order_financial_posted(order, user)
            elif old_grand_total != order.grand_total or old_tax_amount != order.tax_amount:
                from accounting.erp_integration import ERPAccountingBridge
                ERPAccountingBridge.on_sales_order_financial_delta(
                    order,
                    order.grand_total - old_grand_total,
                    order.tax_amount - old_tax_amount,
                    user,
                )

        # Build detailed change diff for timeline & audit
        changes = []
        if old_customer.id != customer.id:
            changes.append({'field': 'العميل', 'old': old_customer.name, 'new': customer.name})
        if old_wh and old_wh.id != source_warehouse.id:
            changes.append({'field': 'المخزن', 'old': old_wh.name, 'new': source_warehouse.name})
        if old_custom_disc != custom_disc_pct:
            changes.append({'field': 'الخصم الإضافي %', 'old': f"{old_custom_disc}%", 'new': f"{custom_disc_pct}%"})
        if old_shipping != shipping:
            changes.append({'field': 'مصاريف الشحن', 'old': f"{old_shipping:,.2f}", 'new': f"{shipping:,.2f}"})
        if old_grand_total != order.grand_total:
            changes.append({'field': 'الإجمالي النهائي', 'old': f"{old_grand_total:,.2f} {_curr()}", 'new': f"{order.grand_total:,.2f} {_curr()}"})
        if old_notes != (notes or ''):
            changes.append({'field': 'الملاحظات', 'old': old_notes or '—', 'new': notes or '—'})
        new_price_by_prod = {it['product'].id: it['unit_price'] for it in normalized_items}
        new_disc_by_prod = {it['product'].id: it['discount_percentage'] for it in normalized_items}
        for pid in sorted(set(old_qty_by_prod.keys()) | set(new_qty_by_prod.keys())):
            oq = old_qty_by_prod.get(pid, Decimal('0.00'))
            nq = new_qty_by_prod.get(pid, Decimal('0.00'))
            op = old_price_by_prod.get(pid)
            np = new_price_by_prod.get(pid)
            od = old_disc_by_prod.get(pid)
            nd = new_disc_by_prod.get(pid)
            if oq != nq or (op is not None and np is not None and op != np) or (od is not None and nd is not None and od != nd):
                old_desc = f"كمية {oq:,.0f}" + (f" × {op:,.2f}" if op is not None else "") + (f" (خصم {od}%)" if od else "")
                new_desc = f"كمية {nq:,.0f}" + (f" × {np:,.2f}" if np is not None else "") + (f" (خصم {nd}%)" if nd else "")
                changes.append({'field': f"صنف: {product_map[pid].name}", 'old': old_desc, 'new': new_desc})

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='sales_order',
            sales_order=order,
            action='edited_by_manager',
            actor=user,
            status_before=order.status,
            status_after=order.status,
            reason=f"تعديل أمر البيع ({len(changes)} تغيير)",
            changes=changes,
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_ORDER_UPDATED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order.order_number}",
            description=f"تعديل أمر بيع رقم {order.order_number} للعميل {customer.name} بإجمالي {order.grand_total}",
            previous_values=previous_values,
            new_values={
                'customer': customer.name,
                'source_warehouse': source_warehouse.name if source_warehouse else '',
                'subtotal': str(order.subtotal),
                'items_discount_total': str(order.items_discount_total),
                'custom_discount_percentage': str(order.custom_discount_percentage),
                'shipping_fees': str(order.shipping_fees),
                'grand_total': str(order.grand_total),
                'due_date': str(order.due_date) if order.due_date else None,
                'notes': order.notes,
                'items_count': len(normalized_items),
                'changes': changes,
            }
        )
        return order

    @classmethod
    def _next_unique_memo_number(cls, base_number: str) -> str:
        if not InventoryMemo.objects.filter(memo_number=base_number).exists():
            return base_number
        idx = 2
        while InventoryMemo.objects.filter(memo_number=f"{base_number}-R{idx}").exists():
            idx += 1
        return f"{base_number}-R{idx}"

    @classmethod
    def _post_stock(cls, order: SalesOrder, user, release_reserved: bool = False):
        """
        Idempotently posts outward stock movement for SalesOrder inside @transaction.atomic.
        No-op if `order.stock_posted` is already True or an active memo is already linked.
        """
        if order.stock_posted or (order.memo_id and getattr(order.memo, 'status', '') == 'applied'):
            if not order.stock_posted:
                order.stock_posted = True
                order.stock_posted_at = order.stock_posted_at or timezone.now()
                order.save(update_fields=['stock_posted', 'stock_posted_at'])
            return order.memo

        from inventory.services import InventoryLotService, InventoryMemoService
        items_list = list(order.items.select_related('product'))
        agg_qty = {}
        prod_map = {}
        for item in items_list:
            prod_map[item.product_id] = item.product
            agg_qty[item.product_id] = agg_qty.get(item.product_id, Decimal('0.00')) + item.quantity

        stocks_map = InventoryMemoService.lock_stocks_canonical(
            [(order.source_warehouse_id, pid) for pid in agg_qty.keys()],
            product_map=prod_map,
        )
        for pid, total_qty in sorted(agg_qty.items()):
            stock = stocks_map[(order.source_warehouse_id, pid)]
            effective_avail = stock.qty_available + (total_qty if release_reserved else Decimal('0.00'))
            if effective_avail < total_qty:
                raise ValidationError(
                    f"الرصيد المتاح من الصنف '{prod_map[pid].name}' في {order.source_warehouse.name} "
                    f"({effective_avail:,.2f}) غير كافٍ للكمية المطلوبة ({total_qty:,.2f})."
                )

        # Allocate FEFO lots before creating memo (validates mandatory batch/expiry atomically)
        allocated_by_prod = {}
        for pid, total_qty in sorted(agg_qty.items()):
            stock = stocks_map[(order.source_warehouse_id, pid)]
            allocated_by_prod[pid] = InventoryLotService.allocate_fefo_lots(stock, total_qty)

        now_dt = timezone.now()
        memo_number = cls._next_unique_memo_number(f"MEMO-OUT-{order.serial_num}")
        memo = InventoryMemo.objects.create(
            memo_number=memo_number,
            memo_type='outward',
            warehouse=order.source_warehouse,
            statement=f"صرف أمر بيع رقم {order.order_number} للعميل {order.customer.name}",
            status='applied',
            applied_at=now_dt,
            notes=f"Generated from Sales Order #{order.order_number}",
            created_by=user,
        )
        total_cogs = Decimal('0.00')
        for pid, total_qty in sorted(agg_qty.items()):
            stock = stocks_map[(order.source_warehouse_id, pid)]
            unit_wac = (stock.product_cost if (stock.product_cost and stock.product_cost > 0) else prod_map[pid].default_purchase_cost) or Decimal('0.00')
            for sl in allocated_by_prod[pid]:
                InventoryMemoItem.objects.create(
                    memo=memo,
                    product=prod_map[pid],
                    quantity=sl['quantity'],
                    unit_cost=unit_wac,
                    batch_number=sl['batch_number'],
                    expiry_date=sl['expiry_date'],
                )
            total_cogs += total_qty * unit_wac
            stock.qty_on_hand = max(Decimal('0.00'), stock.qty_on_hand - total_qty)
            if release_reserved:
                stock.qty_reserved = max(Decimal('0.00'), stock.qty_reserved - total_qty)
            stock.save(update_fields=['qty_on_hand', 'qty_reserved', 'updated_at'])

        order.memo = memo
        order.stock_posted = True
        order.stock_posted_at = now_dt
        order.save(update_fields=['memo', 'stock_posted', 'stock_posted_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_sales_order_stock_posted(order, total_cogs, user)
        return memo

    @classmethod
    def _assign_invoice_number_if_missing(cls, order: SalesOrder, invoice_date=None):
        """
        Allocates an independent yearly sequential fiscal invoice number (`INV-YYYY-00001`)
        strictly when `order.invoice_number` is empty. Must be called inside `@transaction.atomic`
        with `order` row-locked. Never overwrites an already-assigned invoice number.
        """
        if order.invoice_number:
            return order.invoice_number
        from master_data.sequence_service import DocumentSequenceService
        eff_date = _coerce_local_date(invoice_date or order.order_date or timezone.localdate())
        inv_code = DocumentSequenceService.next_yearly_code(
            'sales_invoice',
            year=eff_date.year,
            base_prefix='INV',
            padding=5,
            description='تسلسل أرقام فواتير المبيعات',
            exists_fn=lambda c: SalesOrder.objects.filter(invoice_number=c).exists(),
        )
        order.invoice_number = inv_code
        order.invoice_date = order.invoice_date or eff_date
        return inv_code

    @classmethod
    def _post_financials(cls, order: SalesOrder, user):
        """
        Idempotently posts debit CustomerTransaction for SalesOrder inside @transaction.atomic.
        No-op if `order.financial_posted` is already True or an active non-reversed tx exists.
        """
        account = CustomerAccount.get_or_create_for_customer(order.customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
        existing_tx = find_existing_sales_order_transaction(order, account=account)
        if order.financial_posted or existing_tx:
            update_f = []
            if not order.financial_posted:
                order.financial_posted = True
                order.financial_posted_at = order.financial_posted_at or timezone.now()
                update_f.extend(['financial_posted', 'financial_posted_at'])
            if not order.invoice_number:
                cls._assign_invoice_number_if_missing(order, invoice_date=order.order_date)
                update_f.extend(['invoice_number', 'invoice_date'])
            if update_f:
                order.save(update_fields=update_f)
            return existing_tx

        now_dt = timezone.now()
        tx_date = _coerce_local_date(order.order_date)
        prev_last_date = _coerce_local_date(account.last_transaction_date) if account.last_transaction_date else None
        new_balance = account.current_balance + order.grand_total
        cls._assign_invoice_number_if_missing(order, invoice_date=tx_date)
        tx = CustomerTransaction.objects.create(
            account=account,
            sales_order=order,
            transaction_type='debit',
            reason='sales',
            transaction_date=tx_date,
            due_date=order.due_date,
            debit=order.grand_total,
            credit=Decimal('0.00'),
            running_balance=new_balance,
            description=f"فاتورة مبيعات {order.invoice_number} (أمر بيع #{order.order_number})",
            created_by=user,
        )
        account.current_balance = new_balance
        if not prev_last_date or tx_date > prev_last_date:
            account.last_transaction_date = tx_date
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        if prev_last_date and tx_date < prev_last_date:
            CustomerAccountService.recalculate_account_ledger(account)

        order.financial_posted = True
        order.financial_posted_at = now_dt
        order.save(update_fields=['financial_posted', 'financial_posted_at', 'invoice_number', 'invoice_date'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_sales_order_financial_posted(order, user)
        CustomerAccountService.sync_account_due_balances(account)
        return tx

    @classmethod
    def _reverse_stock(cls, order: SalesOrder, user, reason: str = ''):
        """
        Atomically reverses already-posted outward stock for a SalesOrder on rejection/cancellation.
        Preserves historical InventoryMemo by marking it 'reversed' (never hard-deletes).
        """
        if not order.stock_posted and not (order.memo_id and getattr(order.memo, 'status', '') == 'applied'):
            return
        from inventory.services import InventoryLotService, InventoryMemoService
        items_list = list(order.items.select_related('product'))
        agg_qty = {}
        prod_map = {}
        for item in items_list:
            prod_map[item.product_id] = item.product
            agg_qty[item.product_id] = agg_qty.get(item.product_id, Decimal('0.00')) + item.quantity

        memo_items_by_prod = {}
        if order.memo_id:
            for mi in order.memo.items.all():
                memo_items_by_prod.setdefault(mi.product_id, []).append(mi)

        if agg_qty and order.source_warehouse_id:
            stocks_map = InventoryMemoService.lock_stocks_canonical(
                [(order.source_warehouse_id, pid) for pid in agg_qty.keys()],
                product_map=prod_map,
            )
            for pid, qty in sorted(agg_qty.items()):
                stock = stocks_map[(order.source_warehouse_id, pid)]
                stock.qty_on_hand += qty
                stock.save(update_fields=['qty_on_hand', 'updated_at'])
                if pid in memo_items_by_prod:
                    InventoryLotService.restore_fefo_lots(stock, memo_items_by_prod[pid])

        if order.memo_id:
            memo = order.memo
            memo.status = 'reversed'
            if hasattr(memo, 'reversed_at'):
                memo.reversed_at = timezone.now()
            if hasattr(memo, 'reversed_by'):
                memo.reversed_by = user
            if hasattr(memo, 'reversal_reason'):
                memo.reversal_reason = reason or f"عكس صرف أمر بيع #{order.order_number}"
            memo.save()
        order.memo = None
        order.stock_posted = False
        order.stock_posted_at = None
        order.save(update_fields=['memo', 'stock_posted', 'stock_posted_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_journals_by_event_prefix(
            'salesorder', order.pk, 'so:cogs:', user, reason=reason or f"عكس تكلفة أمر بيع {order.order_number}"
        )

    @classmethod
    def _reverse_financials(cls, order: SalesOrder, user, reason: str = ''):
        """
        Atomically reverses already-posted CustomerTransaction for a SalesOrder via a
        compensating credit adjustment entry (never hard-deletes ledger history).
        """
        if not order.financial_posted:
            return
        account = CustomerAccount.get_or_create_for_customer(order.customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
        orig_tx = find_existing_sales_order_transaction(order, account=account)
        if orig_tx and not orig_tx.is_reversed:
            rev_amount = orig_tx.debit
            new_balance = account.current_balance - rev_amount
            inv_ref = f"فاتورة {order.invoice_number} (أمر بيع #{order.order_number})" if order.invoice_number else f"أمر بيع #{order.order_number}"
            rev_tx = CustomerTransaction.objects.create(
                account=account,
                sales_order=order,
                transaction_type='credit',
                reason='adjustment',
                transaction_date=timezone.now().date(),
                debit=Decimal('0.00'),
                credit=rev_amount,
                running_balance=new_balance,
                description=f"عكس قيد {inv_ref}" + (f" - {reason}" if reason else ""),
                created_by=user,
            )
            orig_tx.is_reversed = True
            orig_tx.reversal_transaction = rev_tx
            orig_tx.save(update_fields=['is_reversed', 'reversal_transaction'])

            account.current_balance = new_balance
            account.last_transaction_date = timezone.now().date()
            account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

        order.financial_posted = False
        order.financial_posted_at = None
        order.save(update_fields=['financial_posted', 'financial_posted_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_journals_by_event_prefix(
            'salesorder', order.pk, 'so:fin:', user, reason=reason or f"عكس أمر بيع {order.order_number}"
        )
        CustomerAccountService.sync_account_due_balances(account)

    @classmethod
    def _post_order_stock_and_ledger(cls, order: SalesOrder, user, release_reserved: bool = False):
        """
        Centralized, idempotent posting for SalesOrder delegating to decoupled
        `_post_stock` and `_post_financials`.
        """
        memo = cls._post_stock(order, user, release_reserved=release_reserved)
        cls._post_financials(order, user)
        return memo

    @classmethod
    @transaction.atomic
    def approve_order(cls, order, user, notes=''):
        """
        Approves the sales order by management with anti-self-approval and manager scoping.
        Automatically executes warehouse dispatch (InventoryMemo + stock deduction)
        and customer ledger invoicing (CustomerTransaction Debit), moving status directly to 'invoiced'.
        """
        order = SalesOrder.objects.select_for_update().get(pk=order.pk)
        if order.status not in ['pending', 'rejected', 'manager_approval']:
            raise ValidationError(f"لا يمكن اعتماد الطلب في حالته الحالية: {order.get_status_display()}.")

        from accounts.permissions import has_perm_or_admin, can_user_access_object
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        if not is_super:
            if not has_perm_or_admin(user, 'sales:orders/approve'):
                raise ValidationError("ليس لديك صلاحية اعتماد أوامر البيع.")
            if order.created_by_id != user.id and not can_user_access_object(user, order, 'approve'):
                raise ValidationError("غير مصرح لك باعتماد أمر البيع لمندوب خارج نطاق منطقتك الرئيسية.")

        status_before = order.status

        # 1. Authoritative atomic stock validation (aggregated by product, deterministic locking)
        if not order.memo_id:
            from inventory.services import InventoryMemoService
            items_list = list(order.items.select_related('product'))
            agg_qty = {}
            prod_map = {}
            for item in items_list:
                prod_map[item.product_id] = item.product
                agg_qty[item.product_id] = agg_qty.get(item.product_id, Decimal('0.00')) + item.quantity
            stocks_map = InventoryMemoService.lock_stocks_canonical(
                [(order.source_warehouse_id, pid) for pid in agg_qty.keys()],
                product_map=prod_map,
            )
            for pid, total_qty in sorted(agg_qty.items()):
                stock = stocks_map[(order.source_warehouse_id, pid)]
                effective_avail = stock.qty_available if status_before != 'preparing' else (stock.qty_available + total_qty)
                if effective_avail < total_qty:
                    raise ValidationError(
                        f"لا يمكن اعتماد أمر البيع لعدم توفر رصيد كافٍ من الصنف '{prod_map[pid].name}' في {order.source_warehouse.name}. "
                        f"الرصيد المتاح: {effective_avail:,.2f}، الكمية المطلوبة: {total_qty:,.2f}."
                    )

        # 2 & 3. Centralized idempotent stock & ledger posting
        memo = cls._post_order_stock_and_ledger(order, user, release_reserved=(status_before == 'preparing'))

        order.status = 'invoiced'
        order.approved_by = user
        order.approved_at = timezone.now()
        order.rejection_reason = ''
        order.save(update_fields=['status', 'approved_by', 'approved_at', 'rejection_reason', 'memo', 'updated_at'])

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='sales_order',
            sales_order=order,
            action='approved',
            actor=user,
            status_before=status_before,
            status_after='invoiced',
            reason=notes or 'اعتماد وصرف وفوترة تلقائية لأمر البيع'
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_ORDER_APPROVED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order.order_number}",
            description=f"اعتماد وصرف وفوترة أمر بيع رقم {order.order_number} بواسطة {user.name or user.username}",
            previous_values={'status': status_before},
            new_values={'status': 'invoiced', 'approved_by': str(user), 'memo': memo.memo_number if memo else None}
        )
        return order

    @classmethod
    @transaction.atomic
    def update_payment_status(cls, order, new_status, user, notes=''):
        """
        Updates the operational payment classification of a sales order with audit trail.
        """
        valid_statuses = [c[0] for c in SalesOrder.PAYMENT_STATUS_CHOICES]
        if new_status not in valid_statuses:
            raise ValidationError(f"حالة سداد غير صالحة: {new_status}")

        old_status = order.payment_status
        if old_status == new_status:
            return order

        order.payment_status = new_status
        order.save(update_fields=['payment_status', 'updated_at'])

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='sales_order',
            sales_order=order,
            action='payment_status_updated',
            actor=user,
            status_before=old_status,
            status_after=new_status,
            reason=notes or f"تغيير حالة السداد التجارية إلى {order.payment_status_display_ar}"
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_ORDER_PAYMENT_STATUS_UPDATED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order.order_number}",
            description=f"تعديل حالة السداد لأمر بيع #{order.order_number} من {old_status} إلى {new_status}",
            previous_values={'payment_status': old_status},
            new_values={'payment_status': new_status, 'notes': notes}
        )
        return order

    @classmethod
    @transaction.atomic
    def reject_order(cls, order, user, reason=''):
        """
        Rejects the sales order with a mandatory reason (row-locked).
        """
        order = SalesOrder.objects.select_for_update().get(pk=order.pk)
        if order.status not in ['pending', 'manager_approval', 'preparing']:
            raise ValidationError(f"لا يمكن رفض الطلب في حالته الحالية: {order.get_status_display()}.")

        from accounts.permissions import has_perm_or_admin, can_user_access_object
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        if not is_super:
            if not has_perm_or_admin(user, 'sales:orders/approve'):
                raise ValidationError("ليس لديك صلاحية رفض أوامر البيع.")
            if order.created_by_id != user.id and not can_user_access_object(user, order, 'approve'):
                raise ValidationError("غير مصرح لك برفض أمر البيع لمندوب خارج نطاق منطقتك الرئيسية.")

        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى كتابة سبب رفض أمر البيع.")

        # Block rejection if active linked collections or active returns exist
        if order.collections.filter(is_reversed=False).exists():
            raise ValidationError("لا يمكن رفض أمر بيع مرتبط بتحصيلات نشطة. يرجى عكس التحصيلات أولاً.")
        if order.return_orders.exclude(status__in=['cancelled', 'rejected']).exists():
            raise ValidationError("لا يمكن رفض أمر بيع مرتبط بمرتجعات نشطة.")

        # Release reserved stock if order was in preparing status (canonical lock order)
        if order.status == 'preparing' and order.source_warehouse_id:
            qty_by_prod = {}
            for item in order.items.all():
                qty_by_prod[item.product_id] = qty_by_prod.get(item.product_id, Decimal('0.00')) + item.quantity
            for prod_id, release_qty in sorted(qty_by_prod.items()):
                stock = InventoryStock.objects.select_for_update().filter(
                    warehouse_id=order.source_warehouse_id,
                    product_id=prod_id,
                ).first()
                if stock:
                    stock.qty_reserved = max(Decimal('0.00'), stock.qty_reserved - release_qty)
                    stock.save(update_fields=['qty_reserved'])

        # Atomically reverse any stock/financial effects that were posted at submission
        if order.stock_posted:
            cls._reverse_stock(order, user, reason=clean_reason)
        if order.financial_posted:
            cls._reverse_financials(order, user, reason=clean_reason)

        status_before = order.status
        order.status = 'rejected'
        order.rejection_reason = clean_reason
        order.approved_by = user
        order.approved_at = timezone.now()
        order.save(update_fields=['status', 'rejection_reason', 'approved_by', 'approved_at', 'updated_at'])

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='sales_order',
            sales_order=order,
            action='rejected',
            actor=user,
            status_before=status_before,
            status_after='rejected',
            reason=clean_reason
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_ORDER_REJECTED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order.order_number}",
            description=f"رفض أمر بيع رقم {order.order_number}: {clean_reason}",
            previous_values={'status': status_before},
            new_values={'status': 'rejected', 'rejection_reason': clean_reason}
        )
        return order

    @classmethod
    @transaction.atomic
    def resubmit_order(cls, order, user):
        """
        Resubmits a rejected sales order after correction.
        Records a fresh posting policy snapshot and applies submission posting flags safely.
        """
        order = SalesOrder.objects.select_for_update().get(pk=order.pk)
        if order.status != 'rejected':
            raise ValidationError("لا يمكن إعادة تقديم إلا الطلبات المرفوضة.")

        from master_data.models import SalesSettings
        sales_settings = SalesSettings.get_settings()
        apply_stock_sub = bool(getattr(sales_settings, 'apply_stock_on_submission', False))
        apply_fin_sub = bool(getattr(sales_settings, 'apply_financial_on_submission', False))

        status_before = order.status
        order.status = 'pending'
        order.rejection_reason = ''
        order.posting_policy_snapshot = {
            'require_manager_approval': bool(getattr(sales_settings, 'require_manager_approval', False)),
            'apply_stock_on_submission': apply_stock_sub,
            'apply_financial_on_submission': apply_fin_sub,
        }
        order.save(update_fields=['status', 'rejection_reason', 'posting_policy_snapshot', 'updated_at'])

        if apply_stock_sub:
            cls._post_stock(order, user)
        if apply_fin_sub:
            cls._post_financials(order, user)

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='sales_order',
            sales_order=order,
            action='resubmitted',
            actor=user,
            status_before=status_before,
            status_after='pending',
            reason='إعادة تقديم أمر البيع للاعتماد بعد التعديل والتصحيح'
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_ORDER_UPDATED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order.order_number}",
            description=f"إعادة تقديم أمر بيع رقم {order.order_number} للاعتماد",
            previous_values={'status': status_before},
            new_values={'status': 'pending'}
        )
        return order

    @classmethod
    @transaction.atomic
    def prepare_order(cls, order, user):
        """
        Moves order to 'preparing' and reserves stock in warehouse.
        """
        if order.status in ['preparing', 'delivered', 'invoiced']:
            return order
        if order.status != 'manager_approval':
            raise ValidationError(f"يجب اعتماد أمر البيع أولاً قبل تجهيزه بالمخزن.")

        # Check and reserve stock
        for item in order.items.select_related('product'):
            stock, _ = InventoryStock.objects.select_for_update().get_or_create(
                warehouse=order.source_warehouse,
                product=item.product,
                defaults={'qty_on_hand': Decimal('0.00'), 'qty_reserved': Decimal('0.00'), 'product_cost': item.product.default_purchase_cost}
            )
            if stock.qty_available < item.quantity:
                raise ValidationError(f"الكمية المتاحة من المنتج '{item.product.name}' في {order.source_warehouse.name} غير كافية. المتاح: {stock.qty_available}، المطلوب: {item.quantity}")

            stock.qty_reserved += item.quantity
            stock.save(update_fields=['qty_reserved'])

        order.status = 'preparing'
        order.save(update_fields=['status', 'updated_at'])
        return order

    @classmethod
    @transaction.atomic
    def deliver_order(cls, order, user):
        """
        Marks order as delivered, generates outward InventoryMemo, and decrements stock.
        """
        if order.status in ['delivered', 'invoiced']:
            return order
        if order.status not in ['preparing', 'manager_approval']:
            raise ValidationError(f"يجب أن يكون الطلب في مرحلة التجهيز (Preparing) قبل تسليمه.")

        now_dt = timezone.now()
        # Create Outward Inventory Memo
        memo_number = cls._next_unique_memo_number(f"MEMO-OUT-{order.serial_num}")
        memo = InventoryMemo.objects.create(
            memo_number=memo_number,
            memo_type='outward',
            warehouse=order.source_warehouse,
            statement=f"صرف أمر بيع رقم {order.order_number} للعميل {order.customer.name}",
            status='applied',
            applied_at=now_dt,
            notes=f"Generated from Sales Order #{order.order_number}",
            created_by=user
        )

        from inventory.services import InventoryLotService
        total_cogs_del = Decimal('0.00')
        for item in order.items.select_related('product'):
            stock = InventoryStock.objects.select_for_update().get(
                warehouse=order.source_warehouse,
                product=item.product
            )
            wac = (stock.product_cost if (stock.product_cost and stock.product_cost > 0) else item.product.default_purchase_cost) or Decimal('0.00')
            total_cogs_del += item.quantity * wac
            slices = InventoryLotService.allocate_fefo_lots(stock, item.quantity)
            for sl in slices:
                InventoryMemoItem.objects.create(
                    memo=memo,
                    product=item.product,
                    quantity=sl['quantity'],
                    unit_cost=wac,
                    batch_number=sl['batch_number'],
                    expiry_date=sl['expiry_date'],
                )
            stock.qty_on_hand = max(Decimal('0.00'), stock.qty_on_hand - item.quantity)
            stock.qty_reserved = max(Decimal('0.00'), stock.qty_reserved - item.quantity)
            stock.save(update_fields=['qty_on_hand', 'qty_reserved'])

        order.memo = memo
        order.status = 'delivered'
        order.stock_posted = True
        order.stock_posted_at = order.stock_posted_at or now_dt
        order.save(update_fields=['memo', 'status', 'stock_posted', 'stock_posted_at', 'updated_at'])

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_sales_order_stock_posted(order, total_cogs_del, user)

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_ORDER_UPDATED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order.order_number}",
            description=f"تسليم أمر بيع رقم {order.order_number} وإصدار إذن صرف مخزني {memo_number}",
            new_values={'status': 'delivered', 'memo': memo_number}
        )
        return order

    @classmethod
    @transaction.atomic
    def invoice_order(cls, order, user):
        """
        Idempotent financial posting for a SalesOrder (auto-reconciles if already posted).
        """
        order = SalesOrder.objects.select_for_update().get(pk=order.pk)
        if order.status == 'invoiced':
            return order
        if order.status not in ['delivered', 'manager_approval', 'preparing']:
            raise ValidationError(f"يجب اعتماد أو تسليم الطلب قبل ترحيل الفاتورة للحسابات.")

        now_dt = timezone.now()
        account = CustomerAccount.get_or_create_for_customer(order.customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
        existing_tx = find_existing_sales_order_transaction(order, account=account)
        cls._assign_invoice_number_if_missing(order, invoice_date=order.order_date or now_dt.date())
        if not existing_tx:
            new_balance = account.current_balance + order.grand_total
            CustomerTransaction.objects.create(
                account=account,
                sales_order=order,
                transaction_type='debit',
                reason='sales',
                transaction_date=order.order_date or now_dt.date(),
                due_date=order.due_date,
                debit=order.grand_total,
                credit=Decimal('0.00'),
                running_balance=new_balance,
                description=f"فاتورة مبيعات {order.invoice_number} (أمر بيع #{order.order_number})",
                created_by=user
            )
            account.current_balance = new_balance
            account.last_transaction_date = order.order_date or now_dt.date()
            account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        else:
            new_balance = account.current_balance

        order.status = 'invoiced'
        order.financial_posted = True
        order.financial_posted_at = order.financial_posted_at or now_dt
        order.save(update_fields=['status', 'financial_posted', 'financial_posted_at', 'invoice_number', 'invoice_date', 'updated_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_sales_order_financial_posted(order, user)
        CustomerAccountService.sync_account_due_balances(account)

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_ORDER_INVOICED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order.order_number}",
            description=f"ترحيل فاتورة مبيعات لأمر بيع رقم {order.order_number} بقيمة {order.grand_total}",
            new_values={'status': 'invoiced', 'customer_balance': str(new_balance), 'reused_existing_tx': bool(existing_tx)}
        )
        return order

    @classmethod
    @transaction.atomic
    def cancel_order(cls, order, user):
        """
        Cancels the order if not yet delivered (row-locked).
        """
        order = SalesOrder.objects.select_for_update().get(pk=order.pk)
        if order.status == 'cancelled':
            raise ValidationError("أمر البيع ملغي بالفعل.")
        if order.status in ['delivered', 'invoiced']:
            raise ValidationError("لا يمكن إلغاء أمر بيع تم تسليمه أو فوترته.")
        if order.collections.filter(is_reversed=False).exists():
            raise ValidationError("لا يمكن إلغاء أمر بيع مرتبط بتحصيلات نشطة. يرجى عكس التحصيلات أولاً.")
        if order.return_orders.exclude(status__in=['cancelled', 'rejected']).exists():
            raise ValidationError("لا يمكن إلغاء أمر بيع مرتبط بمرتجعات نشطة.")

        if order.status == 'preparing' and order.source_warehouse_id:
            # Release reserved stock in canonical ascending product_id order
            qty_by_prod = {}
            for item in order.items.all():
                qty_by_prod[item.product_id] = qty_by_prod.get(item.product_id, Decimal('0.00')) + item.quantity
            for prod_id, release_qty in sorted(qty_by_prod.items()):
                stock = InventoryStock.objects.select_for_update().filter(
                    warehouse_id=order.source_warehouse_id,
                    product_id=prod_id,
                ).first()
                if stock:
                    stock.qty_reserved = max(Decimal('0.00'), stock.qty_reserved - release_qty)
                    stock.save(update_fields=['qty_reserved'])

        if order.stock_posted:
            cls._reverse_stock(order, user, reason='إلغاء أمر البيع')
        if order.financial_posted:
            cls._reverse_financials(order, user, reason='إلغاء أمر البيع')

        status_before = order.status
        order.status = 'cancelled'
        order.save(update_fields=['status', 'updated_at'])

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_ORDER_CANCELLED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order.order_number}",
            description=f"إلغاء أمر بيع رقم {order.order_number}",
            previous_values={'status': status_before},
            new_values={'status': 'cancelled'}
        )
        return order

    @classmethod
    @transaction.atomic
    def delete_order(cls, order, user):
        """
        Deletes a sales order safely with financial and inventory reversal (Requirement B7):
        1. Checks no payments/collections are recorded against this order.
        2. Restores deducted stock to source warehouse.
        3. Creates credit reversal or deletes invoice transaction on customer account.
        4. Deletes outward inventory memo and order line items.
        5. Logs deletion to SecurityAuditLog.
        """
        import re
        order = SalesOrder.objects.select_for_update().get(pk=order.pk)

        if order.collections.filter(is_reversed=False).exists() or (hasattr(order, 'collections_applied') and order.collections_applied.exists()):
            raise ValidationError("لا يمكن حذف أمر بيع مرتبط بمتحصلات مالية مسجلة. يرجى إلغاء أو حذف سندات التحصيل أولاً.")

        if order.return_orders.exclude(status='cancelled').exists():
            raise ValidationError("لا يمكن حذف أمر البيع لوجود مرتجعات مبيعات مسجلة عليه. يرجى حذف أو إلغاء المرتجعات أولاً.")

        was_stocked = bool(order.memo_id) or order.status in ('delivered', 'invoiced') or order.stock_posted
        was_invoiced = order.status == 'invoiced' or order.financial_posted

        # 1. Restore stock & allocated FEFO lots ONLY if stock was actually deducted
        if was_stocked and order.source_warehouse:
            from inventory.services import InventoryLotService
            memo_items_by_prod = {}
            if order.memo_id:
                for mi in order.memo.items.all():
                    memo_items_by_prod.setdefault(mi.product_id, []).append(mi)
            restored_pids = set()
            for item in order.items.select_related('product'):
                stock, _ = InventoryStock.objects.select_for_update().get_or_create(
                    warehouse=order.source_warehouse,
                    product=item.product,
                    defaults={'qty_on_hand': Decimal('0.00'), 'qty_reserved': Decimal('0.00'), 'product_cost': item.product.default_purchase_cost}
                )
                stock.qty_on_hand += item.quantity
                stock.save(update_fields=['qty_on_hand', 'updated_at'])
                if item.product_id in memo_items_by_prod and item.product_id not in restored_pids:
                    InventoryLotService.restore_fefo_lots(stock, memo_items_by_prod[item.product_id])
                    restored_pids.add(item.product_id)

        # 2. Revert Customer Account balance ONLY if invoiced (exact token match avoids SO-1 vs SO-10 collisions)
        account_to_sync = None
        if was_invoiced:
            account = CustomerAccount.get_or_create_for_customer(order.customer)
            account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
            account.current_balance -= order.grand_total
            account.save(update_fields=['current_balance', 'updated_at'])

            matched_ids = list(
                CustomerTransaction.objects.filter(account=account, sales_order=order, reason='sales')
                .values_list('id', flat=True)
            )
            if not matched_ids:
                token_pat = re.compile(r'(^|[^\dA-Za-z])' + re.escape(order.order_number) + r'($|[^\dA-Za-z])')
                candidate_txs = CustomerTransaction.objects.filter(
                    account=account,
                    reason='sales',
                    description__contains=order.order_number
                )
                matched_ids = [t.id for t in candidate_txs if token_pat.search(t.description or '')]
            if matched_ids:
                CustomerTransaction.objects.filter(id__in=matched_ids).delete()
                CustomerAccountService.recalculate_account_ledger(account)
            account_to_sync = account

        # 3. Reverse any posted GL journals & delete outward InventoryMemo if exists
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('salesorder', order.pk, user, reason=f"حذف أمر بيع {order.order_number}")
        memo = order.memo
        if memo:
            order.memo = None
            order.save(update_fields=['memo'])
            memo.items.all().delete()
            memo.delete()

        serial = order.serial_num
        order_num = order.order_number
        customer_name = order.customer.name
        grand_total = str(order.grand_total)

        # 4. Audit Log
        from accounts.services import AuditLogService
        AuditLogService.log(
            action='delete',
            action_type='SALES_ORDER_DELETED',
            module='sales',
            actor=user,
            record_id=order.id,
            record_name=f"Sales Order #{order_num}",
            description=f"حذف أمر بيع رقم {order_num} للعميل {customer_name} وإعادة المخزون وعكس القيد المالي ({grand_total} {_curr()})",
            status='SUCCESS'
        )

        order.items.all().delete()
        order.delete()
        if account_to_sync is not None:
            CustomerAccountService.sync_account_due_balances(account_to_sync)


class CollectionService:

    @classmethod
    @transaction.atomic
    def record_collection(cls, customer, vault, amount, user, payment_method='cash', notes='', sales_order=None, collection_date=None, due_date=None):
        """
        Records customer cash/cheque/bank collection:
        1. Validates customer eligibility and optional SalesOrder ownership.
        2. Concurrency locks Vault and CustomerAccount.
        3. Deposits cash into ANY authorized active Vault chosen by the user.
        4. Posts Credit transaction in Customer Ledger and lowers CustomerAccount.current_balance.
        5. Never auto-modifies SalesOrder.payment_status and never caps by independent order debt.
        6. Records audit log.
        """
        validate_sales_customer_eligibility(
            customer,
            allow_historical_lead=True,
            sales_order=sales_order,
        )
        amount = Decimal(str(amount))
        if amount <= 0:
            raise ValidationError("قيمة التحصيل يجب أن تكون أكبر من الصفر.")

        if sales_order:
            sales_order = SalesOrder.objects.select_for_update().get(pk=sales_order.pk)
            if sales_order.customer_id != customer.id:
                raise ValidationError("أمر البيع المحدد لا ينتمي لهذا العميل.")
            if sales_order.status in ('cancelled', 'rejected'):
                raise ValidationError("لا يمكن تحصيل مبالغ لأمر بيع ملغى أو مرفوض.")

            # Authoritative concurrency-safe order balance cap
            paid_so_far = Collection.objects.filter(
                sales_order=sales_order, is_reversed=False
            ).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
            returned_so_far = SalesReturnOrder.objects.filter(
                SalesOrder.eligible_return_q(),
                sales_order=sales_order,
            ).aggregate(s=Sum('grand_total'))['s'] or Decimal('0.00')
            order_remaining = max(Decimal('0.00'), (sales_order.grand_total or Decimal('0.00')) - paid_so_far - returned_so_far)
            if amount > order_remaining:
                raise ValidationError(
                    f"مبلغ التحصيل ({amount:,.2f} {_curr()}) يتجاوز المبلغ المتبقي على أمر البيع "
                    f"{sales_order.order_number} ({order_remaining:,.2f} {_curr()})."
                )

        # Concurrency lock on Vault and CustomerAccount
        vault = Vault.objects.select_for_update().get(id=vault.id)
        if not vault.is_active:
            raise ValidationError(f"الخزنة ({vault.name}) معطلة حالياً ولا يمكن الإيداع بها.")

        account = CustomerAccount.get_or_create_for_customer(customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
        new_balance = account.current_balance - amount

        actual_date = _coerce_local_date(collection_date)
        collection = Collection.objects.create(
            customer=customer,
            vault=vault,
            amount=amount,
            sales_order=sales_order,
            collection_date=actual_date,
            due_date=due_date or (sales_order.due_date if sales_order else None),
            payment_method=payment_method,
            notes=notes,
            created_by=user
        )

        # Deposit into Vault
        vault.current_balance += amount
        vault.save(update_fields=['current_balance'])

        desc = f"تحصيل نقدية سند رقم #{collection.serial_num} من العميل {customer.name}"
        if sales_order:
            desc += f" لأمر بيع #{sales_order.order_number}"

        VaultTransaction.objects.create(
            vault=vault,
            transaction_type='inflow',
            amount=amount,
            running_balance=vault.current_balance,
            reference_type='customer_collection',
            reference_id=collection.serial_num,
            description=desc,
            created_by=user
        )

        # Customer ledger credit
        CustomerTransaction.objects.create(
            account=account,
            sales_order=sales_order,
            transaction_type='credit',
            reason='collection',
            transaction_date=actual_date,
            debit=Decimal('0.00'),
            credit=amount,
            running_balance=new_balance,
            description=f"سند تحصيل نقدية #{collection.serial_num}" + (f" (أمر بيع #{sales_order.order_number})" if sales_order else ""),
            created_by=user
        )

        account.current_balance = new_balance
        account.last_transaction_date = actual_date
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        CustomerAccountService.sync_account_due_balances(
            account,
            legacy_credit_delta=amount if not sales_order else Decimal('0.00'),
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_collection_created(collection, user)

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='COLLECTION_CREATED',
            module='sales',
            actor=user,
            record_id=collection.id,
            record_name=f"Collection #{collection.serial_num}",
            description=f"تسجيل سند تحصيل نقدية رقم {collection.serial_num} بقيمة {amount} من العميل {customer.name}" + (f" لأمر بيع #{sales_order.order_number}" if sales_order else ""),
            new_values={
                'serial_num': collection.serial_num,
                'customer': customer.name,
                'amount': str(amount),
                'vault': vault.name,
                'sales_order': sales_order.order_number if sales_order else None,
                'collection_date': str(actual_date),
                'payment_method': payment_method,
            }
        )

        return collection

    @classmethod
    @transaction.atomic
    def update_collection(
        cls,
        collection: Collection,
        user,
        *,
        amount=None,
        collection_date=None,
        vault=None,
        payment_method=None,
        notes=None,
        due_date=None,
        reason: str = '',
        request=None,
    ):
        """
        Safely updates an active (non-reversed) Collection with full financial integrity:
        - Locks `customer` and `sales_order` (immutable after creation).
        - Allows editing `amount`, `collection_date`, `vault`, `payment_method`, `notes`, `due_date`.
        - Enforces deterministic Vault locking, non-negative Vault balance check, and SalesOrder remaining cap.
        - Posts explicit adjustment VaultTransaction(s) & CustomerTransaction preserving complete audit trail.
        - Recalculates Vault.current_balance and CustomerAccount balances atomically.
        - Writes SecurityAuditLog (COLLECTION_UPDATED) and emits `sales.collection_updated` notification.
        """
        from decimal import InvalidOperation

        collection = Collection.objects.select_for_update().select_related('customer', 'vault', 'sales_order').get(pk=collection.pk)
        if collection.is_reversed:
            raise ValidationError(f"لا يمكن تعديل سند التحصيل #{collection.serial_num} لأنه تم عكسه / إلغاؤه بالفعل.")

        old_amount = Decimal(str(collection.amount)).quantize(Decimal('0.01'))
        old_vault_id = collection.vault_id
        old_vault_name = collection.vault.name if collection.vault else ''
        old_date = collection.collection_date
        old_method = collection.payment_method
        old_notes = collection.notes or ''
        old_due_date = collection.due_date

        if amount is not None:
            try:
                new_amount = Decimal(str(amount).strip()).quantize(Decimal('0.01'))
            except (InvalidOperation, ValueError, TypeError):
                raise ValidationError("يرجى إدخال مبلغ تحصيل رقمي صالح.")
        else:
            new_amount = old_amount

        if new_amount <= Decimal('0.00'):
            raise ValidationError("قيمة التحصيل يجب أن تكون أكبر من الصفر.")

        valid_methods = {k for k, _ in Collection._meta.get_field('payment_method').choices}
        new_method = (payment_method if payment_method is not None else old_method).strip()
        if new_method not in valid_methods:
            raise ValidationError("طريقة السداد المحددة غير صالحة.")

        new_date = collection_date or old_date
        if isinstance(new_date, str):
            from django.utils.dateparse import parse_date
            parsed = parse_date(new_date.strip())
            if not parsed:
                raise ValidationError("صيغة تاريخ التحصيل غير صالحة.")
            new_date = parsed

        new_due_date = old_due_date
        if due_date is not None:
            if isinstance(due_date, str):
                from django.utils.dateparse import parse_date
                new_due_date = parse_date(due_date.strip()) if due_date.strip() else None
            else:
                new_due_date = due_date

        new_notes = old_notes if notes is None else str(notes).strip()
        new_vault_id = vault.pk if isinstance(vault, Vault) else (int(vault) if vault else old_vault_id)

        # Validate linked SalesOrder remaining balance cap (excluding this collection's old amount)
        if collection.sales_order_id and new_amount != old_amount:
            sales_order = SalesOrder.objects.select_for_update().get(pk=collection.sales_order_id)
            if sales_order.status in ('cancelled', 'rejected'):
                raise ValidationError("لا يمكن تعديل مبلغ تحصيل مرتبط بأمر بيع ملغى أو مرفوض.")
            other_paid = (
                Collection.objects.filter(sales_order=sales_order, is_reversed=False)
                .exclude(pk=collection.pk)
                .aggregate(s=Sum('amount'))['s']
                or Decimal('0.00')
            )
            returned_so_far = (
                SalesReturnOrder.objects.filter(
                    SalesOrder.eligible_return_q(),
                    sales_order=sales_order,
                ).aggregate(s=Sum('grand_total'))['s']
                or Decimal('0.00')
            )
            max_allowed = max(Decimal('0.00'), (sales_order.grand_total or Decimal('0.00')) - other_paid - returned_so_far)
            if new_amount > max_allowed:
                raise ValidationError(
                    f"مبلغ التحصيل الجديد ({new_amount:,.2f} {_curr()}) يتجاوز الحد الأقصى المتبقي على أمر البيع "
                    f"{sales_order.order_number} ({max_allowed:,.2f} {_curr()})."
                )

        # Deterministic lock on affected Vault(s) in ascending PK order
        lock_vault_ids = sorted({old_vault_id, new_vault_id})
        locked_vaults = {
            v.pk: v
            for v in Vault.objects.select_for_update().filter(pk__in=lock_vault_ids).order_by('pk')
        }
        old_vault = locked_vaults.get(old_vault_id)
        new_vault = locked_vaults.get(new_vault_id)
        if not new_vault or not new_vault.is_active:
            raise ValidationError("الخزنة المحددة غير صالحة أو معطلة حالياً.")

        account = CustomerAccount.get_or_create_for_customer(collection.customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)

        amount_delta = new_amount - old_amount
        vault_changed = (old_vault_id != new_vault_id)
        clean_reason = (reason or '').strip()
        reason_suffix = f" — {clean_reason}" if clean_reason else ""

        # 1. Vault balance & VaultTransaction reconciliation (strictly non-negative!)
        if vault_changed:
            if old_vault.current_balance < old_amount:
                raise ValidationError(
                    f"رصيد الخزنة السابقة ({old_vault.name}: {old_vault.current_balance:,.2f} {_curr()}) "
                    f"غير كافٍ لسحب مبلغ التحصيل الأصلي ({old_amount:,.2f} {_curr()}) عند تغيير الخزنة."
                )
            old_vault.current_balance -= old_amount
            old_vault.save(update_fields=['current_balance'])
            VaultTransaction.objects.create(
                vault=old_vault,
                transaction_type='outflow',
                amount=old_amount,
                running_balance=old_vault.current_balance,
                reference_type='collection_adjustment',
                reference_id=collection.serial_num,
                description=(
                    f"تعديل سند تحصيل #{collection.serial_num} ({collection.customer.name}): "
                    f"نقل الإيداع إلى خزنة {new_vault.name}{reason_suffix}"
                )[:255],
                created_by=user,
            )

            new_vault.current_balance += new_amount
            new_vault.save(update_fields=['current_balance'])
            VaultTransaction.objects.create(
                vault=new_vault,
                transaction_type='inflow',
                amount=new_amount,
                running_balance=new_vault.current_balance,
                reference_type='collection_adjustment',
                reference_id=collection.serial_num,
                description=(
                    f"تعديل سند تحصيل #{collection.serial_num} ({collection.customer.name}): "
                    f"إيداع معدل من خزنة {old_vault.name}{reason_suffix}"
                )[:255],
                created_by=user,
            )
        elif amount_delta != Decimal('0.00'):
            if amount_delta < Decimal('0.00') and old_vault.current_balance < abs(amount_delta):
                raise ValidationError(
                    f"رصيد الخزنة ({old_vault.name}: {old_vault.current_balance:,.2f} {_curr()}) "
                    f"غير كافٍ لتخفيض مبلغ التحصيل بمقدار {abs(amount_delta):,.2f} {_curr()}."
                )
            old_vault.current_balance += amount_delta
            old_vault.save(update_fields=['current_balance'])
            VaultTransaction.objects.create(
                vault=old_vault,
                transaction_type='inflow' if amount_delta > Decimal('0.00') else 'outflow',
                amount=abs(amount_delta),
                running_balance=old_vault.current_balance,
                reference_type='collection_adjustment',
                reference_id=collection.serial_num,
                description=(
                    f"تعديل مبلغ سند تحصيل #{collection.serial_num} ({collection.customer.name}) "
                    f"من {old_amount:,.2f} إلى {new_amount:,.2f} {_curr()}{reason_suffix}"
                )[:255],
                created_by=user,
            )

        # 2. CustomerAccount & CustomerTransaction reconciliation
        if amount_delta != Decimal('0.00'):
            # Higher collection lowers debt; lower collection restores debt
            new_cust_balance = account.current_balance - amount_delta
            if amount_delta > Decimal('0.00'):
                CustomerTransaction.objects.create(
                    account=account,
                    transaction_type='credit',
                    reason='adjustment',
                    transaction_date=new_date,
                    debit=Decimal('0.00'),
                    credit=amount_delta,
                    running_balance=new_cust_balance,
                    description=(
                        f"تعديل سند تحصيل #{collection.serial_num} (زيادة المبلغ من {old_amount:,.2f} إلى {new_amount:,.2f} {_curr()}){reason_suffix}"
                    )[:255],
                    created_by=user,
                )
            else:
                CustomerTransaction.objects.create(
                    account=account,
                    transaction_type='debit',
                    reason='adjustment',
                    transaction_date=new_date,
                    debit=abs(amount_delta),
                    credit=Decimal('0.00'),
                    running_balance=new_cust_balance,
                    description=(
                        f"تعديل سند تحصيل #{collection.serial_num} (تخفيض المبلغ من {old_amount:,.2f} إلى {new_amount:,.2f} {_curr()}){reason_suffix}"
                    )[:255],
                    created_by=user,
                )

            account.current_balance = new_cust_balance
            account.last_transaction_date = max(account.last_transaction_date or new_date, new_date)
            account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

        # 3. Persist updated Collection header
        collection.amount = new_amount
        collection.vault = new_vault
        collection.collection_date = new_date
        collection.due_date = new_due_date
        collection.payment_method = new_method
        collection.notes = new_notes
        collection.updated_by = user
        collection.save(update_fields=[
            'amount', 'vault', 'collection_date', 'due_date',
            'payment_method', 'notes', 'updated_by', 'updated_at',
        ])
        CustomerAccountService.sync_account_due_balances(
            account,
            legacy_credit_delta=max(Decimal('0.00'), amount_delta) if not collection.sales_order_id else Decimal('0.00'),
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_collection_updated(collection, old_amount, old_vault, user)

        from accounts.services import AuditLogService
        AuditLogService.log(
            action='update',
            action_type='COLLECTION_UPDATED',
            module='sales',
            actor=user,
            record_id=collection.id,
            record_name=f"Collection #{collection.serial_num}",
            description=(
                f"تعديل سند التحصيل #{collection.serial_num} للعميل {collection.customer.name} "
                f"(المبلغ: {old_amount:,.2f} ← {new_amount:,.2f} {_curr()} | الخزنة: {old_vault_name} ← {new_vault.name}){reason_suffix}"
            ),
            previous_values={
                'amount': str(old_amount),
                'vault': old_vault_name,
                'collection_date': str(old_date),
                'payment_method': old_method,
                'notes': old_notes,
            },
            new_values={
                'amount': str(new_amount),
                'vault': new_vault.name,
                'collection_date': str(new_date),
                'payment_method': new_method,
                'notes': new_notes,
                'customer_balance': str(account.current_balance),
            },
            reason=clean_reason,
            request=request,
        )

        return collection

    @classmethod
    @transaction.atomic
    def reverse_collection(cls, collection: Collection, user, reason: str = '', *, action_label: str = 'delete', request=None):
        """
        Safely reverses an immutable Collection without physical deletion:
        - Locks Collection, optional SalesOrder, Vault, and CustomerAccount
        - Prevents duplicate reversals
        - Posts reversing VaultTransaction (outflow) & CustomerTransaction (debit)
        - Restores CustomerAccount balance & releases linked SalesOrder paid balance
        - Writes SecurityAuditLog (COLLECTION_REVERSED or COLLECTION_DELETED)
        """
        clean_reason = (reason or '').strip()
        if not clean_reason:
            if action_label == 'delete':
                clean_reason = 'حذف وعكس سند التحصيل'
            else:
                raise ValidationError("يرجى توضيح سبب عكس / إلغاء سند التحصيل.")

        collection = Collection.objects.select_for_update().get(pk=collection.pk)
        if collection.is_reversed:
            raise ValidationError(f"سند التحصيل #{collection.serial_num} تم عكسه مسبقاً بالفعل.")

        if collection.sales_order_id:
            SalesOrder.objects.select_for_update().filter(pk=collection.sales_order_id).first()

        vault = Vault.objects.select_for_update().get(pk=collection.vault_id)
        if vault.current_balance < collection.amount:
            raise ValidationError(
                f"رصيد الخزنة ({vault.name}: {vault.current_balance:,.2f} {_curr()}) غير كافٍ لعكس سند التحصيل "
                f"بقيمة {collection.amount:,.2f} {_curr()}."
            )

        account = CustomerAccount.get_or_create_for_customer(collection.customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)

        now_dt = timezone.now()

        # 1. Reverse Vault balance & post reversing VaultTransaction
        vault.current_balance -= collection.amount
        vault.save(update_fields=['current_balance'])
        rev_vault_tx = VaultTransaction.objects.create(
            vault=vault,
            transaction_type='outflow',
            amount=collection.amount,
            running_balance=vault.current_balance,
            reference_type='collection_reversal',
            reference_id=collection.serial_num,
            description=f"عكس سند تحصيل #{collection.serial_num} ({collection.customer.name}) - {clean_reason}"[:255],
            created_by=user,
        )

        # 2. Reverse CustomerAccount balance & post reversing CustomerTransaction
        new_balance = account.current_balance + collection.amount
        rev_cust_tx = CustomerTransaction.objects.create(
            account=account,
            transaction_type='debit',
            reason='adjustment',
            transaction_date=now_dt.date(),
            debit=collection.amount,
            credit=Decimal('0.00'),
            running_balance=new_balance,
            description=f"عكس سند تحصيل #{collection.serial_num} - السبب: {clean_reason}"[:255],
            created_by=user,
        )
        account.current_balance = new_balance
        account.last_transaction_date = now_dt.date()
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

        # 3. Mark Collection reversed (preserving immutable record — zero physical deletion)
        collection.is_reversed = True
        collection.reversed_at = now_dt
        collection.reversed_by = user
        collection.reversal_reason = clean_reason
        collection.updated_by = user
        collection.save(update_fields=['is_reversed', 'reversed_at', 'reversed_by', 'reversal_reason', 'updated_by', 'updated_at'])
        CustomerAccountService.sync_account_due_balances(account)

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('collection', collection.pk, user, reason=clean_reason)

        audit_code = 'COLLECTION_DELETED' if action_label == 'delete' else 'COLLECTION_REVERSED'
        action_verb = 'حذف وعكس' if action_label == 'delete' else 'عكس'
        from accounts.services import AuditLogService
        AuditLogService.log(
            action='delete' if action_label == 'delete' else 'update',
            action_type=audit_code,
            module='sales',
            actor=user,
            record_id=collection.id,
            record_name=f"Collection #{collection.serial_num}",
            description=f"{action_verb} سند تحصيل #{collection.serial_num} بقيمة {collection.amount:,.2f} {_curr()} للعميل {collection.customer.name}: {clean_reason}",
            reason=clean_reason,
            new_values={
                'serial_num': collection.serial_num,
                'amount': str(collection.amount),
                'vault': vault.name,
                'sales_order': collection.sales_order.order_number if collection.sales_order else None,
                'reversal_vault_tx_id': rev_vault_tx.id,
                'reversal_customer_tx_id': rev_cust_tx.id,
                'customer_balance': str(new_balance),
            },
            request=request,
        )

        return collection


class SalesReturnOrderService:

    @classmethod
    @transaction.atomic
    def create_return_order(cls, sales_order, target_warehouse=None, order_date=None, items_data=None, user=None, notes="", **kwargs):
        """
        Creates a new SalesReturnOrder strictly referencing an eligible original order and its items.
        Enforces Returnable Quantity = Original Ordered Quantity - Previously Returned Quantity.
        """
        target_warehouse = target_warehouse or kwargs.get('destination_warehouse')
        notes = notes or kwargs.get('reason', '')
        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في أمر إرجاع المبيعات.")

        if not sales_order:
            raise ValidationError("أمر البيع الأصلي إلزامي لإنشاء مرتجع مبيعات.")

        # Lock parent order to prevent concurrent over-returns
        parent_order = SalesOrder.objects.select_for_update().get(pk=sales_order.pk)
        if parent_order.status not in ['delivered', 'invoiced']:
            raise ValidationError(f"لا يمكن إنشاء مرتجع لأمر بيع بحالة '{parent_order.status_display_ar}'. يجب أن يكون أمر البيع مسلماً أو مفوتراً.")

        warehouse = target_warehouse or parent_order.source_warehouse
        if not warehouse:
            raise ValidationError("يرجى تحديد مخزن استلام المرتجع.")

        from .models import SalesReturnOrder, SalesReturnOrderItem
        from activities.models import ApprovalAuditLog

        return_order = SalesReturnOrder.objects.create(
            sales_order=parent_order,
            customer=parent_order.customer,
            target_warehouse=warehouse,
            order_date=_coerce_local_date(order_date),
            notes=notes,
            created_by=user,
            updated_by=user,
            status='pending'
        )

        for itm in items_data:
            orig_item_id = itm.get('original_item_id') or itm.get('sales_order_item_id') or getattr(itm.get('original_item'), 'id', None)
            if not orig_item_id:
                raise ValidationError("يجب تحديد بند أمر البيع الأصلي لكل صنف في المرتجع.")

            orig_item = parent_order.items.select_for_update().filter(id=orig_item_id).first()
            if not orig_item:
                raise ValidationError("الصنف المحدد غير موجود في بنود أمر البيع الأصلي.")

            qty = parse_positive_integer_quantity(itm.get('quantity'), item_label=orig_item.product.name)

            # Calculate previously returned quantity
            from django.db.models import Sum
            returned_so_far = SalesReturnOrderItem.objects.filter(
                order__sales_order=parent_order,
                original_item=orig_item
            ).exclude(order__status__in=['cancelled', 'rejected']).aggregate(s=Sum('quantity'))['s'] or Decimal('0.00')

            returnable_qty = orig_item.quantity - returned_so_far
            if qty > returnable_qty:
                raise ValidationError(
                    f"الكمية المرتجعة من الصنف '{orig_item.product.name}' ({qty:,.0f}) تتجاوز الكمية المتبقية القابلة للإرجاع ({returnable_qty:,.0f}). "
                    f"(الكمية الأصلية: {orig_item.quantity:,.0f}، المرتجع سابقاً: {returned_so_far:,.0f})"
                )

            unit_price = Decimal(str(itm.get('unit_price', orig_item.unit_price)))
            disc_pct = Decimal(str(itm.get('discount_percentage', orig_item.discount_percentage or 0)))
            tax_pct = Decimal(str(itm.get('tax_percentage', orig_item.tax_percentage or 0)))
            if tax_pct < Decimal('0.00') or tax_pct > Decimal('100.00'):
                raise ValidationError(f"نسبة الضريبة للصنف '{orig_item.product.name}' يجب أن تكون بين 0% و 100%.")
            condition = itm.get('condition')
            if not condition:
                condition = 'damaged' if itm.get('is_damaged') else 'resalable'
            batch = itm.get('batch_number', '')
            expiry = itm.get('expiry_date') or None

            SalesReturnOrderItem.objects.create(
                order=return_order,
                original_item=orig_item,
                product=orig_item.product,
                condition=condition,
                quantity=qty,
                unit_price=unit_price,
                discount_percentage=disc_pct,
                tax_percentage=tax_pct,
                batch_number=batch,
                expiry_date=expiry
            )

        return_order.recalculate_totals()

        from master_data.models import SalesSettings
        from accounts.permissions import has_perm_or_admin
        sales_settings = SalesSettings.get_settings()
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        is_approver = is_super or has_perm_or_admin(user, 'sales:returns/approve')
        require_mgr = bool(getattr(sales_settings, 'require_manager_approval', False))
        apply_stock_sub = bool(getattr(sales_settings, 'apply_stock_on_submission', False))
        apply_fin_sub = bool(getattr(sales_settings, 'apply_financial_on_submission', False))
        needs_approval = require_mgr and not is_approver

        return_order.posting_policy_snapshot = {
            'require_manager_approval': require_mgr,
            'apply_stock_on_submission': apply_stock_sub,
            'apply_financial_on_submission': apply_fin_sub,
        }

        if not needs_approval:
            return_order.approved_by = user
            return_order.approved_at = timezone.now()
            return_order.status = 'settled'
            return_order.save(update_fields=['posting_policy_snapshot', 'approved_by', 'approved_at', 'status'])
            cls._post_stock(return_order, user)
            cls._post_financials(return_order, user)
        else:
            return_order.status = 'pending'
            return_order.save(update_fields=['posting_policy_snapshot', 'status'])
            if apply_stock_sub:
                cls._post_stock(return_order, user)
            if apply_fin_sub:
                cls._post_financials(return_order, user)

        ApprovalAuditLog.objects.create(
            record_type='sales_return',
            sales_return=return_order,
            action='created',
            actor=user,
            status_before='',
            status_after=return_order.status,
            reason=(
                f"إنشاء مرتجع مبيعات بانتظار الاعتماد لأمر البيع #{parent_order.order_number}"
                if needs_approval
                else f"إنشاء وتنفيذ إشعار مرتجع مبيعات لأمر البيع #{parent_order.order_number}"
            ),
            changes=[{'field': 'الحالة', 'old': '-', 'new': return_order.status_display_ar}],
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_RETURN_CREATED',
            module='sales',
            actor=user,
            record_id=return_order.id,
            record_name=f"{return_order.order_number} ({return_order.customer.name})",
            description=f"إنشاء مرتجع مبيعات {return_order.order_number} لأمر البيع {parent_order.order_number} بمبلغ {return_order.grand_total:,.2f} {_curr()}",
            new_values={
                'order_number': return_order.order_number,
                'sales_order': parent_order.order_number,
                'customer': return_order.customer.name,
                'warehouse': return_order.target_warehouse.name,
                'grand_total': str(return_order.grand_total),
                'status': return_order.status,
                'stock_posted': return_order.stock_posted,
                'financial_posted': return_order.financial_posted,
            }
        )
        return return_order

    @staticmethod
    def _collect_applied_return_lots(return_order: SalesReturnOrder, items_list) -> dict:
        """
        Compute the exact `(product_id, batch_number) -> quantity` map that was
        previously added to `InventoryLot` by this SalesReturnOrder (combining
        explicit resalable batched lines AND unbatched FEFO parent-restored slices
        recorded on `return_order.memo.items`, while excluding damaged lines and
        never double-counting or skipping mixed batched/unbatched lines of the
        same product).
        """
        lot_qty = {}
        non_fefo_memo_qty = {}
        for it in items_list:
            b_clean = (it.batch_number or '').strip()
            if it.condition == 'resalable' and (b_clean or it.expiry_date):
                lk = (it.product_id, b_clean or 'DEFAULT')
                lot_qty[lk] = lot_qty.get(lk, Decimal('0.00')) + it.quantity
                if b_clean:
                    mk = (it.product_id, b_clean)
                    non_fefo_memo_qty[mk] = non_fefo_memo_qty.get(mk, Decimal('0.00')) + it.quantity
            elif it.condition != 'resalable' and b_clean:
                mk = (it.product_id, b_clean)
                non_fefo_memo_qty[mk] = non_fefo_memo_qty.get(mk, Decimal('0.00')) + it.quantity

        if return_order.memo_id:
            for mi in return_order.memo.items.filter(batch_number__gt=''):
                mk = (mi.product_id, mi.batch_number.strip())
                already_accounted = non_fefo_memo_qty.get(mk, Decimal('0.00'))
                if already_accounted > Decimal('0.00'):
                    consumed = min(already_accounted, mi.quantity)
                    non_fefo_memo_qty[mk] = already_accounted - consumed
                    fefo_rem = mi.quantity - consumed
                else:
                    fefo_rem = mi.quantity
                if fefo_rem > Decimal('0.00'):
                    lot_qty[mk] = lot_qty.get(mk, Decimal('0.00')) + fefo_rem
        return lot_qty

    @classmethod
    @transaction.atomic
    def update_return_order(cls, return_order, items_data, user, target_warehouse=None, order_date=None, notes=None, return_date=None):
        """
        Net-delta editing for a SalesReturnOrder (non-cancelled, non-rejected):
        - Validates returnable quantities against parent SalesOrder excluding this return order
        - Reconciles resalable stock & lots via net delta (canonical locking)
        - Syncs linked InventoryMemo and CustomerAccount/CustomerTransaction by net delta
        - Logs structured diff to ApprovalAuditLog & SecurityAuditLog
        """
        import re
        from inventory.services import InventoryMemoService

        return_order = SalesReturnOrder.objects.select_for_update().get(pk=return_order.pk)
        if return_order.status in ('cancelled', 'rejected'):
            raise ValidationError("لا يمكن تعديل مرتجع مبيعات ملغى أو مرفوض.")
        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في مرتجع المبيعات.")

        parent_order = (
            SalesOrder.objects.select_for_update().filter(pk=return_order.sales_order_id).first()
            if return_order.sales_order_id
            else None
        )
        new_wh = target_warehouse or return_order.target_warehouse
        if not new_wh or not new_wh.is_active:
            raise ValidationError("مخزن الاستلام المحدد غير صالح أو معطل.")

        old_wh = return_order.target_warehouse
        old_grand_total = return_order.grand_total
        was_stocked = bool(return_order.stock_posted or return_order.memo_id) or return_order.status in ('delivered', 'settled')
        was_settled = bool(return_order.financial_posted) or (return_order.status == 'settled')

        old_items = list(return_order.items.select_related('product', 'original_item'))
        product_map = {oi.product_id: oi.product for oi in old_items}
        old_resalable_by_prod = {}
        old_qty_by_prod = {}
        for oi in old_items:
            old_qty_by_prod[oi.product_id] = old_qty_by_prod.get(oi.product_id, Decimal('0.00')) + oi.quantity
            if oi.condition == 'resalable':
                old_resalable_by_prod[oi.product_id] = old_resalable_by_prod.get(oi.product_id, Decimal('0.00')) + oi.quantity

        old_lot_qty = cls._collect_applied_return_lots(return_order, old_items) if was_stocked else {}

        # Validate returnable quantities (linked vs standalone)
        normalized_items = []
        new_resalable_by_prod = {}
        new_qty_by_prod = {}
        new_lot_qty = {}
        qty_by_orig_item = {}

        for itm in items_data:
            orig_item = None
            if parent_order is not None:
                orig_item_id = itm.get('original_item_id') or getattr(itm.get('original_item'), 'id', None)
                if orig_item_id:
                    orig_item = parent_order.items.select_for_update().filter(id=orig_item_id).first()
                elif itm.get('product'):
                    orig_item = parent_order.items.select_for_update().filter(product=itm['product']).first()
                if not orig_item:
                    raise ValidationError("أحد البنود المحددة غير مرتبط بأمر البيع الأصلي.")
                product = orig_item.product
                # Decision 2: Linked Sales Returns lock price, discount & tax to the original Sales Order item
                unit_price = orig_item.unit_price
                disc = orig_item.discount_percentage
                tax_pct = orig_item.tax_percentage
            else:
                product = itm.get('product')
                if not product:
                    raise ValidationError("يجب تحديد منتج صالح لكل بند في مرتجع المبيعات.")
                unit_price = Decimal(str(itm.get('unit_price', 0)))
                disc = Decimal(str(itm.get('discount_percentage', 0)))
                tax_pct = Decimal(str(itm.get('tax_percentage', 0)))
                if unit_price < Decimal('0.00'):
                    raise ValidationError(f"سعر الوحدة للصنف '{product.name}' لا يمكن أن يكون سالباً.")
                if disc < Decimal('0.00') or disc > Decimal('100.00'):
                    raise ValidationError(f"نسبة الخصم للصنف '{product.name}' يجب أن تكون بين 0% و 100%.")
                if tax_pct < Decimal('0.00') or tax_pct > Decimal('100.00'):
                    raise ValidationError(f"نسبة الضريبة للصنف '{product.name}' يجب أن تكون بين 0% و 100%.")

            product_map[product.id] = product
            qty = parse_positive_integer_quantity(itm.get('quantity'), item_label=product.name)
            condition = itm.get('condition') or 'resalable'
            if condition not in ('resalable', 'damaged'):
                raise ValidationError("حالة الصنف المرتجع غير صالحة.")
            batch = (itm.get('batch_number') or '').strip()
            expiry = itm.get('expiry_date') or None

            if parent_order is not None and orig_item is not None:
                qty_by_orig_item[orig_item.id] = qty_by_orig_item.get(orig_item.id, Decimal('0.00')) + qty
                other_returned = SalesReturnOrderItem.objects.filter(
                    order__sales_order=parent_order,
                    original_item=orig_item,
                ).exclude(order=return_order).exclude(order__status__in=['cancelled', 'rejected']).aggregate(
                    s=Sum('quantity')
                )['s'] or Decimal('0.00')
                max_returnable = orig_item.quantity - other_returned
                if qty_by_orig_item[orig_item.id] > max_returnable:
                    raise ValidationError(
                        f"الكمية المرتجعة للصنف '{product.name}' ({qty_by_orig_item[orig_item.id]:,.0f}) "
                        f"تتجاوز الكمية المتاحة للإرجاع ({max_returnable:,.0f})."
                    )

            new_qty_by_prod[product.id] = new_qty_by_prod.get(product.id, Decimal('0.00')) + qty
            if condition == 'resalable':
                new_resalable_by_prod[product.id] = new_resalable_by_prod.get(product.id, Decimal('0.00')) + qty
                if batch or expiry:
                    lk = (product.id, batch or 'DEFAULT')
                    new_lot_qty[lk] = new_lot_qty.get(lk, Decimal('0.00')) + qty

            normalized_items.append({
                'original_item': orig_item,
                'product': product,
                'quantity': qty,
                'unit_price': unit_price,
                'discount_percentage': disc,
                'tax_percentage': tax_pct,
                'condition': condition,
                'batch_number': batch,
                'expiry_date': expiry,
            })

        # Net-delta resalable stock reconciliation
        net_stock_deltas = {}
        stocks_map = {}
        if was_stocked and old_wh:
            for pid, q in old_resalable_by_prod.items():
                net_stock_deltas[(old_wh.id, pid)] = net_stock_deltas.get((old_wh.id, pid), Decimal('0.00')) - q
            for pid, q in new_resalable_by_prod.items():
                net_stock_deltas[(new_wh.id, pid)] = net_stock_deltas.get((new_wh.id, pid), Decimal('0.00')) + q

            if net_stock_deltas:
                stocks_map = InventoryMemoService.lock_stocks_canonical(
                    net_stock_deltas.keys(), product_map=product_map
                )
                for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
                    if delta < Decimal('0.00'):
                        st = stocks_map[(wh_id, pid)]
                        if st.qty_available < abs(delta):
                            raise ValidationError(
                                f"لا يمكن تقليل الكمية المرتجعة القابلة للبيع من الصنف '{product_map[pid].name}' "
                                f"لأن الرصيد المتاح بالمخزن ({st.qty_available:,.0f}) أقل من الفرق المطلوب خصمه ({abs(delta):,.0f})."
                            )

        # Update return header & items
        return_order.target_warehouse = new_wh
        effective_date = order_date if order_date is not None else return_date
        if effective_date is not None:
            return_order.order_date = effective_date
        if notes is not None:
            return_order.notes = notes
        return_order.updated_by = user
        return_order.save(update_fields=['target_warehouse', 'order_date', 'notes', 'updated_by', 'updated_at'])

        return_order.items.all().delete()
        for itm in normalized_items:
            SalesReturnOrderItem.objects.create(
                order=return_order,
                original_item=itm['original_item'],
                product=itm['product'],
                quantity=itm['quantity'],
                unit_price=itm['unit_price'],
                discount_percentage=itm['discount_percentage'],
                tax_percentage=itm['tax_percentage'],
                condition=itm['condition'],
                batch_number=itm['batch_number'],
                expiry_date=itm['expiry_date'],
            )
        return_order.recalculate_totals()

        # Apply net stock & lot deltas
        if was_stocked and old_wh:
            for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
                if delta == Decimal('0.00'):
                    continue
                st = stocks_map[(wh_id, pid)]
                st.qty_on_hand = max(Decimal('0.00'), st.qty_on_hand + delta)
                st.save(update_fields=['qty_on_hand', 'updated_at'])

            lot_deltas = {}
            for (pid, b), q in old_lot_qty.items():
                lot_deltas[(old_wh.id, pid, b)] = lot_deltas.get((old_wh.id, pid, b), Decimal('0.00')) - q
            for (pid, b), q in new_lot_qty.items():
                lot_deltas[(new_wh.id, pid, b)] = lot_deltas.get((new_wh.id, pid, b), Decimal('0.00')) + q
            for (wh_id, pid, b), ldelta in sorted(lot_deltas.items()):
                if ldelta == Decimal('0.00'):
                    continue
                st = stocks_map[(wh_id, pid)]
                if ldelta > Decimal('0.00'):
                    lot, _ = InventoryLot.objects.select_for_update().get_or_create(
                        stock=st, batch_number=b, defaults={'quantity': Decimal('0.00')}
                    )
                    lot.quantity += ldelta
                    lot.save(update_fields=['quantity'])
                else:
                    lot = InventoryLot.objects.select_for_update().filter(stock=st, batch_number=b).first()
                    if lot:
                        lot.quantity = max(Decimal('0.00'), lot.quantity + ldelta)
                        lot.save(update_fields=['quantity'])

            from inventory.services import InventoryLotService
            parent_memo = getattr(parent_order, 'memo', None) if parent_order else None
            restored_slices_by_item = {}
            for itm in return_order.items.select_related('product'):
                if itm.condition == 'resalable' and not (itm.batch_number or itm.expiry_date) and parent_memo is not None:
                    st = stocks_map.get((new_wh.id, itm.product_id))
                    if st is not None:
                        slices = InventoryLotService.restore_lots_from_parent_memo(
                            st, parent_memo, itm.product_id, itm.quantity
                        )
                        if slices:
                            restored_slices_by_item[itm.id] = slices

            if return_order.memo:
                return_order.memo.warehouse = new_wh
                return_order.memo.save(update_fields=['warehouse'])
                return_order.memo.items.all().delete()
                for itm in return_order.items.select_related('product'):
                    slices = restored_slices_by_item.get(itm.id)
                    if slices:
                        restored_qty = sum((s['quantity'] for s in slices), Decimal('0.00'))
                        for sl in slices:
                            InventoryMemoItem.objects.create(
                                memo=return_order.memo,
                                product=itm.product,
                                quantity=sl['quantity'],
                                unit_cost=itm.product.default_purchase_cost,
                                batch_number=sl['batch_number'],
                                expiry_date=sl['expiry_date'],
                            )
                        rem_unbatched = (itm.quantity - restored_qty).quantize(Decimal('0.01'))
                        if rem_unbatched > Decimal('0.00'):
                            InventoryMemoItem.objects.create(
                                memo=return_order.memo,
                                product=itm.product,
                                quantity=rem_unbatched,
                                unit_cost=itm.product.default_purchase_cost,
                                batch_number='',
                                expiry_date=None,
                            )
                    else:
                        InventoryMemoItem.objects.create(
                            memo=return_order.memo,
                            product=itm.product,
                            quantity=itm.quantity,
                            unit_cost=itm.product.default_purchase_cost,
                            batch_number=itm.batch_number or '',
                            expiry_date=itm.expiry_date,
                        )

        # Apply net customer ledger delta (return credit reduces balance, so balance_delta = old_total - new_total)
        if was_settled:
            account = CustomerAccount.get_or_create_for_customer(return_order.customer)
            account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
            balance_delta = old_grand_total - return_order.grand_total
            if balance_delta != Decimal('0.00'):
                account.current_balance += balance_delta
                account.last_transaction_date = timezone.now().date()
                account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

            tx = find_existing_sales_return_transaction(return_order, account=account)
            if tx:
                tx.credit = return_order.grand_total
                tx.running_balance = account.current_balance
                tx.save(update_fields=['credit', 'running_balance'])
                CustomerAccountService.recalculate_account_ledger(account)
            CustomerAccountService.sync_account_due_balances(
                account,
                legacy_credit_delta=max(Decimal('0.00'), return_order.grand_total - old_grand_total) if not return_order.sales_order_id else Decimal('0.00'),
            )

        changes = []
        if old_wh and old_wh.id != new_wh.id:
            changes.append({'field': 'مخزن الاستلام', 'old': old_wh.name, 'new': new_wh.name})
        if old_grand_total != return_order.grand_total:
            changes.append({'field': 'إجمالي المرتجع', 'old': f"{old_grand_total:,.2f} {_curr()}", 'new': f"{return_order.grand_total:,.2f} {_curr()}"})
        for pid in sorted(set(old_qty_by_prod.keys()) | set(new_qty_by_prod.keys())):
            oq = old_qty_by_prod.get(pid, Decimal('0.00'))
            nq = new_qty_by_prod.get(pid, Decimal('0.00'))
            if oq != nq:
                changes.append({'field': f"صنف: {product_map[pid].name}", 'old': f"{oq:,.0f}", 'new': f"{nq:,.0f}"})

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='sales_return',
            sales_return=return_order,
            action='edited_by_manager',
            actor=user,
            status_before=return_order.status,
            status_after=return_order.status,
            reason=f"تعديل مرتجع المبيعات ({len(changes)} تغيير)",
            changes=changes,
        )

        from accounts.services import AuditLogService
        AuditLogService.log(
            action_type='SALES_RETURN_UPDATED',
            module='sales',
            actor=user,
            record_id=return_order.id,
            record_name=f"{return_order.order_number} ({return_order.customer.name})",
            description=f"تعديل مرتجع مبيعات {return_order.order_number} بإجمالي {return_order.grand_total:,.2f} {_curr()}",
            previous_values={'grand_total': str(old_grand_total)},
            new_values={'grand_total': str(return_order.grand_total), 'changes': changes},
        )
        if was_stocked or was_settled:
            from accounting.erp_integration import ERPAccountingBridge
            ERPAccountingBridge.reverse_source_journals(
                'salesreturnorder', return_order.pk, user, reason=f"تعديل مرتجع مبيعات {return_order.order_number}"
            )
            if was_stocked:
                res_cogs = Decimal('0.00')
                dmg_cogs = Decimal('0.00')
                for item in return_order.items.select_related('product'):
                    st = InventoryStock.objects.filter(warehouse=return_order.target_warehouse, product=item.product).first()
                    wac = (st.product_cost if (st and st.product_cost and st.product_cost > 0) else item.product.default_purchase_cost) or Decimal('0.00')
                    if item.condition == 'resalable':
                        res_cogs += item.quantity * wac
                    else:
                        dmg_cogs += item.quantity * wac
                ERPAccountingBridge.on_sales_return_stock_posted(return_order, res_cogs, dmg_cogs, user)
            if was_settled:
                ERPAccountingBridge.on_sales_return_financial_posted(return_order, user)
        return return_order

    @classmethod
    @transaction.atomic
    def delete_return_order(cls, return_order, user):
        """
        Deletes a sales return order safely with financial and inventory reversal:
        1. Checks warehouse available stock is sufficient before deducting.
        2. Deducts returned stock from warehouse.
        3. Reverts Customer Account balance (restores debt).
        4. Deletes inward memo and return order.
        5. Logs deletion to SecurityAuditLog.
        """
        import re
        return_order = SalesReturnOrder.objects.select_for_update().get(pk=return_order.pk)
        was_stocked = return_order.stock_posted or bool(return_order.memo_id) or return_order.status in ('delivered', 'settled')
        was_settled = return_order.financial_posted or return_order.status == 'settled'

        if was_stocked and return_order.target_warehouse:
            all_items = list(return_order.items.select_related('product'))
            resalable_items = [i for i in all_items if i.condition == 'resalable']
            qty_by_prod = {}
            prod_names = {}
            for item in resalable_items:
                qty_by_prod[item.product_id] = qty_by_prod.get(item.product_id, Decimal('0.00')) + item.quantity
                prod_names[item.product_id] = item.product.name
            for prod_id, needed_qty in sorted(qty_by_prod.items()):
                stock = InventoryStock.objects.select_for_update().filter(
                    warehouse=return_order.target_warehouse,
                    product_id=prod_id,
                ).first()
                if not stock or stock.qty_available < needed_qty:
                    raise ValidationError(
                        f"لا يمكن حذف مرتجع المبيعات لأن رصيد الصنف '{prod_names[prod_id]}' المتاح في المخزن أقل من الكمية المرتجعة."
                    )
            for item in resalable_items:
                stock = InventoryStock.objects.select_for_update().get(
                    warehouse=return_order.target_warehouse,
                    product=item.product,
                )
                stock.qty_on_hand -= item.quantity
                stock.save(update_fields=['qty_on_hand', 'updated_at'])

            # Reverse exact applied lots (both explicit batched lines and FEFO parent-restored slices)
            applied_lots = cls._collect_applied_return_lots(return_order, all_items)
            for (pid, batch_key), lot_q in sorted(applied_lots.items()):
                if lot_q <= Decimal('0.00'):
                    continue
                stock = InventoryStock.objects.select_for_update().filter(
                    warehouse=return_order.target_warehouse,
                    product_id=pid,
                ).first()
                if stock:
                    lot = InventoryLot.objects.select_for_update().filter(
                        stock=stock, batch_number=batch_key
                    ).first()
                    if lot:
                        lot.quantity = max(Decimal('0.00'), lot.quantity - lot_q)
                        lot.save(update_fields=['quantity'])

        account_to_sync = None
        if was_settled:
            account = CustomerAccount.get_or_create_for_customer(return_order.customer)
            account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
            account.current_balance += return_order.grand_total
            account.save(update_fields=['current_balance', 'updated_at'])

            matched_ids = list(
                CustomerTransaction.objects.filter(account=account, sales_return_order=return_order, reason='sales_return')
                .values_list('id', flat=True)
            )
            if not matched_ids:
                token_pat = re.compile(r'(^|[^\dA-Za-z])' + re.escape(return_order.order_number) + r'($|[^\dA-Za-z])')
                candidate_txs = CustomerTransaction.objects.filter(
                    account=account,
                    reason='sales_return',
                    description__contains=return_order.order_number
                )
                matched_ids = [t.id for t in candidate_txs if token_pat.search(t.description or '')]
            if matched_ids:
                CustomerTransaction.objects.filter(id__in=matched_ids).delete()
                CustomerAccountService.recalculate_account_ledger(account)
            account_to_sync = account

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('salesreturnorder', return_order.pk, user, reason=f"حذف مرتجع مبيعات {return_order.order_number}")

        memo = return_order.memo
        if memo:
            return_order.memo = None
            return_order.save(update_fields=['memo'])
            memo.items.all().delete()
            memo.delete()

        order_num = return_order.order_number
        customer_name = return_order.customer.name
        grand_total = str(return_order.grand_total)

        from accounts.services import AuditLogService
        AuditLogService.log(
            action='delete',
            action_type='SALES_RETURN_DELETED',
            module='sales',
            actor=user,
            record_id=return_order.id,
            record_name=f"Sales Return #{order_num}",
            description=f"حذف مرتجع مبيعات رقم {order_num} للعميل {customer_name} وعكس المخزون والقيد المالي ({grand_total} {_curr()})",
            status='SUCCESS'
        )

        return_order.items.all().delete()
        return_order.delete()
        if account_to_sync is not None:
            CustomerAccountService.sync_account_due_balances(account_to_sync)

    @classmethod
    def _post_stock(cls, locked_order: SalesReturnOrder, user):
        """Idempotently posts inward stock & lots for resalable items of a SalesReturnOrder."""
        if locked_order.stock_posted or (locked_order.memo_id and getattr(locked_order.memo, 'status', '') == 'applied'):
            if not locked_order.stock_posted:
                locked_order.stock_posted = True
                locked_order.stock_posted_at = locked_order.stock_posted_at or locked_order.stocked_at or timezone.now()
                locked_order.save(update_fields=['stock_posted', 'stock_posted_at'])
            return locked_order.memo

        from inventory.services import InventoryLotService, InventoryMemoService
        now_dt = timezone.now()
        items_list = list(locked_order.items.select_related('product'))
        resalable_pairs = set()
        prod_map = {}
        for item in items_list:
            prod_map[item.product_id] = item.product
            if item.condition == 'resalable':
                resalable_pairs.add((locked_order.target_warehouse_id, item.product_id))

        stocks_map = InventoryMemoService.lock_stocks_canonical(resalable_pairs, product_map=prod_map) if resalable_pairs else {}
        memo_number = SalesOrderService._next_unique_memo_number(f"MEMO-IN-RET-{locked_order.serial_num}")
        memo = InventoryMemo.objects.create(
            memo_number=memo_number,
            memo_type='inward',
            warehouse=locked_order.target_warehouse,
            statement=f"إذن إضافة استلام مرتجع مبيعات {locked_order.order_number} من العميل {locked_order.customer.name}",
            status='applied',
            applied_at=now_dt,
            notes=f"Generated from Sales Return #{locked_order.order_number}",
            created_by=user,
        )
        parent_memo = getattr(locked_order.sales_order, 'memo', None) if locked_order.sales_order_id else None
        resalable_cogs = Decimal('0.00')
        damaged_cogs = Decimal('0.00')
        for item in items_list:
            st = stocks_map.get((locked_order.target_warehouse_id, item.product_id))
            if st is None:
                st = InventoryStock.objects.filter(warehouse=locked_order.target_warehouse, product=item.product).first()
            wac = (st.product_cost if (st and st.product_cost and st.product_cost > 0) else item.product.default_purchase_cost) or Decimal('0.00')
            if item.condition == 'resalable':
                resalable_cogs += item.quantity * wac
                stock = stocks_map[(locked_order.target_warehouse_id, item.product_id)]
                stock.qty_on_hand += item.quantity
                stock.save(update_fields=['qty_on_hand', 'updated_at'])
                if item.batch_number or item.expiry_date:
                    InventoryLotService.restore_fefo_lots(
                        stock,
                        [{'batch_number': item.batch_number or 'DEFAULT', 'expiry_date': item.expiry_date, 'quantity': item.quantity}],
                    )
                    InventoryMemoItem.objects.create(
                        memo=memo,
                        product=item.product,
                        quantity=item.quantity,
                        unit_cost=wac,
                        batch_number=item.batch_number,
                        expiry_date=item.expiry_date,
                    )
                else:
                    restored_slices = InventoryLotService.restore_lots_from_parent_memo(
                        stock, parent_memo, item.product_id, item.quantity
                    )
                    if restored_slices:
                        restored_qty = sum((s['quantity'] for s in restored_slices), Decimal('0.00'))
                        for sl in restored_slices:
                            InventoryMemoItem.objects.create(
                                memo=memo,
                                product=item.product,
                                quantity=sl['quantity'],
                                unit_cost=wac,
                                batch_number=sl['batch_number'],
                                expiry_date=sl['expiry_date'],
                            )
                        rem_unbatched = (item.quantity - restored_qty).quantize(Decimal('0.01'))
                        if rem_unbatched > Decimal('0.00'):
                            InventoryMemoItem.objects.create(
                                memo=memo, product=item.product, quantity=rem_unbatched, unit_cost=wac
                            )
                    else:
                        InventoryMemoItem.objects.create(
                            memo=memo, product=item.product, quantity=item.quantity, unit_cost=wac
                        )
            else:
                damaged_cogs += item.quantity * wac
                InventoryMemoItem.objects.create(
                    memo=memo,
                    product=item.product,
                    quantity=item.quantity,
                    unit_cost=wac,
                    batch_number=item.batch_number,
                    expiry_date=item.expiry_date,
                )

        locked_order.memo = memo
        locked_order.stocked_at = now_dt
        locked_order.stock_posted = True
        locked_order.stock_posted_at = now_dt
        locked_order.save(update_fields=['memo', 'stocked_at', 'stock_posted', 'stock_posted_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_sales_return_stock_posted(locked_order, resalable_cogs, damaged_cogs, user)
        return memo

    @classmethod
    def _assign_credit_note_number_if_missing(cls, locked_order: SalesReturnOrder, cn_date=None):
        """
        Allocates an independent yearly sequential credit note number (`CN-YYYY-00001`)
        strictly when `locked_order.credit_note_number` is empty. Never overwrites existing values.
        """
        if locked_order.credit_note_number:
            return locked_order.credit_note_number
        from master_data.sequence_service import DocumentSequenceService
        eff_date = _coerce_local_date(cn_date or locked_order.order_date or timezone.localdate())
        cn_code = DocumentSequenceService.next_yearly_code(
            'sales_credit_note',
            year=eff_date.year,
            base_prefix='CN',
            padding=5,
            description='تسلسل إشعارات الدائن لمرتجعات المبيعات',
            exists_fn=lambda c: SalesReturnOrder.objects.filter(credit_note_number=c).exists(),
        )
        locked_order.credit_note_number = cn_code
        locked_order.credit_note_date = locked_order.credit_note_date or eff_date
        return cn_code

    @classmethod
    def _post_financials(cls, locked_order: SalesReturnOrder, user):
        """Idempotently posts credit CustomerTransaction for a SalesReturnOrder."""
        account = CustomerAccount.get_or_create_for_customer(locked_order.customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
        existing_tx = find_existing_sales_return_transaction(locked_order, account=account)
        if locked_order.financial_posted or existing_tx:
            update_f = []
            if not locked_order.financial_posted:
                locked_order.financial_posted = True
                locked_order.financial_posted_at = locked_order.financial_posted_at or locked_order.settled_at or timezone.now()
                update_f.extend(['financial_posted', 'financial_posted_at'])
            if not locked_order.credit_note_number:
                cls._assign_credit_note_number_if_missing(locked_order, cn_date=locked_order.order_date)
                update_f.extend(['credit_note_number', 'credit_note_date'])
            if update_f:
                locked_order.save(update_fields=update_f)
            return existing_tx

        now_dt = timezone.now()
        tx_date = _coerce_local_date(locked_order.order_date)
        prev_last_date = _coerce_local_date(account.last_transaction_date) if account.last_transaction_date else None
        new_balance = account.current_balance - locked_order.grand_total
        cls._assign_credit_note_number_if_missing(locked_order, cn_date=tx_date)
        tx = CustomerTransaction.objects.create(
            account=account,
            sales_return_order=locked_order,
            transaction_type='credit',
            reason='sales_return',
            transaction_date=tx_date,
            credit=locked_order.grand_total,
            debit=Decimal('0.00'),
            running_balance=new_balance,
            description=f"إشعار دائن {locked_order.credit_note_number} مرتجع مبيعات {locked_order.order_number}" + (f" (أمر بيع #{locked_order.sales_order.order_number})" if locked_order.sales_order else ""),
            created_by=user,
        )
        account.current_balance = new_balance
        if not prev_last_date or tx_date > prev_last_date:
            account.last_transaction_date = tx_date
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        if prev_last_date and tx_date < prev_last_date:
            CustomerAccountService.recalculate_account_ledger(account)

        locked_order.settled_at = locked_order.settled_at or now_dt
        locked_order.financial_posted = True
        locked_order.financial_posted_at = now_dt
        locked_order.save(update_fields=['settled_at', 'financial_posted', 'financial_posted_at', 'credit_note_number', 'credit_note_date'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_sales_return_financial_posted(locked_order, user)
        CustomerAccountService.sync_account_due_balances(
            account,
            legacy_credit_delta=locked_order.grand_total if not locked_order.sales_order_id else Decimal('0.00'),
        )
        return tx

    @classmethod
    def _reverse_stock(cls, locked_order: SalesReturnOrder, user, reason: str = ''):
        """
        Atomically reverses already-posted inward stock for a SalesReturnOrder.
        Verifies sufficient available quantity before deducting (never creates negative stock).
        """
        if not locked_order.stock_posted and not (locked_order.memo_id and getattr(locked_order.memo, 'status', '') == 'applied'):
            return
        from inventory.services import InventoryMemoService
        items_list = list(locked_order.items.select_related('product'))
        agg_resalable = {}
        prod_map = {}
        for item in items_list:
            if item.condition == 'resalable':
                prod_map[item.product_id] = item.product
                agg_resalable[item.product_id] = agg_resalable.get(item.product_id, Decimal('0.00')) + item.quantity

        if agg_resalable and locked_order.target_warehouse_id:
            stocks_map = InventoryMemoService.lock_stocks_canonical(
                [(locked_order.target_warehouse_id, pid) for pid in agg_resalable.keys()],
                product_map=prod_map,
            )
            for pid, qty in sorted(agg_resalable.items()):
                stock = stocks_map[(locked_order.target_warehouse_id, pid)]
                if stock.qty_available < qty:
                    raise ValidationError(
                        f"لا يمكن عكس مخزون المرتجع لأن الرصيد المتاح من '{prod_map[pid].name}' "
                        f"({stock.qty_available:,.2f}) أقل من الكمية المطلوب خصمها ({qty:,.2f})."
                    )
            for pid, qty in sorted(agg_resalable.items()):
                stock = stocks_map[(locked_order.target_warehouse_id, pid)]
                stock.qty_on_hand = max(Decimal('0.00'), stock.qty_on_hand - qty)
                stock.save(update_fields=['qty_on_hand', 'updated_at'])
            applied_lots = cls._collect_applied_return_lots(locked_order, items_list)
            for (pid, batch_key), lot_q in sorted(applied_lots.items()):
                if lot_q <= Decimal('0.00'):
                    continue
                stock = stocks_map.get((locked_order.target_warehouse_id, pid))
                if stock:
                    lot = InventoryLot.objects.select_for_update().filter(
                        stock=stock, batch_number=batch_key
                    ).first()
                    if lot:
                        lot.quantity = max(Decimal('0.00'), lot.quantity - lot_q)
                        lot.save(update_fields=['quantity'])

        if locked_order.memo_id:
            memo = locked_order.memo
            memo.status = 'reversed'
            if hasattr(memo, 'reversed_at'):
                memo.reversed_at = timezone.now()
            if hasattr(memo, 'reversed_by'):
                memo.reversed_by = user
            if hasattr(memo, 'reversal_reason'):
                memo.reversal_reason = reason or f"عكس استلام مرتجع مبيعات {locked_order.order_number}"
            memo.save()

        locked_order.memo = None
        locked_order.stocked_at = None
        locked_order.stock_posted = False
        locked_order.stock_posted_at = None
        locked_order.save(update_fields=['memo', 'stocked_at', 'stock_posted', 'stock_posted_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_journal_by_event_key(
            f"sret:cogs:post:{locked_order.pk}", user, reason=reason or f"عكس تكلفة مرتجع مبيعات {locked_order.order_number}"
        )

    @classmethod
    def _reverse_financials(cls, locked_order: SalesReturnOrder, user, reason: str = ''):
        """Atomically reverses already-posted credit CustomerTransaction via compensating debit adjustment."""
        if not locked_order.financial_posted:
            return
        account = CustomerAccount.get_or_create_for_customer(locked_order.customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
        orig_tx = find_existing_sales_return_transaction(locked_order, account=account)
        if orig_tx and not orig_tx.is_reversed:
            rev_amount = orig_tx.credit
            new_balance = account.current_balance + rev_amount
            rev_tx = CustomerTransaction.objects.create(
                account=account,
                sales_return_order=locked_order,
                transaction_type='debit',
                reason='adjustment',
                transaction_date=timezone.now().date(),
                debit=rev_amount,
                credit=Decimal('0.00'),
                running_balance=new_balance,
                description=f"عكس إشعار دائن مرتجع مبيعات {locked_order.order_number}" + (f" - {reason}" if reason else ""),
                created_by=user,
            )
            orig_tx.is_reversed = True
            orig_tx.reversal_transaction = rev_tx
            orig_tx.save(update_fields=['is_reversed', 'reversal_transaction'])

            account.current_balance = new_balance
            account.last_transaction_date = timezone.now().date()
            account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

        locked_order.settled_at = None
        locked_order.financial_posted = False
        locked_order.financial_posted_at = None
        locked_order.save(update_fields=['settled_at', 'financial_posted', 'financial_posted_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_journal_by_event_key(
            f"sret:fin:post:{locked_order.pk}", user, reason=reason or f"عكس مرتجع مبيعات {locked_order.order_number}"
        )
        CustomerAccountService.sync_account_due_balances(account)

    @classmethod
    def _post_return_stock_and_ledger(cls, locked_order: SalesReturnOrder, user):
        cls._post_stock(locked_order, user)
        tx = cls._post_financials(locked_order, user)
        locked_order.status = 'settled'
        return tx

    @classmethod
    @transaction.atomic
    def approve_return_order(cls, return_order, user, notes="", **kwargs):
        """
        Approves a pending SalesReturnOrder with anti-self-approval and
        automatically posts warehouse stock receipt and customer ledger credit ('settled').
        """
        from accounts.permissions import can_user_access_object
        from activities.models import ApprovalAuditLog
        from accounts.services import AuditLogService

        locked_order = return_order.__class__.objects.select_for_update().get(pk=return_order.pk)
        if locked_order.status != 'pending':
            raise ValidationError(f"لا يمكن اعتماد مرتجع بحالة: {locked_order.status_display_ar}")

        if not can_user_access_object(user, locked_order, 'approve'):
            raise ValidationError("غير مصرح لك باعتماد أمر الإرجاع خارج نطاق صلاحياتك.")

        status_before = locked_order.status
        locked_order.approved_by = user
        locked_order.approved_at = timezone.now()
        locked_order.updated_by = user
        tx = cls._post_return_stock_and_ledger(locked_order, user)
        locked_order.save()

        ApprovalAuditLog.objects.create(
            record_type='sales_return',
            sales_return=locked_order,
            action='approved',
            actor=user,
            status_before=status_before,
            status_after='settled',
            reason=notes or "اعتماد واستلام وترحيل تلقائي لمرتجع المبيعات",
            changes=[{'field': 'الحالة', 'old': 'قيد الانتظار', 'new': 'تم الترحيل للحسابات'}],
        )

        AuditLogService.log(
            action_type='SALES_RETURN_APPROVED',
            module='sales',
            actor=user,
            record_id=locked_order.id,
            record_name=f"{locked_order.order_number} ({locked_order.customer.name})",
            description=f"اعتماد وترحيل تلقائي لمرتجع مبيعات {locked_order.order_number}",
            previous_values={'status': status_before},
            new_values={'status': 'settled', 'transaction_serial': tx.serial if tx else None}
        )

        return locked_order

    @classmethod
    @transaction.atomic
    def reject_return_order(cls, return_order, user, rejection_reason="", reason="", **kwargs):
        """Rejects a pending sales return order."""
        rejection_reason = rejection_reason or reason or kwargs.get('notes', '')
        from activities.models import ApprovalAuditLog
        from accounts.services import AuditLogService

        locked_order = return_order.__class__.objects.select_for_update().get(pk=return_order.pk)
        if locked_order.status != 'pending':
            raise ValidationError(f"لا يمكن رفض مرتجع بحالة: {locked_order.status_display_ar}")

        status_before = locked_order.status
        if locked_order.stock_posted:
            cls._reverse_stock(locked_order, user, reason=rejection_reason or "رفض مرتجع المبيعات")
        if locked_order.financial_posted:
            cls._reverse_financials(locked_order, user, reason=rejection_reason or "رفض مرتجع المبيعات")

        locked_order.status = 'rejected'
        locked_order.rejection_reason = rejection_reason
        locked_order.approved_by = user
        locked_order.approved_at = timezone.now()
        locked_order.updated_by = user
        locked_order.save(update_fields=['status', 'rejection_reason', 'approved_by', 'approved_at', 'updated_by', 'updated_at'])

        ApprovalAuditLog.objects.create(
            record_type='sales_return',
            sales_return=locked_order,
            action='rejected',
            actor=user,
            status_before=status_before,
            status_after='rejected',
            reason=rejection_reason or "رفض مرتجع المبيعات",
            changes=[{'field': 'الحالة', 'old': 'قيد الانتظار', 'new': 'مرفوض'}],
        )

        AuditLogService.log(
            action_type='SALES_RETURN_REJECTED',
            module='sales',
            actor=user,
            record_id=locked_order.id,
            record_name=f"{locked_order.order_number} ({locked_order.customer.name})",
            description=f"رفض مرتجع مبيعات {locked_order.order_number}: {rejection_reason}",
            previous_values={'status': status_before},
            new_values={'status': 'rejected', 'rejection_reason': rejection_reason}
        )
        return locked_order

    @classmethod
    @transaction.atomic
    def deliver_return_order(cls, return_order, user):
        """
        Warehouse Receiving / Inward Memo:
        1. Resalable goods are added to InventoryStock and InventoryLot.
        2. Damaged goods are documented in memo without adding to usable InventoryStock.
        3. Transitions status to 'delivered'.
        """
        from activities.models import ApprovalAuditLog
        from accounts.services import AuditLogService
        from inventory.models import InventoryLot

        locked_order = return_order.__class__.objects.select_for_update().get(pk=return_order.pk)
        if locked_order.status in ['delivered', 'settled']:
            return locked_order
        if locked_order.status != 'approved':
            raise ValidationError(f"لا يمكن استلام بضاعة المرتجع بالمخزن إلا بعد الاعتماد الإداري (الحالة الحالية: {locked_order.status_display_ar}).")

        memo = cls._post_stock(locked_order, user)
        locked_order.status = 'delivered'
        locked_order.updated_by = user
        locked_order.save(update_fields=['status', 'updated_by', 'updated_at'])

        ApprovalAuditLog.objects.create(
            record_type='sales_return',
            sales_return=locked_order,
            action='status_changed',
            actor=user,
            status_before='approved',
            status_after='delivered',
            reason=f"استلام بضاعة المرتجع بالمخزن {locked_order.target_warehouse.name} (إذن إضافة {memo.memo_number})",
            changes=[{'field': 'الحالة', 'old': 'معتمد', 'new': 'مستلم بالمخزن'}],
        )

        AuditLogService.log(
            action_type='SALES_RETURN_DELIVERED',
            module='sales',
            actor=user,
            record_id=locked_order.id,
            record_name=f"{locked_order.order_number} ({locked_order.customer.name})",
            description=f"استلام مرتجع مبيعات {locked_order.order_number} في مخزن {locked_order.target_warehouse.name} (إذن إضافة {memo.memo_number})",
            previous_values={'status': 'approved'},
            new_values={'status': 'delivered', 'memo_number': memo.memo_number}
        )
        return locked_order

    @classmethod
    @transaction.atomic
    def settle_return_order(cls, return_order, user):
        """
        Financial Settlement / Credit Note:
        1. Ensures goods were physically received in warehouse (status='delivered').
        2. Posts Credit entry in CustomerTransaction.
        3. Decrements customer debt balance in CustomerAccount.
        4. Transitions status to 'settled'.
        """
        from activities.models import ApprovalAuditLog
        from accounts.services import AuditLogService

        locked_order = return_order.__class__.objects.select_for_update().get(pk=return_order.pk)
        if locked_order.status == 'settled':
            return locked_order
        if locked_order.status != 'delivered':
            raise ValidationError("يجب استلام بضاعة المرتجع بالمخزن أولاً (Delivered) قبل الترحيل للحسابات.")

        tx = cls._post_financials(locked_order, user)
        account = CustomerAccount.get_or_create_for_customer(locked_order.customer)
        new_balance = account.current_balance
        locked_order.status = 'settled'
        locked_order.updated_by = user
        locked_order.save(update_fields=['status', 'updated_by', 'updated_at'])
        CustomerAccountService.sync_account_due_balances(account)

        ApprovalAuditLog.objects.create(
            record_type='sales_return',
            sales_return=locked_order,
            action='status_changed',
            actor=user,
            status_before='delivered',
            status_after='settled',
            reason=f"ترحيل مرتجع المبيعات للحسابات (إشعار دائن #{tx.serial} بمبلغ {locked_order.grand_total:,.2f} {_curr()})",
            changes=[{'field': 'الحالة', 'old': 'مستلم بالمخزن', 'new': 'تم الترحيل للحسابات'}],
        )

        AuditLogService.log(
            action_type='SALES_RETURN_SETTLED',
            module='sales',
            actor=user,
            record_id=locked_order.id,
            record_name=f"{locked_order.order_number} ({locked_order.customer.name})",
            description=f"ترحيل مرتجع مبيعات {locked_order.order_number} للحسابات (إشعار دائن #{tx.serial} بمبلغ {locked_order.grand_total:,.2f} {_curr()})",
            previous_values={'status': 'delivered'},
            new_values={'status': 'settled', 'transaction_serial': tx.serial, 'customer_balance': str(new_balance)}
        )
        return locked_order

    @classmethod
    @transaction.atomic
    def cancel_return_order(cls, return_order, user, reason=''):
        """Cancels a pending or approved return order before warehouse receiving."""
        from activities.models import ApprovalAuditLog
        from accounts.services import AuditLogService

        locked_order = return_order.__class__.objects.select_for_update().get(pk=return_order.pk)
        if locked_order.status in ['delivered', 'settled']:
            raise ValidationError("لا يمكن إلغاء أمر مرتجع بعد استلام البضاعة في المخزن أو ترحيله للحسابات.")

        status_before = locked_order.status
        if locked_order.stock_posted:
            cls._reverse_stock(locked_order, user, reason=reason or "إلغاء مرتجع المبيعات")
        if locked_order.financial_posted:
            cls._reverse_financials(locked_order, user, reason=reason or "إلغاء مرتجع المبيعات")

        locked_order.status = 'cancelled'
        locked_order.updated_by = user
        locked_order.save(update_fields=['status', 'updated_by', 'updated_at'])

        ApprovalAuditLog.objects.create(
            record_type='sales_return',
            sales_return=locked_order,
            action='cancelled',
            actor=user,
            status_before=status_before,
            status_after='cancelled',
            reason="إلغاء أمر مرتجع المبيعات",
            changes=[{'field': 'الحالة', 'old': status_before, 'new': 'ملغي'}],
        )

        AuditLogService.log(
            action_type='SALES_RETURN_CANCELLED',
            module='sales',
            actor=user,
            record_id=locked_order.id,
            record_name=f"{locked_order.order_number} ({locked_order.customer.name})",
            description=f"إلغاء أمر مرتجع مبيعات {locked_order.order_number}",
            previous_values={'status': status_before},
            new_values={'status': 'cancelled'}
        )
        return locked_order


def build_sales_order_timeline(order):
    """Builds a unified chronological Arabic timeline for a SalesOrder including edits and status changes."""
    events = []
    if order.created_at:
        events.append({
            'timestamp': order.created_at,
            'title': 'إنشاء أمر البيع',
            'actor': order.created_by,
            'icon': 'add_shopping_cart',
            'color': 'brand',
            'details': f"إجمالي الطلب: {order.grand_total:,.2f} {_curr()}",
            'changes': [],
        })

    action_meta = {
        'submitted': ('تقديم للاعتماد', 'send', 'amber'),
        'approved': ('اعتماد وترحيل الفاتورة', 'verified', 'emerald'),
        'rejected': ('رفض أمر البيع', 'cancel', 'rose'),
        'resubmitted': ('إعادة تقديم للاعتماد', 'refresh', 'blue'),
        'edited_by_manager': ('تعديل أمر البيع', 'edit', 'amber'),
        'status_changed': ('تحديث حالة الدفع / التنفيذ', 'sync_alt', 'blue'),
        'cancelled': ('إلغاء أمر البيع', 'block', 'rose'),
    }
    for log in order.approval_history.select_related('actor').order_by('created_at'):
        if log.action == 'created':
            continue
        title, icon, color = action_meta.get(log.action, (log.get_action_display(), 'history', 'slate'))
        events.append({
            'timestamp': log.created_at,
            'title': title,
            'actor': log.actor,
            'icon': icon,
            'color': color,
            'details': log.reason or '',
            'changes': log.changes if isinstance(log.changes, list) else [],
        })
    return events


def build_sales_return_timeline(return_order):
    """Builds full chronological timeline for a sales return order."""
    from activities.models import ApprovalAuditLog
    from accounts.models import SecurityAuditLog

    events = []
    creator_name = (return_order.created_by.get_full_name() or return_order.created_by.username) if return_order.created_by else "النظام"

    events.append({
        'timestamp': return_order.created_at,
        'title': f"إنشاء مرتجع المبيعات {return_order.order_number}",
        'actor': creator_name,
        'icon': 'assignment_return',
        'color': 'teal',
        'details': f"تم تسجيل إشعار مرتجع مبيعات للعميل «{return_order.customer.name}» لأمر البيع #{return_order.sales_order.order_number if return_order.sales_order else '-'}.",
        'changes': None,
        'approval_required': False,
    })

    for log in return_order.approval_history.select_related('actor').order_by('created_at', 'id'):
        if log.action == 'created':
            continue
        actor_str = (log.actor.get_full_name() or log.actor.username) if log.actor else "النظام"
        icon = 'history'
        color = 'slate'
        title = log.get_action_display()

        if log.action == 'approved':
            icon = 'check_circle'
            color = 'emerald'
            title = 'اعتماد مرتجع المبيعات'
        elif log.action == 'rejected':
            icon = 'cancel'
            color = 'rose'
            title = 'رفض مرتجع المبيعات'
        elif log.action == 'status_changed':
            if log.status_after == 'delivered':
                icon = 'warehouse'
                color = 'sky'
                title = 'استلام البضاعة في المخزن'
            elif log.status_after == 'settled':
                icon = 'account_balance'
                color = 'emerald'
                title = 'الترحيل للحسابات'
            else:
                icon = 'tune'
                color = 'purple'
                title = 'تغيير الحالة'
        elif log.action == 'cancelled':
            icon = 'block'
            color = 'rose'
            title = 'إلغاء مرتجع المبيعات'

        events.append({
            'timestamp': log.created_at,
            'title': title,
            'actor': actor_str,
            'icon': icon,
            'color': color,
            'details': log.reason or '',
            'changes': log.changes if log.changes else None,
            'approval_required': False,
        })

    events.sort(key=lambda x: x['timestamp'] or timezone.now())
    return events

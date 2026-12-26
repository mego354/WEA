from decimal import Decimal
from master_data.formatting import get_currency_symbol as _curr
from django.db import transaction
from django.utils import timezone
from django.core.exceptions import ValidationError
from .models import (
    Vault, VendorAccount, VendorTransaction, VendorInstallment, VendorPayment,
    Settlement, VaultTransaction
)
from contacts.models import Contact
from accounts.services import AuditLogService
from purchases.models import PurchaseOrder


class TreasuryService:

    @staticmethod
    def recalculate_vendor_account_ledger(account: VendorAccount):
        """
        Recomputes chronological running_balance across all VendorTransactions of `account`
        (ordered by serial, id) and syncs `account.current_balance` to the exact cumulative
        Sum(credit) - Sum(debit) whenever transactions exist.
        """
        txs = list(
            VendorTransaction.objects.filter(account=account)
            .order_by('serial', 'id')
            .only('id', 'credit', 'debit', 'running_balance')
        )
        if not txs:
            return account.current_balance

        running = Decimal('0.00')
        to_update = []
        for tx in txs:
            running += (tx.credit or Decimal('0.00')) - (tx.debit or Decimal('0.00'))
            if tx.running_balance != running:
                tx.running_balance = running
                to_update.append(tx)
        if to_update:
            VendorTransaction.objects.bulk_update(to_update, ['running_balance'])
        if account.current_balance != running:
            account.current_balance = running
            account.save(update_fields=['current_balance', 'updated_at'])
        return running

    @staticmethod
    def compute_vendor_due_metrics(accounts, today=None, legacy_debit_deltas=None):
        """
        Authoritative bulk calculation of `effective_balance` and `overdue_balance`
        for one or more VendorAccounts in O(1) set-based queries (zero N+1).
        Uses Cairo-local date (`timezone.localdate()`), PurchaseOrder due dates, active
        VendorPayments, eligible PurchaseReturnOrders, FIFO unallocated debits, and
        Decision 3 Option C legacy preservation.
        """
        from django.db.models import Count, Q, Sum
        from purchases.models import PurchaseReturnOrder

        acc_list = list(accounts)
        if not acc_list:
            return {}

        zero = Decimal('0.00')
        ref_date = today or timezone.localdate()
        legacy_debit_deltas = legacy_debit_deltas or {}

        account_ids = [a.id for a in acc_list]
        supplier_ids = [a.supplier_id for a in acc_list]

        # Query 1: Authoritative ledger balance per account (credit-positive)
        tx_rows = (
            VendorTransaction.objects.filter(account_id__in=account_ids)
            .values('account_id')
            .annotate(
                tx_cnt=Count('id'),
                credit_sum=Sum('credit'),
                debit_sum=Sum('debit'),
            )
        )
        ledger_map = {}
        for row in tx_rows:
            if row['tx_cnt']:
                ledger_map[row['account_id']] = (row['credit_sum'] or zero) - (row['debit_sum'] or zero)

        # Query 2: Eligible posted PurchaseOrders with due_date
        dated_orders = list(
            PurchaseOrder.objects.filter(
                Q(financial_posted=True) | Q(invoiced_at__isnull=False) | Q(status='settled'),
                supplier_id__in=supplier_ids,
                due_date__isnull=False,
                grand_total__gt=zero,
            )
            .exclude(status__in=['cancelled', 'rejected'])
            .values('id', 'supplier_id', 'grand_total', 'due_date')
            .order_by('due_date', 'id')
        )

        paid_by_order = {}
        ret_by_order = {}
        if dated_orders:
            order_ids = [o['id'] for o in dated_orders]
            # Query 3: Active linked vendor payments
            paid_by_order = dict(
                VendorPayment.objects.filter(
                    purchase_order_id__in=order_ids,
                    status='cleared',
                    is_reversed=False,
                )
                .values('purchase_order_id')
                .annotate(total=Sum('amount'))
                .values_list('purchase_order_id', 'total')
            )
            # Query 4: Eligible linked purchase returns
            ret_by_order = dict(
                PurchaseReturnOrder.objects.filter(
                    PurchaseOrder.eligible_return_q(),
                    purchase_order_id__in=order_ids,
                )
                .values('purchase_order_id')
                .annotate(total=Sum('grand_total'))
                .values_list('purchase_order_id', 'total')
            )

        orders_by_supplier = {}
        for o in dated_orders:
            paid = paid_by_order.get(o['id']) or zero
            ret = ret_by_order.get(o['id']) or zero
            rem = max(zero, (o['grand_total'] or zero) - paid - ret)
            if rem > zero:
                orders_by_supplier.setdefault(o['supplier_id'], []).append({
                    'id': o['id'],
                    'due_date': o['due_date'],
                    'remaining': rem,
                })

        result = {}
        for acc in acc_list:
            eff_bal = ledger_map[acc.id] if acc.id in ledger_map else (acc.current_balance or zero)
            eff_bal = eff_bal.quantize(Decimal('0.01'))
            if eff_bal <= zero:
                result[acc.id] = {
                    'effective_balance': eff_bal,
                    'overdue_balance': zero,
                }
                continue

            supp_orders = orders_by_supplier.get(acc.supplier_id, [])
            total_dated_rem = sum((o['remaining'] for o in supp_orders), zero)

            if total_dated_rem > zero:
                unalloc_debit = max(zero, total_dated_rem - eff_bal)
                order_overdue = zero
                for o in supp_orders:
                    rem = o['remaining']
                    if unalloc_debit > zero:
                        applied = min(rem, unalloc_debit)
                        rem -= applied
                        unalloc_debit -= applied
                    if rem > zero and o['due_date'] < ref_date:
                        order_overdue += rem
                legacy_unbacked = max(zero, eff_bal - total_dated_rem)
            else:
                order_overdue = zero
                legacy_unbacked = eff_bal

            stored_overdue = max(zero, acc.overdue_balance or zero)
            debit_delta = max(zero, Decimal(str(legacy_debit_deltas.get(acc.id, zero) or zero)))

            if legacy_unbacked > zero:
                base_legacy_overdue = max(zero, stored_overdue - order_overdue) if total_dated_rem > zero else stored_overdue
                if debit_delta > zero:
                    base_legacy_overdue = max(zero, base_legacy_overdue - debit_delta)
                legacy_overdue = min(legacy_unbacked, base_legacy_overdue)
            else:
                legacy_overdue = zero

            final_overdue = min(eff_bal, order_overdue + legacy_overdue).quantize(Decimal('0.01'))
            result[acc.id] = {
                'effective_balance': eff_bal,
                'overdue_balance': final_overdue,
            }
        return result

    @classmethod
    def sync_vendor_due_balances(cls, account: VendorAccount, today=None, legacy_debit_delta=Decimal('0.00')):
        """Synchronizes `account.overdue_balance` in-place using `compute_vendor_due_metrics`."""
        metrics = cls.compute_vendor_due_metrics(
            [account],
            today=today,
            legacy_debit_deltas={account.id: legacy_debit_delta} if legacy_debit_delta else None,
        ).get(account.id)
        if not metrics:
            return account
        new_overdue = metrics['overdue_balance']
        if account.overdue_balance != new_overdue:
            account.overdue_balance = new_overdue
            account.save(update_fields=['overdue_balance', 'updated_at'])
        return account

    @staticmethod
    @transaction.atomic
    def zero_vendor_balance(supplier: Contact, user, reason_note: str, adjustment_date=None, request=None):
        """
        Zeros a supplier's VendorAccount balance via a non-cash adjustment transaction.
        STRICT INVARIANTS:
        - Does NOT touch any Vault or create VaultTransaction / VendorPayment records.
        - Does NOT modify any individual PurchaseOrder.payment_status.
        - Preserves full VendorTransaction history and statements.
        - Writes SecurityAuditLog and emits notification on commit.
        """
        clean_reason = (reason_note or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى إدخال سبب تصفير حساب المورد للتوثيق المحاسبي.")

        account = VendorAccount.get_or_create_for_supplier(supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)
        previous_balance = account.current_balance or Decimal('0.00')
        if previous_balance == Decimal('0.00'):
            raise ValidationError("رصيد حساب المورد صفر بالفعل ولا يحتاج إلى تصفير.")

        tx_date = adjustment_date or timezone.now().date()
        if previous_balance > Decimal('0.00'):
            tx_type = 'debit'
            debit_amt = previous_balance
            credit_amt = Decimal('0.00')
        else:
            tx_type = 'credit'
            debit_amt = Decimal('0.00')
            credit_amt = abs(previous_balance)

        tx = VendorTransaction.objects.create(
            account=account,
            purchase_order=None,
            transaction_type=tx_type,
            reason='adjustment',
            transaction_date=tx_date,
            debit=debit_amt,
            credit=credit_amt,
            running_balance=Decimal('0.00'),
            description=f"تصفير رصيد حساب المورد (تسوية غير نقدية) - {clean_reason}"[:255],
            notes=clean_reason,
            created_by=user,
        )

        account.current_balance = Decimal('0.00')
        account.overdue_balance = Decimal('0.00')
        account.last_transaction_date = tx_date
        account.save(update_fields=['current_balance', 'overdue_balance', 'last_transaction_date', 'updated_at'])

        AuditLogService.log(
            action='update',
            action_type='VENDOR_BALANCE_ZEROED',
            module='treasury',
            actor=user,
            record_id=account.id,
            record_name=f"حساب المورد: {supplier.name}",
            description=(
                f"تصفير رصيد حساب المورد {supplier.name} من {previous_balance:,.2f} {_curr()} إلى 0.00 {_curr()} "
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
                event_code='treasury.vendor_balance_zeroed',
                target_obj=account,
                actor=user,
                title=f"تصفير رصيد حساب المورد {supplier.name}",
                body=f"تم تصفير الرصيد من {previous_balance:,.2f} {_curr()} إلى 0.00 {_curr()} (تسوية غير نقدية) - {clean_reason}",
                action_url=f"{reverse('vendor_transactions_list')}?vendor_id={supplier.id}",
                dedupe_key=f"treasury.vendor_balance_zeroed:{tx.serial}",
            )
        except Exception:
            pass

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vendor_settlement(tx, user)

        return tx, previous_balance

    @staticmethod
    @transaction.atomic
    def record_vendor_settlement(
        supplier: Contact,
        amount: Decimal,
        direction: str,
        user,
        reason_note: str,
        settlement_date=None,
        reference: str = '',
        request=None,
    ):
        """
        Records a non-cash vendor account settlement / adjustment.
        STRICT INVARIANTS:
        - Affects VendorAccount.current_balance ONLY via VendorTransaction(reason='settlement').
        - direction='debit' reduces vendor payable (current_balance -= amount).
        - direction='credit' increases vendor payable (current_balance += amount).
        - Strictly ZERO Vault / VaultTransaction / VendorPayment / Inventory impact.
        - Never modifies PurchaseOrder.payment_status.
        - Writes SecurityAuditLog.
        """
        amount = Decimal(str(amount or '0.00')).quantize(Decimal('0.01'))
        if amount <= Decimal('0.00'):
            raise ValidationError("مبلغ التسوية يجب أن يكون أكبر من الصفر.")

        if direction not in ('debit', 'credit'):
            raise ValidationError("نوع التسوية يجب أن يكون مدين (تخفيض مستحق المورد) أو دائن (زيادة مستحق المورد).")

        clean_reason = (reason_note or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى إدخال سبب التسوية للتوثيق المحاسبي.")

        clean_ref = (reference or '').strip()
        account = VendorAccount.get_or_create_for_supplier(supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)
        previous_balance = account.current_balance or Decimal('0.00')

        if direction == 'debit':
            debit_amt = amount
            credit_amt = Decimal('0.00')
            new_balance = previous_balance - amount
        else:
            debit_amt = Decimal('0.00')
            credit_amt = amount
            new_balance = previous_balance + amount

        tx_date = settlement_date or timezone.now().date()
        ref_part = f" [مرجع: {clean_ref}]" if clean_ref else ""
        desc = f"تسوية حساب مورد (غير نقدية){ref_part} - {clean_reason}"[:255]

        tx = VendorTransaction.objects.create(
            account=account,
            purchase_order=None,
            transaction_type=direction,
            reason='settlement',
            transaction_date=tx_date,
            debit=debit_amt,
            credit=credit_amt,
            running_balance=new_balance,
            description=desc,
            notes=clean_reason,
            created_by=user,
        )

        account.current_balance = new_balance
        account.last_transaction_date = tx_date
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        TreasuryService.sync_vendor_due_balances(
            account,
            legacy_debit_delta=amount if direction == 'debit' else Decimal('0.00'),
        )

        AuditLogService.log(
            action='create',
            action_type='VENDOR_SETTLEMENT_CREATED',
            module='treasury',
            actor=user,
            record_id=tx.id,
            record_name=f"تسوية حساب مورد #{tx.serial} ({supplier.name})",
            description=(
                f"تسجيل تسوية حساب غير نقدية للمورد {supplier.name} ({'مدين / تخفيض' if direction == 'debit' else 'دائن / زيادة'}) "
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
        ERPAccountingBridge.on_vendor_settlement(tx, user)

        return tx, previous_balance

    @staticmethod
    @transaction.atomic
    def reverse_vendor_settlement(tx_id, user, reason_note: str = '', request=None):
        """
        Reverses a non-cash vendor settlement/adjustment transaction by posting an opposing entry.
        ZERO vault impact. Prevents double reversal.
        """
        tx = VendorTransaction.objects.select_for_update().select_related('account__supplier').get(pk=tx_id)
        if tx.reason not in ('settlement', 'adjustment'):
            raise ValidationError("يمكن عكس قيود التسويات والتعديلات الحسابية فقط.")
        if tx.is_reversed:
            raise ValidationError(f"قيد التسوية #{tx.serial} معكوس بالفعل.")

        account = VendorAccount.objects.select_for_update().get(pk=tx.account_id)
        previous_balance = account.current_balance or Decimal('0.00')
        amount = tx.debit if tx.transaction_type == 'debit' else tx.credit
        opp_type = 'credit' if tx.transaction_type == 'debit' else 'debit'
        if opp_type == 'credit':
            debit_amt, credit_amt = Decimal('0.00'), amount
            new_balance = previous_balance + amount
        else:
            debit_amt, credit_amt = amount, Decimal('0.00')
            new_balance = previous_balance - amount

        clean_reason = (reason_note or '').strip() or 'عكس قيد تسوية'
        tx_date = timezone.now().date()
        rev_tx = VendorTransaction.objects.create(
            account=account,
            purchase_order=None,
            transaction_type=opp_type,
            reason='settlement',
            transaction_date=tx_date,
            debit=debit_amt,
            credit=credit_amt,
            running_balance=new_balance,
            description=f"عكس تسوية #{tx.serial} - {clean_reason}"[:255],
            notes=clean_reason,
            created_by=user,
        )

        tx.is_reversed = True
        tx.reversal_transaction = rev_tx
        tx.save(update_fields=['is_reversed', 'reversal_transaction'])

        account.current_balance = new_balance
        account.last_transaction_date = tx_date
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        TreasuryService.sync_vendor_due_balances(
            account,
            legacy_debit_delta=amount if opp_type == 'debit' else Decimal('0.00'),
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('vendortransaction', tx.pk, user, reason=clean_reason)

        AuditLogService.log(
            action='update',
            action_type='VENDOR_SETTLEMENT_REVERSED',
            module='treasury',
            actor=user,
            record_id=tx.id,
            record_name=f"عكس تسوية مورد #{tx.serial}",
            description=(
                f"عكس تسوية حساب المورد {account.supplier.name} #{tx.serial} بمبلغ {amount:,.2f} {_curr()} "
                f"(قيد العكس #{rev_tx.serial} — بدون تأثير على الخزن)"
            ),
            previous_values={'current_balance': str(previous_balance), 'is_reversed': False},
            new_values={'current_balance': str(new_balance), 'is_reversed': True, 'reversal_serial': rev_tx.serial},
            reason=clean_reason,
            request=request,
        )

        return rev_tx

    VAULT_BALANCE_EXCEEDING_PERM = 'treasury:payments/allow_vault_balance_exceeding'
    VAULT_SETTLE_PERM = 'treasury:vaults/settle'

    @classmethod
    @transaction.atomic
    def settle_vault_to_zero(cls, vault: Vault, user, reason_note: str, request=None):
        """
        Directly zeroes a Vault's balance to Decimal('0.00') via a dedicated settlement record.
        STRICT INVARIANTS (Confirmed Decision 1):
        - Strictly zeroes to 0.00 only (no arbitrary target balance).
        - Works for both positive and negative starting balances.
        - Does NOT create an 'inflow' or 'outflow' cash transaction.
        - Does NOT inflate cash inflow, outflow, or net-flow statistics.
        - Enforces explicit Role Settings permission `treasury:vaults/settle` (defense-in-depth).
        - Locks Vault row with select_for_update() inside @transaction.atomic.
        - Records previous_balance, running_balance=0.00, abs(previous_balance) delta, actor, reason, and SecurityAuditLog.
        """
        from accounts.permissions import has_explicit_role_permission
        if not has_explicit_role_permission(user, cls.VAULT_SETTLE_PERM):
            raise ValidationError("عذراً، لا تمتلك صلاحية تصفير رصيد الخزنة (تسوية الرصيد).")

        clean_reason = (reason_note or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى إدخال سبب تصفير رصيد الخزنة للتوثيق المالي.")

        vault_locked = Vault.objects.select_for_update().get(pk=vault.pk)
        previous_balance = (vault_locked.current_balance or Decimal('0.00')).quantize(Decimal('0.01'))
        if previous_balance == Decimal('0.00'):
            raise ValidationError("رصيد الخزنة صفر بالفعل ولا يحتاج إلى تصفير.")

        adjusted_amount = abs(previous_balance)
        new_balance = Decimal('0.00')

        vault_locked.current_balance = new_balance
        vault_locked.save(update_fields=['current_balance'])

        bal_dir_label = "عجز" if previous_balance < Decimal('0.00') else "رصيد"
        desc = f"تسوية تصفير رصيد الخزنة (من {previous_balance:,.2f} {_curr()} {bal_dir_label} إلى 0.00 {_curr()}) - {clean_reason}"[:255]

        tx = VaultTransaction.objects.create(
            vault=vault_locked,
            transaction_type='settlement',
            previous_balance=previous_balance,
            amount=adjusted_amount,
            running_balance=new_balance,
            reference_type='vault_zero_balance',
            reference_id=vault_locked.id,
            description=desc,
            created_by=user,
        )

        AuditLogService.log(
            action='update',
            action_type='VAULT_BALANCE_SETTLED',
            module='treasury',
            actor=user,
            record_id=vault_locked.id,
            record_name=f"خزنة: {vault_locked.name}",
            description=(
                f"تصفير رصيد الخزنة {vault_locked.name} (#{vault_locked.serial_num}) "
                f"من {previous_balance:,.2f} {_curr()} إلى 0.00 {_curr()} (حركة تسوية #{tx.id}) - السبب: {clean_reason}"
            ),
            previous_values={'current_balance': str(previous_balance)},
            new_values={
                'current_balance': '0.00',
                'adjusted_amount': str(adjusted_amount),
                'vault_transaction_id': tx.id,
                'reason': clean_reason,
            },
            reason=clean_reason,
            request=request,
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vault_zero_settlement(tx, user)

        try:
            from notifications.services import NotificationService
            from django.urls import reverse
            NotificationService.emit(
                event_code='treasury.vault_balance_settled',
                target_obj=vault_locked,
                actor=user,
                title=f"تصفير رصيد خزنة {vault_locked.name}",
                body=(
                    f"تم تصفير رصيد خزنة {vault_locked.name} من {previous_balance:,.2f} {_curr()} إلى 0.00 {_curr()} "
                    f"(تسوية رصيد #{tx.id}) - السبب: {clean_reason}"
                ),
                route_key='treasury.vault_detail',
                action_url=reverse('vault_detail', kwargs={'pk': vault_locked.pk}),
                dedupe_key=f"treasury.vault_balance_settled:{tx.id}",
            )
        except Exception:
            pass

        return tx, previous_balance

    @staticmethod
    @transaction.atomic
    def record_vendor_payment(supplier: Contact, vault: Vault, amount: Decimal, user,
                              purchase_order: PurchaseOrder = None, payment_date=None,
                              payment_method='cash', reference_number='', notes='',
                              allow_negative_vault_balance: bool = False):
        """
        Executes a vendor payment:
        1. Checks sufficient vault balance using row-level locking (select_for_update).
           Exceeding the vault balance is strictly rejected unless BOTH:
           - caller explicitly opts in via allow_negative_vault_balance=True, AND
           - user holds the explicit Role Settings permission
             'treasury:payments/allow_vault_balance_exceeding' (no SuperAdmin bypass).
        2. Deducts amount from Vault and records VaultTransaction (outflow).
        3. Debits VendorAccount and posts VendorTransaction (debit purchase_payments).
        4. Matches open VendorInstallment records or specific order installment and creates Settlement records.
        5. Updates supplier balance and purchase order paid balance.
        6. Logs audit event via AuditLogService.
        """
        amount = Decimal(str(amount))
        if amount <= Decimal('0.00'):
            raise ValidationError("مبلغ السداد يجب أن يكون أكبر من الصفر.")

        # Concurrency safety: Lock the vault record
        vault_locked = Vault.objects.select_for_update().get(id=vault.id)
        if not vault_locked.is_active:
            raise ValidationError(f"الخزنة ({vault_locked.name}) معطلة حالياً ولا يمكن الصرف منها.")

        previous_vault_balance = vault_locked.current_balance
        vault_balance_exceeded = previous_vault_balance < amount
        if vault_balance_exceeded:
            from accounts.permissions import has_explicit_role_permission
            if not (
                allow_negative_vault_balance
                and has_explicit_role_permission(user, TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)
            ):
                raise ValidationError(
                    f"رصيد الخزنة ({vault_locked.name}: {vault_locked.current_balance:,.2f} {_curr()}) غير كافٍ لسداد {amount:,.2f} {_curr()}."
                )

        # If linked to a purchase order, lock and validate ownership, status & authoritative remaining balance
        if purchase_order:
            from purchases.models import PurchaseOrder, PurchaseReturnOrder
            from django.db.models import Sum
            purchase_order = PurchaseOrder.objects.select_for_update().get(pk=purchase_order.pk)
            if purchase_order.status in ('cancelled', 'rejected'):
                raise ValidationError("لا يمكن تسجيل سداد لأمر شراء ملغى أو مرفوض.")
            if purchase_order.supplier_id != supplier.id:
                raise ValidationError("أمر الشراء المحدد لا ينتمي إلى هذا المورد.")

            paid_so_far = VendorPayment.objects.filter(
                purchase_order=purchase_order, status='cleared', is_reversed=False
            ).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
            returned_so_far = PurchaseReturnOrder.objects.filter(
                PurchaseOrder.eligible_return_q(),
                purchase_order=purchase_order,
            ).aggregate(s=Sum('grand_total'))['s'] or Decimal('0.00')
            order_remaining = max(Decimal('0.00'), (purchase_order.grand_total or Decimal('0.00')) - paid_so_far - returned_so_far)
            if amount > order_remaining:
                raise ValidationError(
                    f"مبلغ السداد ({amount:,.2f} {_curr()}) يتجاوز المبلغ المتبقي على أمر الشراء "
                    f"{purchase_order.order_number} ({order_remaining:,.2f} {_curr()})."
                )

        account = VendorAccount.get_or_create_for_supplier(supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)
        p_date = payment_date or timezone.now().date()

        # 1. Deduct Vault Balance
        vault_locked.current_balance -= amount
        vault_locked.save(update_fields=['current_balance'])

        # 2. Record Vault Transaction
        vault_tx = VaultTransaction.objects.create(
            vault=vault_locked,
            transaction_type='outflow',
            amount=amount,
            running_balance=vault_locked.current_balance,
            reference_type='vendor_payment',
            description=f"سداد نقدي للمورد {supplier.name}" + (f" لأمر الشراء {purchase_order.order_number}" if purchase_order else ""),
            created_by=user
        )

        # 3. Post Vendor Debit Transaction
        previous_supplier_balance = account.current_balance
        new_vendor_balance = previous_supplier_balance - amount
        vendor_tx = VendorTransaction.objects.create(
            account=account,
            purchase_order=purchase_order,
            transaction_type='debit',
            reason='purchase_payments',
            transaction_date=p_date,
            credit=Decimal('0.00'),
            debit=amount,
            running_balance=new_vendor_balance,
            description=f"سداد للمورد {supplier.name} من {vault_locked.name}" + (f" ({purchase_order.order_number})" if purchase_order else ""),
            notes=notes,
            created_by=user
        )

        # 4. Create Vendor Payment Record
        payment = VendorPayment.objects.create(
            purchase_order=purchase_order,
            supplier=supplier,
            vault=vault_locked,
            payment_date=p_date,
            amount=amount,
            payment_method=payment_method,
            reference_number=reference_number,
            notes=notes,
            status='cleared',
            debit_transaction=vendor_tx,
            created_by=user
        )

        vault_tx.reference_id = payment.serial_num
        vault_tx.save(update_fields=['reference_id'])

        # 5. Settlement matching: target purchase order installments first if linked, else FIFO
        # Lock installments deterministically via select_for_update() to prevent concurrent double-allocation.
        remaining_to_allocate = amount
        if purchase_order:
            order_installments = VendorInstallment.objects.select_for_update().filter(
                transaction__purchase_order=purchase_order,
                is_settled=False
            ).order_by('due_date', 'id')
            for inst in order_installments:
                if remaining_to_allocate <= Decimal('0.00'):
                    break
                allocated = min(remaining_to_allocate, inst.open_amount)
                if allocated <= Decimal('0.00'):
                    continue
                inst.closed_amount += allocated
                inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                inst.is_settled = (inst.open_amount <= Decimal('0.00'))
                inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])

                Settlement.objects.create(
                    payment_transaction=vendor_tx,
                    target_installment=inst,
                    amount=allocated,
                    created_by=user
                )
                remaining_to_allocate -= allocated

        # Any remaining amount allocated to older open installments FIFO
        if remaining_to_allocate > Decimal('0.00'):
            open_installments = VendorInstallment.objects.select_for_update().filter(
                transaction__account=account,
                is_settled=False
            ).order_by('due_date', 'transaction__serial', 'id')

            for inst in open_installments:
                if remaining_to_allocate <= Decimal('0.00'):
                    break
                allocated = min(remaining_to_allocate, inst.open_amount)
                if allocated <= Decimal('0.00'):
                    continue
                inst.closed_amount += allocated
                inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                inst.is_settled = (inst.open_amount <= Decimal('0.00'))
                inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])

                Settlement.objects.create(
                    payment_transaction=vendor_tx,
                    target_installment=inst,
                    amount=allocated,
                    created_by=user
                )
                remaining_to_allocate -= allocated

        # 6. Update Account Balance & sync authoritative overdue_balance
        account.current_balance = new_vendor_balance
        account.last_transaction_date = p_date
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        TreasuryService.sync_vendor_due_balances(
            account,
            legacy_debit_delta=amount if not purchase_order else Decimal('0.00'),
        )

        # 7. Audit Logging
        overdraft_amount = (
            abs(vault_locked.current_balance)
            if vault_locked.current_balance < Decimal('0.00')
            else Decimal('0.00')
        )
        audit_desc = (
            f"تسجيل سند صرف للمورد {supplier.name} بمبلغ {amount:,.2f} {_curr()} من خزنة {vault_locked.name}"
            + (f" لأمر الشراء {purchase_order.order_number}" if purchase_order else "")
        )
        if vault_balance_exceeded:
            audit_desc += (
                f" [تجاوز رصيد الخزنة بصلاحية معتمدة — الرصيد من {previous_vault_balance:,.2f} "
                f"إلى {vault_locked.current_balance:,.2f} {_curr()}]"
            )
        AuditLogService.log(
            action_type='VENDOR_PAYMENT_CREATED',
            module='purchases',
            actor=user,
            record_id=payment.serial_num,
            record_name=f"سند صرف #{payment.serial_num} ({supplier.name})",
            description=audit_desc,
            previous_values={
                'vault_balance': str(previous_vault_balance),
                'supplier_balance': str(previous_supplier_balance),
            },
            new_values={
                'serial_num': payment.serial_num,
                'supplier': supplier.name,
                'vault': vault_locked.name,
                'amount': str(amount),
                'purchase_order': purchase_order.order_number if purchase_order else None,
                'payment_method': payment_method,
                'payment_date': str(p_date),
                'previous_vault_balance': str(previous_vault_balance),
                'new_vault_balance': str(vault_locked.current_balance),
                'new_supplier_balance': str(new_vendor_balance),
                'vault_balance_exceeded': vault_balance_exceeded,
                'overdraft_amount': str(overdraft_amount),
                'override_permission_used': (
                    TreasuryService.VAULT_BALANCE_EXCEEDING_PERM if vault_balance_exceeded else None
                ),
            }
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vendor_payment_created(payment, user)

        return payment

    _UNSET = object()

    @staticmethod
    def find_matching_unlinked_debit_transaction(payment: VendorPayment, account: VendorAccount = None, *, lock: bool = True):
        """
        Deterministically locate an existing unlinked VendorTransaction(reason='purchase_payments')
        matching an unlinked VendorPayment by:
          - Same supplier VendorAccount
          - reason='purchase_payments', transaction_type='debit', is_reversed=False
          - vendor_payment__isnull=True (not already linked to another payment)
          - Exact '#<serial_num>' token in description (not a substring of a longer number)
          - debit == payment.amount
        Returns:
          ('matched', VendorTransaction)   when exactly 1 unambiguous candidate matches
          ('ambiguous', [VendorTransaction, ...]) when >1 candidates match
          ('none', None)                   when 0 candidates match
        """
        import re

        if not payment or not payment.serial_num:
            return ('none', None)

        if account is None:
            account = VendorAccount.objects.filter(supplier_id=payment.supplier_id).first()
            if account is None:
                return ('none', None)

        qs = VendorTransaction.objects.filter(
            account=account,
            reason='purchase_payments',
            transaction_type='debit',
            is_reversed=False,
            vendor_payment__isnull=True,
            debit=payment.amount,
        ).order_by('id')
        if lock:
            qs = qs.select_for_update()

        token_re = re.compile(rf'(?<!\d)#{int(payment.serial_num)}(?!\d)')
        candidates = [tx for tx in qs if token_re.search(tx.description or '')]
        if len(candidates) == 1:
            return ('matched', candidates[0])
        if len(candidates) > 1:
            return ('ambiguous', candidates)
        return ('none', None)

    @staticmethod
    @transaction.atomic
    def update_vendor_payment(
        payment: VendorPayment,
        user,
        *,
        amount=None,
        payment_date=None,
        vault=None,
        payment_method=None,
        reference_number=None,
        notes=None,
        purchase_order=_UNSET,
        reason: str = '',
        allow_negative_vault_balance: bool = False,
        request=None,
    ):
        """
        Atomically updates an active (non-reversed) VendorPayment across all supported fields
        including changing the linked PurchaseOrder (PO A -> PO B, PO -> free, free -> PO),
        vault, amount, payment_date, payment_method, reference_number, and notes.
        Supplier remains strictly locked.
        """
        from django.db.models import Sum
        from purchases.models import PurchaseOrder, PurchaseReturnOrder
        from accounts.permissions import has_explicit_role_permission
        from master_data.validation_utils import parse_decimal_input

        payment = VendorPayment.objects.select_for_update().select_related(
            'supplier', 'vault', 'purchase_order', 'debit_transaction'
        ).get(pk=payment.pk)
        if payment.is_reversed or payment.status == 'reversed':
            raise ValidationError(f"لا يمكن تعديل سند الصرف #{payment.serial_num} لأنه معكوس / ملغى بالفعل.")

        old_amount = payment.amount
        old_vault_id = payment.vault_id
        old_vault_name = payment.vault.name if payment.vault_id else ''
        old_po_id = payment.purchase_order_id
        old_po_number = payment.purchase_order.order_number if payment.purchase_order_id else None
        old_date = payment.payment_date
        old_method = payment.payment_method
        old_ref = payment.reference_number or ''
        old_notes = payment.notes or ''

        if amount is not None:
            new_amount = parse_decimal_input(amount, field_label='مبلغ السداد')
            if new_amount is None or new_amount <= Decimal('0.00'):
                raise ValidationError("مبلغ السداد يجب أن يكون أكبر من الصفر.")
            new_amount = new_amount.quantize(Decimal('0.01'))
        else:
            new_amount = old_amount

        new_vault_id = vault.pk if isinstance(vault, Vault) else (int(vault) if vault else old_vault_id)
        new_method = payment_method if payment_method is not None else old_method
        valid_methods = {c[0] for c in VendorPayment._meta.get_field('payment_method').choices}
        if new_method not in valid_methods:
            raise ValidationError("طريقة الدفع المحددة غير صالحة.")

        if payment_date is not None and payment_date != '':
            if isinstance(payment_date, str):
                from datetime import date as _date
                try:
                    new_date = _date.fromisoformat(payment_date.strip())
                except ValueError:
                    raise ValidationError("تاريخ السداد غير صالح.")
            else:
                new_date = payment_date
        else:
            new_date = old_date

        new_ref = (reference_number if reference_number is not None else old_ref).strip()
        new_notes = (notes if notes is not None else old_notes).strip()
        clean_reason = (reason or '').strip()
        reason_suffix = f" — {clean_reason}" if clean_reason else ""

        if purchase_order is TreasuryService._UNSET:
            new_po_id = old_po_id
        elif purchase_order is None or purchase_order == '':
            new_po_id = None
        elif isinstance(purchase_order, PurchaseOrder):
            new_po_id = purchase_order.pk
        else:
            new_po_id = int(purchase_order)

        # Canonical row locking: Vaults (asc pk) -> PurchaseOrders (asc pk) -> VendorAccount
        lock_vault_ids = sorted({old_vault_id, new_vault_id})
        locked_vaults = {
            v.pk: v
            for v in Vault.objects.select_for_update().filter(pk__in=lock_vault_ids).order_by('pk')
        }
        old_vault = locked_vaults.get(old_vault_id)
        new_vault = locked_vaults.get(new_vault_id)
        if not new_vault or not new_vault.is_active:
            raise ValidationError("الخزنة المحددة غير صالحة أو معطلة حالياً.")

        lock_po_ids = sorted({pid for pid in (old_po_id, new_po_id) if pid})
        locked_pos = {
            po.pk: po
            for po in PurchaseOrder.objects.select_for_update().filter(pk__in=lock_po_ids).order_by('pk')
        } if lock_po_ids else {}
        new_po = locked_pos.get(new_po_id) if new_po_id else None
        if new_po_id and new_po is None:
            raise ValidationError("أمر الشراء المحدد غير موجود.")

        if new_po is not None:
            if new_po.status in ('cancelled', 'rejected'):
                raise ValidationError("لا يمكن ربط سند الصرف بأمر شراء ملغى أو مرفوض.")
            if new_po.supplier_id != payment.supplier_id:
                raise ValidationError("أمر الشراء المحدد لا يتبع نفس المورد.")
            other_paid = (
                VendorPayment.objects.filter(
                    purchase_order=new_po,
                    status='cleared',
                    is_reversed=False,
                )
                .exclude(pk=payment.pk)
                .aggregate(s=Sum('amount'))['s']
                or Decimal('0.00')
            )
            returned_so_far = (
                PurchaseReturnOrder.objects.filter(
                    PurchaseOrder.eligible_return_q(),
                    purchase_order=new_po,
                ).aggregate(s=Sum('grand_total'))['s']
                or Decimal('0.00')
            )
            max_allowed = max(Decimal('0.00'), (new_po.grand_total or Decimal('0.00')) - other_paid - returned_so_far)
            if new_amount > max_allowed:
                raise ValidationError(
                    f"مبلغ السداد الجديد ({new_amount:,.2f} {_curr()}) يتجاوز الحد الأقصى المتبقي على أمر الشراء "
                    f"{new_po.order_number} ({max_allowed:,.2f} {_curr()})."
                )

        account = VendorAccount.get_or_create_for_supplier(payment.supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)
        previous_supplier_balance = account.current_balance or Decimal('0.00')

        can_exceed_vault = bool(
            allow_negative_vault_balance
            and has_explicit_role_permission(user, TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)
        )
        vault_changed = (old_vault_id != new_vault_id)
        amount_delta = new_amount - old_amount
        previous_target_vault_balance = new_vault.current_balance or Decimal('0.00')
        vault_balance_exceeded = False

        # 1. Vault reconciliation (always paired with immutable VaultTransaction)
        if not vault_changed:
            if amount_delta > Decimal('0.00'):
                if new_vault.current_balance < amount_delta:
                    if not can_exceed_vault:
                        raise ValidationError(
                            f"رصيد الخزنة ({new_vault.name}: {new_vault.current_balance:,.2f} {_curr()}) غير كافٍ "
                            f"لزيادة مبلغ السند بمقدار {amount_delta:,.2f} {_curr()}."
                        )
                    vault_balance_exceeded = True
                new_vault.current_balance -= amount_delta
                new_vault.save(update_fields=['current_balance'])
                VaultTransaction.objects.create(
                    vault=new_vault,
                    transaction_type='outflow',
                    amount=amount_delta,
                    running_balance=new_vault.current_balance,
                    reference_type='vendor_payment_adjustment',
                    reference_id=payment.serial_num,
                    description=(
                        f"تعديل سند صرف مورد #{payment.serial_num} ({payment.supplier.name}) — "
                        f"زيادة من {old_amount:,.2f} إلى {new_amount:,.2f} {_curr()}{reason_suffix}"
                    )[:255],
                    created_by=user,
                )
            elif amount_delta < Decimal('0.00'):
                refund_amt = abs(amount_delta)
                new_vault.current_balance += refund_amt
                new_vault.save(update_fields=['current_balance'])
                VaultTransaction.objects.create(
                    vault=new_vault,
                    transaction_type='inflow',
                    amount=refund_amt,
                    running_balance=new_vault.current_balance,
                    reference_type='vendor_payment_adjustment',
                    reference_id=payment.serial_num,
                    description=(
                        f"تعديل سند صرف مورد #{payment.serial_num} ({payment.supplier.name}) — "
                        f"تخفيض من {old_amount:,.2f} إلى {new_amount:,.2f} {_curr()}{reason_suffix}"
                    )[:255],
                    created_by=user,
                )
        else:
            # Restore old vault
            old_vault.current_balance += old_amount
            old_vault.save(update_fields=['current_balance'])
            VaultTransaction.objects.create(
                vault=old_vault,
                transaction_type='inflow',
                amount=old_amount,
                running_balance=old_vault.current_balance,
                reference_type='vendor_payment_transfer_out',
                reference_id=payment.serial_num,
                description=(
                    f"تحويل سند صرف مورد #{payment.serial_num} ({payment.supplier.name}) إلى خزنة {new_vault.name}{reason_suffix}"
                )[:255],
                created_by=user,
            )
            # Deduct from new vault
            if new_vault.current_balance < new_amount:
                if not can_exceed_vault:
                    raise ValidationError(
                        f"رصيد الخزنة الجديدة ({new_vault.name}: {new_vault.current_balance:,.2f} {_curr()}) غير كافٍ "
                        f"لمبلغ السند {new_amount:,.2f} {_curr()}."
                    )
                vault_balance_exceeded = True
            new_vault.current_balance -= new_amount
            new_vault.save(update_fields=['current_balance'])
            VaultTransaction.objects.create(
                vault=new_vault,
                transaction_type='outflow',
                amount=new_amount,
                running_balance=new_vault.current_balance,
                reference_type='vendor_payment_transfer_in',
                reference_id=payment.serial_num,
                description=(
                    f"تحويل سند صرف مورد #{payment.serial_num} ({payment.supplier.name}) من خزنة {old_vault_name}{reason_suffix}"
                )[:255],
                created_by=user,
            )

        # 2. Roll back previous Settlement allocations on VendorInstallments
        debit_tx = payment.debit_transaction
        if debit_tx is None:
            match_status, matched = TreasuryService.find_matching_unlinked_debit_transaction(
                payment, account=account, lock=True
            )
            if match_status == 'ambiguous':
                cand_serials = ', '.join(f"#{tx.serial}" for tx in matched)
                raise ValidationError(
                    f"تعذر ربط سند الصرف #{payment.serial_num} تلقائياً لوجود أكثر من قيد مرشح غير مرتبط ({cand_serials}). "
                    "يرجى مراجعة قيود المورد أو تشغيل أمر المطابقة قبل التعديل."
                )
            if match_status == 'matched':
                debit_tx = matched
                payment.debit_transaction = debit_tx

        if debit_tx is not None:
            existing_settlements = list(
                Settlement.objects.filter(payment_transaction_id=debit_tx.id)
                .order_by('target_installment_id', 'id')
            )
            if existing_settlements:
                inst_ids = sorted({s.target_installment_id for s in existing_settlements})
                locked_insts = {
                    inst.pk: inst
                    for inst in VendorInstallment.objects.select_for_update().filter(pk__in=inst_ids).order_by('pk')
                }
                for s in existing_settlements:
                    inst = locked_insts[s.target_installment_id]
                    inst.closed_amount = max(Decimal('0.00'), inst.closed_amount - s.amount)
                    inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                    inst.is_settled = (inst.open_amount == Decimal('0.00'))
                    inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
                Settlement.objects.filter(id__in=[s.id for s in existing_settlements]).delete()

        # 3. Update (or create) 1:1 VendorTransaction and recalculate continuous ledger running balances
        tx_desc = (
            f"سداد مورد ({payment.get_payment_method_display()})"
            + (f" لأمر شراء {new_po.order_number}" if new_po else "")
            + (f" - مرجع: {new_ref}" if new_ref else "")
        )[:255]
        if debit_tx is not None:
            debit_tx.purchase_order = new_po
            debit_tx.transaction_date = new_date
            debit_tx.debit = new_amount
            debit_tx.credit = Decimal('0.00')
            debit_tx.description = tx_desc
            debit_tx.notes = new_notes
            debit_tx.save(update_fields=[
                'purchase_order', 'transaction_date', 'debit', 'credit', 'description', 'notes'
            ])
        else:
            debit_tx = VendorTransaction.objects.create(
                account=account,
                purchase_order=new_po,
                transaction_type='debit',
                reason='purchase_payments',
                transaction_date=new_date,
                credit=Decimal('0.00'),
                debit=new_amount,
                running_balance=account.current_balance - new_amount,
                description=tx_desc,
                notes=new_notes,
                created_by=user,
            )
            payment.debit_transaction = debit_tx

        new_vendor_balance = TreasuryService.recalculate_vendor_account_ledger(account)
        if not account.last_transaction_date or new_date > account.last_transaction_date:
            account.last_transaction_date = new_date
            account.save(update_fields=['last_transaction_date', 'updated_at'])

        # 4. Re-allocate Settlements: new_po installments first, then FIFO open installments on account
        remaining_to_allocate = new_amount
        if new_po is not None:
            for inst in VendorInstallment.objects.select_for_update().filter(
                transaction__purchase_order=new_po,
                is_settled=False,
            ).order_by('due_date', 'id'):
                if remaining_to_allocate <= Decimal('0.00'):
                    break
                allocated = min(remaining_to_allocate, inst.open_amount)
                if allocated > Decimal('0.00'):
                    inst.closed_amount += allocated
                    inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                    inst.is_settled = (inst.open_amount == Decimal('0.00'))
                    inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
                    Settlement.objects.create(
                        payment_transaction=debit_tx,
                        target_installment=inst,
                        amount=allocated,
                        created_by=user,
                    )
                    remaining_to_allocate -= allocated

        if remaining_to_allocate > Decimal('0.00'):
            for inst in VendorInstallment.objects.select_for_update().filter(
                transaction__account=account,
                is_settled=False,
            ).order_by('due_date', 'id'):
                if remaining_to_allocate <= Decimal('0.00'):
                    break
                allocated = min(remaining_to_allocate, inst.open_amount)
                if allocated > Decimal('0.00'):
                    inst.closed_amount += allocated
                    inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                    inst.is_settled = (inst.open_amount == Decimal('0.00'))
                    inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
                    Settlement.objects.create(
                        payment_transaction=debit_tx,
                        target_installment=inst,
                        amount=allocated,
                        created_by=user,
                    )
                    remaining_to_allocate -= allocated

        # 5. Persist updated VendorPayment header
        payment.purchase_order = new_po
        payment.vault = new_vault
        payment.amount = new_amount
        payment.payment_date = new_date
        payment.payment_method = new_method
        payment.reference_number = new_ref
        payment.notes = new_notes
        payment.updated_by = user
        payment.save(update_fields=[
            'purchase_order', 'vault', 'amount', 'payment_date',
            'payment_method', 'reference_number', 'notes',
            'debit_transaction', 'updated_by', 'updated_at',
        ])

        # 6. Sync authoritative VendorAccount overdue_balance
        TreasuryService.sync_vendor_due_balances(
            account,
            legacy_debit_delta=max(Decimal('0.00'), amount_delta) if not new_po else Decimal('0.00'),
        )

        # 7. Audit logging with old/new diff and overdraft metadata
        overdraft_amount = (
            abs(new_vault.current_balance)
            if new_vault.current_balance < Decimal('0.00')
            else Decimal('0.00')
        )
        AuditLogService.log(
            action='update',
            action_type='VENDOR_PAYMENT_UPDATED',
            module='purchases',
            actor=user,
            record_id=payment.serial_num,
            record_name=f"سند صرف #{payment.serial_num} ({payment.supplier.name})",
            description=(
                f"تعديل سند صرف مورد #{payment.serial_num} ({payment.supplier.name}) "
                f"(المبلغ: {old_amount:,.2f} ← {new_amount:,.2f} {_curr()} | الخزنة: {old_vault_name} ← {new_vault.name}"
                + (
                    f" | أمر الشراء: {old_po_number or 'سداد حر'} ← {new_po.order_number if new_po else 'سداد حر'}"
                    if old_po_id != new_po_id
                    else ""
                )
                + f"){reason_suffix}"
            ),
            previous_values={
                'amount': str(old_amount),
                'vault': old_vault_name,
                'vault_id': old_vault_id,
                'purchase_order': old_po_number,
                'purchase_order_id': old_po_id,
                'payment_date': str(old_date),
                'payment_method': old_method,
                'reference_number': old_ref,
                'notes': old_notes,
                'supplier_balance': str(previous_supplier_balance),
            },
            new_values={
                'serial_num': payment.serial_num,
                'amount': str(new_amount),
                'vault': new_vault.name,
                'vault_id': new_vault.id,
                'purchase_order': new_po.order_number if new_po else None,
                'purchase_order_id': new_po.id if new_po else None,
                'payment_date': str(new_date),
                'payment_method': new_method,
                'reference_number': new_ref,
                'notes': new_notes,
                'new_supplier_balance': str(new_vendor_balance),
                'previous_vault_balance': str(previous_target_vault_balance),
                'new_vault_balance': str(new_vault.current_balance),
                'vault_balance_exceeded': vault_balance_exceeded,
                'overdraft_amount': str(overdraft_amount),
                'override_permission_used': (
                    TreasuryService.VAULT_BALANCE_EXCEEDING_PERM if vault_balance_exceeded else None
                ),
            },
            reason=clean_reason,
            request=request,
        )
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vendor_payment_updated(payment, old_amount, old_vault, user)

        return payment

    @staticmethod
    @transaction.atomic
    def reverse_vendor_payment(payment: VendorPayment, user, reason: str = ''):
        """
        Safely reverses an immutable VendorPayment without physical deletion:
        - Locks VendorPayment, optional PurchaseOrder, Vault, VendorAccount, and affected VendorInstallments
        - Prevents duplicate reversals
        - Posts reversing VaultTransaction (inflow) & VendorTransaction (credit)
        - Restores exact Settlement allocations on target VendorInstallments (without touching unrelated installments)
        - Releases linked PurchaseOrder paid amount and logs VENDOR_PAYMENT_REVERSED
        """
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى توضيح سبب عكس / إلغاء سند صرف المورد.")

        payment = VendorPayment.objects.select_for_update().get(pk=payment.pk)
        if payment.is_reversed or payment.status == 'reversed':
            raise ValidationError(f"سند الصرف #{payment.serial_num} تم عكسه مسبقاً بالفعل.")

        # Canonical lock order matching record_vendor_payment & update_vendor_payment:
        # VendorPayment -> Vault -> PurchaseOrder -> VendorAccount -> VendorInstallment (asc pk)
        vault_locked = Vault.objects.select_for_update().get(pk=payment.vault_id)
        if payment.purchase_order_id:
            from purchases.models import PurchaseOrder
            PurchaseOrder.objects.select_for_update().filter(pk=payment.purchase_order_id).first()

        account = VendorAccount.get_or_create_for_supplier(payment.supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)

        now_dt = timezone.now()

        # 1. Restore Vault balance & post reversing VaultTransaction (inflow)
        vault_locked.current_balance += payment.amount
        vault_locked.save(update_fields=['current_balance'])
        rev_vault_tx = VaultTransaction.objects.create(
            vault=vault_locked,
            transaction_type='inflow',
            amount=payment.amount,
            running_balance=vault_locked.current_balance,
            reference_type='vendor_payment_reversal',
            reference_id=payment.serial_num,
            description=f"عكس سند صرف مورد #{payment.serial_num} ({payment.supplier.name}) - {clean_reason}",
            created_by=user,
        )

        # 2. Restore VendorAccount balance & post reversing VendorTransaction (credit)
        new_vendor_balance = account.current_balance + payment.amount
        rev_vendor_tx = VendorTransaction.objects.create(
            account=account,
            purchase_order=payment.purchase_order,
            transaction_type='credit',
            reason='adjustment',
            transaction_date=now_dt.date(),
            credit=payment.amount,
            debit=Decimal('0.00'),
            running_balance=new_vendor_balance,
            description=f"عكس سند صرف مورد #{payment.serial_num} - السبب: {clean_reason}",
            notes=clean_reason,
            created_by=user,
        )
        account.current_balance = new_vendor_balance
        account.last_transaction_date = now_dt.date()
        account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

        # 3. Restore exact VendorInstallment settlements linked to this payment's debit_transaction
        if not payment.debit_transaction_id:
            match_status, matched = TreasuryService.find_matching_unlinked_debit_transaction(
                payment, account=account, lock=True
            )
            if match_status == 'ambiguous':
                cand_serials = ', '.join(f"#{tx.serial}" for tx in matched)
                raise ValidationError(
                    f"تعذر عكس سند الصرف #{payment.serial_num} لوجود أكثر من قيد مرشح غير مرتبط ({cand_serials})."
                )
            if match_status == 'matched':
                payment.debit_transaction = matched

        restored_installments = 0
        if payment.debit_transaction_id:
            settlements = list(
                Settlement.objects.filter(payment_transaction_id=payment.debit_transaction_id)
                .order_by('target_installment_id', 'id')
            )
            if settlements:
                inst_ids = sorted({s.target_installment_id for s in settlements})
                locked_insts = {
                    inst.pk: inst
                    for inst in VendorInstallment.objects.select_for_update().filter(pk__in=inst_ids).order_by('pk')
                }
                for s in settlements:
                    inst = locked_insts[s.target_installment_id]
                    inst.closed_amount = max(Decimal('0.00'), inst.closed_amount - s.amount)
                    inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                    inst.is_settled = (inst.open_amount == Decimal('0.00'))
                    inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
                    restored_installments += 1
                Settlement.objects.filter(id__in=[s.id for s in settlements]).delete()

        # 4. Mark VendorPayment reversed (preserving immutable record)
        payment.status = 'reversed'
        payment.is_reversed = True
        payment.reversed_at = now_dt
        payment.reversed_by = user
        payment.reversal_reason = clean_reason
        payment.save(update_fields=['status', 'is_reversed', 'reversed_at', 'reversed_by', 'reversal_reason', 'debit_transaction'])
        TreasuryService.sync_vendor_due_balances(account)

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('vendorpayment', payment.pk, user, reason=clean_reason)

        AuditLogService.log(
            action_type='VENDOR_PAYMENT_REVERSED',
            module='purchases',
            actor=user,
            record_id=payment.serial_num,
            record_name=f"سند صرف #{payment.serial_num} ({payment.supplier.name})",
            description=f"عكس سند صرف مورد #{payment.serial_num} بقيمة {payment.amount:,.2f} {_curr()}: {clean_reason}",
            reason=clean_reason,
            new_values={
                'serial_num': payment.serial_num,
                'amount': str(payment.amount),
                'vault': vault_locked.name,
                'purchase_order': payment.purchase_order.order_number if payment.purchase_order else None,
                'restored_installments': restored_installments,
                'reversal_vault_tx_id': rev_vault_tx.id,
                'reversal_vendor_tx_id': rev_vendor_tx.id,
            }
        )
        return payment

    @staticmethod
    @transaction.atomic
    def transfer_funds(source_vault: Vault, destination_vault: Vault, amount: Decimal, user, notes: str = '', description: str = ''):
        """
        Executes an atomic funds transfer between two vaults:
        1. Validates amount and distinct vaults.
        2. Acquires row-level locks on both vaults in a fixed order (to prevent deadlocks).
        3. Validates source vault has sufficient balance.
        4. Deducts from source vault and records VaultTransaction (outflow).
        5. Adds to destination vault and records VaultTransaction (inflow).
        6. Logs security audit entry via AuditLogService.
        """
        transfer_desc = description or notes or "تحويل أموال بين الخزن"
        amount = Decimal(str(amount))
        if amount <= Decimal('0.00'):
            raise ValidationError("مبلغ التحويل يجب أن يكون أكبر من الصفر.")

        if source_vault.id == destination_vault.id:
            raise ValidationError("لا يمكن التحويل إلى نفس الخزنة.")

        # Deadlock prevention: lock in ascending ID order (evaluate queryset to acquire row locks!)
        v_ids = sorted([source_vault.id, destination_vault.id])
        locked_map = {
            v.id: v
            for v in Vault.objects.select_for_update().filter(id__in=v_ids).order_by('id')
        }
        src_locked = locked_map[source_vault.id]
        dst_locked = locked_map[destination_vault.id]

        if not src_locked.is_active:
            raise ValidationError(f"الخزنة المصدر ({src_locked.name}) معطلة حالياً.")
        if not dst_locked.is_active:
            raise ValidationError(f"الخزنة المحول إليها ({dst_locked.name}) معطلة حالياً.")

        if src_locked.current_balance < amount:
            raise ValidationError(
                f"رصيد الخزنة المصدر ({src_locked.name}: {src_locked.current_balance:,.2f} {_curr()}) غير كافٍ لتحويل {amount:,.2f} {_curr()}."
            )

        # 1. Deduct from source
        src_locked.current_balance -= amount
        src_locked.save(update_fields=['current_balance'])

        outflow_tx = VaultTransaction.objects.create(
            vault=src_locked,
            transaction_type='outflow',
            amount=amount,
            running_balance=src_locked.current_balance,
            reference_type='vault_transfer_out',
            reference_id=dst_locked.id,
            description=f"تحويل نقدي صادر إلى {dst_locked.name}" + (f" - {transfer_desc}" if transfer_desc != "تحويل أموال بين الخزن" else ""),
            created_by=user
        )

        # 2. Add to destination
        dst_locked.current_balance += amount
        dst_locked.save(update_fields=['current_balance'])

        inflow_tx = VaultTransaction.objects.create(
            vault=dst_locked,
            transaction_type='inflow',
            amount=amount,
            running_balance=dst_locked.current_balance,
            reference_type='vault_transfer_in',
            reference_id=src_locked.id,
            description=f"تحويل نقدي وارد من {src_locked.name}" + (f" - {transfer_desc}" if transfer_desc != "تحويل أموال بين الخزن" else ""),
            created_by=user
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vault_transfer(src_locked, dst_locked, amount, user, ref_id=outflow_tx.pk)

        # 3. Audit log
        AuditLogService.log(
            action_type='VAULT_TRANSFER',
            module='treasury',
            actor=user,
            record_id=outflow_tx.id,
            record_name=f"تحويل نقدي #{outflow_tx.id}",
            description=f"تحويل مبلغ {amount:,.2f} {_curr()} من خزنة {src_locked.name} إلى خزنة {dst_locked.name}",
            new_values={
                'source_vault': src_locked.name,
                'destination_vault': dst_locked.name,
                'amount': str(amount),
                'source_new_balance': str(src_locked.current_balance),
                'destination_new_balance': str(dst_locked.current_balance),
                'outflow_tx_id': outflow_tx.id,
                'inflow_tx_id': inflow_tx.id,
            }
        )

        return outflow_tx, inflow_tx

    MANUALLY_REVERSIBLE_VAULT_TX_TYPES = frozenset({
        'deposit',
        'withdrawal',
        'manual_entry',
        'vault_zero_balance',
    })

    @staticmethod
    @transaction.atomic
    def reverse_vault_transaction(tx_id=None, user=None, reason: str = '', transaction=None, tx=None, **kwargs):
        """
        Reverses a standalone manual VaultTransaction by executing an exact balancing entry.
        Enforces an explicit allowlist (`MANUALLY_REVERSIBLE_VAULT_TX_TYPES`) so parent-managed
        transactions (collections, vendor payments, expenses, payroll, advances, transfers,
        opening balances) and reversal entries can NEVER be reversed standalone from the vault
        ledger, preserving vault/subledger/GL integrity.
        """
        if transaction is None:
            transaction = tx
        if transaction is not None:
            target_id = transaction.id if hasattr(transaction, 'id') else transaction
        elif hasattr(tx_id, 'id'):
            target_id = tx_id.id
        else:
            target_id = tx_id

        tx = VaultTransaction.objects.select_for_update().get(id=target_id)
        if tx.is_reversed:
            raise ValidationError(f"هذه الحركة (معرف #{tx.id}) معكوسة بالفعل مسبقاً.")

        if tx.reference_type not in TreasuryService.MANUALLY_REVERSIBLE_VAULT_TX_TYPES:
            raise ValidationError(
                "لا يمكن عكس هذه الحركة النقدية بشكل منفرد من سجل الخزينة (نوع مرجعي محمي أو مرتبط بعملية أخرى). "
                "يرجى تنفيذ العكس أو التعديل من المستند أو العملية الأصلية حفاظاً على توازن الخزينة والحسابات والقيود."
            )

        vault_locked = Vault.objects.select_for_update().get(id=tx.vault_id)

        if tx.transaction_type == 'settlement':
            from accounts.permissions import has_explicit_role_permission
            if not has_explicit_role_permission(user, TreasuryService.VAULT_SETTLE_PERM):
                raise ValidationError("عذراً، عكس تسوية تصفير رصيد الخزنة يتطلب صلاحية تصفير رصيد الخزنة.")
            if tx.previous_balance is None:
                raise ValidationError("تعذر تحديد الرصيد الأصلي قبل التسوية لعكس هذه الحركة.")

            current_before = (vault_locked.current_balance or Decimal('0.00')).quantize(Decimal('0.01'))
            # Restore the exact balance adjustment undone by the original settlement
            restore_delta = (tx.previous_balance - tx.running_balance).quantize(Decimal('0.01'))
            restored_balance = (current_before + restore_delta).quantize(Decimal('0.01'))

            vault_locked.current_balance = restored_balance
            vault_locked.save(update_fields=['current_balance'])

            reversal_tx = VaultTransaction.objects.create(
                vault=vault_locked,
                transaction_type='settlement',
                previous_balance=current_before,
                amount=abs(restore_delta),
                running_balance=restored_balance,
                reference_type='settlement_reversal',
                reference_id=tx.id,
                description=(f"عكس تسوية تصفير رصيد #{tx.id} (استعادة الرصيد إلى {restored_balance:,.2f} {_curr()})" + (f" [السبب: {reason}]" if reason else ""))[:255],
                created_by=user,
            )

            tx.is_reversed = True
            tx.reversed_by = user
            tx.reversal_transaction = reversal_tx
            tx.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

            from accounting.erp_integration import ERPAccountingBridge
            ERPAccountingBridge.reverse_source_journals('vaulttransaction', tx.pk, user, reason=reason or 'عكس تسوية خزنة')

            AuditLogService.log(
                action='update',
                action_type='VAULT_SETTLEMENT_REVERSED',
                module='treasury',
                actor=user,
                record_id=tx.id,
                record_name=f"عكس تسوية خزنة #{tx.id}",
                description=(
                    f"عكس تسوية تصفير رصيد خزنة {vault_locked.name} (#{tx.id}) "
                    f"— الرصيد من {current_before:,.2f} {_curr()} إلى {restored_balance:,.2f} {_curr()} (حركة العكس #{reversal_tx.id})"
                ),
                previous_values={'current_balance': str(current_before), 'is_reversed': False},
                new_values={
                    'original_tx_id': tx.id,
                    'reversal_tx_id': reversal_tx.id,
                    'vault': vault_locked.name,
                    'current_balance': str(restored_balance),
                    'reason': reason,
                    'is_reversed': True,
                },
                reason=reason,
            )
            return reversal_tx

        # Determine opposing direction for cash inflow/outflow
        if tx.transaction_type == 'inflow':
            # Reversing an inflow requires deducting the amount from vault
            if vault_locked.current_balance < tx.amount:
                raise ValidationError(
                    f"رصيد الخزنة الحالي ({vault_locked.current_balance:,.2f} {_curr()}) غير كافٍ لعكس هذا الإيداع بقيمة {tx.amount:,.2f} {_curr()}."
                )
            reversal_type = 'outflow'
            vault_locked.current_balance -= tx.amount
        else:
            # Reversing an outflow restores funds to vault
            reversal_type = 'inflow'
            vault_locked.current_balance += tx.amount

        vault_locked.save(update_fields=['current_balance'])

        reversal_tx = VaultTransaction.objects.create(
            vault=vault_locked,
            transaction_type=reversal_type,
            amount=tx.amount,
            running_balance=vault_locked.current_balance,
            reference_type='reversal',
            reference_id=tx.id,
            description=f"عكس حركة #{tx.id}: {tx.description}" + (f" [السبب: {reason}]" if reason else ""),
            created_by=user
        )

        tx.is_reversed = True
        tx.reversed_by = user
        tx.reversal_transaction = reversal_tx
        tx.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('vaulttransaction', tx.pk, user, reason=reason or 'عكس حركة خزنة')

        AuditLogService.log(
            action_type='VAULT_TRANSACTION_REVERSED',
            module='treasury',
            actor=user,
            record_id=tx.id,
            record_name=f"عكس حركة #{tx.id}",
            description=f"عكس حركة خزينة #{tx.id} ({tx.description}) بمبلغ {tx.amount:,.2f} {_curr()}. حركة العكس #{reversal_tx.id}",
            new_values={
                'original_tx_id': tx.id,
                'reversal_tx_id': reversal_tx.id,
                'vault': vault_locked.name,
                'amount': str(tx.amount),
                'new_balance': str(vault_locked.current_balance),
                'reason': reason
            }
        )

        return reversal_tx

    @staticmethod
    @transaction.atomic
    def record_vault_manual_transaction(vault: Vault, tx_type: str, amount: Decimal, user, description: str, notes: str = ''):
        """
        Records a manual deposit or expense into a Vault with concurrency locking.
        """
        amount = Decimal(str(amount))
        if amount <= Decimal('0.00'):
            raise ValidationError("مبلغ الحركة يجب أن يكون أكبر من الصفر.")

        if tx_type not in ['inflow', 'outflow']:
            raise ValidationError("نوع الحركة غير صالح (يجب أن يكون إيداع أو صرف).")

        vault_locked = Vault.objects.select_for_update().get(id=vault.id)

        if not vault_locked.is_active:
            raise ValidationError(f"الخزنة ({vault_locked.name}) معطلة ولا يمكن تنفيذ حركات عليها.")

        if tx_type == 'outflow' and vault_locked.current_balance < amount:
            raise ValidationError(
                f"رصيد الخزنة ({vault_locked.name}: {vault_locked.current_balance:,.2f} {_curr()}) غير كافٍ لصرف {amount:,.2f} {_curr()}."
            )

        if tx_type == 'inflow':
            vault_locked.current_balance += amount
        else:
            vault_locked.current_balance -= amount

        vault_locked.save(update_fields=['current_balance'])

        tx = VaultTransaction.objects.create(
            vault=vault_locked,
            transaction_type=tx_type,
            amount=amount,
            running_balance=vault_locked.current_balance,
            reference_type='manual_entry',
            description=description + (f" - {notes}" if notes else ""),
            created_by=user
        )

        AuditLogService.log(
            action_type='VAULT_MANUAL_TRANSACTION',
            module='treasury',
            actor=user,
            record_id=tx.id,
            record_name=f"حركة خزينة #{tx.id}",
            description=f"تسجيل حركة {tx.get_transaction_type_display()} بمبلغ {amount:,.2f} {_curr()} في خزنة {vault_locked.name}",
            new_values={
                'tx_id': tx.id,
                'vault': vault_locked.name,
                'type': tx_type,
                'amount': str(amount),
                'new_balance': str(vault_locked.current_balance),
                'description': description
            }
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vault_manual_tx(tx, user)

        return tx

    @staticmethod
    @transaction.atomic
    def deposit_funds(vault: Vault, amount: Decimal, user, description: str, transaction_date=None, reference_number: str = '', notes: str = ''):
        """
        Executes a cash deposit into a vault:
        1. Validates positive amount and active vault status.
        2. Acquires row-level lock on the vault (select_for_update).
        3. Authoritatively updates vault current_balance.
        4. Records VaultTransaction (inflow) with running balance.
        5. Logs security audit trail via AuditLogService.
        """
        amount = Decimal(str(amount))
        if amount <= Decimal('0.00'):
            raise ValidationError("مبلغ الإيداع يجب أن يكون أكبر من الصفر.")

        vault_locked = Vault.objects.select_for_update().get(id=vault.id)
        if not vault_locked.is_active:
            raise ValidationError(f"الخزنة ({vault_locked.name}) معطلة حالياً ولا يمكن إيداع مبالغ بها.")

        vault_locked.current_balance += amount
        vault_locked.save(update_fields=['current_balance'])

        full_desc = description.strip()
        if reference_number:
            full_desc += f" (مرجع: {reference_number.strip()})"
        if notes:
            full_desc += f" - {notes.strip()}"

        tx = VaultTransaction.objects.create(
            vault=vault_locked,
            transaction_type='inflow',
            amount=amount,
            running_balance=vault_locked.current_balance,
            reference_type='deposit',
            description=full_desc,
            created_by=user
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vault_manual_tx(tx, user, entry_date=transaction_date)

        AuditLogService.log(
            action_type='VAULT_DEPOSIT',
            module='treasury',
            actor=user,
            record_id=tx.id,
            record_name=f"إيداع نقدي #{tx.id}",
            description=f"إيداع مبلغ {amount:,.2f} {_curr()} في خزنة {vault_locked.name} - {description}",
            new_values={
                'tx_id': tx.id,
                'vault': vault_locked.name,
                'amount': str(amount),
                'new_balance': str(vault_locked.current_balance),
                'reference_number': reference_number,
                'description': full_desc,
                'date': str(transaction_date or timezone.now().date())
            }
        )
        return tx

    @staticmethod
    @transaction.atomic
    def withdraw_funds(vault: Vault, amount: Decimal, user, description: str, transaction_date=None, reference_number: str = '', notes: str = ''):
        """
        Executes a cash withdrawal/expense from a vault:
        1. Validates positive amount and active vault status.
        2. Acquires row-level lock on the vault (select_for_update).
        3. Validates available balance; prevents overdrafts.
        4. Authoritatively updates vault current_balance.
        5. Records VaultTransaction (outflow) with running balance.
        6. Logs security audit trail via AuditLogService.
        """
        amount = Decimal(str(amount))
        if amount <= Decimal('0.00'):
            raise ValidationError("مبلغ الصرف / السحب يجب أن يكون أكبر من الصفر.")

        vault_locked = Vault.objects.select_for_update().get(id=vault.id)
        if not vault_locked.is_active:
            raise ValidationError(f"الخزنة ({vault_locked.name}) معطلة حالياً ولا يمكن صرف مبالغ منها.")

        if vault_locked.current_balance < amount:
            raise ValidationError(
                f"رصيد الخزنة ({vault_locked.name}: {vault_locked.current_balance:,.2f} {_curr()}) غير كافٍ لصرف {amount:,.2f} {_curr()}."
            )

        vault_locked.current_balance -= amount
        vault_locked.save(update_fields=['current_balance'])

        full_desc = description.strip()
        if reference_number:
            full_desc += f" (مرجع: {reference_number.strip()})"
        if notes:
            full_desc += f" - {notes.strip()}"

        tx = VaultTransaction.objects.create(
            vault=vault_locked,
            transaction_type='outflow',
            amount=amount,
            running_balance=vault_locked.current_balance,
            reference_type='withdrawal',
            description=full_desc,
            created_by=user
        )

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vault_manual_tx(tx, user, entry_date=transaction_date)

        AuditLogService.log(
            action_type='VAULT_WITHDRAWAL',
            module='treasury',
            actor=user,
            record_id=tx.id,
            record_name=f"صرف نقدي #{tx.id}",
            description=f"صرف مبلغ {amount:,.2f} {_curr()} من خزنة {vault_locked.name} - {description}",
            new_values={
                'tx_id': tx.id,
                'vault': vault_locked.name,
                'amount': str(amount),
                'new_balance': str(vault_locked.current_balance),
                'reference_number': reference_number,
                'description': full_desc,
                'date': str(transaction_date or timezone.now().date())
            }
        )
        return tx


# Module-level convenience aliases
transfer_funds = TreasuryService.transfer_funds
reverse_vault_transaction = TreasuryService.reverse_vault_transaction
record_vault_manual_transaction = TreasuryService.record_vault_manual_transaction
deposit_funds = TreasuryService.deposit_funds
withdraw_funds = TreasuryService.withdraw_funds


class VaultService:
    """
    Enterprise service layer for Vault and Safe CRUD operations:
    - Atomic creation and initial opening balance setup
    - Custodian / User assignment and branch association
    - Strict financial transaction and balance integrity checks before deletion
    - Full SecurityAuditLog audit trails
    """

    @classmethod
    @transaction.atomic
    def create_vault(cls, data: dict, user, request=None):
        from master_data.models import Area
        from accounts.models import User

        name = data.get('name', '').strip()
        vault_type = (data.get('vault_type') or 'cash').strip().lower()
        valid_types = {k for k, _ in Vault.VAULT_TYPES}
        if vault_type not in valid_types:
            raise ValidationError("نوع الخزنة غير صالح.")
        bank_name = (data.get('bank_name') or '').strip()[:100]
        account_number = (data.get('account_number') or '').strip()[:80]
        iban = (data.get('iban') or '').strip()[:50]
        gl_account = None
        gl_account_id = data.get('gl_account')
        if gl_account_id:
            from accounting.models import Account
            gl_account = Account.objects.filter(pk=gl_account_id, is_active=True).first()
            if gl_account is None:
                raise ValidationError("الحساب المحاسبي المحدد غير موجود أو معطل.")
        is_rep_vault = data.get('is_rep_vault') in [True, 'on', 'true', 'True', '1', 1]
        is_active = data.get('is_active') in [True, 'on', 'true', 'True', '1', 1] if 'is_active' in data else True
        initial_balance_raw = (data.get('initial_balance') or data.get('current_balance') or '0.00')

        if not name:
            raise ValidationError("اسم الخزنة / الحساب حقل إلزامي.")

        if Vault.objects.filter(name__iexact=name).exists():
            raise ValidationError(f"توجد خزنة مسجلة مسبقاً بنفس الاسم ({name}).")

        assigned_user = None
        assigned_user_id = data.get('assigned_user')
        if assigned_user_id:
            assigned_user = User.objects.filter(id=assigned_user_id, is_active=True).first()

        area = None
        area_id = data.get('area')
        if area_id:
            area = Area.objects.filter(id=area_id).first()

        try:
            init_bal = Decimal(str(initial_balance_raw or '0.00'))
            if init_bal < Decimal('0.00'):
                raise ValidationError("الرصيد الافتتاحي لا يمكن أن يكون سالباً.")
        except Exception:
            raise ValidationError("قيمة الرصيد الافتتاحي غير صحيحة.")

        vault = Vault.objects.create(
            name=name,
            vault_type=vault_type,
            bank_name=bank_name,
            account_number=account_number,
            iban=iban,
            gl_account=gl_account,
            assigned_user=assigned_user,
            area=area,
            is_rep_vault=is_rep_vault,
            is_active=is_active,
            current_balance=init_bal
        )

        if init_bal > Decimal('0.00'):
            opening_tx = VaultTransaction.objects.create(
                vault=vault,
                transaction_type='inflow',
                amount=init_bal,
                running_balance=init_bal,
                reference_type='opening_balance',
                description=f"رصيد افتتاحي عند إنشاء الخزنة ({vault.name})",
                created_by=user
            )
            from accounting.erp_integration import ERPAccountingBridge
            ERPAccountingBridge.on_vault_manual_tx(opening_tx, user)
            AuditLogService.log(
                action_type='VAULT_OPENING_BALANCE',
                module='treasury',
                actor=user,
                record_id=opening_tx.id,
                record_name=f"رصيد افتتاحي {vault.name}",
                description=f"تسجيل قيد رصيد افتتاحي بمبلغ {init_bal:,.2f} {_curr()} لخزنة {vault.name}",
                new_values={'vault': vault.name, 'amount': str(init_bal), 'tx_id': opening_tx.id},
                request=request
            )

        AuditLogService.log(
            action_type='VAULT_CREATED',
            module='treasury',
            actor=user,
            record_id=vault.id,
            record_name=vault.name,
            description=f"إنشاء خزنة جديدة: {vault.name} برقم مسلسل #{vault.serial_num} ورصيد افتتاحي {init_bal:,.2f} {_curr()}",
            new_values={
                'name': vault.name,
                'serial_num': vault.serial_num,
                'vault_type': vault.vault_type,
                'bank_name': vault.bank_name,
                'account_number': vault.account_number,
                'iban': vault.iban,
                'gl_account': vault.gl_account.code if vault.gl_account else None,
                'is_rep_vault': vault.is_rep_vault,
                'is_active': vault.is_active,
                'initial_balance': str(init_bal),
                'area': vault.area.name if vault.area else None,
                'assigned_user': vault.assigned_user.username if vault.assigned_user else None,
            },
            request=request
        )
        return vault

    @classmethod
    @transaction.atomic
    def update_vault(cls, vault: Vault, data: dict, user, request=None):
        from master_data.models import Area
        from accounts.models import User

        name = data.get('name', '').strip()
        vault_type = (data.get('vault_type') or vault.vault_type).strip().lower()
        valid_types = {k for k, _ in Vault.VAULT_TYPES}
        if vault_type not in valid_types:
            raise ValidationError("نوع الخزنة غير صالح.")
        bank_name = (data.get('bank_name') if 'bank_name' in data else vault.bank_name or '').strip()[:100]
        account_number = (data.get('account_number') if 'account_number' in data else vault.account_number or '').strip()[:80]
        iban = (data.get('iban') if 'iban' in data else vault.iban or '').strip()[:50]
        if 'gl_account' in data:
            gl_account = None
            gl_account_id = data.get('gl_account')
            if gl_account_id:
                from accounting.models import Account
                gl_account = Account.objects.filter(pk=gl_account_id, is_active=True).first()
                if gl_account is None:
                    raise ValidationError("الحساب المحاسبي المحدد غير موجود أو معطل.")
        else:
            gl_account = vault.gl_account
        is_rep_vault = data.get('is_rep_vault') in [True, 'on', 'true', 'True', '1', 1]
        is_active = data.get('is_active') in [True, 'on', 'true', 'True', '1', 1] if 'is_active' in data else True

        if not name:
            raise ValidationError("اسم الخزنة / الحساب حقل إلزامي.")

        if Vault.objects.filter(name__iexact=name).exclude(id=vault.id).exists():
            raise ValidationError(f"توجد خزنة أخرى مسجلة بنفس الاسم ({name}).")

        assigned_user = None
        assigned_user_id = data.get('assigned_user')
        if assigned_user_id:
            assigned_user = User.objects.filter(id=assigned_user_id, is_active=True).first()

        area = None
        area_id = data.get('area')
        if area_id:
            area = Area.objects.filter(id=area_id).first()

        prev_values = {
            'name': vault.name,
            'vault_type': vault.vault_type,
            'bank_name': vault.bank_name,
            'account_number': vault.account_number,
            'iban': vault.iban,
            'gl_account': vault.gl_account.code if vault.gl_account else None,
            'is_rep_vault': vault.is_rep_vault,
            'is_active': vault.is_active,
            'area': vault.area.name if vault.area else None,
            'assigned_user': vault.assigned_user.username if vault.assigned_user else None,
        }

        vault.name = name
        vault.vault_type = vault_type
        vault.bank_name = bank_name
        vault.account_number = account_number
        vault.iban = iban
        vault.gl_account = gl_account
        vault.assigned_user = assigned_user
        vault.area = area
        vault.is_rep_vault = is_rep_vault
        vault.is_active = is_active
        vault.save()

        new_values = {
            'name': vault.name,
            'vault_type': vault.vault_type,
            'bank_name': vault.bank_name,
            'account_number': vault.account_number,
            'iban': vault.iban,
            'gl_account': vault.gl_account.code if vault.gl_account else None,
            'is_rep_vault': vault.is_rep_vault,
            'is_active': vault.is_active,
            'area': vault.area.name if vault.area else None,
            'assigned_user': vault.assigned_user.username if vault.assigned_user else None,
        }

        AuditLogService.log(
            action_type='VAULT_UPDATED',
            module='treasury',
            actor=user,
            record_id=vault.id,
            record_name=vault.name,
            description=f"تحديث بيانات الخزنة: {vault.name} (#{vault.serial_num})",
            previous_values=prev_values,
            new_values=new_values,
            request=request
        )
        return vault

    @classmethod
    @transaction.atomic
    def delete_vault(cls, vault: Vault, user, request=None):
        # 1. Financial transactions check
        if VaultTransaction.objects.filter(vault=vault).exists():
            raise ValidationError("لا يمكن حذف الخزنة لوجود حركات مالية مسجلة عليها. يمكنك تعطيل الخزنة بدلاً من حذفها.")

        # 2. Balance check
        if vault.current_balance != Decimal('0.00'):
            raise ValidationError(f"لا يمكن حذف الخزنة لوجود رصيد حالي بها ({vault.current_balance:,.2f} {_curr()}). يجب تصفية الرصيد أولاً.")

        # 3. Vendor payments check
        if VendorPayment.objects.filter(vault=vault).exists():
            raise ValidationError("لا يمكن حذف الخزنة لوجود سندات صرف موردين مسجلة عليها.")

        # 4. Sales collections check
        from sales.models import Collection
        if Collection.objects.filter(vault=vault).exists():
            raise ValidationError("لا يمكن حذف الخزنة لوجود سندات تحصيل مبيعات مسجلة عليها.")

        v_id = vault.id
        v_name = vault.name
        v_serial = vault.serial_num

        vault.delete()

        AuditLogService.log(
            action_type='VAULT_DELETED',
            module='treasury',
            actor=user,
            record_id=v_id,
            record_name=v_name,
            description=f"حذف الخزنة: {v_name} (#{v_serial})",
            request=request
        )
        return True



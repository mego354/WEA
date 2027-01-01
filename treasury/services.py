from decimal import Decimal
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
                f"تصفير رصيد حساب المورد {supplier.name} من {previous_balance:,.2f} ج.م إلى 0.00 ج.م "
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
                body=f"تم تصفير الرصيد من {previous_balance:,.2f} ج.م إلى 0.00 ج.م (تسوية غير نقدية) - {clean_reason}",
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
                f"بمبلغ {amount:,.2f} ج.م — الرصيد من {previous_balance:,.2f} إلى {new_balance:,.2f} ج.م (بدون تأثير على الخزن) - {clean_reason}"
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
                f"عكس تسوية حساب المورد {account.supplier.name} #{tx.serial} بمبلغ {amount:,.2f} ج.م "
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

    STANDALONE_EDITABLE_REFERENCE_TYPES = (
        'deposit',
        'withdrawal',
        'manual_entry',
    )
    STANDALONE_REVERSIBLE_REFERENCE_TYPES = (
        'deposit',
        'withdrawal',
        'manual_entry',
        'vault_zero_balance',
        '',
    )
    PROTECTED_OPENING_REFERENCE_TYPES = (
        'opening_balance',
    )
    REVERSAL_REFERENCE_TYPES = (
        'reversal',
        'settlement_reversal',
        'collection_reversal',
        'vendor_payment_reversal',
        'expense_voucher_reversal',
        'revenue_voucher_reversal',
        'payroll_payment_reversal',
        'payroll_custody_offset_reversal',
        'employee_advance_reversal',
        'employee_advance_repayment_reversal',
        'vault_transfer_reversal',
    )
    LINKED_REFERENCE_TYPES = (
        'vault_transfer_out',
        'vault_transfer_in',
        'vendor_payment',
        'vendor_payment_adjustment',
        'vendor_payment_transfer_out',
        'vendor_payment_transfer_in',
        'customer_collection',
        'collection_adjustment',
        'expense_voucher',
        'expense_voucher_edit',
        'revenue_voucher',
        'employee_advance',
        'employee_advance_adjustment',
        'employee_advance_repayment',
        'payroll_payment',
        'payroll_custody_offset',
        'payroll_custody_offset_adjustment',
        'eos_settlement',
        'eos_custody_offset',
        'manual_adjustment',
    )

    @staticmethod
    def _can_exceed_vault_balance(user, allow_negative_vault_balance: bool) -> bool:
        """
        Defense-in-depth gate for controlled vault balance exceeding: requires BOTH
        caller opt-in (`allow_negative_vault_balance=True`) AND explicit Role Settings
        permission `treasury:payments/allow_vault_balance_exceeding` (no SuperAdmin bypass).
        """
        if not allow_negative_vault_balance or not user:
            return False
        from accounts.permissions import has_explicit_role_permission
        return has_explicit_role_permission(user, TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)

    @staticmethod
    def _vault_overdraft_audit_meta(prev_bal: Decimal, new_bal: Decimal, exceeded: bool) -> dict:
        if not exceeded:
            return {}
        overdraft = abs(new_bal) if new_bal < Decimal('0.00') else Decimal('0.00')
        return {
            'previous_vault_balance': str(prev_bal.quantize(Decimal('0.01'))),
            'new_vault_balance': str(new_bal.quantize(Decimal('0.01'))),
            'vault_balance_exceeded': True,
            'overdraft_amount': str(overdraft.quantize(Decimal('0.01'))),
            'override_permission_used': TreasuryService.VAULT_BALANCE_EXCEEDING_PERM,
        }

    @staticmethod
    def _assert_not_pre_cutover_protected(tx: VaultTransaction):
        """
        Enforces Decision 2 pre-cutover protection: once an active Opening Balance
        JournalEntry exists at/after AccountingSettings.cutover_date, blocks mutating
        or reversing VaultTransactions dated strictly before cutover_date so opening
        equity and historical cutover balances cannot be rewritten.
        """
        from accounting.models import JournalEntry
        from accounting.posting_service import AccountingPostingService

        cfg = AccountingPostingService.get_settings()
        if not cfg.cutover_date:
            return
        has_cutover_opening = JournalEntry.objects.filter(
            source_type='opening_balance',
            status='posted',
            entry_date__gte=cfg.cutover_date,
        ).exists()
        if not has_cutover_opening:
            return
        tx_date = timezone.localtime(tx.created_at).date() if tx.created_at else timezone.localdate()
        if tx_date < cfg.cutover_date:
            raise ValidationError(
                f"لا يمكن تعديل أو عكس حركة خزينة تاريخية بتاريخ ({tx_date}) لأنها تسبق تاريخ قطع الأرصدة الافتتاحية ({cfg.cutover_date})."
            )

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
        desc = f"تسوية تصفير رصيد الخزنة (من {previous_balance:,.2f} ج.م {bal_dir_label} إلى 0.00 ج.م) - {clean_reason}"[:255]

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
                f"من {previous_balance:,.2f} ج.م إلى 0.00 ج.م (حركة تسوية #{tx.id}) - السبب: {clean_reason}"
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
                    f"تم تصفير رصيد خزنة {vault_locked.name} من {previous_balance:,.2f} ج.م إلى 0.00 ج.م "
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
                    f"رصيد الخزنة ({vault_locked.name}: {vault_locked.current_balance:,.2f} ج.م) غير كافٍ لسداد {amount:,.2f} ج.م."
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
                    f"مبلغ السداد ({amount:,.2f} ج.م) يتجاوز المبلغ المتبقي على أمر الشراء "
                    f"{purchase_order.order_number} ({order_remaining:,.2f} ج.م)."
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
        remaining_to_allocate = amount
        if purchase_order:
            order_installments = VendorInstallment.objects.filter(
                transaction__purchase_order=purchase_order,
                is_settled=False
            ).order_by('due_date')
            for inst in order_installments:
                if remaining_to_allocate <= Decimal('0.00'):
                    break
                allocated = min(remaining_to_allocate, inst.open_amount)
                inst.closed_amount += allocated
                inst.open_amount -= allocated
                if inst.open_amount <= Decimal('0.00'):
                    inst.is_settled = True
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
            open_installments = VendorInstallment.objects.filter(
                transaction__account=account,
                is_settled=False
            ).order_by('due_date', 'transaction__serial')

            for inst in open_installments:
                if remaining_to_allocate <= Decimal('0.00'):
                    break
                allocated = min(remaining_to_allocate, inst.open_amount)
                inst.closed_amount += allocated
                inst.open_amount -= allocated
                if inst.open_amount <= Decimal('0.00'):
                    inst.is_settled = True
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
            f"تسجيل سند صرف للمورد {supplier.name} بمبلغ {amount:,.2f} ج.م من خزنة {vault_locked.name}"
            + (f" لأمر الشراء {purchase_order.order_number}" if purchase_order else "")
        )
        if vault_balance_exceeded:
            audit_desc += (
                f" [تجاوز رصيد الخزنة بصلاحية معتمدة — الرصيد من {previous_vault_balance:,.2f} "
                f"إلى {vault_locked.current_balance:,.2f} ج.م]"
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
                    f"مبلغ السداد الجديد ({new_amount:,.2f} ج.م) يتجاوز الحد الأقصى المتبقي على أمر الشراء "
                    f"{new_po.order_number} ({max_allowed:,.2f} ج.م)."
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
                            f"رصيد الخزنة ({new_vault.name}: {new_vault.current_balance:,.2f} ج.م) غير كافٍ "
                            f"لزيادة مبلغ السند بمقدار {amount_delta:,.2f} ج.م."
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
                        f"زيادة من {old_amount:,.2f} إلى {new_amount:,.2f} ج.م{reason_suffix}"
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
                        f"تخفيض من {old_amount:,.2f} إلى {new_amount:,.2f} ج.م{reason_suffix}"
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
                        f"رصيد الخزنة الجديدة ({new_vault.name}: {new_vault.current_balance:,.2f} ج.م) غير كافٍ "
                        f"لمبلغ السند {new_amount:,.2f} ج.م."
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
                f"(المبلغ: {old_amount:,.2f} ← {new_amount:,.2f} ج.م | الخزنة: {old_vault_name} ← {new_vault.name}"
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

        if payment.purchase_order_id:
            from purchases.models import PurchaseOrder
            PurchaseOrder.objects.select_for_update().filter(pk=payment.purchase_order_id).first()

        vault_locked = Vault.objects.select_for_update().get(pk=payment.vault_id)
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
        # Synchronize reversal status on original & adjustment VaultTransactions for this payment
        orig_vtxs = list(
            VaultTransaction.objects.select_for_update()
            .filter(
                reference_id=payment.serial_num,
                reference_type__in=(
                    'vendor_payment',
                    'vendor_payment_adjustment',
                    'vendor_payment_transfer_out',
                    'vendor_payment_transfer_in',
                ),
                is_reversed=False,
            )
            .order_by('id')
        )
        primary_linked = False
        for orig_vtx in orig_vtxs:
            orig_vtx.is_reversed = True
            orig_vtx.reversed_by = user
            upd_fields = ['is_reversed', 'reversed_by']
            if not primary_linked and orig_vtx.reference_type == 'vendor_payment':
                orig_vtx.reversal_transaction = rev_vault_tx
                upd_fields.append('reversal_transaction')
                primary_linked = True
            orig_vtx.save(update_fields=upd_fields)
        if not primary_linked and orig_vtxs:
            orig_vtxs[0].reversal_transaction = rev_vault_tx
            orig_vtxs[0].save(update_fields=['reversal_transaction'])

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
                .select_related('target_installment')
            )
            for s in settlements:
                inst = VendorInstallment.objects.select_for_update().get(pk=s.target_installment_id)
                inst.closed_amount = max(Decimal('0.00'), inst.closed_amount - s.amount)
                inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                inst.is_settled = (inst.open_amount == Decimal('0.00'))
                inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
                restored_installments += 1
            if settlements:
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
        from accounting.posting_service import AccountingPostingService
        open_rev_date = AccountingPostingService.resolve_open_posting_date(
            max(timezone.localdate(), payment.payment_date)
        )
        ERPAccountingBridge.reverse_source_journals(
            'vendorpayment', payment.pk, user, reason=clean_reason, reversal_date=open_rev_date
        )

        AuditLogService.log(
            action_type='VENDOR_PAYMENT_REVERSED',
            module='purchases',
            actor=user,
            record_id=payment.serial_num,
            record_name=f"سند صرف #{payment.serial_num} ({payment.supplier.name})",
            description=f"عكس سند صرف مورد #{payment.serial_num} بقيمة {payment.amount:,.2f} ج.م: {clean_reason}",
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
                f"رصيد الخزنة المصدر ({src_locked.name}: {src_locked.current_balance:,.2f} ج.م) غير كافٍ لتحويل {amount:,.2f} ج.م."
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
        outflow_tx.paired_transaction = inflow_tx
        outflow_tx.save(update_fields=['paired_transaction'])

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vault_transfer(src_locked, dst_locked, amount, user, ref_id=outflow_tx.pk)

        # 3. Audit log
        AuditLogService.log(
            action_type='VAULT_TRANSFER',
            module='treasury',
            actor=user,
            record_id=outflow_tx.id,
            record_name=f"تحويل نقدي #{outflow_tx.id}",
            description=f"تحويل مبلغ {amount:,.2f} ج.م من خزنة {src_locked.name} إلى خزنة {dst_locked.name}",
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

    @staticmethod
    def resolve_paired_transfer_legs(tx: VaultTransaction, *, lock: bool = True):
        """
        Deterministically resolves `(outflow_tx, inflow_tx)` for a paired vault transfer
        given either leg (`vault_transfer_out` or `vault_transfer_in`).
        Uses direct `paired_transaction` FK first, then `SecurityAuditLog(VAULT_TRANSFER)`,
        then strict mutual 1:1 timestamp/vault/amount fallback (±5s).
        Returns `(None, None)` if pairing is missing or ambiguous (never guesses).
        """
        if tx.reference_type not in ('vault_transfer_out', 'vault_transfer_in'):
            return None, None

        out_id = None
        in_id = None

        if tx.reference_type == 'vault_transfer_out' and tx.paired_transaction_id:
            out_id, in_id = tx.id, tx.paired_transaction_id
        elif tx.reference_type == 'vault_transfer_in':
            partner = VaultTransaction.objects.filter(paired_transaction_id=tx.id).only('id').first()
            if partner:
                out_id, in_id = partner.id, tx.id

        # Fallback 1: Authoritative SecurityAuditLog
        if not out_id or not in_id:
            from accounts.models import SecurityAuditLog
            logs = SecurityAuditLog.objects.filter(action_type='VAULT_TRANSFER').only('record_id', 'new_values')
            if tx.reference_type == 'vault_transfer_out':
                logs = logs.filter(record_id=str(tx.id))
            for lg in logs.order_by('-id')[:50]:
                nv = lg.new_values if isinstance(lg.new_values, dict) else {}
                try:
                    o_cand = int(nv.get('outflow_tx_id') or 0)
                    i_cand = int(nv.get('inflow_tx_id') or 0)
                except (TypeError, ValueError):
                    continue
                if o_cand and i_cand and tx.id in (o_cand, i_cand):
                    out_id, in_id = o_cand, i_cand
                    break

        # Fallback 2: Strict mutual 1:1 matching within ±5 seconds for unpaired legacy transfers
        if not out_id or not in_id:
            from datetime import timedelta
            if tx.created_at and tx.reference_id:
                win_start = tx.created_at - timedelta(seconds=5)
                win_end = tx.created_at + timedelta(seconds=5)
                if tx.reference_type == 'vault_transfer_out':
                    cands = list(
                        VaultTransaction.objects.filter(
                            reference_type='vault_transfer_in',
                            vault_id=tx.reference_id,
                            reference_id=tx.vault_id,
                            amount=tx.amount,
                            created_by_id=tx.created_by_id,
                            is_reversed=tx.is_reversed,
                            created_at__gte=win_start,
                            created_at__lte=win_end,
                        ).exclude(paired_counterpart__isnull=False)
                    )
                    if len(cands) == 1:
                        cand_in = cands[0]
                        rev_cands = VaultTransaction.objects.filter(
                            reference_type='vault_transfer_out',
                            vault_id=cand_in.reference_id,
                            reference_id=cand_in.vault_id,
                            amount=cand_in.amount,
                            created_by_id=cand_in.created_by_id,
                            is_reversed=cand_in.is_reversed,
                            paired_transaction_id__isnull=True,
                            created_at__gte=cand_in.created_at - timedelta(seconds=5),
                            created_at__lte=cand_in.created_at + timedelta(seconds=5),
                        ).count()
                        if rev_cands == 1:
                            out_id, in_id = tx.id, cand_in.id
                else:
                    cands = list(
                        VaultTransaction.objects.filter(
                            reference_type='vault_transfer_out',
                            vault_id=tx.reference_id,
                            reference_id=tx.vault_id,
                            amount=tx.amount,
                            created_by_id=tx.created_by_id,
                            is_reversed=tx.is_reversed,
                            paired_transaction_id__isnull=True,
                            created_at__gte=win_start,
                            created_at__lte=win_end,
                        )
                    )
                    if len(cands) == 1:
                        cand_out = cands[0]
                        rev_cands = VaultTransaction.objects.filter(
                            reference_type='vault_transfer_in',
                            vault_id=cand_out.reference_id,
                            reference_id=cand_out.vault_id,
                            amount=cand_out.amount,
                            created_by_id=cand_out.created_by_id,
                            is_reversed=cand_out.is_reversed,
                            created_at__gte=cand_out.created_at - timedelta(seconds=5),
                            created_at__lte=cand_out.created_at + timedelta(seconds=5),
                        ).exclude(paired_counterpart__isnull=False).count()
                        if rev_cands == 1:
                            out_id, in_id = cand_out.id, tx.id

        if not out_id or not in_id or out_id == in_id:
            return None, None

        qs = VaultTransaction.objects.filter(pk__in=sorted([out_id, in_id])).order_by('id')
        if lock:
            qs = qs.select_for_update()
        tx_map = {t.id: t for t in qs}
        out_tx = tx_map.get(out_id)
        in_tx = tx_map.get(in_id)
        if (
            not out_tx or not in_tx
            or out_tx.reference_type != 'vault_transfer_out'
            or in_tx.reference_type != 'vault_transfer_in'
            or out_tx.amount != in_tx.amount
            or out_tx.reference_id != in_tx.vault_id
            or in_tx.reference_id != out_tx.vault_id
        ):
            return None, None
        return out_tx, in_tx

    @staticmethod
    @transaction.atomic
    def reverse_vault_transfer(tx_id, user, reason: str = '', allow_negative_vault_balance: bool = False, request=None):
        """
        Atomically reverses a paired internal vault transfer given either leg
        (`vault_transfer_out` or `vault_transfer_in`):
        - Enforces treasury:vaults/transfer + treasury:transactions/reverse + manage scope on BOTH vaults.
        - Locks both legs and both vaults in ascending PK order.
        - Verifies destination vault has sufficient balance (no overdraft).
        - Uses cross-period open posting date (Decision 2) and blocks pre-cutover transfers.
        - Posts paired `vault_transfer_reversal` entries, marks BOTH original legs reversed,
          reverses the associated GL JournalEntry, and logs VAULT_TRANSFER_REVERSED.
        """
        from accounts.permissions import has_perm_or_admin
        from accounts.permissions import can_user_access_object
        from accounting.posting_service import AccountingPostingService

        if not (
            has_perm_or_admin(user, 'treasury:vaults/transfer')
            and has_perm_or_admin(user, 'treasury:transactions/reverse')
        ):
            raise ValidationError("عكس التحويل بين الخزن يتطلب صلاحيتي التحويل بين الخزن وعكس حركات الخزينة.")

        target_id = tx_id.id if hasattr(tx_id, 'id') else int(tx_id)
        tx = VaultTransaction.objects.select_for_update().get(pk=target_id)
        if tx.reference_type not in ('vault_transfer_out', 'vault_transfer_in'):
            raise ValidationError("هذه الحركة ليست حركة تحويل بين خزن.")

        out_tx, in_tx = TreasuryService.resolve_paired_transfer_legs(tx, lock=True)
        if not out_tx or not in_tx:
            raise ValidationError(
                "تعذر تحديد طرفي التحويل بين الخزن بدقة (حركة تاريخية غير مقترنة بشكل قاطع)؛ "
                "لا يمكن عكس التحويل تلقائياً حفاظاً على توازن الخزائن."
            )
        if out_tx.is_reversed or in_tx.is_reversed:
            raise ValidationError(f"تم عكس هذا التحويل (#{out_tx.id} / #{in_tx.id}) مسبقاً بالفعل.")

        TreasuryService._assert_not_pre_cutover_protected(out_tx)
        clean_reason = (reason or '').strip() or 'عكس تحويل بين خزن'

        v_ids = sorted([out_tx.vault_id, in_tx.vault_id])
        locked_vaults = {
            v.id: v
            for v in Vault.objects.select_for_update().filter(id__in=v_ids).order_by('id')
        }
        src_vault = locked_vaults[out_tx.vault_id]
        dst_vault = locked_vaults[in_tx.vault_id]

        if not (can_user_access_object(user, src_vault, 'transfer') and can_user_access_object(user, dst_vault, 'transfer')):
            raise ValidationError("يتطلب عكس التحويل صلاحية ونطاق إدارة على كلتا الخزنتين (المصدر والمستلمة).")
        if not src_vault.is_active or not dst_vault.is_active:
            raise ValidationError("يجب أن تكون كلتا الخزنتين مفعلتين لعكس التحويل بينهما.")

        amount = out_tx.amount
        can_exceed_vault = TreasuryService._can_exceed_vault_balance(user, allow_negative_vault_balance)
        dst_exceeded = dst_vault.current_balance < amount
        if dst_exceeded and not can_exceed_vault:
            raise ValidationError(
                f"رصيد الخزنة المستلمة ({dst_vault.name}: {dst_vault.current_balance:,.2f} ج.م) "
                f"غير كافٍ لعكس التحويل بقيمة {amount:,.2f} ج.م."
            )

        orig_date = timezone.localtime(out_tx.created_at).date() if out_tx.created_at else timezone.localdate()
        open_rev_date = AccountingPostingService.resolve_open_posting_date(max(timezone.localdate(), orig_date))

        # 1. Deduct back from destination vault
        dst_prev = dst_vault.current_balance
        dst_vault.current_balance -= amount
        dst_vault.save(update_fields=['current_balance'])
        rev_dst_tx = VaultTransaction.objects.create(
            vault=dst_vault,
            transaction_type='outflow',
            previous_balance=dst_prev,
            amount=amount,
            running_balance=dst_vault.current_balance,
            reference_type='vault_transfer_reversal',
            reference_id=in_tx.id,
            description=f"عكس تحويل نقدي وارد #{in_tx.id} (رد إلى {src_vault.name}) - {clean_reason}"[:255],
            created_by=user,
        )

        # 2. Restore back to source vault
        src_prev = src_vault.current_balance
        src_vault.current_balance += amount
        src_vault.save(update_fields=['current_balance'])
        rev_src_tx = VaultTransaction.objects.create(
            vault=src_vault,
            transaction_type='inflow',
            previous_balance=src_prev,
            amount=amount,
            running_balance=src_vault.current_balance,
            reference_type='vault_transfer_reversal',
            reference_id=out_tx.id,
            description=f"عكس تحويل نقدي صادر #{out_tx.id} (مسترد من {dst_vault.name}) - {clean_reason}"[:255],
            created_by=user,
        )
        rev_dst_tx.paired_transaction = rev_src_tx
        rev_dst_tx.save(update_fields=['paired_transaction'])

        # 3. Mark both original legs reversed (and persist pairing if resolved via legacy fallback)
        out_upd = ['is_reversed', 'reversed_by', 'reversal_transaction']
        out_tx.is_reversed = True
        out_tx.reversed_by = user
        out_tx.reversal_transaction = rev_src_tx
        if not out_tx.paired_transaction_id:
            out_tx.paired_transaction = in_tx
            out_upd.append('paired_transaction')
        out_tx.save(update_fields=out_upd)

        in_tx.is_reversed = True
        in_tx.reversed_by = user
        in_tx.reversal_transaction = rev_dst_tx
        in_tx.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

        # 4. Reverse associated GL JournalEntry (source_id=out_tx.pk)
        from accounting.erp_integration import ERPAccountingBridge
        rev_jes = ERPAccountingBridge.reverse_source_journals(
            'vaulttransaction', out_tx.pk, user,
            reason=clean_reason,
            reversal_date=open_rev_date,
        )

        AuditLogService.log(
            action='update',
            action_type='VAULT_TRANSFER_REVERSED',
            module='treasury',
            actor=user,
            record_id=out_tx.id,
            record_name=f"عكس تحويل نقدي #{out_tx.id}",
            description=(
                f"عكس التحويل النقدي (#{out_tx.id} / #{in_tx.id}) بقيمة {amount:,.2f} ج.م "
                f"من {src_vault.name} إلى {dst_vault.name} - السبب: {clean_reason}"
            ),
            previous_values={
                'source_vault': src_vault.name,
                'destination_vault': dst_vault.name,
                'amount': str(amount),
                'source_balance': str(src_prev),
                'destination_balance': str(dst_prev),
            },
            new_values={
                'outflow_tx_id': out_tx.id,
                'inflow_tx_id': in_tx.id,
                'rev_src_tx_id': rev_src_tx.id,
                'rev_dst_tx_id': rev_dst_tx.id,
                'source_new_balance': str(src_vault.current_balance),
                'destination_new_balance': str(dst_vault.current_balance),
                'reversed_journals': [j.entry_number for j in rev_jes],
                'reason': clean_reason,
                **TreasuryService._vault_overdraft_audit_meta(dst_prev, dst_vault.current_balance, dst_exceeded),
            },
            reason=clean_reason,
            request=request,
        )
        return rev_dst_tx, rev_src_tx

    @staticmethod
    @transaction.atomic
    def update_vault_transfer(
        tx_id,
        user,
        *,
        source_vault=None,
        destination_vault=None,
        amount=None,
        description: str = None,
        reason: str = '',
        allow_negative_vault_balance: bool = False,
        request=None,
    ):
        """
        Atomically updates a paired internal vault transfer using safe reverse-and-repost
        inside a single transaction:
        - Preserves immutable historical transfer legs and GL journal entries.
        - Locks all affected vaults (up to 4) in ascending PK order to prevent deadlocks.
        - Enforces treasury:vaults/transfer + treasury:transactions/edit + manage scope on ALL affected vaults.
        - Validates final net balance >= 0 on every affected vault before writing.
        - Posts replacement paired transfer legs + GL JE on open posting date (Decision 2).
        """
        from accounts.permissions import has_perm_or_admin
        from accounts.permissions import can_user_access_object
        from accounting.posting_service import AccountingPostingService
        from master_data.validation_utils import parse_decimal_input

        if not (
            has_perm_or_admin(user, 'treasury:vaults/transfer')
            and has_perm_or_admin(user, 'treasury:transactions/edit')
        ):
            raise ValidationError("تعديل التحويل بين الخزن يتطلب صلاحيتي التحويل بين الخزن وتعديل حركات الخزينة.")

        target_id = tx_id.id if hasattr(tx_id, 'id') else int(tx_id)
        tx = VaultTransaction.objects.select_for_update().get(pk=target_id)
        if tx.reference_type not in ('vault_transfer_out', 'vault_transfer_in'):
            raise ValidationError("هذه الحركة ليست حركة تحويل بين خزن.")

        out_tx, in_tx = TreasuryService.resolve_paired_transfer_legs(tx, lock=True)
        if not out_tx or not in_tx:
            raise ValidationError(
                "تعذر تحديد طرفي التحويل بدقة (حركة تاريخية غير مقترنة بشكل قاطع)؛ لا يمكن تعديل التحويل تلقائياً."
            )
        if out_tx.is_reversed or in_tx.is_reversed:
            raise ValidationError("لا يمكن تعديل تحويل تم عكسه مسبقاً.")

        TreasuryService._assert_not_pre_cutover_protected(out_tx)

        old_src_id = out_tx.vault_id
        old_dst_id = in_tx.vault_id
        old_amount = out_tx.amount

        new_src_id = source_vault.pk if isinstance(source_vault, Vault) else (int(source_vault) if source_vault else old_src_id)
        new_dst_id = destination_vault.pk if isinstance(destination_vault, Vault) else (int(destination_vault) if destination_vault else old_dst_id)
        if new_src_id == new_dst_id:
            raise ValidationError("لا يمكن التحويل إلى نفس الخزنة.")

        if amount is not None and amount != '':
            new_amount = parse_decimal_input(amount, field_label='مبلغ التحويل')
            if new_amount is None or new_amount <= Decimal('0.00'):
                raise ValidationError("مبلغ التحويل يجب أن يكون أكبر من الصفر.")
            new_amount = new_amount.quantize(Decimal('0.01'))
        else:
            new_amount = old_amount

        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى إدخال سبب تعديل التحويل النقدي.")
        new_desc = (description if description is not None else '').strip()

        all_v_ids = sorted({old_src_id, old_dst_id, new_src_id, new_dst_id})
        locked_vaults = {
            v.id: v
            for v in Vault.objects.select_for_update().filter(id__in=all_v_ids).order_by('id')
        }
        for vid in all_v_ids:
            v = locked_vaults.get(vid)
            if not v or not v.is_active:
                raise ValidationError("إحدى الخزن المحددة غير صالحة أو معطلة حالياً.")
            if not can_user_access_object(user, v, 'transfer'):
                raise ValidationError(f"لا تملك صلاحية ونطاق إدارة على الخزنة ({v.name}).")

        # Validate net balance >= 0 on every affected vault before mutating (unless explicit overdraft perm)
        can_exceed_vault = TreasuryService._can_exceed_vault_balance(user, allow_negative_vault_balance)
        deltas = {vid: Decimal('0.00') for vid in all_v_ids}
        deltas[old_src_id] += old_amount
        deltas[old_dst_id] -= old_amount
        deltas[new_src_id] -= new_amount
        deltas[new_dst_id] += new_amount
        overdraft_meta = {}
        for vid, d_val in deltas.items():
            v = locked_vaults[vid]
            if v.current_balance + d_val < Decimal('0.00'):
                if not can_exceed_vault:
                    raise ValidationError(
                        f"رصيد الخزنة ({v.name}: {v.current_balance:,.2f} ج.م) غير كافٍ لتنفيذ هذا التعديل "
                        f"(الرصيد الناتج سيكون {(v.current_balance + d_val):,.2f} ج.م)."
                    )
                overdraft_meta = TreasuryService._vault_overdraft_audit_meta(
                    v.current_balance, v.current_balance + d_val, True
                )

        orig_date = timezone.localtime(out_tx.created_at).date() if out_tx.created_at else timezone.localdate()
        open_date = AccountingPostingService.resolve_open_posting_date(max(timezone.localdate(), orig_date))

        old_src = locked_vaults[old_src_id]
        old_dst = locked_vaults[old_dst_id]
        new_src = locked_vaults[new_src_id]
        new_dst = locked_vaults[new_dst_id]

        # Step 1: Reverse original transfer legs (immutable history)
        old_dst_prev = old_dst.current_balance
        old_dst.current_balance -= old_amount
        old_dst.save(update_fields=['current_balance'])
        rev_dst_tx = VaultTransaction.objects.create(
            vault=old_dst,
            transaction_type='outflow',
            previous_balance=old_dst_prev,
            amount=old_amount,
            running_balance=old_dst.current_balance,
            reference_type='vault_transfer_reversal',
            reference_id=in_tx.id,
            description=f"عكس تحويل #{in_tx.id} للتعديل - {clean_reason}"[:255],
            created_by=user,
        )

        old_src_prev = old_src.current_balance
        old_src.current_balance += old_amount
        old_src.save(update_fields=['current_balance'])
        rev_src_tx = VaultTransaction.objects.create(
            vault=old_src,
            transaction_type='inflow',
            previous_balance=old_src_prev,
            amount=old_amount,
            running_balance=old_src.current_balance,
            reference_type='vault_transfer_reversal',
            reference_id=out_tx.id,
            description=f"عكس تحويل #{out_tx.id} للتعديل - {clean_reason}"[:255],
            created_by=user,
        )
        rev_dst_tx.paired_transaction = rev_src_tx
        rev_dst_tx.save(update_fields=['paired_transaction'])

        out_upd = ['is_reversed', 'reversed_by', 'reversal_transaction']
        out_tx.is_reversed = True
        out_tx.reversed_by = user
        out_tx.reversal_transaction = rev_src_tx
        if not out_tx.paired_transaction_id:
            out_tx.paired_transaction = in_tx
            out_upd.append('paired_transaction')
        out_tx.save(update_fields=out_upd)

        in_tx.is_reversed = True
        in_tx.reversed_by = user
        in_tx.reversal_transaction = rev_dst_tx
        in_tx.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

        from accounting.erp_integration import ERPAccountingBridge
        rev_jes = ERPAccountingBridge.reverse_source_journals(
            'vaulttransaction', out_tx.pk, user,
            reason=f"تعديل تحويل نقدي #{out_tx.id} - {clean_reason}",
            reversal_date=open_date,
        )

        # Step 2: Post replacement paired transfer legs
        desc_tail = f" - {new_desc}" if new_desc else f" (معدّل من #{out_tx.id}: {clean_reason})"
        new_src_prev = new_src.current_balance
        new_src.current_balance -= new_amount
        new_src.save(update_fields=['current_balance'])
        new_out_tx = VaultTransaction.objects.create(
            vault=new_src,
            transaction_type='outflow',
            previous_balance=new_src_prev,
            amount=new_amount,
            running_balance=new_src.current_balance,
            reference_type='vault_transfer_out',
            reference_id=new_dst.id,
            description=f"تحويل نقدي صادر إلى {new_dst.name}{desc_tail}"[:255],
            created_by=user,
        )

        new_dst_prev = new_dst.current_balance
        new_dst.current_balance += new_amount
        new_dst.save(update_fields=['current_balance'])
        new_in_tx = VaultTransaction.objects.create(
            vault=new_dst,
            transaction_type='inflow',
            previous_balance=new_dst_prev,
            amount=new_amount,
            running_balance=new_dst.current_balance,
            reference_type='vault_transfer_in',
            reference_id=new_src.id,
            description=f"تحويل نقدي وارد من {new_src.name}{desc_tail}"[:255],
            created_by=user,
        )
        new_out_tx.paired_transaction = new_in_tx
        new_out_tx.save(update_fields=['paired_transaction'])

        new_je = ERPAccountingBridge.on_vault_transfer(
            new_src, new_dst, new_amount, user, ref_id=new_out_tx.pk, entry_date=open_date
        )

        AuditLogService.log(
            action='update',
            action_type='VAULT_TRANSFER_UPDATED',
            module='treasury',
            actor=user,
            record_id=new_out_tx.id,
            record_name=f"تعديل تحويل نقدي #{out_tx.id} ← #{new_out_tx.id}",
            description=(
                f"تعديل التحويل النقدي (#{out_tx.id}) من {old_src.name} ← {old_dst.name} ({old_amount:,.2f} ج.م) "
                f"إلى {new_src.name} ← {new_dst.name} ({new_amount:,.2f} ج.م) - السبب: {clean_reason}"
            ),
            previous_values={
                'outflow_tx_id': out_tx.id,
                'inflow_tx_id': in_tx.id,
                'source_vault': old_src.name,
                'destination_vault': old_dst.name,
                'amount': str(old_amount),
            },
            new_values={
                'outflow_tx_id': new_out_tx.id,
                'inflow_tx_id': new_in_tx.id,
                'source_vault': new_src.name,
                'destination_vault': new_dst.name,
                'amount': str(new_amount),
                'reversed_journals': [j.entry_number for j in rev_jes],
                'new_journal': new_je.entry_number if new_je else None,
                'reason': clean_reason,
                **overdraft_meta,
            },
            reason=clean_reason,
            request=request,
        )
        return new_out_tx, new_in_tx

    @staticmethod
    @transaction.atomic
    def update_manual_vault_transaction(
        tx_id,
        user,
        *,
        amount=None,
        vault=None,
        description: str = None,
        transaction_date=None,
        reference_number: str = None,
        notes: str = None,
        reason: str = '',
        allow_negative_vault_balance: bool = False,
        request=None,
    ):
        """
        Atomically updates a standalone manual VaultTransaction (`deposit`, `withdrawal`,
        `manual_entry`) via immutable reverse-and-repost:
        - Preserves original VaultTransaction and JournalEntry audit trail.
        - Enforces `treasury:transactions/edit` + manage scope on original & new vaults.
        - Enforces non-negative vault balances across all affected vaults.
        - Honors cross-period open posting date (Decision 2) and pre-cutover protection.
        """
        from accounts.permissions import has_perm_or_admin
        from accounts.permissions import can_user_access_object
        from accounting.posting_service import AccountingPostingService
        from master_data.validation_utils import parse_decimal_input

        if not has_perm_or_admin(user, 'treasury:transactions/edit'):
            raise ValidationError("تعديل حركات الخزينة يتطلب صلاحية تعديل حركات الخزينة (treasury:transactions/edit).")

        target_id = tx_id.id if hasattr(tx_id, 'id') else int(tx_id)
        tx = VaultTransaction.objects.select_for_update().get(pk=target_id)
        if tx.is_reversed:
            raise ValidationError(f"لا يمكن تعديل الحركة #{tx.id} لأنها معكوسة بالفعل.")
        if tx.reference_type not in TreasuryService.STANDALONE_EDITABLE_REFERENCE_TYPES:
            raise ValidationError(
                "يمكن تعديل حركات الإيداع والصرف اليدوية فقط بهذه الأداة؛ "
                "الحركات المرتبطة بعمليات أخرى يتم تعديلها من خلال العملية الأصلية."
            )

        TreasuryService._assert_not_pre_cutover_protected(tx)

        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى إدخال سبب تعديل الحركة النقدية للتوثيق المحاسبي.")

        old_vault_id = tx.vault_id
        old_amount = tx.amount
        old_desc = tx.description

        new_vault_id = vault.pk if isinstance(vault, Vault) else (int(vault) if vault else old_vault_id)
        if amount is not None and amount != '':
            new_amount = parse_decimal_input(amount, field_label='مبلغ الحركة')
            if new_amount is None or new_amount <= Decimal('0.00'):
                raise ValidationError("مبلغ الحركة يجب أن يكون أكبر من الصفر.")
            new_amount = new_amount.quantize(Decimal('0.01'))
        else:
            new_amount = old_amount

        base_desc = (description if description is not None else old_desc).strip()
        if not base_desc:
            raise ValidationError("بيان الحركة النقدية مطلوب.")
        full_desc = base_desc
        if reference_number and reference_number.strip():
            full_desc += f" (مرجع: {reference_number.strip()})"
        if notes and notes.strip():
            full_desc += f" - {notes.strip()}"
        full_desc = full_desc[:255]

        parsed_tx_date = None
        if transaction_date not in (None, ''):
            if isinstance(transaction_date, str):
                from datetime import date as _date
                try:
                    parsed_tx_date = _date.fromisoformat(transaction_date.strip()[:10])
                except ValueError:
                    raise ValidationError("صيغة تاريخ الحركة غير صالحة.")
            elif hasattr(transaction_date, 'date'):
                parsed_tx_date = transaction_date.date()
            else:
                parsed_tx_date = transaction_date

        lock_v_ids = sorted({old_vault_id, new_vault_id})
        locked_vaults = {
            v.id: v
            for v in Vault.objects.select_for_update().filter(id__in=lock_v_ids).order_by('id')
        }
        old_vault = locked_vaults.get(old_vault_id)
        new_vault = locked_vaults.get(new_vault_id)
        if not old_vault or not new_vault or not old_vault.is_active or not new_vault.is_active:
            raise ValidationError("الخزنة المحددة غير صالحة أو معطلة حالياً.")
        if not (can_user_access_object(user, old_vault, 'edit_tx') and can_user_access_object(user, new_vault, 'edit_tx')):
            raise ValidationError("لا تملك صلاحية ونطاق إدارة لتعديل حركات هذه الخزنة.")

        # Validate net balance >= 0 on every affected vault (unless explicit overdraft perm)
        can_exceed_vault = TreasuryService._can_exceed_vault_balance(user, allow_negative_vault_balance)
        deltas = {vid: Decimal('0.00') for vid in lock_v_ids}
        if tx.transaction_type == 'inflow':
            deltas[old_vault_id] -= old_amount
            deltas[new_vault_id] += new_amount
        else:
            deltas[old_vault_id] += old_amount
            deltas[new_vault_id] -= new_amount

        overdraft_meta = {}
        for vid, d_val in deltas.items():
            v = locked_vaults[vid]
            if v.current_balance + d_val < Decimal('0.00'):
                if not can_exceed_vault:
                    raise ValidationError(
                        f"رصيد الخزنة ({v.name}: {v.current_balance:,.2f} ج.م) غير كافٍ لتنفيذ هذا التعديل "
                        f"(الرصيد الناتج سيكون {(v.current_balance + d_val):,.2f} ج.م)."
                    )
                overdraft_meta = TreasuryService._vault_overdraft_audit_meta(
                    v.current_balance, v.current_balance + d_val, True
                )

        orig_date = timezone.localtime(tx.created_at).date() if tx.created_at else timezone.localdate()
        open_rev_date = AccountingPostingService.resolve_open_posting_date(max(timezone.localdate(), orig_date))
        open_post_date = AccountingPostingService.resolve_open_posting_date(parsed_tx_date or orig_date)

        # 1. Reverse original immutable VaultTransaction
        old_prev = old_vault.current_balance
        if tx.transaction_type == 'inflow':
            rev_type = 'outflow'
            old_vault.current_balance -= old_amount
        else:
            rev_type = 'inflow'
            old_vault.current_balance += old_amount
        old_vault.save(update_fields=['current_balance'])

        rev_tx = VaultTransaction.objects.create(
            vault=old_vault,
            transaction_type=rev_type,
            previous_balance=old_prev,
            amount=old_amount,
            running_balance=old_vault.current_balance,
            reference_type='reversal',
            reference_id=tx.id,
            description=f"عكس حركة #{tx.id} للتعديل: {clean_reason}"[:255],
            created_by=user,
        )
        tx.is_reversed = True
        tx.reversed_by = user
        tx.reversal_transaction = rev_tx
        tx.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

        from accounting.erp_integration import ERPAccountingBridge
        rev_jes = ERPAccountingBridge.reverse_source_journals(
            'vaulttransaction', tx.pk, user,
            reason=f"تعديل حركة خزنة #{tx.id} - {clean_reason}",
            reversal_date=open_rev_date,
        )

        # 2. Post replacement manual VaultTransaction
        new_prev = new_vault.current_balance
        if tx.transaction_type == 'inflow':
            new_vault.current_balance += new_amount
        else:
            new_vault.current_balance -= new_amount
        new_vault.save(update_fields=['current_balance'])

        new_tx = VaultTransaction.objects.create(
            vault=new_vault,
            transaction_type=tx.transaction_type,
            previous_balance=new_prev,
            amount=new_amount,
            running_balance=new_vault.current_balance,
            reference_type=tx.reference_type,
            reference_id=tx.id,
            description=full_desc,
            created_by=user,
        )
        new_je = ERPAccountingBridge.on_vault_manual_tx(new_tx, user, entry_date=open_post_date)

        AuditLogService.log(
            action='update',
            action_type='VAULT_TRANSACTION_UPDATED',
            module='treasury',
            actor=user,
            record_id=new_tx.id,
            record_name=f"تعديل حركة خزينة #{tx.id} ← #{new_tx.id}",
            description=(
                f"تعديل حركة خزينة #{tx.id} ({old_vault.name}: {old_amount:,.2f} ج.م) "
                f"إلى #{new_tx.id} ({new_vault.name}: {new_amount:,.2f} ج.م) - السبب: {clean_reason}"
            ),
            previous_values={
                'tx_id': tx.id,
                'vault': old_vault.name,
                'vault_id': old_vault_id,
                'amount': str(old_amount),
                'description': old_desc,
                'reference_type': tx.reference_type,
            },
            new_values={
                'tx_id': new_tx.id,
                'reversal_tx_id': rev_tx.id,
                'vault': new_vault.name,
                'vault_id': new_vault_id,
                'amount': str(new_amount),
                'description': full_desc,
                'post_date': str(open_post_date),
                'reversed_journals': [j.entry_number for j in rev_jes],
                'new_journal': new_je.entry_number if new_je else None,
                'reason': clean_reason,
                **overdraft_meta,
            },
            reason=clean_reason,
            request=request,
        )
        return new_tx

    @staticmethod
    @transaction.atomic
    def reverse_vault_transaction(
        tx_id=None,
        user=None,
        reason: str = '',
        transaction=None,
        tx=None,
        allow_negative_vault_balance: bool = False,
        **kwargs,
    ):
        """
        Reverses a posted VaultTransaction by executing an exact balancing entry.
        Preserves complete financial audit trail without destructive deletes.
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

        if tx.reference_type in TreasuryService.REVERSAL_REFERENCE_TYPES:
            raise ValidationError("لا يمكن عكس حركة تسوية / عكس سابقة.")

        if tx.reference_type in TreasuryService.PROTECTED_OPENING_REFERENCE_TYPES:
            raise ValidationError(
                "لا يمكن عكس قيد الرصيد الافتتاحي للخزنة بشكل منفرد حفاظاً على توازن الأرصدة الافتتاحية."
            )

        if tx.reference_type in TreasuryService.LINKED_REFERENCE_TYPES:
            raise ValidationError(
                "لا يمكن عكس حركة خزينة مرتبطة بعملية أخرى (تحويل بين خزن / سداد مورد / تحصيل عميل / مصروفات / مرتبات / سلف) بشكل منفرد حفاظاً على توازن القيد المزدوج."
            )

        ref_norm = (tx.reference_type or '').strip()
        if ref_norm not in TreasuryService.STANDALONE_REVERSIBLE_REFERENCE_TYPES:
            raise ValidationError(
                f"لا يمكن عكس حركة خزينة ذات مرجع غير قياسي ({ref_norm}) بشكل منفرد حفاظاً على سلامة الدفاتر."
            )

        TreasuryService._assert_not_pre_cutover_protected(tx)

        from accounting.posting_service import AccountingPostingService
        tx_date = timezone.localtime(tx.created_at).date() if tx.created_at else timezone.localdate()
        open_rev_date = AccountingPostingService.resolve_open_posting_date(max(timezone.localdate(), tx_date))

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
                description=(f"عكس تسوية تصفير رصيد #{tx.id} (استعادة الرصيد إلى {restored_balance:,.2f} ج.م)" + (f" [السبب: {reason}]" if reason else ""))[:255],
                created_by=user,
            )

            tx.is_reversed = True
            tx.reversed_by = user
            tx.reversal_transaction = reversal_tx
            tx.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

            from accounting.erp_integration import ERPAccountingBridge
            ERPAccountingBridge.reverse_source_journals(
                'vaulttransaction', tx.pk, user,
                reason=reason or 'عكس تسوية خزنة',
                reversal_date=open_rev_date,
            )

            AuditLogService.log(
                action='update',
                action_type='VAULT_SETTLEMENT_REVERSED',
                module='treasury',
                actor=user,
                record_id=tx.id,
                record_name=f"عكس تسوية خزنة #{tx.id}",
                description=(
                    f"عكس تسوية تصفير رصيد خزنة {vault_locked.name} (#{tx.id}) "
                    f"— الرصيد من {current_before:,.2f} ج.م إلى {restored_balance:,.2f} ج.م (حركة العكس #{reversal_tx.id})"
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
        prev_bal = vault_locked.current_balance
        vault_exceeded = False
        if tx.transaction_type == 'inflow':
            # Reversing an inflow requires deducting the amount from vault
            vault_exceeded = vault_locked.current_balance < tx.amount
            if vault_exceeded and not TreasuryService._can_exceed_vault_balance(user, allow_negative_vault_balance):
                raise ValidationError(
                    f"رصيد الخزنة الحالي ({vault_locked.current_balance:,.2f} ج.م) غير كافٍ لعكس هذا الإيداع بقيمة {tx.amount:,.2f} ج.م."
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
        ERPAccountingBridge.reverse_source_journals(
            'vaulttransaction', tx.pk, user,
            reason=reason or 'عكس حركة خزنة',
            reversal_date=open_rev_date,
        )

        AuditLogService.log(
            action_type='VAULT_TRANSACTION_REVERSED',
            module='treasury',
            actor=user,
            record_id=tx.id,
            record_name=f"عكس حركة #{tx.id}",
            description=f"عكس حركة خزينة #{tx.id} ({tx.description}) بمبلغ {tx.amount:,.2f} ج.م. حركة العكس #{reversal_tx.id}",
            new_values={
                'original_tx_id': tx.id,
                'reversal_tx_id': reversal_tx.id,
                'vault': vault_locked.name,
                'amount': str(tx.amount),
                'new_balance': str(vault_locked.current_balance),
                'reason': reason,
                **TreasuryService._vault_overdraft_audit_meta(prev_bal, vault_locked.current_balance, vault_exceeded),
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
                f"رصيد الخزنة ({vault_locked.name}: {vault_locked.current_balance:,.2f} ج.م) غير كافٍ لصرف {amount:,.2f} ج.م."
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
            description=f"تسجيل حركة {tx.get_transaction_type_display()} بمبلغ {amount:,.2f} ج.م في خزنة {vault_locked.name}",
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
            description=f"إيداع مبلغ {amount:,.2f} ج.م في خزنة {vault_locked.name} - {description}",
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
                f"رصيد الخزنة ({vault_locked.name}: {vault_locked.current_balance:,.2f} ج.م) غير كافٍ لصرف {amount:,.2f} ج.م."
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
            description=f"صرف مبلغ {amount:,.2f} ج.م من خزنة {vault_locked.name} - {description}",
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
        vault_type = data.get('vault_type', 'cash')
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
                description=f"تسجيل قيد رصيد افتتاحي بمبلغ {init_bal:,.2f} ج.م لخزنة {vault.name}",
                new_values={'vault': vault.name, 'amount': str(init_bal), 'tx_id': opening_tx.id},
                request=request
            )

        AuditLogService.log(
            action_type='VAULT_CREATED',
            module='treasury',
            actor=user,
            record_id=vault.id,
            record_name=vault.name,
            description=f"إنشاء خزنة جديدة: {vault.name} برقم مسلسل #{vault.serial_num} ورصيد افتتاحي {init_bal:,.2f} ج.م",
            new_values={
                'name': vault.name,
                'serial_num': vault.serial_num,
                'vault_type': vault.vault_type,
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
        vault_type = data.get('vault_type', vault.vault_type)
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
            'is_rep_vault': vault.is_rep_vault,
            'is_active': vault.is_active,
            'area': vault.area.name if vault.area else None,
            'assigned_user': vault.assigned_user.username if vault.assigned_user else None,
        }

        vault.name = name
        vault.vault_type = vault_type
        vault.assigned_user = assigned_user
        vault.area = area
        vault.is_rep_vault = is_rep_vault
        vault.is_active = is_active
        vault.save()

        new_values = {
            'name': vault.name,
            'vault_type': vault.vault_type,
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
            raise ValidationError(f"لا يمكن حذف الخزنة لوجود رصيد حالي بها ({vault.current_balance:,.2f} ج.م). يجب تصفية الرصيد أولاً.")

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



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

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_vendor_settlement(tx, user)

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
        if new_balance <= Decimal('0.00'):
            account.overdue_balance = Decimal('0.00')
        elif (account.overdue_balance or Decimal('0.00')) > new_balance:
            account.overdue_balance = new_balance
        account.last_transaction_date = tx_date
        account.save(update_fields=['current_balance', 'overdue_balance', 'last_transaction_date', 'updated_at'])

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
                purchase_order=purchase_order,
                status__in=['settled', 'delivered', 'approved']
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

        # 6. Update Account Balance & clamp overdue_balance against remaining debt
        account.current_balance = new_vendor_balance
        account.last_transaction_date = p_date
        max_open_vendor = max(Decimal('0.00'), new_vendor_balance)
        vendor_update_fields = ['current_balance', 'last_transaction_date', 'updated_at']
        if account.overdue_balance > max_open_vendor:
            account.overdue_balance = max_open_vendor
            vendor_update_fields.append('overdue_balance')
        account.save(update_fields=vendor_update_fields)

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
        payment.save(update_fields=['status', 'is_reversed', 'reversed_at', 'reversed_by', 'reversal_reason'])

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('vendorpayment', payment.pk, user, reason=clean_reason)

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
    @transaction.atomic
    def reverse_vault_transaction(tx_id=None, user=None, reason: str = '', transaction=None, tx=None, **kwargs):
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

        if tx.reference_type in (
            'reversal',
            'settlement_reversal',
            'collection_reversal',
            'vendor_payment_reversal',
            'expense_voucher_reversal',
            'revenue_voucher_reversal',
            'payroll_payment_reversal',
            'payroll_custody_offset_reversal',
        ):
            raise ValidationError("لا يمكن عكس حركة تسوية / عكس سابقة.")

        if tx.reference_type in (
            'vault_transfer_out',
            'vault_transfer_in',
            'vendor_payment',
            'customer_collection',
            'expense_voucher',
            'revenue_voucher',
            'employee_advance',
            'employee_advance_repayment',
            'payroll_payment',
            'payroll_custody_offset',
            'eos_settlement',
            'eos_custody_offset',
        ):
            raise ValidationError(
                "لا يمكن عكس حركة خزينة مرتبطة بعملية أخرى (تحويل بين خزن / سداد مورد / تحصيل عميل / مصروفات / مرتبات / سلف) بشكل منفرد حفاظاً على توازن القيد المزدوج."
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
                description=(f"عكس تسوية تصفير رصيد #{tx.id} (استعادة الرصيد إلى {restored_balance:,.2f} ج.م)" + (f" [السبب: {reason}]" if reason else ""))[:255],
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
        if tx.transaction_type == 'inflow':
            # Reversing an inflow requires deducting the amount from vault
            if vault_locked.current_balance < tx.amount:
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
        ERPAccountingBridge.reverse_source_journals('vaulttransaction', tx.pk, user, reason=reason or 'عكس حركة خزنة')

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
        ERPAccountingBridge.on_vault_manual_tx(tx, user)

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
        ERPAccountingBridge.on_vault_manual_tx(tx, user)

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



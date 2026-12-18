from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from accounts.services import AuditLogService
from accounting.models import (
    Account,
    ExpenseVoucher,
    RevenueVoucher,
    VendorBill,
)
from accounting.posting_service import AccountingPostingService, FiscalPeriodService
from treasury.models import Vault, VaultTransaction, VendorAccount, VendorInstallment, VendorTransaction

TWO_DP = Decimal('0.01')


def _emit_accounting_notification(event_code: str, target_obj, actor, title: str, body: str):
    try:
        from notifications.services import NotificationService
        NotificationService.emit(
            event_code=event_code,
            target_obj=target_obj,
            actor=actor,
            title=title,
            body=body,
            dedupe_key=f"{event_code}:{target_obj.__class__.__name__.lower()}:{target_obj.pk}",
        )
    except Exception:
        pass


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _next_doc_number(model_cls, field_name: str, prefix: str) -> str:
    last_obj = (
        model_cls.objects.select_for_update()
        .filter(**{f"{field_name}__startswith": prefix})
        .order_by('-id')
        .first()
    )
    seq = 1
    if last_obj:
        last_val = getattr(last_obj, field_name, '') or ''
        try:
            seq = int(last_val.split('-')[-1]) + 1
        except (ValueError, IndexError):
            seq = model_cls.objects.filter(**{f"{field_name}__startswith": prefix}).count() + 1
    candidate = f"{prefix}{seq:04d}"
    while model_cls.objects.filter(**{field_name: candidate}).exists():
        seq += 1
        candidate = f"{prefix}{seq:04d}"
    return candidate


class ExpenseService:
    VAULT_BALANCE_EXCEEDING_PERM = 'treasury:payments/allow_vault_balance_exceeding'

    @classmethod
    def _validate_vault_balance(cls, vault_locked: Vault, amount: Decimal, user, allow_negative_vault_balance: bool) -> bool:
        """
        Checks vault balance under row lock. Exceeding balance is strictly rejected unless BOTH:
        - caller explicitly opts in via allow_negative_vault_balance=True, AND
        - user holds the explicit Role Settings permission
          'treasury:payments/allow_vault_balance_exceeding' (no SuperAdmin auto-bypass).
        Returns True if this expense will exceed the current vault balance.
        """
        vault_balance_exceeded = vault_locked.current_balance < amount
        if vault_balance_exceeded:
            from accounts.permissions import has_explicit_role_permission
            if not (
                allow_negative_vault_balance
                and has_explicit_role_permission(user, cls.VAULT_BALANCE_EXCEEDING_PERM)
            ):
                raise ValidationError(
                    f"رصيد الخزنة ({vault_locked.name}: {vault_locked.current_balance:,.2f} ج.م) لا يكفي لصرف المصروف ({amount:,.2f} ج.م)."
                )
        return vault_balance_exceeded

    @classmethod
    @transaction.atomic
    def create_expense(
        cls,
        *,
        expense_date: date,
        expense_type,
        amount,
        description: str,
        user,
        payment_mode: str = 'paid_vault',
        payment_method: str = 'cash',
        vault: Vault = None,
        gl_account: Account = None,
        supplier=None,
        area=None,
        brick=None,
        responsible_user=None,
        employee=None,
        department=None,
        reference_number: str = '',
        request=None,
        allow_negative_vault_balance: bool = False,
    ) -> ExpenseVoucher:
        amount = _q2(amount)
        if amount <= Decimal('0.00'):
            raise ValidationError("يجب أن تكون قيمة المصروف أكبر من صفر.")
        if not description or not description.strip():
            raise ValidationError("بيان المصروف مطلوب.")
        if hasattr(expense_date, 'date'):
            expense_date = expense_date.date()

        FiscalPeriodService.assert_period_open(expense_date)
        settings_obj = AccountingPostingService.get_settings()

        target_gl = gl_account or getattr(expense_type, 'gl_account', None)
        if not target_gl:
            target_gl = AccountingPostingService.get_account_by_code('6200')

        if payment_mode != 'paid_vault':
            raise ValidationError(
                "المصروفات المستحقة (غير المسددة من خزنة) معطلة مؤقتاً في هذا الإصدار لحين تفعيل دورة سدادها. يرجى اختيار مصروف مدفوع من خزنة."
            )
        valid_methods = dict(ExpenseVoucher.PAYMENT_METHODS)
        if payment_method not in valid_methods:
            raise ValidationError("طريقة الدفع المحددة غير صالحة.")
        if not vault:
            raise ValidationError("يجب اختيار الخزنة أو الحساب البنكي للمصروف المدفوع.")

        threshold = settings_obj.require_expense_approval_above or Decimal('0.00')
        from accounts.permissions import can_user_access_object, has_perm_or_admin

        voucher_number = _next_doc_number(ExpenseVoucher, 'voucher_number', f"EXP-{expense_date.year}-")
        resolved_area = area or (brick.parent if brick and getattr(brick, 'parent', None) else None)
        voucher_kwargs = {
            'voucher_number': voucher_number,
            'expense_date': expense_date,
            'expense_type': expense_type,
            'gl_account': target_gl,
            'amount': amount,
            'description': description.strip(),
            'payment_mode': payment_mode,
            'payment_method': payment_method,
            'vault': vault if payment_mode == 'paid_vault' else None,
            'supplier': supplier,
            'area': resolved_area,
            'brick': brick,
            'responsible_user': responsible_user or user,
            'reference_number': (reference_number or '')[:100],
            'status': 'draft',
            'created_by': user,
        }
        # Support optional HR links if present on model
        v_fields = {f.name for f in ExpenseVoucher._meta.get_fields()}
        if 'employee' in v_fields and employee is not None:
            voucher_kwargs['employee'] = employee
        if 'department' in v_fields and department is not None:
            voucher_kwargs['department'] = department

        voucher = ExpenseVoucher.objects.create(**voucher_kwargs)

        can_auto_approve = bool(
            user
            and has_perm_or_admin(user, 'accounting:expenses/approve')
            and can_user_access_object(user, voucher, 'approve')
        )
        needs_approval = threshold > Decimal('0.00') and amount > threshold and not can_auto_approve

        if not needs_approval:
            voucher = cls._post_expense(
                voucher,
                user,
                request=request,
                allow_negative_vault_balance=allow_negative_vault_balance,
            )
        else:
            if payment_mode == 'paid_vault' and vault:
                vault_locked = Vault.objects.select_for_update().get(pk=vault.pk)
                if not vault_locked.is_active:
                    raise ValidationError("الخزنة المختارة غير مفعلة.")
                cls._validate_vault_balance(vault_locked, amount, user, allow_negative_vault_balance)
            voucher.status = 'pending_approval'
            voucher.save(update_fields=['status'])
            AuditLogService.log(
                action_type='EXPENSE_PENDING_APPROVAL',
                module='accounting',
                actor=user,
                record_id=voucher.pk,
                record_name=voucher.voucher_number,
                new_values={'amount': str(amount), 'expense_type': expense_type.name, 'status': 'pending_approval'},
                description=f"تسجيل مصروف {voucher.voucher_number} بانتظار الاعتماد بقيمة {amount:,.2f} ج.م",
                request=request,
            )
            _emit_accounting_notification(
                'accounting.expense_pending',
                voucher,
                user,
                title=f"سند مصروف بانتظار الاعتماد ({voucher.voucher_number})",
                body=f"سند مصروف ({expense_type.name}) بقيمة {amount:,.2f} ج.م بانتظار الاعتماد.",
            )
        return voucher

    @classmethod
    @transaction.atomic
    def _post_expense(
        cls,
        voucher: ExpenseVoucher,
        user,
        request=None,
        allow_negative_vault_balance: bool = False,
    ) -> ExpenseVoucher:
        voucher = ExpenseVoucher.objects.select_for_update().get(pk=voucher.pk)
        if voucher.status == 'posted':
            return voucher
        FiscalPeriodService.assert_period_open(voucher.expense_date)
        settings_obj = AccountingPostingService.get_settings()

        vault_tx = None
        prev_bal = None
        new_vault_bal = None
        vault_balance_exceeded = False
        overdraft_amount = Decimal('0.00')
        if voucher.payment_mode == 'paid_vault':
            vault = Vault.objects.select_for_update().get(pk=voucher.vault_id)
            if not vault.is_active:
                raise ValidationError("الخزنة المختارة غير مفعلة.")
            vault_balance_exceeded = cls._validate_vault_balance(
                vault, voucher.amount, user, allow_negative_vault_balance
            )
            prev_bal = vault.current_balance
            vault.current_balance = _q2(prev_bal - voucher.amount)
            new_vault_bal = vault.current_balance
            if new_vault_bal < Decimal('0.00'):
                overdraft_amount = abs(new_vault_bal)
            vault.save(update_fields=['current_balance'])
            vault_tx = VaultTransaction.objects.create(
                vault=vault,
                transaction_type='outflow',
                previous_balance=prev_bal,
                amount=voucher.amount,
                running_balance=vault.current_balance,
                reference_type='expense_voucher',
                reference_id=voucher.pk,
                description=f"سند مصروف {voucher.voucher_number} - {voucher.expense_type.name}: {voucher.description[:120]}",
                created_by=user,
            )
            credit_account = AccountingPostingService.get_vault_gl_account(vault)
        else:
            credit_account = settings_obj.accrued_expenses_account or AccountingPostingService.get_account_by_code('2300')

        je = AccountingPostingService.post_journal_entry(
            entry_date=voucher.expense_date,
            description=f"سند مصروف {voucher.voucher_number} ({voucher.expense_type.name}) - {voucher.description[:120]}",
            lines_data=[
                {
                    'account': voucher.gl_account,
                    'debit': voucher.amount,
                    'credit': Decimal('0.00'),
                    'description': voucher.description[:200],
                    'area': voucher.area,
                    'contact': voucher.supplier,
                    'employee': getattr(voucher, 'employee', None),
                    'department': getattr(voucher, 'department', None),
                },
                {
                    'account': credit_account,
                    'debit': Decimal('0.00'),
                    'credit': voucher.amount,
                    'description': f"سداد/استحقاق {voucher.voucher_number}",
                    'vault': voucher.vault,
                    'area': voucher.area,
                },
            ],
            user=user,
            source_type='expense_voucher',
            source_model='expensevoucher',
            source_id=voucher.pk,
            source_event_key=f"expense_voucher:post:{voucher.pk}",
            reference=voucher.voucher_number,
            allow_control_account=True,
            request=request,
        )

        voucher.vault_transaction = vault_tx
        voucher.journal_entry = je
        voucher.status = 'posted'
        voucher.approved_by = user
        voucher.approved_at = timezone.now()
        voucher.save(update_fields=['vault_transaction', 'journal_entry', 'status', 'approved_by', 'approved_at', 'updated_at'])

        audit_desc = f"ترحيل سند مصروف {voucher.voucher_number} بقيمة {voucher.amount:,.2f} ج.م"
        if vault_balance_exceeded and prev_bal is not None and new_vault_bal is not None:
            audit_desc += (
                f" [تجاوز رصيد الخزنة بصلاحية معتمدة — الرصيد من {prev_bal:,.2f} إلى {new_vault_bal:,.2f} ج.م]"
            )
        audit_new_values = {
            'amount': str(voucher.amount),
            'gl_account': voucher.gl_account.code,
            'journal': je.entry_number,
            'vault_balance_exceeded': vault_balance_exceeded,
            'overdraft_amount': str(overdraft_amount),
            'override_permission_used': cls.VAULT_BALANCE_EXCEEDING_PERM if vault_balance_exceeded else None,
        }
        if prev_bal is not None:
            audit_new_values['previous_vault_balance'] = str(prev_bal)
            audit_new_values['new_vault_balance'] = str(new_vault_bal)

        AuditLogService.log(
            action_type='EXPENSE_POSTED',
            module='accounting',
            actor=user,
            record_id=voucher.pk,
            record_name=voucher.voucher_number,
            new_values=audit_new_values,
            description=audit_desc,
            request=request,
        )
        _emit_accounting_notification(
            'accounting.expense_posted',
            voucher,
            user,
            title=f"ترحيل سند مصروف ({voucher.voucher_number})",
            body=f"تم ترحيل سند مصروف ({voucher.expense_type.name}) بقيمة {voucher.amount:,.2f} ج.م.",
        )
        return voucher

    @classmethod
    @transaction.atomic
    def update_expense(
        cls,
        voucher: ExpenseVoucher,
        *,
        user,
        expense_date: date = None,
        expense_type=None,
        amount=None,
        description: str = None,
        payment_mode: str = None,
        payment_method: str = None,
        vault: Vault = None,
        supplier=None,
        area=None,
        brick=None,
        responsible_user=None,
        reference_number: str = None,
        request=None,
        allow_negative_vault_balance: bool = False,
    ) -> ExpenseVoucher:
        """Allows editing ONLY unposted (draft / pending_approval) expense vouchers."""
        voucher = ExpenseVoucher.objects.select_for_update().get(pk=voucher.pk)
        if voucher.status not in ('draft', 'pending_approval'):
            raise ValidationError("لا يمكن تعديل سند مصروف مرحّل أو معكوس. يرجى استخدام العكس المحاسبي.")

        prev_vals = {'amount': str(voucher.amount), 'expense_type': voucher.expense_type.name, 'description': voucher.description}
        if expense_date is not None:
            if hasattr(expense_date, 'date'):
                expense_date = expense_date.date()
            FiscalPeriodService.assert_period_open(expense_date)
            voucher.expense_date = expense_date
        if expense_type is not None:
            voucher.expense_type = expense_type
            voucher.gl_account = getattr(expense_type, 'gl_account', None) or AccountingPostingService.get_account_by_code('6200')
        if amount is not None:
            amt = _q2(amount)
            if amt <= Decimal('0.00'):
                raise ValidationError("يجب أن تكون قيمة المصروف أكبر من صفر.")
            voucher.amount = amt
        if description is not None:
            if not description.strip():
                raise ValidationError("بيان المصروف مطلوب.")
            voucher.description = description.strip()
        if payment_mode is not None:
            if payment_mode != 'paid_vault':
                raise ValidationError(
                    "المصروفات المستحقة (غير المسددة من خزنة) معطلة مؤقتاً في هذا الإصدار لحين تفعيل دورة سدادها. يرجى اختيار مصروف مدفوع من خزنة."
                )
            voucher.payment_mode = payment_mode
        if payment_method is not None:
            if payment_method not in dict(ExpenseVoucher.PAYMENT_METHODS):
                raise ValidationError("طريقة الدفع المحددة غير صالحة.")
            voucher.payment_method = payment_method
        if voucher.payment_mode != 'paid_vault':
            raise ValidationError(
                "المصروفات المستحقة (غير المسددة من خزنة) معطلة مؤقتاً في هذا الإصدار لحين تفعيل دورة سدادها. يرجى اختيار مصروف مدفوع من خزنة."
            )
        target_vault = vault if vault is not None else voucher.vault
        if not target_vault:
            raise ValidationError("يجب اختيار الخزنة أو الحساب البنكي للمصروف المدفوع.")
        vault_locked = Vault.objects.select_for_update().get(pk=target_vault.pk)
        if not vault_locked.is_active:
            raise ValidationError("الخزنة المختارة غير مفعلة.")
        cls._validate_vault_balance(vault_locked, voucher.amount, user, allow_negative_vault_balance)
        voucher.vault = vault_locked
        if supplier is not None or 'supplier' in (request.POST if request else {}):
            voucher.supplier = supplier
        if brick is not None or 'brick' in (request.POST if request else {}):
            voucher.brick = brick
            if brick and getattr(brick, 'parent', None) and not area:
                voucher.area = brick.parent
        if area is not None or 'area' in (request.POST if request else {}):
            voucher.area = area or (voucher.brick.parent if voucher.brick and getattr(voucher.brick, 'parent', None) else None)
        if responsible_user is not None:
            voucher.responsible_user = responsible_user
        if reference_number is not None:
            voucher.reference_number = (reference_number or '')[:100]

        voucher.save()
        AuditLogService.log(
            action_type='EXPENSE_PENDING_APPROVAL',
            module='accounting',
            actor=user,
            record_id=voucher.pk,
            record_name=voucher.voucher_number,
            previous_values=prev_vals,
            new_values={'amount': str(voucher.amount), 'expense_type': voucher.expense_type.name},
            description=f"تعديل مسودة/طلب مصروف {voucher.voucher_number}",
            request=request,
        )
        return voucher

    @classmethod
    @transaction.atomic
    def cancel_pending_expense(cls, voucher: ExpenseVoucher, user, reason: str = '', request=None) -> ExpenseVoucher:
        """Cancels an unposted (draft / pending_approval) expense without deleting audit history."""
        voucher = ExpenseVoucher.objects.select_for_update().get(pk=voucher.pk)
        if voucher.status not in ('draft', 'pending_approval'):
            raise ValidationError("يمكن إلغاء المسودات والطلبات المعلقة فقط؛ للسندات المرحّلة استخدم العكس.")
        voucher.status = 'reversed'
        voucher.reversed_by = user
        voucher.reversed_at = timezone.now()
        voucher.reversal_reason = (reason or 'إلغاء قبل الاعتماد').strip()
        voucher.save(update_fields=['status', 'reversed_by', 'reversed_at', 'reversal_reason', 'updated_at'])
        AuditLogService.log(
            action_type='EXPENSE_REVERSED',
            module='accounting',
            actor=user,
            record_id=voucher.pk,
            record_name=voucher.voucher_number,
            reason=voucher.reversal_reason,
            new_values={'status': 'reversed'},
            description=f"إلغاء طلب مصروف غير مرحّل {voucher.voucher_number}",
            request=request,
        )
        return voucher

    @classmethod
    @transaction.atomic
    def approve_expense(
        cls,
        voucher: ExpenseVoucher,
        user,
        request=None,
        allow_negative_vault_balance: bool = False,
    ) -> ExpenseVoucher:
        voucher = ExpenseVoucher.objects.select_for_update().get(pk=voucher.pk)
        if voucher.status != 'pending_approval':
            raise ValidationError("هذا المصروف ليس بانتظار الاعتماد.")
        return cls._post_expense(
            voucher,
            user,
            request=request,
            allow_negative_vault_balance=allow_negative_vault_balance,
        )

    @classmethod
    @transaction.atomic
    def reverse_expense(cls, voucher: ExpenseVoucher, user, reason: str = '', request=None) -> ExpenseVoucher:
        voucher = ExpenseVoucher.objects.select_for_update().get(pk=voucher.pk)
        if voucher.status == 'reversed':
            raise ValidationError("سند المصروف معكوس بالفعل.")
        if voucher.status != 'posted':
            raise ValidationError("يمكن عكس سندات المصروفات المرحّلة فقط.")
        FiscalPeriodService.assert_period_open(timezone.localdate())

        if voucher.vault_transaction_id and voucher.vault_id:
            vault = Vault.objects.select_for_update().get(pk=voucher.vault_id)
            prev_bal = vault.current_balance
            vault.current_balance = _q2(prev_bal + voucher.amount)
            vault.save(update_fields=['current_balance'])
            rev_vtx = VaultTransaction.objects.create(
                vault=vault,
                transaction_type='inflow',
                previous_balance=prev_bal,
                amount=voucher.amount,
                running_balance=vault.current_balance,
                reference_type='expense_voucher_reversal',
                reference_id=voucher.pk,
                description=f"عكس سند مصروف {voucher.voucher_number}: {reason or 'إلغاء'}",
                created_by=user,
            )
            orig_vtx = voucher.vault_transaction
            orig_vtx.is_reversed = True
            orig_vtx.reversed_by = user
            orig_vtx.reversal_transaction = rev_vtx
            orig_vtx.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

        if voucher.journal_entry_id and voucher.journal_entry.status == 'posted':
            AccountingPostingService.reverse_journal_entry(
                voucher.journal_entry,
                user=user,
                reason=reason or f"عكس سند مصروف {voucher.voucher_number}",
                request=request,
            )

        voucher.status = 'reversed'
        voucher.reversed_by = user
        voucher.reversed_at = timezone.now()
        voucher.reversal_reason = reason
        voucher.save(update_fields=['status', 'reversed_by', 'reversed_at', 'reversal_reason', 'updated_at'])

        AuditLogService.log(
            action_type='EXPENSE_REVERSED',
            module='accounting',
            actor=user,
            record_id=voucher.pk,
            record_name=voucher.voucher_number,
            reason=reason,
            new_values={'status': 'reversed', 'amount': str(voucher.amount)},
            description=f"عكس سند مصروف {voucher.voucher_number} بقيمة {voucher.amount:,.2f} ج.م",
            request=request,
        )
        _emit_accounting_notification(
            'accounting.expense_reversed',
            voucher,
            user,
            title=f"عكس سند مصروف ({voucher.voucher_number})",
            body=f"تم عكس سند مصروف ({voucher.expense_type.name}) بقيمة {voucher.amount:,.2f} ج.م.",
        )
        return voucher


class RevenueService:
    @classmethod
    @transaction.atomic
    def create_revenue(
        cls,
        *,
        revenue_date: date,
        amount,
        description: str,
        vault: Vault,
        user,
        gl_account: Account = None,
        payment_method: str = 'cash',
        area=None,
        reference_number: str = '',
        request=None,
    ) -> RevenueVoucher:
        amount = _q2(amount)
        if amount <= Decimal('0.00'):
            raise ValidationError("يجب أن تكون قيمة الإيراد أكبر من صفر.")
        if not vault:
            raise ValidationError("يجب اختيار الخزنة أو البنك.")
        if hasattr(revenue_date, 'date'):
            revenue_date = revenue_date.date()

        FiscalPeriodService.assert_period_open(revenue_date)
        settings_obj = AccountingPostingService.get_settings()
        target_gl = gl_account or settings_obj.other_revenue_account or AccountingPostingService.get_account_by_code('4200')

        vault = Vault.objects.select_for_update().get(pk=vault.pk)
        if not vault.is_active:
            raise ValidationError("الخزنة المختارة غير مفعلة.")

        voucher_number = _next_doc_number(RevenueVoucher, 'voucher_number', f"REV-{revenue_date.year}-")
        voucher = RevenueVoucher.objects.create(
            voucher_number=voucher_number,
            revenue_date=revenue_date,
            gl_account=target_gl,
            amount=amount,
            description=description.strip(),
            payment_method=payment_method,
            vault=vault,
            area=area,
            reference_number=(reference_number or '')[:100],
            status='posted',
            created_by=user,
        )

        prev_bal = vault.current_balance
        vault.current_balance = _q2(prev_bal + amount)
        vault.save(update_fields=['current_balance'])
        vault_tx = VaultTransaction.objects.create(
            vault=vault,
            transaction_type='inflow',
            previous_balance=prev_bal,
            amount=amount,
            running_balance=vault.current_balance,
            reference_type='revenue_voucher',
            reference_id=voucher.pk,
            description=f"سند إيراد آخر {voucher.voucher_number}: {voucher.description[:120]}",
            created_by=user,
        )

        debit_account = AccountingPostingService.get_vault_gl_account(vault)
        je = AccountingPostingService.post_journal_entry(
            entry_date=revenue_date,
            description=f"سند إيراد آخر {voucher.voucher_number}: {voucher.description[:120]}",
            lines_data=[
                {'account': debit_account, 'debit': amount, 'credit': Decimal('0.00'), 'vault': vault, 'area': area},
                {'account': target_gl, 'debit': Decimal('0.00'), 'credit': amount, 'area': area},
            ],
            user=user,
            source_type='revenue_voucher',
            source_model='revenuevoucher',
            source_id=voucher.pk,
            source_event_key=f"revenue_voucher:post:{voucher.pk}",
            reference=voucher.voucher_number,
            allow_control_account=True,
            request=request,
        )
        voucher.vault_transaction = vault_tx
        voucher.journal_entry = je
        voucher.save(update_fields=['vault_transaction', 'journal_entry'])
        AuditLogService.log(
            action_type='JOURNAL_POSTED',
            module='accounting',
            actor=user,
            record_id=voucher.pk,
            record_name=voucher.voucher_number,
            new_values={'amount': str(voucher.amount), 'gl_account': voucher.gl_account.code, 'journal': je.entry_number},
            description=f"ترحيل سند إيراد آخر {voucher.voucher_number} بقيمة {voucher.amount:,.2f} ج.م",
            request=request,
        )
        return voucher

    @classmethod
    @transaction.atomic
    def reverse_revenue(cls, voucher: RevenueVoucher, user, reason: str = '', request=None) -> RevenueVoucher:
        voucher = RevenueVoucher.objects.select_for_update().get(pk=voucher.pk)
        if voucher.status != 'posted':
            raise ValidationError("يمكن عكس سندات الإيرادات المرحّلة فقط.")
        FiscalPeriodService.assert_period_open(timezone.localdate())

        vault = Vault.objects.select_for_update().get(pk=voucher.vault_id)
        if vault.current_balance < voucher.amount:
            raise ValidationError("رصيد الخزنة لا يكفي لعكس سند الإيراد.")
        prev_bal = vault.current_balance
        vault.current_balance = _q2(prev_bal - voucher.amount)
        vault.save(update_fields=['current_balance'])
        rev_vtx = VaultTransaction.objects.create(
            vault=vault,
            transaction_type='outflow',
            previous_balance=prev_bal,
            amount=voucher.amount,
            running_balance=vault.current_balance,
            reference_type='revenue_voucher_reversal',
            reference_id=voucher.pk,
            description=f"عكس سند إيراد {voucher.voucher_number}: {reason or 'إلغاء'}",
            created_by=user,
        )
        if voucher.vault_transaction_id:
            orig = voucher.vault_transaction
            orig.is_reversed = True
            orig.reversed_by = user
            orig.reversal_transaction = rev_vtx
            orig.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

        if voucher.journal_entry_id and voucher.journal_entry.status == 'posted':
            AccountingPostingService.reverse_journal_entry(voucher.journal_entry, user=user, reason=reason, request=request)

        voucher.status = 'reversed'
        voucher.reversed_by = user
        voucher.reversed_at = timezone.now()
        voucher.reversal_reason = reason
        voucher.save(update_fields=['status', 'reversed_by', 'reversed_at', 'reversal_reason', 'updated_at'])
        AuditLogService.log(
            action_type='JOURNAL_REVERSED',
            module='accounting',
            actor=user,
            record_id=voucher.pk,
            record_name=voucher.voucher_number,
            reason=reason,
            new_values={'status': 'reversed', 'amount': str(voucher.amount)},
            description=f"عكس سند إيراد آخر {voucher.voucher_number}",
            request=request,
        )
        return voucher


class VendorBillService:
    """
    Posts non-inventory supplier bills (toll manufacturing, packaging, printing plates, setup, freight)
    directly to treasury.VendorAccount (so supplier can be paid via VendorPayment) AND to the General Ledger.
    """

    @classmethod
    @transaction.atomic
    def create_bill(
        cls,
        *,
        supplier,
        expense_type,
        amount,
        bill_date: date,
        description: str,
        user,
        gl_account: Account = None,
        due_date: date = None,
        supplier_invoice_ref: str = '',
        request=None,
    ) -> VendorBill:
        amount = _q2(amount)
        if amount <= Decimal('0.00'):
            raise ValidationError("يجب أن تكون قيمة الفاتورة أكبر من صفر.")
        if not getattr(supplier, 'is_supplier', False):
            raise ValidationError("جهة الاتصال المختارة ليست مورداً.")
        if hasattr(bill_date, 'date'):
            bill_date = bill_date.date()

        FiscalPeriodService.assert_period_open(bill_date)
        settings_obj = AccountingPostingService.get_settings()
        target_gl = gl_account or getattr(expense_type, 'gl_account', None) or AccountingPostingService.get_account_by_code('5200')
        ap_account = settings_obj.ap_account or AccountingPostingService.get_account_by_code('2100')

        bill_number = _next_doc_number(VendorBill, 'bill_number', f"VB-{bill_date.year}-")
        bill = VendorBill.objects.create(
            bill_number=bill_number,
            supplier_invoice_ref=(supplier_invoice_ref or '')[:100],
            bill_date=bill_date,
            due_date=due_date or bill_date,
            supplier=supplier,
            expense_type=expense_type,
            gl_account=target_gl,
            amount=amount,
            description=description.strip(),
            status='posted',
            created_by=user,
        )

        # Update existing VendorAccount subledger atomically
        va = VendorAccount.get_or_create_for_supplier(supplier)
        va = VendorAccount.objects.select_for_update().get(pk=va.pk)
        va.current_balance = _q2(va.current_balance + amount)
        va.last_transaction_date = bill_date
        va.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

        vtx = VendorTransaction.objects.create(
            account=va,
            transaction_type='credit',
            reason='expense_bill',
            transaction_date=bill_date,
            due_date=bill.due_date,
            credit=amount,
            debit=Decimal('0.00'),
            running_balance=va.current_balance,
            description=f"فاتورة خدمات مورد {bill.bill_number}: {bill.description[:150]}",
            notes=bill.supplier_invoice_ref,
            created_by=user,
        )
        VendorInstallment.objects.create(
            transaction=vtx,
            total_amount=amount,
            closed_amount=Decimal('0.00'),
            open_amount=amount,
            due_date=bill.due_date,
            is_settled=False,
        )

        je = AccountingPostingService.post_journal_entry(
            entry_date=bill_date,
            description=f"فاتورة خدمات مورد {bill.bill_number} - {supplier.name}: {bill.description[:120]}",
            lines_data=[
                {'account': target_gl, 'debit': amount, 'credit': Decimal('0.00'), 'contact': supplier, 'description': bill.description[:200]},
                {'account': ap_account, 'debit': Decimal('0.00'), 'credit': amount, 'contact': supplier, 'description': f"استحقاق مورد {bill.bill_number}"},
            ],
            user=user,
            source_type='vendor_bill',
            source_model='vendorbill',
            source_id=bill.pk,
            source_event_key=f"vendor_bill:post:{bill.pk}",
            reference=bill.bill_number,
            allow_control_account=True,
            request=request,
        )

        bill.vendor_transaction = vtx
        bill.journal_entry = je
        bill.save(update_fields=['vendor_transaction', 'journal_entry'])

        AuditLogService.log(
            action_type='VENDOR_BILL_POSTED',
            module='accounting',
            actor=user,
            record_id=bill.pk,
            record_name=bill.bill_number,
            new_values={'supplier_id': supplier.pk, 'amount': str(amount), 'gl_account': target_gl.code, 'journal': je.entry_number},
            description=f"ترحيل فاتورة خدمات مورد {bill.bill_number} ({supplier.name}) بقيمة {amount:,.2f} ج.م",
            request=request,
        )
        _emit_accounting_notification(
            'accounting.vendor_bill_posted',
            bill,
            user,
            title=f"ترحيل فاتورة خدمات مورد ({bill.bill_number})",
            body=f"تم ترحيل فاتورة خدمات المورد ({supplier.name}) بقيمة {amount:,.2f} ج.م.",
        )
        return bill

    @classmethod
    @transaction.atomic
    def reverse_bill(cls, bill: VendorBill, user, reason: str = '', request=None) -> VendorBill:
        bill = VendorBill.objects.select_for_update().get(pk=bill.pk)
        if bill.status != 'posted':
            raise ValidationError("يمكن عكس فواتير خدمات الموردين المرحّلة فقط.")
        FiscalPeriodService.assert_period_open(timezone.localdate())

        if bill.vendor_transaction_id:
            if VendorInstallment.objects.filter(transaction=bill.vendor_transaction, closed_amount__gt=Decimal('0.00')).exists():
                raise ValidationError("لا يمكن عكس فاتورة مورد تم سداد جزء منها. يرجى عكس سندات الصرف أولاً.")
            va = VendorAccount.objects.select_for_update().get(pk=bill.vendor_transaction.account_id)
            va.current_balance = _q2(va.current_balance - bill.amount)
            va.last_transaction_date = timezone.localdate()
            va.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

            rev_vtx = VendorTransaction.objects.create(
                account=va,
                transaction_type='debit',
                reason='adjustment',
                transaction_date=timezone.localdate(),
                credit=Decimal('0.00'),
                debit=bill.amount,
                running_balance=va.current_balance,
                description=f"عكس فاتورة خدمات مورد {bill.bill_number}: {reason or 'إلغاء'}",
                created_by=user,
            )
            orig_vtx = bill.vendor_transaction
            orig_vtx.is_reversed = True
            orig_vtx.reversal_transaction = rev_vtx
            orig_vtx.save(update_fields=['is_reversed', 'reversal_transaction'])
            VendorInstallment.objects.filter(transaction=orig_vtx).update(open_amount=Decimal('0.00'), is_settled=True)

        if bill.journal_entry_id and bill.journal_entry.status == 'posted':
            AccountingPostingService.reverse_journal_entry(bill.journal_entry, user=user, reason=reason, request=request)

        bill.status = 'reversed'
        bill.reversed_by = user
        bill.reversed_at = timezone.now()
        bill.reversal_reason = reason
        bill.save(update_fields=['status', 'reversed_by', 'reversed_at', 'reversal_reason', 'updated_at'])

        AuditLogService.log(
            action_type='VENDOR_BILL_REVERSED',
            module='accounting',
            actor=user,
            record_id=bill.pk,
            record_name=bill.bill_number,
            reason=reason,
            new_values={'status': 'reversed'},
            description=f"عكس فاتورة خدمات مورد {bill.bill_number}",
            request=request,
        )
        return bill

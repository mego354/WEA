import calendar
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone

from accounts.permissions import can_user_access_object, has_perm_or_admin
from accounts.services import AuditLogService
from accounting.posting_service import AccountingPostingService, FiscalPeriodService
from hr.attendance_service import AttendanceService
from hr.models import (
    Employee,
    EmployeeAdjustment,
    EmployeeAdvance,
    EmployeeAdvanceInstallment,
    EmployeeIncentiveAward,
    EndOfServiceSettlement,
    HRSettings,
    LeaveRequest,
    PayrollDisbursement,
    PayrollEntry,
    PayrollRun,
)
from treasury.models import Vault, VaultTransaction

TWO_DP = Decimal('0.01')
VAULT_BALANCE_EXCEEDING_PERM = 'treasury:payments/allow_vault_balance_exceeding'


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _validate_hr_vault_balance(
    vault_locked: Vault,
    amount: Decimal,
    actor,
    allow_negative_vault_balance: bool,
    error_message: str,
) -> bool:
    """
    Checks vault balance under row lock. Exceeding balance is strictly rejected unless BOTH:
    - caller explicitly opts in via allow_negative_vault_balance=True, AND
    - actor holds the explicit Role Settings permission
      'treasury:payments/allow_vault_balance_exceeding' (no SuperAdmin auto-bypass).
    Returns True if this operation will exceed the current vault balance.
    """
    vault_balance_exceeded = vault_locked.current_balance < amount
    if vault_balance_exceeded:
        from accounts.permissions import has_explicit_role_permission
        if not (
            allow_negative_vault_balance
            and has_explicit_role_permission(actor, VAULT_BALANCE_EXCEEDING_PERM)
        ):
            raise ValidationError(error_message)
    return vault_balance_exceeded


def _vault_overdraft_audit_meta(prev_bal: Decimal, new_bal: Decimal, exceeded: bool) -> dict:
    if not exceeded:
        return {}
    return {
        'previous_vault_balance': str(_q2(prev_bal)),
        'new_vault_balance': str(_q2(new_bal)),
        'vault_balance_exceeded': True,
        'overdraft_amount': str(_q2(abs(new_bal))) if new_bal < Decimal('0.00') else '0.00',
        'override_permission_used': VAULT_BALANCE_EXCEEDING_PERM,
    }


def _next_seq_number(model_cls, field_name: str, prefix: str) -> str:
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


class EmployeeAdvanceService:
    @classmethod
    def _emit_advance_notification(cls, event_code: str, adv: EmployeeAdvance, actor, title: str, body: str):
        try:
            from notifications.services import NotificationService
            NotificationService.emit(
                event_code=event_code,
                target_obj=adv,
                actor=actor,
                title=title,
                body=body,
                dedupe_key=f"{event_code}:employeeadvance:{adv.pk}:{adv.status}",
            )
        except Exception:
            pass

    @classmethod
    def _build_installments(cls, adv: EmployeeAdvance):
        adv.installments.all().delete()
        yr, mo = adv.start_year, adv.start_month
        allocated = Decimal('0.00')
        inst_objs = []
        for idx in range(adv.installments_count):
            if idx == adv.installments_count - 1:
                inst_amt = _q2(adv.amount - allocated)
            else:
                inst_amt = adv.monthly_installment
                allocated += inst_amt
            inst_objs.append(
                EmployeeAdvanceInstallment(
                    advance=adv,
                    year=yr,
                    month=mo,
                    scheduled_amount=inst_amt,
                    paid_amount=Decimal('0.00'),
                    status='pending',
                )
            )
            mo += 1
            if mo > 12:
                mo = 1
                yr += 1
        EmployeeAdvanceInstallment.objects.bulk_create(inst_objs)

    @classmethod
    @transaction.atomic
    def create_advance(
        cls,
        *,
        employee: Employee,
        amount,
        installments_count: int = 1,
        start_year: int = None,
        start_month: int = None,
        advance_date: date = None,
        payout_mode: str = 'vault_disbursement',
        allow_limit_override: bool = False,
        reason: str = '',
        actor,
        request=None,
    ) -> EmployeeAdvance:
        amount = _q2(amount)
        if amount <= Decimal('0.00'):
            raise ValidationError("قيمة السلفة يجب أن تكون أكبر من صفر.")
        if installments_count < 1 or installments_count > 60:
            raise ValidationError("عدد الأقساط يجب أن يكون بين 1 و 60 شهراً.")
        if payout_mode not in ('vault_disbursement', 'payroll_only'):
            payout_mode = 'vault_disbursement'

        hr_cfg = HRSettings.get_settings()
        can_approve_now = bool(
            actor
            and has_perm_or_admin(actor, 'hr:advances/approve')
            and can_user_access_object(actor, employee, 'manage')
        )

        if not hr_cfg.allow_multiple_active_advances:
            has_open = EmployeeAdvance.objects.filter(
                employee=employee,
                status__in=('pending', 'approved', 'disbursed', 'partially_repaid'),
            ).exists()
            if has_open and not (allow_limit_override and can_approve_now):
                raise ValidationError("يوجد سلفة نشطة حالياً لهذا الموظف؛ تعدد السلف معطّل في إعدادات الموارد البشرية.")

        max_pct = _q2(getattr(hr_cfg, 'max_advance_percentage_of_salary', Decimal('100.00')))
        monthly_pkg = _q2((employee.basic_salary or Decimal('0.00')) + (employee.default_allowances or Decimal('0.00')))
        if max_pct > Decimal('0.00') and monthly_pkg > Decimal('0.00'):
            max_allowed = _q2(monthly_pkg * (max_pct / Decimal('100.00')))
            if amount > max_allowed and not (allow_limit_override and can_approve_now):
                raise ValidationError(
                    f"قيمة السلفة ({amount:,.2f} ج.م) تتجاوز الحد المسموح ({max_pct:.0f}% من الراتب الشهري = {max_allowed:,.2f} ج.م)."
                )

        adv_date = advance_date or timezone.localdate()
        s_year = start_year or adv_date.year
        s_month = start_month or adv_date.month
        monthly = _q2(amount / Decimal(installments_count))

        adv_num = _next_seq_number(EmployeeAdvance, 'advance_number', f"ADV-{adv_date.year}-")
        now = timezone.now()
        adv = EmployeeAdvance.objects.create(
            advance_number=adv_num,
            employee=employee,
            advance_date=adv_date,
            payout_mode=payout_mode,
            amount=amount,
            installments_count=installments_count,
            monthly_installment=monthly,
            start_year=s_year,
            start_month=s_month,
            repaid_amount=Decimal('0.00'),
            remaining_amount=amount,
            reason=(reason or '').strip(),
            status='approved' if can_approve_now else 'pending',
            approved_by=actor if can_approve_now else None,
            approved_at=now if can_approve_now else None,
            decision_notes='اعتماد تلقائي لصلاحية المنشئ' if can_approve_now else '',
            created_by=actor,
        )
        if can_approve_now and payout_mode == 'payroll_only':
            cls._build_installments(adv)

        AuditLogService.log(
            action_type='ADVANCE_REQUESTED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            new_values={
                'employee': employee.employee_code,
                'amount': str(amount),
                'installments': installments_count,
                'payout_mode': payout_mode,
                'status': adv.status,
            },
            description=f"طلب سلفة {adv.advance_number} للموظف {employee.full_name} بقيمة {amount:,.2f} ج.م",
            request=request,
        )
        if can_approve_now:
            cls._emit_advance_notification(
                'hr.advance_approved',
                adv,
                actor,
                title=f"تم اعتماد السلفة ({adv.advance_number})",
                body=f"تم اعتماد سلفة بقيمة {amount:,.2f} ج.م للموظف {employee.full_name} على {installments_count} قسط.",
            )
        else:
            cls._emit_advance_notification(
                'hr.advance_requested',
                adv,
                actor,
                title=f"طلب سلفة جديد ({adv.advance_number})",
                body=f"قدم {employee.full_name} طلب سلفة بقيمة {amount:,.2f} ج.م بانتظار الاعتماد.",
            )
        return adv

    @classmethod
    @transaction.atomic
    def approve_advance(cls, advance: EmployeeAdvance, *, actor, decision_notes: str = '', request=None) -> EmployeeAdvance:
        if not has_perm_or_admin(actor, 'hr:advances/approve'):
            raise ValidationError("ليس لديك صلاحية اعتماد طلبات السلف.")
        if not can_user_access_object(actor, advance, 'approve'):
            raise ValidationError("طلب السلفة خارج نطاق الصلاحيات الخاص بك.")
        adv = EmployeeAdvance.objects.select_for_update().select_related('employee').get(pk=advance.pk)
        if adv.status != 'pending':
            raise ValidationError("يمكن اعتماد طلبات السلف قيد المراجعة فقط.")
        adv.status = 'approved'
        adv.approved_by = actor
        adv.approved_at = timezone.now()
        adv.decision_notes = (decision_notes or '').strip()
        adv.save(update_fields=['status', 'approved_by', 'approved_at', 'decision_notes'])
        if adv.payout_mode == 'payroll_only':
            cls._build_installments(adv)
        AuditLogService.log(
            action_type='ADVANCE_APPROVED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            new_values={'status': 'approved', 'payout_mode': adv.payout_mode},
            description=f"اعتماد طلب سلفة {adv.advance_number} للموظف {adv.employee.full_name}",
            request=request,
        )
        cls._emit_advance_notification(
            'hr.advance_approved',
            adv,
            actor,
            title=f"تم اعتماد طلب السلفة ({adv.advance_number})",
            body=f"تم اعتماد طلب السلفة بقيمة {adv.amount:,.2f} ج.م.",
        )
        return adv

    @classmethod
    @transaction.atomic
    def reject_advance(cls, advance: EmployeeAdvance, *, actor, decision_notes: str = '', request=None) -> EmployeeAdvance:
        if not has_perm_or_admin(actor, 'hr:advances/approve'):
            raise ValidationError("ليس لديك صلاحية رفض طلبات السلف.")
        if not can_user_access_object(actor, advance, 'approve'):
            raise ValidationError("طلب السلفة خارج نطاق الصلاحيات الخاص بك.")
        adv = EmployeeAdvance.objects.select_for_update().select_related('employee').get(pk=advance.pk)
        if adv.status != 'pending':
            raise ValidationError("يمكن رفض طلبات السلف قيد المراجعة فقط.")
        adv.status = 'rejected'
        adv.rejected_by = actor
        adv.rejected_at = timezone.now()
        adv.decision_notes = (decision_notes or '').strip()
        adv.save(update_fields=['status', 'rejected_by', 'rejected_at', 'decision_notes'])
        AuditLogService.log(
            action_type='ADVANCE_REJECTED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            reason=adv.decision_notes,
            new_values={'status': 'rejected'},
            description=f"رفض طلب سلفة {adv.advance_number} للموظف {adv.employee.full_name}",
            request=request,
        )
        cls._emit_advance_notification(
            'hr.advance_rejected',
            adv,
            actor,
            title=f"تم رفض طلب السلفة ({adv.advance_number})",
            body=f"تم رفض طلب السلفة بقيمة {adv.amount:,.2f} ج.م. {adv.decision_notes}".strip(),
        )
        return adv

    @classmethod
    @transaction.atomic
    def cancel_advance(cls, advance: EmployeeAdvance, *, actor, reason: str = '', request=None) -> EmployeeAdvance:
        adv = EmployeeAdvance.objects.select_for_update().select_related('employee').get(pk=advance.pk)
        if adv.status not in ('pending', 'approved'):
            raise ValidationError("يمكن إلغاء السلف قبل الصرف النقدي أو الاستقطاع فقط.")
        if adv.repaid_amount > Decimal('0.00'):
            raise ValidationError("لا يمكن إلغاء سلفة تم سداد أو استقطاع جزء منها.")
        is_owner = bool(actor and (adv.created_by_id == actor.pk or adv.employee.user_id == actor.pk) and adv.status == 'pending')
        can_mgr = bool(actor and has_perm_or_admin(actor, 'hr:advances/approve') and can_user_access_object(actor, adv, 'manage'))
        if not can_mgr and not is_owner:
            raise ValidationError("غير مصرح لك بإلغاء طلب السلفة هذا.")
        adv.installments.all().delete()
        adv.status = 'cancelled'
        adv.cancelled_by = actor
        adv.cancelled_at = timezone.now()
        adv.decision_notes = (reason or 'إلغاء قبل الصرف').strip()
        adv.save(update_fields=['status', 'cancelled_by', 'cancelled_at', 'decision_notes'])
        # Auto-sync any draft payroll runs for this employee so stale advance deductions are cleared
        for dr in PayrollRun.objects.select_for_update().filter(status='draft', entries__employee=adv.employee).distinct():
            PayrollService.sync_draft_run(dr, actor=actor, request=request)
        AuditLogService.log(
            action_type='ADVANCE_CANCELLED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            reason=adv.decision_notes,
            new_values={'status': 'cancelled'},
            description=f"إلغاء سلفة {adv.advance_number}",
            request=request,
        )
        return adv

    @classmethod
    def can_edit_advance(cls, adv: EmployeeAdvance, actor) -> bool:
        """
        Determines whether `actor` may safely edit `adv`.
        - `pending`: editable by creator/employee (with `hr:advances/create`) or approver within manage scope.
        - `approved`: editable ONLY by an authorized approver within manage scope, and ONLY when:
          * `vault_disbursement`: not disbursed yet (no vault_transaction, no journal_entry, repaid_amount == 0).
          * `payroll_only`: repaid_amount == 0 and no installment is paid or linked to a non-draft PayrollRun.
        - All other statuses (`disbursed`, `partially_repaid`, `repaid`, `rejected`, `cancelled`) are immutable.
        """
        if not actor or not adv:
            return False
        can_mgr = bool(
            has_perm_or_admin(actor, 'hr:advances/approve')
            and can_user_access_object(actor, adv, 'manage')
        )
        if adv.status == 'pending':
            is_owner = bool(
                (adv.created_by_id == actor.pk or adv.employee.user_id == actor.pk)
                and has_perm_or_admin(actor, 'hr:advances/create')
            )
            return can_mgr or is_owner
        if adv.status == 'approved':
            if not can_mgr:
                return False
            if (adv.repaid_amount or Decimal('0.00')) > Decimal('0.00'):
                return False
            if adv.payout_mode == 'vault_disbursement':
                if adv.vault_transaction_id or adv.journal_entry_id or adv.disbursed_at:
                    return False
                return True
            if adv.payout_mode == 'payroll_only':
                has_locked = adv.installments.filter(
                    Q(status__in=('deducted', 'paid_cash'))
                    | Q(paid_amount__gt=Decimal('0.00'))
                    | (Q(payroll_entry__isnull=False) & ~Q(payroll_entry__payroll_run__status='draft'))
                ).exists()
                return not has_locked
        return False

    @classmethod
    @transaction.atomic
    def update_pending_advance(
        cls,
        advance: EmployeeAdvance,
        *,
        amount=None,
        installments_count: int = None,
        start_year: int = None,
        start_month: int = None,
        payout_mode: str = None,
        reason: str = None,
        allow_limit_override: bool = False,
        actor,
        request=None,
    ) -> EmployeeAdvance:
        adv = EmployeeAdvance.objects.select_for_update().select_related('employee').get(pk=advance.pk)
        if adv.status not in ('pending', 'approved'):
            raise ValidationError("لا يمكن تعديل السلفة بعد صرفها أو سدادها أو إغلاقها.")

        is_owner = bool(actor and (adv.created_by_id == actor.pk or adv.employee.user_id == actor.pk) and has_perm_or_admin(actor, 'hr:advances/create'))
        can_mgr = bool(actor and has_perm_or_admin(actor, 'hr:advances/approve') and can_user_access_object(actor, adv, 'manage'))

        if adv.status == 'pending':
            if not can_mgr and not is_owner:
                raise ValidationError("غير مصرح لك بتعديل طلب السلفة هذا.")
        else:  # adv.status == 'approved'
            if not can_mgr:
                raise ValidationError("تعديل السلفة المعتمدة يتطلب صلاحية اعتماد السلف ضمن نطاق إدارتك.")
            if (adv.repaid_amount or Decimal('0.00')) > Decimal('0.00'):
                raise ValidationError("لا يمكن تعديل سلفة تم سداد جزء منها أو كاملها.")
            if adv.payout_mode == 'vault_disbursement':
                if adv.vault_transaction_id or adv.journal_entry_id or adv.disbursed_at:
                    raise ValidationError("لا يمكن تعديل السلفة بعد صرفها من الخزنة.")
            else:
                has_locked = adv.installments.filter(
                    Q(status__in=('deducted', 'paid_cash'))
                    | Q(paid_amount__gt=Decimal('0.00'))
                    | (Q(payroll_entry__isnull=False) & ~Q(payroll_entry__payroll_run__status='draft'))
                ).exists()
                if has_locked:
                    raise ValidationError("لا يمكن تعديل السلفة لارتباط أقساطها بكشف مرتبات معتمد أو مدفوع.")

        prev_vals = {
            'amount': str(adv.amount),
            'installments_count': adv.installments_count,
            'start_year': adv.start_year,
            'start_month': adv.start_month,
            'payout_mode': adv.payout_mode,
            'reason': adv.reason,
            'status': adv.status,
        }
        old_periods = set(adv.installments.values_list('year', 'month'))

        new_amt = _q2(amount) if amount is not None else adv.amount
        if new_amt <= Decimal('0.00'):
            raise ValidationError("قيمة السلفة يجب أن تكون أكبر من صفر.")
        new_inst = int(installments_count) if installments_count is not None else adv.installments_count
        if new_inst < 1 or new_inst > 60:
            raise ValidationError("عدد الأقساط يجب أن يكون بين 1 و 60 شهراً.")
        new_mode = payout_mode if payout_mode in ('vault_disbursement', 'payroll_only') else adv.payout_mode
        new_year = int(start_year) if start_year is not None else adv.start_year
        new_month = int(start_month) if start_month is not None else adv.start_month
        if new_month < 1 or new_month > 12:
            raise ValidationError("شهر بدء الاستقطاع يجب أن يكون بين 1 و 12.")

        hr_cfg = HRSettings.get_settings()
        max_pct = _q2(getattr(hr_cfg, 'max_advance_percentage_of_salary', Decimal('100.00')))
        monthly_pkg = _q2((adv.employee.basic_salary or Decimal('0.00')) + (adv.employee.default_allowances or Decimal('0.00')))
        if max_pct > Decimal('0.00') and monthly_pkg > Decimal('0.00'):
            max_allowed = _q2(monthly_pkg * (max_pct / Decimal('100.00')))
            if new_amt > max_allowed and not (allow_limit_override and can_mgr):
                raise ValidationError(
                    f"قيمة السلفة ({new_amt:,.2f} ج.م) تتجاوز الحد المسموح ({max_pct:.0f}% من الراتب الشهري = {max_allowed:,.2f} ج.م)."
                )

        adv.amount = new_amt
        adv.installments_count = new_inst
        adv.monthly_installment = _q2(new_amt / Decimal(new_inst))
        adv.remaining_amount = new_amt
        adv.start_year = new_year
        adv.start_month = new_month
        adv.payout_mode = new_mode
        if reason is not None:
            adv.reason = (reason or '').strip()
        adv.save(update_fields=[
            'amount', 'installments_count', 'monthly_installment', 'remaining_amount',
            'start_year', 'start_month', 'payout_mode', 'reason',
        ])

        if adv.status == 'approved' and adv.payout_mode == 'payroll_only':
            cls._build_installments(adv)
        elif adv.installments.exists():
            if adv.status == 'approved' and adv.payout_mode == 'vault_disbursement':
                # Switched from payroll_only to undisbursed vault_disbursement: clear pre-built installments until disbursement
                adv.installments.all().delete()
            else:
                cls._build_installments(adv)

        new_periods = set(adv.installments.values_list('year', 'month'))
        affected_periods = old_periods | new_periods
        synced_runs = []
        if adv.status == 'approved' and affected_periods:
            period_q = Q()
            for yr, mo in affected_periods:
                period_q |= Q(year=yr, month=mo)
            draft_runs = list(
                PayrollRun.objects.select_for_update()
                .filter(status='draft', entries__employee=adv.employee)
                .filter(period_q)
                .distinct()
            )
            for dr in draft_runs:
                PayrollService.sync_draft_run(dr, actor=actor, request=request)
                synced_runs.append(dr.run_code)

        AuditLogService.log(
            action_type='ADVANCE_UPDATED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            previous_values=prev_vals,
            new_values={
                'amount': str(adv.amount),
                'installments_count': adv.installments_count,
                'start_year': adv.start_year,
                'start_month': adv.start_month,
                'payout_mode': adv.payout_mode,
                'reason': adv.reason,
                'status': adv.status,
                'synced_draft_runs': synced_runs,
            },
            description=f"تعديل السلفة {adv.advance_number} ({adv.get_status_display()}) للموظف {adv.employee.full_name}",
            request=request,
        )
        return adv

    update_advance = update_pending_advance

    @classmethod
    @transaction.atomic
    def reverse_advance_disbursement(
        cls,
        advance: EmployeeAdvance,
        *,
        actor,
        reason: str = '',
        reversal_date: date = None,
        request=None,
    ) -> EmployeeAdvance:
        """
        Decision E: Audited reversal of a disbursed vault advance ONLY when:
        - actor holds BOTH hr:advances/disburse AND hr:payroll/reverse within manage DataScope
        - repaid_amount == 0 and no installment has been deducted or paid
        - vault and GL transactions can be safely reversed atomically
        """
        if not (has_perm_or_admin(actor, 'hr:advances/disburse') and has_perm_or_admin(actor, 'hr:payroll/reverse')):
            raise ValidationError("عكس السلفة المصروفة يتطلب صلاحية صرف السلف وصلاحية عكس المرتبات.")
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError("يجب كتابة سبب عكس صرف السلفة.")

        adv = EmployeeAdvance.objects.select_for_update().select_related(
            'employee', 'vault', 'vault_transaction', 'journal_entry'
        ).get(pk=advance.pk)
        if not can_user_access_object(actor, adv, 'manage'):
            raise ValidationError("السلفة خارج نطاق الصلاحيات الخاص بك.")
        if adv.status != 'disbursed' or adv.payout_mode != 'vault_disbursement':
            raise ValidationError("يمكن عكس السلف المصروفة من الخزنة فقط قبل بدء أي سداد أو استقطاع.")
        if adv.repaid_amount > Decimal('0.00'):
            raise ValidationError("لا يمكن عكس سلفة تم سداد أو استقطاع جزء منها.")
        if adv.installments.filter(
            ~Q(status='pending') | Q(paid_amount__gt=Decimal('0.00')) | Q(payroll_entry__isnull=False)
        ).exists():
            raise ValidationError("لا يمكن عكس سلفة بها أقساط مستقطعة أو مرتبطة بكشف مرتبات.")
        if not adv.vault_id:
            raise ValidationError("لا توجد خزنة مرتبطة بهذه السلفة لعكس الحركة.")
        if adv.vault_transaction_id and adv.vault_transaction.is_reversed:
            raise ValidationError("تم عكس حركة الخزنة الخاصة بهذه السلفة بالفعل.")

        rev_date = reversal_date or timezone.localdate()
        FiscalPeriodService.assert_period_open(rev_date)

        vault = Vault.objects.select_for_update().get(pk=adv.vault_id)
        if not vault.is_active:
            raise ValidationError("الخزنة المرتبطة بالسلفة غير مفعلة.")

        prev_bal = vault.current_balance
        vault.current_balance = _q2(prev_bal + adv.amount)
        vault.save(update_fields=['current_balance'])
        rev_vtx = VaultTransaction.objects.create(
            vault=vault,
            transaction_type='inflow',
            previous_balance=prev_bal,
            amount=adv.amount,
            running_balance=vault.current_balance,
            reference_type='employee_advance_reversal',
            reference_id=adv.pk,
            description=f"عكس صرف سلفة {adv.advance_number} - {adv.employee.full_name}: {clean_reason}",
            created_by=actor,
        )
        if adv.vault_transaction_id:
            orig_vtx = adv.vault_transaction
            orig_vtx.is_reversed = True
            orig_vtx.reversed_by = actor
            orig_vtx.reversal_transaction = rev_vtx
            orig_vtx.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

        rev_je = None
        if adv.journal_entry_id and adv.journal_entry.status == 'posted':
            rev_je = AccountingPostingService.reverse_journal_entry(
                adv.journal_entry,
                user=actor,
                reason=clean_reason,
                reversal_date=rev_date,
                request=request,
            )

        adv.installments.all().delete()
        adv.status = 'cancelled'
        adv.remaining_amount = Decimal('0.00')
        adv.cancelled_by = actor
        adv.cancelled_at = timezone.now()
        adv.decision_notes = f"عكس صرف السلفة: {clean_reason}"
        adv.save(update_fields=['status', 'remaining_amount', 'cancelled_by', 'cancelled_at', 'decision_notes'])

        AuditLogService.log(
            action_type='ADVANCE_REVERSED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            previous_values={'status': 'disbursed', 'amount': str(adv.amount), 'vault': vault.name},
            new_values={
                'status': 'cancelled',
                'reversal_vault_tx_id': rev_vtx.pk,
                'reversal_journal': rev_je.entry_number if rev_je else None,
            },
            reason=clean_reason,
            description=f"عكس صرف سلفة {adv.advance_number} للموظف {adv.employee.full_name} بمبلغ {adv.amount:,.2f} ج.م",
            request=request,
        )
        cls._emit_advance_notification(
            'hr.advance_reversed',
            adv,
            actor,
            title=f"تم عكس صرف السلفة ({adv.advance_number})",
            body=f"تم عكس صرف سلفة بقيمة {adv.amount:,.2f} ج.م للموظف {adv.employee.full_name}.",
        )
        return adv

    @classmethod
    @transaction.atomic
    def approve_and_disburse(
        cls,
        advance: EmployeeAdvance,
        *,
        vault: Vault,
        actor,
        disburse_date: date = None,
        allow_negative_vault_balance: bool = False,
        request=None,
    ) -> EmployeeAdvance:
        adv = EmployeeAdvance.objects.select_for_update().select_related('employee').get(pk=advance.pk)
        if actor and not can_user_access_object(actor, adv, 'manage'):
            raise ValidationError("السلفة خارج نطاق الصلاحيات الخاص بك.")
        if adv.status not in ('pending', 'approved'):
            raise ValidationError("لا يمكن صرف هذه السلفة في حالتها الحالية.")
        if adv.payout_mode == 'payroll_only':
            raise ValidationError("هذه السلفة مخصصة للخصم من الراتب فقط ولا تُصرف نقداً من الخزنة.")
        if adv.installments.filter(Q(payroll_entry__isnull=False) | Q(paid_amount__gt=Decimal('0.00'))).exists():
            raise ValidationError("لا يمكن إعادة صرف سلفة بها أقساط مرتبطة بكشف مرتبات أو مسددة.")
        d_date = disburse_date or timezone.localdate()
        FiscalPeriodService.assert_period_open(d_date)

        vault = Vault.objects.select_for_update().get(pk=vault.pk)
        if not vault.is_active:
            raise ValidationError("الخزنة المختارة غير مفعلة.")
        vault_exceeded = _validate_hr_vault_balance(
            vault,
            adv.amount,
            actor,
            allow_negative_vault_balance,
            f"رصيد الخزنة ({vault.name}: {vault.current_balance:,.2f} ج.م) لا يكفي لصرف السلفة ({adv.amount:,.2f} ج.م).",
        )

        prev_bal = vault.current_balance
        vault.current_balance = _q2(prev_bal - adv.amount)
        vault.save(update_fields=['current_balance'])
        vtx = VaultTransaction.objects.create(
            vault=vault,
            transaction_type='outflow',
            previous_balance=prev_bal,
            amount=adv.amount,
            running_balance=vault.current_balance,
            reference_type='employee_advance',
            reference_id=adv.pk,
            description=f"صرف سلفة موظف {adv.advance_number} - {adv.employee.full_name}",
            created_by=actor,
        )
        if disburse_date and disburse_date != timezone.localdate():
            from datetime import datetime as _dt, time as _time
            anchored_dt = timezone.make_aware(_dt.combine(disburse_date, _time(12, 0)), timezone.get_current_timezone())
            VaultTransaction.objects.filter(pk=vtx.pk).update(created_at=anchored_dt)
            vtx.created_at = anchored_dt

        settings_obj = AccountingPostingService.get_settings()
        je = None
        if AccountingPostingService.should_auto_post_operational(d_date):
            adv_gl = settings_obj.employee_advances_account or AccountingPostingService.get_account_by_code('1400')
            vault_gl = AccountingPostingService.get_vault_gl_account(vault)
            je = AccountingPostingService.post_journal_entry(
                entry_date=d_date,
                description=f"صرف سلفة موظف {adv.advance_number} - {adv.employee.full_name}",
                lines_data=[
                    {'account': adv_gl, 'debit': adv.amount, 'credit': Decimal('0.00'), 'employee': adv.employee},
                    {'account': vault_gl, 'debit': Decimal('0.00'), 'credit': adv.amount, 'vault': vault},
                ],
                user=actor,
                source_type='employee_advance',
                source_model='employeeadvance',
                source_id=adv.pk,
                source_event_key=f"employee_advance:disburse:{adv.pk}",
                reference=adv.advance_number,
                allow_control_account=True,
                request=request,
            )

        # Build exact installment schedule summing precisely to adv.amount
        cls._build_installments(adv)

        adv.payout_mode = 'vault_disbursement'
        adv.vault = vault
        adv.vault_transaction = vtx
        adv.journal_entry = je
        if not adv.approved_by_id:
            adv.approved_by = actor
            adv.approved_at = timezone.now()
        now_ts = timezone.now()
        if disburse_date and disburse_date != timezone.localdate():
            from datetime import datetime as _dt, time as _time
            adv.disbursed_at = timezone.make_aware(_dt.combine(disburse_date, _time(12, 0)), timezone.get_current_timezone())
        else:
            adv.disbursed_at = now_ts
        adv.status = 'disbursed'
        adv.save(update_fields=['payout_mode', 'vault', 'vault_transaction', 'journal_entry', 'approved_by', 'approved_at', 'disbursed_at', 'status'])

        AuditLogService.log(
            action_type='ADVANCE_DISBURSED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            new_values={
                'vault': vault.name,
                'amount': str(adv.amount),
                'journal': je.entry_number if je else None,
                **_vault_overdraft_audit_meta(prev_bal, vault.current_balance, vault_exceeded),
            },
            description=(
                f"اعتماد وصرف سلفة {adv.advance_number} للموظف {adv.employee.full_name}"
                + (
                    f" [تجاوز رصيد الخزنة بصلاحية معتمدة — الرصيد من {prev_bal:,.2f} إلى {vault.current_balance:,.2f} ج.م]"
                    if vault_exceeded else ""
                )
            ),
            request=request,
        )
        cls._emit_advance_notification(
            'hr.advance_disbursed',
            adv,
            actor,
            title=f"تم صرف السلفة ({adv.advance_number})",
            body=f"تم صرف سلفة بقيمة {adv.amount:,.2f} ج.م للموظف {adv.employee.full_name} من ({vault.name}).",
        )
        return adv

    @classmethod
    @transaction.atomic
    def record_cash_repayment(
        cls,
        advance: EmployeeAdvance,
        *,
        vault: Vault,
        amount,
        actor,
        payment_date: date = None,
        notes: str = '',
        request=None,
    ) -> EmployeeAdvance:
        adv = EmployeeAdvance.objects.select_for_update().select_related('employee').get(pk=advance.pk)
        if actor and not can_user_access_object(actor, adv, 'manage'):
            raise ValidationError("السلفة خارج نطاق الصلاحيات الخاص بك.")
        if adv.payout_mode != 'vault_disbursement':
            raise ValidationError("سلف الخصم من المرتب فقط لا تقبل السداد النقدي بالخزنة؛ يتم تسويتها عبر كشف المرتبات فقط.")
        if adv.status not in ('disbursed', 'partially_repaid'):
            raise ValidationError("لا يمكن سداد سلفة غير مصروفة أو مسددة بالكامل.")
        amount = _q2(amount)
        if amount <= Decimal('0.00') or amount > adv.remaining_amount:
            raise ValidationError(f"قيمة السداد يجب أن تكون بين 0.01 و {adv.remaining_amount:,.2f} ج.م.")
        p_date = payment_date or timezone.localdate()
        FiscalPeriodService.assert_period_open(p_date)

        vault = Vault.objects.select_for_update().get(pk=vault.pk)
        if not vault.is_active:
            raise ValidationError("الخزنة المختارة غير مفعلة.")
        prev_bal = vault.current_balance
        vault.current_balance = _q2(prev_bal + amount)
        vault.save(update_fields=['current_balance'])
        repay_vtx = VaultTransaction.objects.create(
            vault=vault,
            transaction_type='inflow',
            previous_balance=prev_bal,
            amount=amount,
            running_balance=vault.current_balance,
            reference_type='employee_advance_repayment',
            reference_id=adv.pk,
            description=f"سداد نقدي لسلفة {adv.advance_number} - {adv.employee.full_name}",
            created_by=actor,
        )
        if payment_date and payment_date != timezone.localdate():
            from datetime import datetime as _dt, time as _time
            anchored_dt = timezone.make_aware(_dt.combine(payment_date, _time(12, 0)), timezone.get_current_timezone())
            VaultTransaction.objects.filter(pk=repay_vtx.pk).update(created_at=anchored_dt)
            repay_vtx.created_at = anchored_dt

        settings_obj = AccountingPostingService.get_settings()
        if AccountingPostingService.should_auto_post_operational(p_date):
            adv_gl = settings_obj.employee_advances_account or AccountingPostingService.get_account_by_code('1400')
            vault_gl = AccountingPostingService.get_vault_gl_account(vault)
            AccountingPostingService.post_journal_entry(
                entry_date=p_date,
                description=f"سداد نقدي سلفة {adv.advance_number} - {adv.employee.full_name}",
                lines_data=[
                    {'account': vault_gl, 'debit': amount, 'credit': Decimal('0.00'), 'vault': vault},
                    {'account': adv_gl, 'debit': Decimal('0.00'), 'credit': amount, 'employee': adv.employee},
                ],
                user=actor,
                source_type='employee_advance',
                source_model='employeeadvance',
                source_id=adv.pk,
                source_event_key=f"employee_advance:repay:{adv.pk}:{repay_vtx.pk}",
                reference=adv.advance_number,
                allow_control_account=True,
                request=request,
            )

        # Apply FIFO to pending installments
        rem_to_apply = amount
        for inst in adv.installments.select_for_update().filter(status='pending').order_by('year', 'month', 'id'):
            if rem_to_apply <= 0:
                break
            due = _q2(inst.scheduled_amount - inst.paid_amount)
            pay_here = min(due, rem_to_apply)
            inst.paid_amount = _q2(inst.paid_amount + pay_here)
            if inst.paid_amount >= inst.scheduled_amount:
                inst.status = 'paid_cash'
            inst.save(update_fields=['paid_amount', 'status'])
            rem_to_apply = _q2(rem_to_apply - pay_here)

        adv.repaid_amount = _q2(adv.repaid_amount + amount)
        adv.remaining_amount = _q2(adv.amount - adv.repaid_amount)
        adv.status = 'repaid' if adv.remaining_amount <= Decimal('0.00') else 'partially_repaid'
        adv.save(update_fields=['repaid_amount', 'remaining_amount', 'status'])

        AuditLogService.log(
            action_type='ADVANCE_REPAID',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            new_values={'cash_repayment': str(amount), 'remaining_amount': str(adv.remaining_amount), 'vault': vault.name},
            reason=notes,
            description=f"سداد نقدي لسلفة {adv.advance_number} للموظف {adv.employee.full_name} بمبلغ {amount:,.2f} ج.م",
            request=request,
        )
        cls._emit_advance_notification(
            'hr.advance_repaid',
            adv,
            actor,
            title=f"تم تسجيل سداد نقدي للسلفة ({adv.advance_number})",
            body=f"تم تحصيل سداد نقدي بمبلغ {amount:,.2f} ج.م لسلفة {adv.employee.full_name} في ({vault.name}). المتبقي: {adv.remaining_amount:,.2f} ج.م.",
        )
        return adv

    @classmethod
    @transaction.atomic
    def reverse_cash_repayment(
        cls,
        advance: EmployeeAdvance,
        *,
        vault_tx_id: int,
        actor,
        reason: str = '',
        reversal_date: date = None,
        allow_negative_vault_balance: bool = False,
        request=None,
    ) -> EmployeeAdvance:
        """Atomically reverse an erroneous cash repayment on a vault-disbursed advance."""
        if not (has_perm_or_admin(actor, 'hr:advances/disburse') and has_perm_or_admin(actor, 'hr:payroll/reverse')):
            raise ValidationError("عكس سداد السلفة يتطلب صلاحية صرف السلف وصلاحية عكس المرتبات.")
        adv = EmployeeAdvance.objects.select_for_update().select_related('employee').get(pk=advance.pk)
        if actor and not can_user_access_object(actor, adv, 'manage'):
            raise ValidationError("السلفة خارج نطاق الصلاحيات الخاص بك.")
        if adv.payout_mode != 'vault_disbursement':
            raise ValidationError("لا يوجد سداد نقدي لعكسه على سلف الخصم من المرتب فقط.")

        orig_tx = VaultTransaction.objects.select_for_update().select_related('vault').filter(
            pk=vault_tx_id,
            reference_type='employee_advance_repayment',
            reference_id=adv.pk,
            transaction_type='inflow',
            is_reversed=False,
        ).first()
        if not orig_tx:
            raise ValidationError("حركة السداد النقدي غير موجودة أو تم عكسها مسبقاً.")

        rev_date = reversal_date or timezone.localdate()
        FiscalPeriodService.assert_period_open(rev_date)
        amt = _q2(orig_tx.amount)

        vault = Vault.objects.select_for_update().get(pk=orig_tx.vault_id)
        _validate_hr_vault_balance(
            vault,
            amt,
            actor,
            allow_negative_vault_balance,
            f"رصيد الخزنة ({vault.name}: {vault.current_balance:,.2f} ج.م) لا يكفي لعكس حركة السداد ({amt:,.2f} ج.م).",
        )

        prev_bal = vault.current_balance
        vault.current_balance = _q2(prev_bal - amt)
        vault.save(update_fields=['current_balance'])
        rev_vtx = VaultTransaction.objects.create(
            vault=vault,
            transaction_type='outflow',
            previous_balance=prev_bal,
            amount=amt,
            running_balance=vault.current_balance,
            reference_type='employee_advance_repayment_reversal',
            reference_id=adv.pk,
            description=f"عكس سداد نقدي لسلفة {adv.advance_number} - {adv.employee.full_name} ({reason or 'تصحيح'})",
            created_by=actor,
        )
        orig_tx.is_reversed = True
        orig_tx.save(update_fields=['is_reversed'])

        from accounting.models import JournalEntry
        orig_je = JournalEntry.objects.filter(
            source_event_key=f"employee_advance:repay:{adv.pk}:{orig_tx.pk}",
            status='posted',
        ).first()
        if orig_je:
            AccountingPostingService.reverse_journal_entry(
                orig_je,
                user=actor,
                reason=reason or f"عكس سداد نقدي لسلفة {adv.advance_number}",
                reversal_date=rev_date,
                source_event_key=f"employee_advance:repay_reverse:{adv.pk}:{orig_tx.pk}",
                request=request,
            )

        # Roll back cash-repaid installments LIFO (never touching payroll-deducted installments)
        rem_rollback = amt
        for inst in adv.installments.select_for_update().filter(
            status__in=('paid_cash', 'pending'),
            paid_amount__gt=Decimal('0.00'),
            payroll_entry__isnull=True,
        ).order_by('-year', '-month', '-id'):
            if rem_rollback <= Decimal('0.00'):
                break
            take = min(_q2(inst.paid_amount), rem_rollback)
            inst.paid_amount = _q2(inst.paid_amount - take)
            if inst.paid_amount < inst.scheduled_amount:
                inst.status = 'pending'
            inst.save(update_fields=['paid_amount', 'status'])
            rem_rollback = _q2(rem_rollback - take)

        adv.repaid_amount = max(Decimal('0.00'), _q2(adv.repaid_amount - amt))
        adv.remaining_amount = _q2(adv.amount - adv.repaid_amount)
        adv.status = 'disbursed' if adv.repaid_amount == Decimal('0.00') else 'partially_repaid'
        adv.save(update_fields=['repaid_amount', 'remaining_amount', 'status'])

        AuditLogService.log(
            action_type='ADVANCE_REPAYMENT_REVERSED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            new_values={'reversed_tx_id': orig_tx.pk, 'reversal_vtx_id': rev_vtx.pk, 'amount': str(amt), 'remaining_amount': str(adv.remaining_amount)},
            reason=reason,
            description=f"عكس سداد نقدي لسلفة {adv.advance_number} بمبلغ {amt:,.2f} ج.م",
            request=request,
        )
        cls._emit_advance_notification(
            'hr.advance_reversed',
            adv,
            actor,
            title=f"تم عكس سداد نقدي للسلفة ({adv.advance_number})",
            body=f"تم عكس سداد نقدي بقيمة {amt:,.2f} ج.م لسلفة {adv.employee.full_name}.",
        )
        return adv


class PayrollService:
    @classmethod
    def _refresh_run_totals(cls, run: PayrollRun):
        agg = run.entries.aggregate(
            b=Sum('basic_salary'),
            g=Sum('gross_earnings'),
            d=Sum('total_deductions'),
            n=Sum('net_salary'),
            p=Sum('paid_amount'),
        )
        run.total_basic = agg['b'] or Decimal('0.00')
        run.total_gross = agg['g'] or Decimal('0.00')
        run.total_deductions = agg['d'] or Decimal('0.00')
        run.total_net = agg['n'] or Decimal('0.00')
        run.total_paid = agg['p'] or Decimal('0.00')
        run.save(update_fields=['total_basic', 'total_gross', 'total_deductions', 'total_net', 'total_paid', 'updated_at'])

    @classmethod
    @transaction.atomic
    def generate_payroll_run(cls, *, year: int, month: int, actor, notes: str = '', request=None) -> PayrollRun:
        if actor is not None and not (getattr(actor, 'is_superuser', False) or getattr(actor, 'is_super_admin', False)):
            from accounts.scope_service import ScopeResolutionService
            hr_m = ScopeResolutionService.get_user_scope(actor, 'hr', 'manage')
            acc_m = ScopeResolutionService.get_user_scope(actor, 'accounting', 'manage')
            if hr_m != 'all' and acc_m != 'all':
                raise ValidationError("يتطلب إنشاء كشف المرتبات الشهري صلاحية نطاق إدارة شامل (All) على الموارد البشرية أو المحاسبة.")
        if month < 1 or month > 12:
            raise ValidationError("الشهر غير صالح.")
        if PayrollRun.objects.select_for_update().filter(year=year, month=month).exclude(status='reversed').exists():
            raise ValidationError(f"يوجد كشف مرتبات مسجل بالفعل لشهر {year}-{month:02d}.")

        from hr.period_service import WorkingPeriodService
        period_info = WorkingPeriodService.get_period_bounds_for_new_run(year, month)
        p_start = period_info['period_start']
        p_end = period_info['period_end']
        fiscal_period = FiscalPeriodService.assert_period_open(p_end)
        combined_notes = (notes or '').strip()
        if period_info['is_transition'] and period_info['transition_note']:
            combined_notes = f"{combined_notes}\n{period_info['transition_note']}".strip()

        base_code = f"PAY-{year}-{month:02d}"
        run_code = base_code
        suffix = 1
        while PayrollRun.objects.filter(run_code=run_code).exists():
            suffix += 1
            run_code = f"{base_code}-R{suffix}"

        run = PayrollRun.objects.create(
            run_code=run_code,
            year=year,
            month=month,
            period_start=p_start,
            period_end=p_end,
            fiscal_period=fiscal_period,
            status='draft',
            notes=combined_notes,
            created_by=actor,
        )

        # Eligible employees: active/on_leave as of period_end (honoring EmployeeStatusHistory for historical months!)
        from hr.models import EmployeeSalaryHistory, EmployeeStatusHistory
        candidate_emps = list(
            Employee.objects.filter(hiring_date__lte=p_end).select_related('user').order_by('employee_code')
        )
        employees = []
        for emp in candidate_emps:
            if emp.employment_status in ('active', 'on_leave'):
                employees.append(emp)
            else:
                # Historical check: was this employee active/on_leave during [p_start, p_end] before terminating after p_start?
                last_hist = (
                    EmployeeStatusHistory.objects.filter(employee=emp, effective_date__lte=p_end)
                    .order_by('-effective_date', '-id')
                    .first()
                )
                if last_hist and last_hist.new_status in ('active', 'on_leave'):
                    employees.append(emp)
                elif last_hist and last_hist.new_status in ('resigned', 'dismissed') and last_hist.effective_date > p_start and last_hist.previous_status in ('active', 'on_leave'):
                    employees.append(emp)

        for emp in employees:
            # Resolve historical basic_salary & default_allowances as of period_end (fallback to live values)
            hist_sal = (
                EmployeeSalaryHistory.objects.filter(employee=emp, effective_date__lte=p_end)
                .order_by('-effective_date', '-id')
                .first()
            )
            eff_basic = _q2(hist_sal.new_basic_salary) if hist_sal else _q2(emp.basic_salary)
            eff_fixed_allowances = _q2(hist_sal.new_allowances) if hist_sal else _q2(emp.default_allowances)

            # Due advance installments: remaining (scheduled - paid) for current AND overdue prior months, capped at remaining_amount
            due_adv = cls._compute_due_advance_for_employee(emp, year, month)

            # Approved Penalties, Rewards & Allowances targeting this payroll month (unlinked)
            period_adjs = list(
                EmployeeAdjustment.objects.select_for_update().filter(
                    employee=emp,
                    status='approved',
                    payroll_entry__isnull=True,
                ).filter(
                    Q(target_payroll_year=year, target_payroll_month=month)
                    | Q(target_payroll_year__isnull=True, effective_date__gte=p_start, effective_date__lte=p_end)
                )
            )
            rewards_amt = sum((a.amount for a in period_adjs if a.adjustment_type == 'reward'), Decimal('0.00'))
            allowances_adj_amt = sum((a.amount for a in period_adjs if a.adjustment_type == 'allowance'), Decimal('0.00'))
            penalties_amt = sum((a.amount for a in period_adjs if a.adjustment_type == 'penalty'), Decimal('0.00'))

            # Confirmed Sales Target Incentives for this payroll month (unlinked)
            period_awards = list(
                EmployeeIncentiveAward.objects.select_for_update().filter(
                    employee=emp,
                    status='confirmed',
                    payroll_entry__isnull=True,
                    payroll_year=year,
                    payroll_month=month,
                )
            )
            incentives_amt = sum((aw.incentive_amount for aw in period_awards), Decimal('0.00'))

            # Attendance & unpaid leave transparent snapshot (strictly clipped & deduplicated per date)
            att_summary, unpaid_days, dedup_absent_days, unpaid_ded = cls._compute_attendance_and_unpaid_leave(
                emp, year, month, p_start, p_end, eff_basic
            )

            # Link rep custody vault if exists (does not auto-deduct without HR/Finance confirmation, shows live balance)
            custody_vault = None
            if emp.user_id:
                custody_vault = (
                    Vault.objects.filter(assigned_user_id=emp.user_id, is_rep_vault=True, is_active=True)
                    .order_by('-current_balance', 'id')
                    .first()
                )

            eff_role_id = emp.role_id or (emp.user.role_id if emp.user_id else None)
            entry = PayrollEntry(
                payroll_run=run,
                employee=emp,
                basic_salary=eff_basic,
                fixed_allowances_amount=eff_fixed_allowances,
                allowance_adjustments_amount=_q2(allowances_adj_amt),
                allowances=_q2(eff_fixed_allowances + allowances_adj_amt),
                overtime=Decimal('0.00'),
                rewards_amount=_q2(rewards_amt),
                target_incentives_amount=_q2(incentives_amt),
                manual_bonuses_amount=Decimal('0.00'),
                incentives_bonuses=_q2(rewards_amt + incentives_amt),
                mobile_deduction=emp.default_mobile_deduction,
                insurance_deduction=emp.default_insurance_deduction,
                penalties_amount=_q2(penalties_amt),
                absence_unpaid_deduction_amount=unpaid_ded,
                manual_deductions_amount=Decimal('0.00'),
                other_deductions=_q2(penalties_amt + unpaid_ded),
                collection_custody_deduction=Decimal('0.00'),
                advance_deduction=_q2(due_adv),
                payout_method=emp.payout_method,
                payout_reference=f"{emp.payout_bank_name} {emp.payout_account_ref}".strip(),
                custody_vault=custody_vault,
                branch_snapshot_id=emp.assigned_branch_id,
                role_snapshot_id=eff_role_id,
                unpaid_leave_days=unpaid_days,
                absent_days=dedup_absent_days,
                overtime_minutes=att_summary['total_overtime_minutes'],
            )
            entry.recalculate_totals()
            entry.save()

            if period_adjs:
                EmployeeAdjustment.objects.filter(pk__in=[a.pk for a in period_adjs]).update(payroll_entry=entry)
            if period_awards:
                EmployeeIncentiveAward.objects.filter(pk__in=[aw.pk for aw in period_awards]).update(payroll_entry=entry)

        cls._refresh_run_totals(run)
        AuditLogService.log(
            action_type='PAYROLL_DRAFT_GENERATED',
            module='hr',
            actor=actor,
            record_id=run.pk,
            record_name=run.run_code,
            new_values={
                'year': run.year,
                'month': run.month,
                'total_gross': str(run.total_gross),
                'total_deductions': str(run.total_deductions),
                'total_net': str(run.total_net),
            },
            description=f"إنشاء مسودة كشف مرتبات {run.run_code} ({run.year}-{run.month:02d})",
            request=request,
        )
        return run

    @classmethod
    def _compute_due_advance_for_employee(cls, emp: Employee, year: int, month: int) -> Decimal:
        """
        Compute remaining due advance installments for (year, month) PLUS any overdue
        unpaid prior-month installments, using (scheduled_amount - paid_amount) and strictly
        capped at each advance's live remaining_amount so partial cash repayments never over-deduct.
        """
        insts = list(
            EmployeeAdvanceInstallment.objects.select_related('advance').filter(
                advance__employee=emp,
                status='pending',
            )
            .filter(Q(year__lt=year) | Q(year=year, month__lte=month))
            .filter(
                Q(advance__payout_mode='vault_disbursement', advance__status__in=('disbursed', 'partially_repaid'))
                | Q(advance__payout_mode='payroll_only', advance__status__in=('approved', 'partially_repaid'))
            )
        )
        # Exclude prior-month installments that belong to another currently open DRAFT PayrollRun for this employee
        # (so two concurrent drafts don't double-count the earlier month's installment), while carrying forward
        # any truly overdue installments from skipped or already-finalized prior months!
        other_draft_periods = set(
            PayrollEntry.objects.filter(
                employee=emp,
                payroll_run__status='draft',
            )
            .exclude(payroll_run__year=year, payroll_run__month=month)
            .values_list('payroll_run__year', 'payroll_run__month')
        )
        by_adv = {}
        adv_cap = {}
        for inst in insts:
            if (inst.year, inst.month) != (year, month) and (inst.year, inst.month) in other_draft_periods:
                continue
            rem = max(Decimal('0.00'), _q2(inst.scheduled_amount - inst.paid_amount))
            if rem > Decimal('0.00'):
                by_adv[inst.advance_id] = by_adv.get(inst.advance_id, Decimal('0.00')) + rem
                adv_cap[inst.advance_id] = max(Decimal('0.00'), _q2(inst.advance.remaining_amount))
        total = Decimal('0.00')
        for aid, inst_sum in by_adv.items():
            total += min(inst_sum, adv_cap.get(aid, Decimal('0.00')))
        return _q2(total)

    @classmethod
    def _compute_attendance_and_unpaid_leave(cls, emp: Employee, year: int, month: int, p_start: date, p_end: date, basic_salary: Decimal):
        """
        Compute unpaid leave days (passing leave_type + employee so schedule & holiday policy is honored,
        including half-day leaves) and absent days deduplicated against ALL approved leaves (paid & unpaid)
        AND against approved automatic absence penalties when `auto_penalty_replace_base_absence_deduction=True`.
        """
        from datetime import timedelta as _td
        from hr.leave_service import LeaveService
        from hr.models import AttendanceRecord

        att_summary = AttendanceService.get_monthly_summary(emp, year, month, period_start=p_start, period_end=p_end)
        approved_lrs = list(
            LeaveRequest.objects.select_related('leave_type').filter(
                employee=emp,
                status='approved',
                start_date__lte=p_end,
                end_date__gte=p_start,
            )
        )
        unpaid_days = Decimal('0.0')
        approved_leave_date_set = set()
        for lr in approved_lrs:
            clipped_start = max(lr.start_date, p_start)
            clipped_end = min(lr.end_date, p_end)
            if clipped_end >= clipped_start:
                if not lr.leave_type.is_paid:
                    if getattr(lr, 'is_half_day', False) and lr.start_date == lr.end_date:
                        unpaid_days += Decimal('0.5')
                    else:
                        unpaid_days += LeaveService.calculate_working_days(
                            clipped_start, clipped_end, leave_type=lr.leave_type, employee=emp
                        )
                # Full-day approved leaves (paid OR unpaid) must never double-deduct an absent AttendanceRecord
                if not getattr(lr, 'is_half_day', False):
                    cur = clipped_start
                    while cur <= clipped_end:
                        approved_leave_date_set.add(cur)
                        cur += _td(days=1)

        # Deduplicate absent AttendanceRecord dates against approved leaves AND replaced auto-absence penalties
        hr_cfg = HRSettings.get_settings()
        replaced_absence_dates = set()
        if getattr(hr_cfg, 'auto_penalty_replace_base_absence_deduction', True):
            replaced_absence_dates = set(
                EmployeeAdjustment.objects.filter(
                    employee=emp,
                    is_auto_generated=True,
                    source_category='attendance_absence',
                    status__in=('approved', 'applied'),
                ).filter(
                    Q(target_payroll_year=year, target_payroll_month=month)
                    | Q(target_payroll_year__isnull=True, effective_date__gte=p_start, effective_date__lte=p_end)
                ).values_list('effective_date', flat=True)
            )

        if (approved_leave_date_set or replaced_absence_dates) and att_summary.get('absent_days', 0) > 0:
            absent_dates = set(
                AttendanceRecord.objects.filter(
                    employee=emp,
                    work_date__gte=p_start,
                    work_date__lte=p_end,
                    status='absent',
                ).values_list('work_date', flat=True)
            )
            dedup_absent_days = len(absent_dates - approved_leave_date_set - replaced_absence_dates)
        else:
            dedup_absent_days = int(att_summary.get('absent_days', 0) or 0)

        daily_rate = _q2(basic_salary / Decimal('30')) if basic_salary > 0 else Decimal('0.00')
        unpaid_ded = _q2(daily_rate * (unpaid_days + Decimal(dedup_absent_days)))
        return att_summary, unpaid_days, dedup_absent_days, unpaid_ded

    @classmethod
    @transaction.atomic
    def sync_draft_run(cls, run: PayrollRun, *, actor, request=None) -> PayrollRun:
        """Re-syncs Adjustments, confirmed Target Incentives, remaining Advance Installments, and Attendance/Unpaid Leaves into a DRAFT run while preserving manual overrides."""
        run = PayrollRun.objects.select_for_update().get(pk=run.pk)
        if run.status != 'draft':
            raise ValidationError("يمكن تحديث المسودة فقط قبل اعتماد كشف المرتبات.")

        for entry in run.entries.select_for_update().select_related('employee'):
            emp = entry.employee
            # Attach any newly approved unlinked adjustments targeting this month
            new_adjs = list(
                EmployeeAdjustment.objects.select_for_update().filter(
                    employee=emp,
                    status='approved',
                    payroll_entry__isnull=True,
                ).filter(
                    Q(target_payroll_year=run.year, target_payroll_month=run.month)
                    | Q(target_payroll_year__isnull=True, effective_date__gte=run.period_start, effective_date__lte=run.period_end)
                )
            )
            if new_adjs:
                EmployeeAdjustment.objects.filter(pk__in=[a.pk for a in new_adjs]).update(payroll_entry=entry)

            all_adjs = list(entry.adjustments.filter(status='approved'))
            entry.rewards_amount = _q2(sum((a.amount for a in all_adjs if a.adjustment_type == 'reward'), Decimal('0.00')))
            entry.allowance_adjustments_amount = _q2(sum((a.amount for a in all_adjs if a.adjustment_type == 'allowance'), Decimal('0.00')))
            entry.penalties_amount = _q2(sum((a.amount for a in all_adjs if a.adjustment_type == 'penalty'), Decimal('0.00')))

            # Attach any newly confirmed unlinked incentive awards for this month
            new_awards = list(
                EmployeeIncentiveAward.objects.select_for_update().filter(
                    employee=emp,
                    status='confirmed',
                    payroll_entry__isnull=True,
                    payroll_year=run.year,
                    payroll_month=run.month,
                )
            )
            if new_awards:
                EmployeeIncentiveAward.objects.filter(pk__in=[aw.pk for aw in new_awards]).update(payroll_entry=entry)

            all_awards = list(entry.incentive_awards.filter(status='confirmed'))
            entry.target_incentives_amount = _q2(sum((aw.incentive_amount for aw in all_awards), Decimal('0.00')))

            # Refresh attendance & unpaid leave deductions (deduplicated)
            _att_sum, unpaid_days, dedup_absent_days, unpaid_ded = cls._compute_attendance_and_unpaid_leave(
                emp, run.year, run.month, run.period_start, run.period_end, entry.basic_salary
            )
            entry.unpaid_leave_days = unpaid_days
            entry.absent_days = dedup_absent_days
            entry.absence_unpaid_deduction_amount = unpaid_ded

            # Refresh remaining due advance installments ONLY when HR has not manually overridden advance_deduction
            if not entry.manual_advance_override:
                entry.advance_deduction = cls._compute_due_advance_for_employee(emp, run.year, run.month)

            entry.allowances = _q2((entry.fixed_allowances_amount or Decimal('0.00')) + entry.allowance_adjustments_amount)
            entry.incentives_bonuses = _q2(entry.rewards_amount + entry.target_incentives_amount + entry.manual_bonuses_amount)
            entry.other_deductions = _q2(entry.penalties_amount + entry.absence_unpaid_deduction_amount + entry.manual_deductions_amount)
            entry.recalculate_totals()
            entry.save()

        cls._refresh_run_totals(run)
        AuditLogService.log(
            action_type='PAYROLL_DRAFT_SYNCED',
            module='hr',
            actor=actor,
            record_id=run.pk,
            record_name=run.run_code,
            new_values={'total_gross': str(run.total_gross), 'total_net': str(run.total_net)},
            description=f"مزامنة مسودة كشف المرتبات {run.run_code} مع أحدث البدلات والجزاءات والمكافآت والحوافز والسلف والحضور",
            request=request,
        )
        return run

    @classmethod
    @transaction.atomic
    def add_employee_to_draft_run(cls, run: PayrollRun, employee: Employee, *, actor, request=None) -> PayrollEntry:
        """Add an eligible employee into an existing DRAFT PayrollRun and sync their components."""
        run = PayrollRun.objects.select_for_update().get(pk=run.pk)
        if run.status != 'draft':
            raise ValidationError("لا يمكن إضافة موظف إلا لكشف مرتبات في حالة مسودة.")
        if PayrollEntry.objects.filter(payroll_run=run, employee=employee).exists():
            raise ValidationError(f"الموظف ({employee.full_name}) مدرج بالفعل في هذا الكشف.")
        from hr.models import EmployeeSalaryHistory
        hist_sal = (
            EmployeeSalaryHistory.objects.filter(employee=employee, effective_date__lte=run.period_end)
            .order_by('-effective_date', '-id')
            .first()
        )
        eff_basic = _q2(hist_sal.new_basic_salary) if hist_sal else _q2(employee.basic_salary)
        eff_fixed_allowances = _q2(hist_sal.new_allowances) if hist_sal else _q2(employee.default_allowances)
        custody_vault = None
        if employee.user_id:
            custody_vault = (
                Vault.objects.filter(assigned_user_id=employee.user_id, is_rep_vault=True, is_active=True)
                .order_by('-current_balance', 'id')
                .first()
            )
        eff_role_id = employee.role_id or (employee.user.role_id if employee.user_id else None)
        entry = PayrollEntry.objects.create(
            payroll_run=run,
            employee=employee,
            basic_salary=eff_basic,
            fixed_allowances_amount=eff_fixed_allowances,
            allowances=eff_fixed_allowances,
            mobile_deduction=employee.default_mobile_deduction,
            insurance_deduction=employee.default_insurance_deduction,
            payout_method=employee.payout_method,
            payout_reference=f"{employee.payout_bank_name} {employee.payout_account_ref}".strip(),
            custody_vault=custody_vault,
            branch_snapshot_id=employee.assigned_branch_id,
            role_snapshot_id=eff_role_id,
        )
        cls.sync_draft_run(run, actor=actor, request=request)
        entry.refresh_from_db()
        AuditLogService.log(
            action_type='PAYROLL_ENTRY_ADDED',
            module='hr',
            actor=actor,
            record_id=entry.pk,
            record_name=f"{run.run_code}-{employee.employee_code}",
            new_values={'employee': employee.employee_code, 'net_salary': str(entry.net_salary)},
            description=f"إضافة الموظف {employee.full_name} إلى مسودة كشف المرتبات {run.run_code}",
            request=request,
        )
        return entry

    @classmethod
    @transaction.atomic
    def update_payroll_entry(cls, entry: PayrollEntry, *, actor, request=None, **updates) -> PayrollEntry:
        entry = PayrollEntry.objects.select_for_update().select_related('payroll_run', 'employee').get(pk=entry.pk)
        if entry.payroll_run.status != 'draft':
            raise ValidationError("لا يمكن تعديل قسيمة راتب بعد اعتماد كشف المرتبات.")

        prev_snapshot = {
            'basic_salary': str(entry.basic_salary),
            'allowances': str(entry.allowances),
            'overtime': str(entry.overtime),
            'incentives_bonuses': str(entry.incentives_bonuses),
            'other_deductions': str(entry.other_deductions),
            'net_salary': str(entry.net_salary),
        }

        editable_decimal_fields = {
            'basic_salary', 'allowances', 'overtime', 'incentives_bonuses',
            'mobile_deduction', 'insurance_deduction', 'other_deductions',
            'collection_custody_deduction', 'advance_deduction',
        }
        for k, v in updates.items():
            if k in editable_decimal_fields:
                val = _q2(v)
                if val < 0:
                    raise ValidationError("لا يمكن إدخال قيم سالبة في مكونات الراتب.")
                setattr(entry, k, val)
            elif k in ('payout_method', 'payout_reference', 'notes'):
                setattr(entry, k, v)

        # Keep manual/fixed breakdown fields in sync so sync_draft_run() never overwrites manual edits
        if 'allowances' in updates:
            auto_allowances = _q2(entry.allowance_adjustments_amount or Decimal('0.00'))
            entry.fixed_allowances_amount = max(Decimal('0.00'), _q2(entry.allowances - auto_allowances))
        if 'incentives_bonuses' in updates:
            auto_bonuses = _q2((entry.rewards_amount or Decimal('0.00')) + (entry.target_incentives_amount or Decimal('0.00')))
            entry.manual_bonuses_amount = max(Decimal('0.00'), _q2(entry.incentives_bonuses - auto_bonuses))
        if 'other_deductions' in updates:
            auto_ded = _q2((entry.penalties_amount or Decimal('0.00')) + (entry.absence_unpaid_deduction_amount or Decimal('0.00')))
            entry.manual_deductions_amount = max(Decimal('0.00'), _q2(entry.other_deductions - auto_ded))
        if 'advance_deduction' in updates:
            entry.manual_advance_override = True

        entry.recalculate_totals()
        if entry.net_salary < 0:
            raise ValidationError(f"صافي راتب الموظف ({entry.employee.full_name}) لا يمكن أن يكون سالباً.")
        entry.save()
        cls._refresh_run_totals(entry.payroll_run)
        AuditLogService.log(
            action_type='PAYROLL_ENTRY_UPDATED',
            module='hr',
            actor=actor,
            record_id=entry.pk,
            record_name=f"{entry.payroll_run.run_code}-{entry.employee.employee_code}",
            previous_values=prev_snapshot,
            new_values={
                'basic_salary': str(entry.basic_salary),
                'allowances': str(entry.allowances),
                'overtime': str(entry.overtime),
                'incentives_bonuses': str(entry.incentives_bonuses),
                'other_deductions': str(entry.other_deductions),
                'net_salary': str(entry.net_salary),
            },
            description=f"تعديل مسودة قسيمة راتب {entry.employee.full_name} في الكشف {entry.payroll_run.run_code}",
            request=request,
        )
        return entry

    @classmethod
    @transaction.atomic
    def approve_payroll_run(
        cls,
        run: PayrollRun,
        *,
        actor,
        allow_negative_vault_balance: bool = False,
        request=None,
    ) -> PayrollRun:
        """
        Approved Q3 Gross-Accrual Accounting Treatment:
        - DR 6100 Salaries Expense = SUM(Gross H - Other Deductions K)
        - CR 6200 Mobile Recovery = SUM(Mobile I)
        - CR 2210 Insurance Payable = SUM(Insurance J)
        - CR 1130 Rep Collection Custody = SUM(Custody L)  [+ atomic VaultTransaction on rep's custody vault!]
        - CR 1400 Employee Advances = SUM(Advances M)      [+ atomic installment settlement!]
        - CR 2200 Salaries Payable = SUM(Net Salary O)
        Guarantees exact double-entry balance and zero double-counting.
        """
        run = PayrollRun.objects.select_for_update().get(pk=run.pk)
        if actor and not can_user_access_object(actor, run, 'manage'):
            raise ValidationError("كشف المرتبات خارج نطاق الصلاحيات الخاص بك.")
        if run.status not in ('draft', 'submitted'):
            raise ValidationError("يمكن اعتماد كشوف المرتبات في حالة المسودة أو المقدمة للاعتماد فقط.")

        FiscalPeriodService.assert_period_open(run.period_end)
        entries = list(run.entries.select_for_update().select_related('employee', 'employee__user', 'custody_vault'))
        if not entries:
            raise ValidationError("كشف المرتبات فارغ ولا يحتوي على موظفين.")

        tot_salary_expense = Decimal('0.00')
        tot_mobile = Decimal('0.00')
        tot_insurance = Decimal('0.00')
        tot_custody = Decimal('0.00')
        tot_advances = Decimal('0.00')
        tot_net = Decimal('0.00')

        for entry in entries:
            entry.recalculate_totals()
            if entry.net_salary < 0:
                raise ValidationError(f"صافي راتب {entry.employee.full_name} سالب ولا يمكن الاعتماد.")
            entry.save(update_fields=['gross_earnings', 'total_deductions', 'net_salary'])

            # 1. Rep Collection Custody Offset (Col L) -> atomic VaultTransaction on rep custody vault
            if entry.collection_custody_deduction > Decimal('0.00'):
                vault = entry.custody_vault
                if not vault and entry.employee.user_id:
                    vault = (
                        Vault.objects.filter(assigned_user_id=entry.employee.user_id, is_rep_vault=True, is_active=True)
                        .order_by('-current_balance', 'id')
                        .first()
                    )
                if not vault:
                    raise ValidationError(
                        f"الموظف {entry.employee.full_name} لديه خصم عهدة تحصيلات ({entry.collection_custody_deduction:,.2f}) بدون خزنة عهدة مرتبطة."
                    )
                vault = Vault.objects.select_for_update().get(pk=vault.pk)
                if not vault.is_active:
                    raise ValidationError(f"خزنة عهدة المندوب ({vault.name}) غير مفعلة.")
                _validate_hr_vault_balance(
                    vault,
                    entry.collection_custody_deduction,
                    actor,
                    allow_negative_vault_balance,
                    f"رصيد عهدة المندوب ({vault.name}: {vault.current_balance:,.2f}) أقل من خصم عهدة التحصيلات ({entry.collection_custody_deduction:,.2f}).",
                )
                prev_bal = vault.current_balance
                vault.current_balance = _q2(prev_bal - entry.collection_custody_deduction)
                vault.save(update_fields=['current_balance'])
                vtx = VaultTransaction.objects.create(
                    vault=vault,
                    transaction_type='outflow',
                    previous_balance=prev_bal,
                    amount=entry.collection_custody_deduction,
                    running_balance=vault.current_balance,
                    reference_type='payroll_custody_offset',
                    reference_id=entry.pk,
                    description=f"تسوية عهدة تحصيلات من راتب {run.run_code} - {entry.employee.full_name}",
                    created_by=actor,
                )
                entry.custody_vault = vault
                entry.custody_vault_transaction = vtx
                entry.save(update_fields=['custody_vault', 'custody_vault_transaction'])

            # 2. Employee Advance Deduction (Col M) -> settle open advances FIFO (both vault-disbursed & payroll-only)
            payroll_only_adv_ded = Decimal('0.00')
            if entry.advance_deduction > Decimal('0.00'):
                rem_ded = entry.advance_deduction
                open_advs = list(
                    EmployeeAdvance.objects.select_for_update()
                    .filter(employee=entry.employee)
                    .filter(
                        Q(payout_mode='vault_disbursement', status__in=('disbursed', 'partially_repaid'))
                        | Q(payout_mode='payroll_only', status__in=('approved', 'partially_repaid'))
                    )
                    .order_by('advance_date', 'id')
                )
                total_open_adv = sum((a.remaining_amount for a in open_advs), Decimal('0.00'))
                if rem_ded > total_open_adv:
                    raise ValidationError(
                        f"استقطاع السلف ({rem_ded:,.2f}) للموظف {entry.employee.full_name} يتجاوز رصيد السلف المفتوحة ({total_open_adv:,.2f})."
                    )
                for adv in open_advs:
                    if rem_ded <= 0:
                        break
                    apply_amt = min(adv.remaining_amount, rem_ded)
                    if adv.payout_mode == 'payroll_only':
                        payroll_only_adv_ded += apply_amt
                    # Mark installments FIFO
                    inst_rem = apply_amt
                    for inst in adv.installments.select_for_update().filter(status='pending').order_by('year', 'month', 'id'):
                        if inst_rem <= 0:
                            break
                        due = _q2(inst.scheduled_amount - inst.paid_amount)
                        pay_i = min(due, inst_rem)
                        inst.paid_amount = _q2(inst.paid_amount + pay_i)
                        inst.payroll_entry = entry
                        if inst.paid_amount >= inst.scheduled_amount:
                            inst.status = 'deducted'
                        inst.save(update_fields=['paid_amount', 'payroll_entry', 'status'])
                        inst_rem = _q2(inst_rem - pay_i)
                    adv.repaid_amount = _q2(adv.repaid_amount + apply_amt)
                    adv.remaining_amount = _q2(adv.amount - adv.repaid_amount)
                    adv.status = 'repaid' if adv.remaining_amount <= Decimal('0.00') else 'partially_repaid'
                    adv.save(update_fields=['repaid_amount', 'remaining_amount', 'status'])
                    rem_ded = _q2(rem_ded - apply_amt)

            # Lock linked Penalties/Rewards & Sales Target Incentives as 'applied'
            entry.adjustments.filter(status='approved').update(status='applied')
            entry.incentive_awards.filter(status='confirmed').update(status='applied')

            vault_adv_ded = _q2(entry.advance_deduction - payroll_only_adv_ded)
            tot_salary_expense += _q2(entry.gross_earnings - entry.other_deductions - payroll_only_adv_ded)
            tot_mobile += entry.mobile_deduction
            tot_insurance += entry.insurance_deduction
            tot_custody += entry.collection_custody_deduction
            tot_advances += vault_adv_ded
            tot_net += entry.net_salary

        # 3. Post balanced Q3 Gross Accrual Journal Entry
        if tot_salary_expense <= Decimal('0.00'):
            raise ValidationError("إجمالي مصروف المرتبات يجب أن يكون أكبر من صفر لاعتماد الكشف.")
        acc_cfg = AccountingPostingService.get_settings()
        lines_data = [
            {
                'account': acc_cfg.salaries_expense_account or '6100',
                'debit': tot_salary_expense,
                'credit': Decimal('0.00'),
                'description': f"مصروف مرتبات وحوافز {run.run_code}",
            },
        ]
        if tot_mobile > 0:
            lines_data.append({
                'account': acc_cfg.mobile_recovery_account or '6200',
                'debit': Decimal('0.00'),
                'credit': tot_mobile,
                'description': f"استرداد خطوط موبايل العاملين {run.run_code}",
            })
        if tot_insurance > 0:
            lines_data.append({
                'account': acc_cfg.insurance_payable_account or '2210',
                'debit': Decimal('0.00'),
                'credit': tot_insurance,
                'description': f"تأمينات طبية واجتماعية مستقطعة {run.run_code}",
            })
        if tot_custody > 0:
            lines_data.append({
                'account': acc_cfg.rep_custody_account or '1130',
                'debit': Decimal('0.00'),
                'credit': tot_custody,
                'description': f"تسوية عهدة تحصيلات مناديب {run.run_code}",
            })
        if tot_advances > 0:
            lines_data.append({
                'account': acc_cfg.employee_advances_account or '1400',
                'debit': Decimal('0.00'),
                'credit': tot_advances,
                'description': f"استقطاع سلف العاملين {run.run_code}",
            })
        if tot_net > 0:
            lines_data.append({
                'account': acc_cfg.salaries_payable_account or '2200',
                'debit': Decimal('0.00'),
                'credit': tot_net,
                'description': f"صافي مرتبات مستحقة الصرف {run.run_code}",
            })

        je = None
        if AccountingPostingService.should_auto_post_operational(run.period_end):
            je = AccountingPostingService.post_journal_entry(
                entry_date=run.period_end,
                description=f"استحقاق كشف المرتبات الشهري {run.run_code}",
                lines_data=lines_data,
                user=actor,
                source_type='payroll_accrual',
                source_model='payrollrun',
                source_id=run.pk,
                source_event_key=f"payroll_run:approve:{run.pk}",
                reference=run.run_code,
                allow_control_account=True,
                request=request,
            )

        run.accrual_journal_entry = je
        run.status = 'approved'
        run.approved_by = actor
        run.approved_at = timezone.now()
        run.save(update_fields=['accrual_journal_entry', 'status', 'approved_by', 'approved_at', 'updated_at'])
        cls._refresh_run_totals(run)

        AuditLogService.log(
            action_type='PAYROLL_APPROVED',
            module='hr',
            actor=actor,
            record_id=run.pk,
            record_name=run.run_code,
            new_values={'total_gross': str(run.total_gross), 'total_net': str(run.total_net), 'journal': je.entry_number if je else None},
            description=f"اعتماد وترحيل كشف المرتبات {run.run_code} بصافي {run.total_net:,.2f} ج.م",
            request=request,
        )
        try:
            from notifications.services import NotificationService
            NotificationService.emit(
                event_code='hr.payroll_approved',
                target_obj=run,
                actor=actor,
                title=f"اعتماد كشف المرتبات ({run.run_code})",
                body=f"تم اعتماد وترحيل كشف المرتبات {run.run_code} بإجمالي صافي {run.total_net:,.2f} ج.م.",
                dedupe_key=f"hr.payroll_approved:payrollrun:{run.pk}",
            )
        except Exception:
            pass
        return run

    @classmethod
    @transaction.atomic
    def disburse_entry(
        cls,
        entry: PayrollEntry,
        *,
        vault: Vault,
        amount,
        actor,
        payment_method: str = None,
        reference_number: str = '',
        payment_date: date = None,
        notes: str = '',
        allow_negative_vault_balance: bool = False,
        request=None,
    ) -> PayrollDisbursement:
        entry = PayrollEntry.objects.select_for_update().select_related('payroll_run', 'employee').get(pk=entry.pk)
        run = PayrollRun.objects.select_for_update().get(pk=entry.payroll_run_id)
        if actor and not (can_user_access_object(actor, run, 'manage') and can_user_access_object(actor, entry, 'manage')):
            raise ValidationError("قسيمة الراتب خارج نطاق الصلاحيات الخاص بك.")
        if run.status not in ('approved', 'partially_paid'):
            raise ValidationError("يجب اعتماد كشف المرتبات قبل الصرف.")

        amount = _q2(amount)
        if amount <= Decimal('0.00'):
            raise ValidationError("مبلغ الصرف يجب أن يكون أكبر من صفر.")
        if amount > entry.remaining_to_pay:
            raise ValidationError(
                f"مبلغ الصرف ({amount:,.2f}) يتجاوز المتبقي للموظف ({entry.remaining_to_pay:,.2f})."
            )

        p_date = payment_date or timezone.localdate()
        FiscalPeriodService.assert_period_open(p_date)

        vault = Vault.objects.select_for_update().get(pk=vault.pk)
        if not vault.is_active:
            raise ValidationError("الخزنة أو البنك المختار غير مفعل.")
        vault_exceeded = _validate_hr_vault_balance(
            vault,
            amount,
            actor,
            allow_negative_vault_balance,
            f"رصيد الخزنة ({vault.name}: {vault.current_balance:,.2f}) لا يكفي لصرف مبلغ ({amount:,.2f}).",
        )

        prev_bal = vault.current_balance
        vault.current_balance = _q2(prev_bal - amount)
        vault.save(update_fields=['current_balance'])
        vtx = VaultTransaction.objects.create(
            vault=vault,
            transaction_type='outflow',
            previous_balance=prev_bal,
            amount=amount,
            running_balance=vault.current_balance,
            reference_type='payroll_payment',
            reference_id=entry.pk,
            description=f"صرف راتب {run.run_code} - {entry.employee.full_name}",
            created_by=actor,
        )

        acc_cfg = AccountingPostingService.get_settings()
        sal_pay_gl = acc_cfg.salaries_payable_account or '2200'
        vault_gl = AccountingPostingService.get_vault_gl_account(vault)
        disb = PayrollDisbursement.objects.create(
            payroll_entry=entry,
            vault=vault,
            payment_date=p_date,
            amount=amount,
            payment_method=payment_method or entry.payout_method,
            reference_number=(reference_number or '')[:120],
            notes=notes,
            vault_transaction=vtx,
            created_by=actor,
        )
        je = None
        if AccountingPostingService.should_auto_post_operational(p_date):
            je = AccountingPostingService.post_journal_entry(
                entry_date=p_date,
                description=f"صرف راتب {run.run_code} - {entry.employee.full_name}",
                lines_data=[
                    {'account': sal_pay_gl, 'debit': amount, 'credit': Decimal('0.00'), 'employee': entry.employee},
                    {'account': vault_gl, 'debit': Decimal('0.00'), 'credit': amount, 'vault': vault},
                ],
                user=actor,
                source_type='payroll_payment',
                source_model='payrolldisbursement',
                source_id=disb.pk,
                source_event_key=f"payroll_disbursement:{disb.pk}",
                reference=run.run_code,
                allow_control_account=True,
                request=request,
            )
            disb.journal_entry = je
            disb.save(update_fields=['journal_entry'])

        entry.paid_amount = _q2(entry.paid_amount + amount)
        entry.payment_status = 'paid' if entry.paid_amount >= entry.net_salary else 'partial'
        entry.save(update_fields=['paid_amount', 'payment_status'])

        cls._refresh_run_totals(run)
        run.status = 'paid' if run.total_paid >= run.total_net else 'partially_paid'
        run.save(update_fields=['status', 'updated_at'])

        AuditLogService.log(
            action_type='PAYROLL_PAID',
            module='hr',
            actor=actor,
            record_id=disb.pk,
            record_name=f"{run.run_code} - {entry.employee.employee_code}",
            new_values={
                'amount': str(amount),
                'vault': vault.name,
                'journal': je.entry_number if je else None,
                **_vault_overdraft_audit_meta(prev_bal, vault.current_balance, vault_exceeded),
            },
            description=(
                f"صرف راتب {entry.employee.full_name} بمبلغ {amount:,.2f} ج.م من {vault.name}"
                + (
                    f" [تجاوز رصيد الخزنة بصلاحية معتمدة — الرصيد من {prev_bal:,.2f} إلى {vault.current_balance:,.2f} ج.م]"
                    if vault_exceeded else ""
                )
            ),
            request=request,
        )
        try:
            from notifications.services import NotificationService
            NotificationService.emit(
                event_code='hr.payroll_paid',
                target_obj=disb,
                actor=actor,
                title=f"تم صرف راتبك ({run.run_code})",
                body=f"تم صرف مبلغ {amount:,.2f} ج.م من مستحقاتك في كشف المرتبات {run.run_code}.",
                dedupe_key=f"hr.payroll_paid:payrolldisbursement:{disb.pk}",
            )
        except Exception:
            pass
        return disb

    @classmethod
    @transaction.atomic
    def reverse_disbursement(cls, disb: PayrollDisbursement, *, actor, reason: str = '', reversal_date: date = None, request=None) -> PayrollDisbursement:
        disb = PayrollDisbursement.objects.select_for_update().select_related('payroll_entry', 'payroll_entry__payroll_run', 'vault').get(pk=disb.pk)
        if actor and not (can_user_access_object(actor, disb.payroll_entry.payroll_run, 'manage') and can_user_access_object(actor, disb, 'manage')):
            raise ValidationError("سند صرف الراتب خارج نطاق الصلاحيات الخاص بك.")
        if disb.is_reversed:
            raise ValidationError("سند صرف الراتب معكوس بالفعل.")
        rev_date = reversal_date or max(timezone.localdate(), disb.payment_date)
        FiscalPeriodService.assert_period_open(rev_date)

        vault = Vault.objects.select_for_update().get(pk=disb.vault_id)
        prev_bal = vault.current_balance
        vault.current_balance = _q2(prev_bal + disb.amount)
        vault.save(update_fields=['current_balance'])
        rev_vtx = VaultTransaction.objects.create(
            vault=vault,
            transaction_type='inflow',
            previous_balance=prev_bal,
            amount=disb.amount,
            running_balance=vault.current_balance,
            reference_type='payroll_payment_reversal',
            reference_id=disb.pk,
            description=f"عكس صرف راتب {disb.payroll_entry.payroll_run.run_code} - {disb.payroll_entry.employee.full_name}: {reason}",
            created_by=actor,
        )
        if disb.vault_transaction_id:
            orig = disb.vault_transaction
            orig.is_reversed = True
            orig.reversed_by = actor
            orig.reversal_transaction = rev_vtx
            orig.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

        if disb.journal_entry_id and disb.journal_entry.status == 'posted':
            AccountingPostingService.reverse_journal_entry(
                disb.journal_entry, user=actor, reason=reason, reversal_date=rev_date, request=request
            )

        disb.is_reversed = True
        disb.reversed_by = actor
        disb.reversed_at = timezone.now()
        disb.reversal_reason = reason
        disb.save(update_fields=['is_reversed', 'reversed_by', 'reversed_at', 'reversal_reason'])

        entry = PayrollEntry.objects.select_for_update().get(pk=disb.payroll_entry_id)
        entry.paid_amount = max(Decimal('0.00'), _q2(entry.paid_amount - disb.amount))
        entry.payment_status = 'unpaid' if entry.paid_amount <= 0 else 'partial'
        entry.save(update_fields=['paid_amount', 'payment_status'])

        run = PayrollRun.objects.select_for_update().get(pk=entry.payroll_run_id)
        cls._refresh_run_totals(run)
        run.status = 'approved' if run.total_paid <= 0 else 'partially_paid'
        run.save(update_fields=['status', 'updated_at'])

        AuditLogService.log(
            action_type='PAYROLL_REVERSED',
            module='hr',
            actor=actor,
            record_id=disb.pk,
            record_name=f"{run.run_code} - {entry.employee.employee_code}",
            reason=reason,
            new_values={'reversed_disbursement_amount': str(disb.amount), 'vault': vault.name},
            description=f"عكس سند صرف راتب {entry.employee.full_name} بمبلغ {disb.amount:,.2f} ج.م",
            request=request,
        )
        try:
            from notifications.services import NotificationService
            NotificationService.emit(
                event_code='hr.disbursement_reversed',
                target_obj=disb,
                actor=actor,
                title=f"تم عكس سند صرف راتب ({run.run_code})",
                body=f"تم عكس سند صرف راتب الموظف {entry.employee.full_name} بمبلغ {disb.amount:,.2f} ج.م ({vault.name}).",
                dedupe_key=f"hr.disbursement_reversed:payrolldisbursement:{disb.pk}",
            )
        except Exception:
            pass
        return disb

    @classmethod
    @transaction.atomic
    def reverse_payroll_run(cls, run: PayrollRun, *, actor, reason: str = '', reversal_date: date = None, request=None) -> PayrollRun:
        run = PayrollRun.objects.select_for_update().get(pk=run.pk)
        if actor and not can_user_access_object(actor, run, 'manage'):
            raise ValidationError("كشف المرتبات خارج نطاق الصلاحيات الخاص بك.")
        if run.status == 'reversed':
            raise ValidationError("كشف المرتبات معكوس بالفعل.")
        if PayrollDisbursement.objects.filter(payroll_entry__payroll_run=run, is_reversed=False).exists():
            raise ValidationError("لا يمكن عكس كشف مرتبات به سندات صرف نشطة. يرجى عكس سندات الصرف أولاً.")
        rev_date = reversal_date or max(timezone.localdate(), run.period_end)
        FiscalPeriodService.assert_period_open(rev_date)

        for entry in run.entries.select_for_update().select_related('custody_vault', 'custody_vault_transaction', 'employee'):
            # Restore custody vault offset
            if entry.custody_vault_transaction_id and entry.custody_vault_id:
                vault = Vault.objects.select_for_update().get(pk=entry.custody_vault_id)
                prev_bal = vault.current_balance
                vault.current_balance = _q2(prev_bal + entry.collection_custody_deduction)
                vault.save(update_fields=['current_balance'])
                rev_vtx = VaultTransaction.objects.create(
                    vault=vault,
                    transaction_type='inflow',
                    previous_balance=prev_bal,
                    amount=entry.collection_custody_deduction,
                    running_balance=vault.current_balance,
                    reference_type='payroll_custody_offset_reversal',
                    reference_id=entry.pk,
                    description=f"عكس تسوية عهدة تحصيلات {run.run_code} - {entry.employee.full_name}",
                    created_by=actor,
                )
                orig = entry.custody_vault_transaction
                orig.is_reversed = True
                orig.reversed_by = actor
                orig.reversal_transaction = rev_vtx
                orig.save(update_fields=['is_reversed', 'reversed_by', 'reversal_transaction'])

            # Restore deducted advance installments (preserving any prior cash repayment portion)
            rem_entry_adv = _q2(entry.advance_deduction)
            for inst in entry.advance_installments.select_for_update().select_related('advance').order_by('-year', '-month', '-id'):
                if rem_entry_adv <= Decimal('0.00'):
                    inst.payroll_entry = None
                    inst.save(update_fields=['payroll_entry'])
                    continue
                adv = EmployeeAdvance.objects.select_for_update().get(pk=inst.advance_id)
                restored = min(inst.paid_amount, rem_entry_adv)
                rem_entry_adv = max(Decimal('0.00'), _q2(rem_entry_adv - restored))
                inst.paid_amount = max(Decimal('0.00'), _q2(inst.paid_amount - restored))
                inst.status = 'pending' if inst.paid_amount < inst.scheduled_amount else 'paid_cash'
                inst.payroll_entry = None
                inst.save(update_fields=['paid_amount', 'status', 'payroll_entry'])
                adv.repaid_amount = max(Decimal('0.00'), _q2(adv.repaid_amount - restored))
                adv.remaining_amount = _q2(adv.amount - adv.repaid_amount)
                if adv.repaid_amount <= 0:
                    adv.status = 'approved' if adv.payout_mode == 'payroll_only' else 'disbursed'
                else:
                    adv.status = 'partially_repaid'
                adv.save(update_fields=['repaid_amount', 'remaining_amount', 'status'])

            # Release linked adjustments & target incentive awards cleanly (both approved/confirmed draft links and applied)
            entry.adjustments.filter(status__in=('approved', 'applied')).update(status='approved', payroll_entry=None)
            entry.incentive_awards.filter(status__in=('confirmed', 'applied')).update(status='confirmed', payroll_entry=None)

        if run.accrual_journal_entry_id and run.accrual_journal_entry.status == 'posted':
            AccountingPostingService.reverse_journal_entry(
                run.accrual_journal_entry, user=actor, reason=reason, reversal_date=rev_date, request=request
            )

        run.status = 'reversed'
        run.reversed_by = actor
        run.reversed_at = timezone.now()
        run.reversal_reason = reason
        run.save(update_fields=['status', 'reversed_by', 'reversed_at', 'reversal_reason', 'updated_at'])

        AuditLogService.log(
            action_type='PAYROLL_REVERSED',
            module='hr',
            actor=actor,
            record_id=run.pk,
            record_name=run.run_code,
            reason=reason,
            new_values={'status': 'reversed'},
            description=f"عكس كشف المرتبات {run.run_code}",
            request=request,
        )
        try:
            from notifications.services import NotificationService
            NotificationService.emit(
                event_code='hr.payroll_reversed',
                target_obj=run,
                actor=actor,
                title=f"تم عكس كشف المرتبات ({run.run_code})",
                body=f"تم عكس كشف المرتبات {run.run_code} ({run.year}-{run.month:02d}). السبب: {reason or 'غير محدد'}.",
                dedupe_key=f"hr.payroll_reversed:payrollrun:{run.pk}",
            )
        except Exception:
            pass
        return run

    @classmethod
    @transaction.atomic
    def delete_draft_run(cls, run: PayrollRun, *, actor, reason: str = '', request=None) -> dict:
        if not has_perm_or_admin(actor, 'hr:payroll/prepare'):
            raise ValidationError("ليس لديك صلاحية حذف مسودة كشف المرتبات.")
        run = PayrollRun.objects.select_for_update().get(pk=run.pk)
        if not can_user_access_object(actor, run, 'manage'):
            raise ValidationError("كشف المرتبات خارج نطاق الصلاحيات الخاص بك.")
        if run.status != 'draft':
            raise ValidationError("يمكن حذف كشوف المرتبات في حالة المسودة فقط؛ استخدم خيار عكس الكشف للكشوف المعتمدة.")
        if run.accrual_journal_entry_id is not None:
            raise ValidationError("لا يمكن حذف كشف مرتبات مرتبط بقيد محاسبي.")
        if PayrollDisbursement.objects.filter(payroll_entry__payroll_run=run).exists():
            raise ValidationError("لا يمكن حذف كشف مرتبات يحتوي على سندات صرف.")

        entry_ids = list(run.entries.values_list('pk', flat=True))
        if entry_ids:
            EmployeeAdjustment.objects.filter(payroll_entry_id__in=entry_ids).update(payroll_entry=None)
            EmployeeIncentiveAward.objects.filter(payroll_entry_id__in=entry_ids).update(payroll_entry=None)

        snapshot = {
            'id': run.pk,
            'run_code': run.run_code,
            'year': run.year,
            'month': run.month,
            'entries_count': len(entry_ids),
            'total_gross': str(run.total_gross),
            'total_net': str(run.total_net),
        }
        run_pk = run.pk
        run_code = run.run_code
        run.delete()

        AuditLogService.log(
            action_type='PAYROLL_DRAFT_DELETED',
            module='hr',
            actor=actor,
            record_id=run_pk,
            record_name=run_code,
            previous_values=snapshot,
            reason=(reason or '').strip(),
            description=f"حذف مسودة كشف المرتبات {run_code} وفك ربط الحركات المرتبطة بها",
            request=request,
        )
        return snapshot

    @classmethod
    @transaction.atomic
    def update_draft_run_notes(cls, run: PayrollRun, *, notes: str, actor, request=None) -> PayrollRun:
        if not has_perm_or_admin(actor, 'hr:payroll/prepare'):
            raise ValidationError("ليس لديك صلاحية تعديل مسودة كشف المرتبات.")
        run = PayrollRun.objects.select_for_update().get(pk=run.pk)
        if not can_user_access_object(actor, run, 'manage'):
            raise ValidationError("كشف المرتبات خارج نطاق الصلاحيات الخاص بك.")
        if run.status != 'draft':
            raise ValidationError("يمكن تعديل ملاحظات الكشف في حالة المسودة فقط.")
        prev_notes = run.notes
        run.notes = (notes or '').strip()
        run.save(update_fields=['notes', 'updated_at'])
        AuditLogService.log(
            action_type='PAYROLL_DRAFT_SYNCED',
            module='hr',
            actor=actor,
            record_id=run.pk,
            record_name=run.run_code,
            previous_values={'notes': prev_notes},
            new_values={'notes': run.notes},
            description=f"تحديث ملاحظات مسودة كشف المرتبات {run.run_code}",
            request=request,
        )
        return run

    @classmethod
    @transaction.atomic
    def remove_draft_entry(cls, entry: PayrollEntry, *, actor, request=None) -> PayrollRun:
        if not has_perm_or_admin(actor, 'hr:payroll/prepare'):
            raise ValidationError("ليس لديك صلاحية تعديل مسودة كشف المرتبات.")
        entry = PayrollEntry.objects.select_for_update().select_related('payroll_run', 'employee').get(pk=entry.pk)
        run = PayrollRun.objects.select_for_update().get(pk=entry.payroll_run_id)
        if not (can_user_access_object(actor, run, 'manage') and can_user_access_object(actor, entry, 'manage')):
            raise ValidationError("قسيمة الراتب خارج نطاق الصلاحيات الخاص بك.")
        if run.status != 'draft':
            raise ValidationError("يمكن استبعاد موظف من كشف المرتبات في حالة المسودة فقط.")
        if entry.disbursements.exists():
            raise ValidationError("لا يمكن استبعاد قسيمة مرتبطة بسندات صرف.")

        emp_name = entry.employee.full_name
        emp_code = entry.employee.employee_code
        entry_pk = entry.pk
        entry.adjustments.update(payroll_entry=None)
        entry.incentive_awards.update(payroll_entry=None)
        entry.delete()
        cls._refresh_run_totals(run)

        AuditLogService.log(
            action_type='PAYROLL_ENTRY_UPDATED',
            module='hr',
            actor=actor,
            record_id=entry_pk,
            record_name=f"{run.run_code}-{emp_code}",
            previous_values={'employee': emp_code, 'removed_from_draft': True},
            description=f"استبعاد الموظف {emp_name} من مسودة كشف المرتبات {run.run_code}",
            request=request,
        )
        return run


class EndOfServiceService:
    @classmethod
    @transaction.atomic
    def create_and_pay_settlement(
        cls,
        *,
        employee: Employee,
        prorated_salary=Decimal('0.00'),
        leave_encashment=Decimal('0.00'),
        other_entitlements=Decimal('0.00'),
        advance_recovery=Decimal('0.00'),
        custody_recovery=Decimal('0.00'),
        allow_negative_vault_balance: bool = False,
        other_deductions=Decimal('0.00'),
        vault: Vault = None,
        settlement_date: date = None,
        notes: str = '',
        actor,
        request=None,
    ) -> EndOfServiceSettlement:
        s_date = settlement_date or timezone.localdate()
        FiscalPeriodService.assert_period_open(s_date)

        eos_num = _next_seq_number(EndOfServiceSettlement, 'settlement_number', f"EOS-{s_date.year}-")
        eos = EndOfServiceSettlement(
            settlement_number=eos_num,
            employee=employee,
            settlement_date=s_date,
            prorated_salary=_q2(prorated_salary),
            leave_encashment=_q2(leave_encashment),
            other_entitlements=_q2(other_entitlements),
            advance_recovery=_q2(advance_recovery),
            custody_recovery=_q2(custody_recovery),
            other_deductions=_q2(other_deductions),
            notes=notes,
            status='paid' if vault else 'approved',
            vault=vault,
            created_by=actor,
        )
        eos.recalculate_net()
        if eos.net_settlement < Decimal('0.00'):
            raise ValidationError("صافي تسوية نهاية الخدمة لا يمكن أن يكون سالباً (إجمالي الاستقطاعات يتجاوز المستحقات).")
        eos.save()

        gross_ent = _q2(eos.prorated_salary + eos.leave_encashment + eos.other_entitlements - eos.other_deductions)
        acc_cfg = AccountingPostingService.get_settings()
        lines_data = []
        if gross_ent > 0:
            lines_data.append({'account': acc_cfg.salaries_expense_account or '6100', 'debit': gross_ent, 'credit': Decimal('0.00'), 'employee': employee})
        if eos.advance_recovery > 0:
            open_advs = list(
                EmployeeAdvance.objects.select_for_update()
                .filter(employee=employee)
                .filter(
                    Q(payout_mode='vault_disbursement', status__in=('disbursed', 'partially_repaid'))
                    | Q(payout_mode='payroll_only', status__in=('approved', 'partially_repaid'))
                )
                .order_by('advance_date', 'id')
            )
            total_open_adv = sum((a.remaining_amount for a in open_advs), Decimal('0.00'))
            if eos.advance_recovery > total_open_adv:
                raise ValidationError(
                    f"قيمة استرداد السلف ({eos.advance_recovery:,.2f}) تتجاوز رصيد السلف المفتوحة ({total_open_adv:,.2f})."
                )
            rem_rec = eos.advance_recovery
            vault_adv_recovered = Decimal('0.00')
            for adv in open_advs:
                if rem_rec <= 0:
                    break
                apply_amt = min(adv.remaining_amount, rem_rec)
                inst_rem = apply_amt
                for inst in adv.installments.select_for_update().filter(status='pending').order_by('year', 'month', 'id'):
                    if inst_rem <= 0:
                        break
                    due = _q2(inst.scheduled_amount - inst.paid_amount)
                    pay_i = min(due, inst_rem)
                    inst.paid_amount = _q2(inst.paid_amount + pay_i)
                    if inst.paid_amount >= inst.scheduled_amount:
                        inst.status = 'paid_cash'
                    inst.save(update_fields=['paid_amount', 'status'])
                    inst_rem = _q2(inst_rem - pay_i)
                adv.repaid_amount = _q2(adv.repaid_amount + apply_amt)
                adv.remaining_amount = _q2(adv.amount - adv.repaid_amount)
                adv.status = 'repaid' if adv.remaining_amount <= Decimal('0.00') else 'partially_repaid'
                adv.save(update_fields=['repaid_amount', 'remaining_amount', 'status'])
                if adv.payout_mode == 'vault_disbursement':
                    vault_adv_recovered = _q2(vault_adv_recovered + apply_amt)
                rem_rec = _q2(rem_rec - apply_amt)
            if vault_adv_recovered > Decimal('0.00'):
                lines_data.append({'account': acc_cfg.employee_advances_account or '1400', 'debit': Decimal('0.00'), 'credit': vault_adv_recovered, 'employee': employee})
        if eos.custody_recovery > 0:
            rep_vault = None
            if employee.user_id:
                rep_vault = (
                    Vault.objects.select_for_update()
                    .filter(assigned_user_id=employee.user_id, is_rep_vault=True, is_active=True)
                    .order_by('-current_balance', 'id')
                    .first()
                )
            if not rep_vault:
                raise ValidationError("لا توجد خزنة عهدة مندوب مرتبطة بالموظف لتسوية عهدة التحصيلات في نهاية الخدمة.")
            _validate_hr_vault_balance(
                rep_vault,
                eos.custody_recovery,
                actor,
                allow_negative_vault_balance,
                f"رصيد عهدة المندوب ({rep_vault.current_balance:,.2f}) أقل من قيمة تسوية العهدة ({eos.custody_recovery:,.2f}).",
            )
            prev_c_bal = rep_vault.current_balance
            rep_vault.current_balance = _q2(prev_c_bal - eos.custody_recovery)
            rep_vault.save(update_fields=['current_balance'])
            VaultTransaction.objects.create(
                vault=rep_vault,
                transaction_type='outflow',
                previous_balance=prev_c_bal,
                amount=eos.custody_recovery,
                running_balance=rep_vault.current_balance,
                reference_type='eos_custody_offset',
                reference_id=eos.pk,
                description=f"تسوية عهدة تحصيلات في نهاية الخدمة {eos.settlement_number} - {employee.full_name}",
                created_by=actor,
            )
            lines_data.append({'account': acc_cfg.rep_custody_account or '1130', 'debit': Decimal('0.00'), 'credit': eos.custody_recovery, 'employee': employee, 'vault': rep_vault})

        if eos.net_settlement > 0:
            if vault:
                vault = Vault.objects.select_for_update().get(pk=vault.pk)
                if not vault.is_active:
                    raise ValidationError("الخزنة المختارة غير مفعلة.")
                _validate_hr_vault_balance(
                    vault,
                    eos.net_settlement,
                    actor,
                    allow_negative_vault_balance,
                    "رصيد الخزنة لا يكفي لصرف تسوية نهاية الخدمة.",
                )
                prev_bal = vault.current_balance
                vault.current_balance = _q2(prev_bal - eos.net_settlement)
                vault.save(update_fields=['current_balance'])
                vtx = VaultTransaction.objects.create(
                    vault=vault,
                    transaction_type='outflow',
                    previous_balance=prev_bal,
                    amount=eos.net_settlement,
                    running_balance=vault.current_balance,
                    reference_type='eos_settlement',
                    reference_id=eos.pk,
                    description=f"صرف تسوية نهاية خدمة {eos.settlement_number} - {employee.full_name}",
                    created_by=actor,
                )
                eos.vault_transaction = vtx
                lines_data.append({'account': AccountingPostingService.get_vault_gl_account(vault), 'debit': Decimal('0.00'), 'credit': eos.net_settlement, 'vault': vault})
            else:
                lines_data.append({'account': acc_cfg.salaries_payable_account or '2200', 'debit': Decimal('0.00'), 'credit': eos.net_settlement, 'employee': employee})

        if AccountingPostingService.should_auto_post_operational(s_date) and len(lines_data) >= 2:
            je = AccountingPostingService.post_journal_entry(
                entry_date=s_date,
                description=f"تسوية نهاية خدمة {eos.settlement_number} - {employee.full_name}",
                lines_data=lines_data,
                user=actor,
                source_type='eos_settlement',
                source_model='endofservicesettlement',
                source_id=eos.pk,
                source_event_key=f"eos_settlement:{eos.pk}",
                reference=eos.settlement_number,
                allow_control_account=True,
                request=request,
            )
            eos.journal_entry = je
        eos.save(update_fields=['vault_transaction', 'journal_entry'])

        AuditLogService.log(
            action_type='EOS_SETTLEMENT_POSTED',
            module='hr',
            actor=actor,
            record_id=eos.pk,
            record_name=eos.settlement_number,
            new_values={'net_settlement': str(eos.net_settlement)},
            description=f"تسوية نهاية خدمة {eos.settlement_number} للموظف {employee.full_name}",
            request=request,
        )
        return eos

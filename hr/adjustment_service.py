"""
Unified Penalties, Rewards & Allowances Service (`hr.EmployeeAdjustment`).
Supports atomic creation (with auto-approval when actor holds `hr:adjustments/approve`),
pending edits, approve/reject/cancel workflows, bulk approval, and payroll locking.
"""

from datetime import date
from master_data.formatting import get_currency_symbol as _curr
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Tuple

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from accounts.permissions import can_user_access_object, has_perm_or_admin
from accounts.services import AuditLogService
from hr.models import Employee, EmployeeAdjustment

TWO_DP = Decimal('0.01')


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _emit_adj_notification(event_code: str, adj: EmployeeAdjustment, actor, title: str, body: str):
    try:
        from notifications.services import NotificationService
        NotificationService.emit(
            event_code=event_code,
            target_obj=adj,
            actor=actor,
            title=title,
            body=body,
            dedupe_key=f"{event_code}:employeeadjustment:{adj.pk}:{adj.status}",
        )
    except Exception:
        pass


class AdjustmentService:
    @classmethod
    def _next_number(cls, year: int) -> str:
        prefix = f"ADJ-{year}-"
        last_val = (
            EmployeeAdjustment.objects.select_for_update()
            .filter(adjustment_number__startswith=prefix)
            .aggregate(m=Max('adjustment_number'))['m']
        )
        seq = 1
        if last_val:
            try:
                seq = int(last_val.split('-')[-1]) + 1
            except (ValueError, IndexError):
                seq = EmployeeAdjustment.objects.filter(adjustment_number__startswith=prefix).count() + 1
        return f"{prefix}{seq:04d}"

    @classmethod
    def _resolve_target_payroll_period(cls, eff_date: date, target_payroll_year=None, target_payroll_month=None):
        """
        Validate that the target payroll settlement period is NOT already finalized.
        If `eff_date` falls in a finalized payroll month, require an explicit open
        `(target_payroll_year, target_payroll_month)` so backdated adjustments are NEVER silently orphaned.
        """
        from hr.models import PayrollRun
        from hr.period_service import WorkingPeriodService

        ty = int(target_payroll_year) if target_payroll_year else None
        tm = int(target_payroll_month) if target_payroll_month else None
        if (ty is not None) != (tm is not None):
            raise ValidationError("يجب تحديد سنة وشهر كشف المرتب المستهدف معاً أو تركهما فارغين.")
        if tm is not None and not (1 <= tm <= 12):
            raise ValidationError("شهر كشف المرتب المستهدف غير صالح (1..12).")

        if ty is not None:
            eff_year, eff_month = ty, tm
            finalized = PayrollRun.objects.filter(
                year=eff_year,
                month=eff_month,
                status__in=('approved', 'partially_paid', 'paid'),
            ).first()
        else:
            eff_year, eff_month, _, _ = WorkingPeriodService.resolve_period_for_date(eff_date)
            finalized = PayrollRun.objects.filter(
                status__in=('approved', 'partially_paid', 'paid'),
            ).filter(
                Q(period_start__lte=eff_date, period_end__gte=eff_date)
                | Q(year=eff_year, month=eff_month)
            ).first()
        if finalized:
            if ty is None:
                raise ValidationError(
                    f"كشف مرتبات {eff_year}-{eff_month:02d} ({finalized.run_code}) معتمد/مصروف بالفعل. "
                    f"لإضافة حركة بأثر رجعي بتاريخ {eff_date}، يرجى تحديد شهر كشف مرتب مفتوح (تسوية بأثر رجعي) "
                    f"أو عكس كشف المرتب غير المصروف أولاً."
                )
            raise ValidationError(
                f"كشف المرتب المستهدف {eff_year}-{eff_month:02d} ({finalized.run_code}) معتمد/مصروف بالفعل. يرجى اختيار شهر مفتوح."
            )
        return ty, tm, eff_year, eff_month

    @classmethod
    def _sync_matching_draft_runs(cls, emp: Employee, eff_year: int, eff_month: int, actor, request=None):
        from hr.models import PayrollRun
        from hr.payroll_service import PayrollService
        synced = []
        for dr in PayrollRun.objects.select_for_update().filter(
            status='draft', year=eff_year, month=eff_month, entries__employee=emp
        ).distinct():
            PayrollService.sync_draft_run(dr, actor=actor, request=request)
            synced.append(dr.run_code)
        return synced

    @classmethod
    @transaction.atomic
    def create_adjustment(
        cls,
        *,
        employee: Employee,
        adjustment_type: str,
        amount,
        effective_date: date,
        reason: str,
        actor,
        target_payroll_year=None,
        target_payroll_month=None,
        request=None,
    ) -> EmployeeAdjustment:
        if adjustment_type not in ('penalty', 'reward', 'allowance'):
            raise ValidationError("نوع الحركة يجب أن يكون جزاء أو مكافأة أو بدل.")
        amt = _q2(amount)
        if amt <= Decimal('0.00'):
            raise ValidationError("المبلغ يجب أن يكون أكبر من صفر.")
        reason_clean = (reason or '').strip()
        if not reason_clean:
            raise ValidationError("يجب كتابة السبب أو البيان.")
        if not can_user_access_object(actor, employee, 'manage'):
            raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")

        eff_date = effective_date or timezone.localdate()
        ty, tm, settle_y, settle_m = cls._resolve_target_payroll_period(
            eff_date, target_payroll_year, target_payroll_month
        )
        auto_approve = bool(
            actor
            and has_perm_or_admin(actor, 'hr:adjustments/approve')
            and can_user_access_object(actor, employee, 'manage')
        )
        now = timezone.now()
        adj = EmployeeAdjustment.objects.create(
            adjustment_number=cls._next_number(eff_date.year),
            employee=employee,
            adjustment_type=adjustment_type,
            amount=amt,
            effective_date=eff_date,
            target_payroll_year=ty,
            target_payroll_month=tm,
            reason=reason_clean,
            status='approved' if auto_approve else 'pending',
            created_by=actor,
            approved_by=actor if auto_approve else None,
            approved_at=now if auto_approve else None,
            decision_notes='اعتماد تلقائي لصلاحية المنشئ' if auto_approve else '',
        )

        if auto_approve:
            cls._sync_matching_draft_runs(employee, settle_y, settle_m, actor=actor, request=request)

        AuditLogService.log(
            action_type='HR_ADJUSTMENT_CREATED',
            module='hr',
            actor=actor,
            record_id=adj.pk,
            record_name=adj.adjustment_number,
            new_values={
                'employee': employee.employee_code,
                'type': adjustment_type,
                'amount': str(amt),
                'effective_date': eff_date.isoformat(),
                'target_payroll_year': ty,
                'target_payroll_month': tm,
                'status': adj.status,
            },
            description=f"تسجيل {adj.get_adjustment_type_display()} ({adj.adjustment_number}) للموظف {employee.full_name} بقيمة {amt:,.2f} {_curr()}",
            request=request,
        )

        if auto_approve:
            _emit_adj_notification(
                'hr.adjustment_approved',
                adj,
                actor,
                title=f"تم اعتماد {adj.get_adjustment_type_display()} ({adj.adjustment_number})",
                body=f"تم تسجيل واعتماد {adj.get_adjustment_type_display()} بقيمة {amt:,.2f} {_curr()} بتاريخ {eff_date}. السبب: {reason_clean}",
            )
        else:
            _emit_adj_notification(
                'hr.adjustment_created',
                adj,
                actor,
                title=f"{adj.get_adjustment_type_display()} بانتظار الاعتماد ({adj.adjustment_number})",
                body=f"تم تسجيل {adj.get_adjustment_type_display()} للموظف {employee.full_name} بقيمة {amt:,.2f} {_curr()} بانتظار الاعتماد.",
            )
        return adj

    @classmethod
    def can_edit_adjustment(cls, adj: EmployeeAdjustment, actor) -> bool:
        """
        Determines whether `actor` may safely edit `adj`.
        - `pending`: editable by creator (with `hr:adjustments/create`) or approver within manage scope.
        - `approved`: editable ONLY by an authorized approver within manage scope, and ONLY when
          not linked to a non-draft PayrollRun.
        - `applied`, `rejected`, `cancelled` are immutable.
        """
        if not actor or not adj:
            return False
        if adj.status == 'applied' or adj.status in ('rejected', 'cancelled'):
            return False
        if adj.payroll_entry_id and adj.payroll_entry.payroll_run.status != 'draft':
            return False
        can_mgr = bool(
            has_perm_or_admin(actor, 'hr:adjustments/approve')
            and can_user_access_object(actor, adj, 'manage')
        )
        if adj.status == 'pending':
            can_creator = bool(
                has_perm_or_admin(actor, 'hr:adjustments/create')
                and can_user_access_object(actor, adj, 'manage')
            )
            return can_mgr or can_creator
        if adj.status == 'approved':
            return can_mgr
        return False

    @classmethod
    @transaction.atomic
    def update_adjustment(
        cls,
        adj: EmployeeAdjustment,
        *,
        adjustment_type: str = None,
        amount=None,
        effective_date: date = None,
        reason: str = None,
        actor,
        request=None,
    ) -> EmployeeAdjustment:
        adj = (
            EmployeeAdjustment.objects.select_for_update()
            .select_related('employee', 'payroll_entry__payroll_run')
            .get(pk=adj.pk)
        )
        if adj.status == 'applied' or (adj.payroll_entry_id and adj.payroll_entry.payroll_run.status != 'draft'):
            raise ValidationError("لا يمكن تعديل حركة مدرجة بالفعل في كشف مرتبات معتمد.")
        if adj.status not in ('pending', 'approved'):
            raise ValidationError("لا يمكن تعديل حركة ملغاة أو مرفوضة.")

        can_mgr = bool(
            actor
            and has_perm_or_admin(actor, 'hr:adjustments/approve')
            and can_user_access_object(actor, adj, 'manage')
        )
        if adj.status == 'pending':
            can_creator = bool(
                actor
                and has_perm_or_admin(actor, 'hr:adjustments/create')
                and can_user_access_object(actor, adj, 'manage')
            )
            if not can_mgr and not can_creator:
                raise ValidationError("غير مصرح لك بتعديل هذه الحركة.")
        else:  # approved
            if not can_mgr:
                raise ValidationError("تعديل الحركة المعتمدة يتطلب صلاحية اعتماد الجزاءات والمكافآت ضمن نطاق إدارتك.")

        prev_vals = {
            'type': adj.adjustment_type,
            'amount': str(adj.amount),
            'effective_date': adj.effective_date.isoformat(),
            'reason': adj.reason,
            'status': adj.status,
        }
        old_draft_run = (
            adj.payroll_entry.payroll_run
            if (adj.payroll_entry_id and adj.payroll_entry.payroll_run.status == 'draft')
            else None
        )

        if adjustment_type is not None:
            if adjustment_type not in ('penalty', 'reward', 'allowance'):
                raise ValidationError("نوع الحركة غير صالح.")
            adj.adjustment_type = adjustment_type
        if amount is not None:
            amt = _q2(amount)
            if amt <= Decimal('0.00'):
                raise ValidationError("المبلغ يجب أن يكون أكبر من صفر.")
            adj.amount = amt
        if effective_date is not None:
            adj.effective_date = effective_date
        if reason is not None:
            r_clean = reason.strip()
            if not r_clean:
                raise ValidationError("السبب مطلوب.")
            adj.reason = r_clean

        # Validate that the updated settlement period is not already finalized
        _, _, settle_y, settle_m = cls._resolve_target_payroll_period(
            adj.effective_date, adj.target_payroll_year, adj.target_payroll_month
        )

        # If target settlement moved away from the currently linked draft payroll run, unlink so old & new runs sync cleanly
        if old_draft_run is not None:
            still_same_run = (
                (adj.target_payroll_year == old_draft_run.year and adj.target_payroll_month == old_draft_run.month)
                if adj.target_payroll_year is not None
                else (old_draft_run.period_start <= adj.effective_date <= old_draft_run.period_end)
            )
            if not still_same_run:
                adj.payroll_entry = None

        adj.save()

        synced_runs = []
        if adj.status == 'approved':
            from hr.models import PayrollRun
            from hr.payroll_service import PayrollService

            draft_runs_map = {}
            if old_draft_run is not None:
                draft_runs_map[old_draft_run.pk] = old_draft_run
            new_matching_runs = list(
                PayrollRun.objects.select_for_update()
                .filter(status='draft', year=settle_y, month=settle_m, entries__employee=adj.employee)
                .distinct()
            )
            for dr in new_matching_runs:
                draft_runs_map[dr.pk] = dr
            for dr in draft_runs_map.values():
                PayrollService.sync_draft_run(dr, actor=actor, request=request)
                synced_runs.append(dr.run_code)

        AuditLogService.log(
            action_type='HR_ADJUSTMENT_UPDATED',
            module='hr',
            actor=actor,
            record_id=adj.pk,
            record_name=adj.adjustment_number,
            previous_values=prev_vals,
            new_values={
                'type': adj.adjustment_type,
                'amount': str(adj.amount),
                'effective_date': adj.effective_date.isoformat(),
                'reason': adj.reason,
                'status': adj.status,
                'synced_draft_runs': synced_runs,
            },
            description=f"تعديل {adj.get_adjustment_type_display()} ({adj.adjustment_number})",
            request=request,
        )
        return adj

    @classmethod
    @transaction.atomic
    def approve_adjustment(
        cls,
        adj: EmployeeAdjustment,
        *,
        actor,
        decision_notes: str = '',
        request=None,
    ) -> EmployeeAdjustment:
        if not has_perm_or_admin(actor, 'hr:adjustments/approve'):
            raise ValidationError("ليس لديك صلاحية اعتماد الجزاءات والمكافآت.")
        if not can_user_access_object(actor, adj, 'approve'):
            raise ValidationError("هذه الحركة خارج نطاق صلاحياتك.")
        adj = EmployeeAdjustment.objects.select_for_update().select_related('employee').get(pk=adj.pk)
        if adj.status != 'pending':
            raise ValidationError("يمكن اعتماد الحركات قيد المراجعة فقط.")

        adj.status = 'approved'
        adj.approved_by = actor
        adj.approved_at = timezone.now()
        adj.decision_notes = (decision_notes or '').strip()
        # Verify settlement period is not finalized before approving
        _, _, settle_y, settle_m = cls._resolve_target_payroll_period(
            adj.effective_date, adj.target_payroll_year, adj.target_payroll_month
        )
        adj.save(update_fields=['status', 'approved_by', 'approved_at', 'decision_notes', 'updated_at'])

        # Auto-sync any existing draft PayrollRun for the settlement period
        cls._sync_matching_draft_runs(adj.employee, settle_y, settle_m, actor=actor, request=request)

        AuditLogService.log(
            action_type='HR_ADJUSTMENT_APPROVED',
            module='hr',
            actor=actor,
            record_id=adj.pk,
            record_name=adj.adjustment_number,
            new_values={'status': 'approved'},
            description=f"اعتماد {adj.get_adjustment_type_display()} ({adj.adjustment_number}) للموظف {adj.employee.full_name}",
            request=request,
        )
        _emit_adj_notification(
            'hr.adjustment_approved',
            adj,
            actor,
            title=f"تم اعتماد {adj.get_adjustment_type_display()} ({adj.adjustment_number})",
            body=f"تم اعتماد {adj.get_adjustment_type_display()} بقيمة {adj.amount:,.2f} {_curr()} لإدراجه في كشف المرتبات.",
        )
        return adj

    @classmethod
    @transaction.atomic
    def reject_adjustment(
        cls,
        adj: EmployeeAdjustment,
        *,
        actor,
        decision_notes: str = '',
        request=None,
    ) -> EmployeeAdjustment:
        if not has_perm_or_admin(actor, 'hr:adjustments/approve'):
            raise ValidationError("ليس لديك صلاحية رفض الجزاءات والمكافآت.")
        if not can_user_access_object(actor, adj, 'approve'):
            raise ValidationError("هذه الحركة خارج نطاق صلاحياتك.")
        adj = EmployeeAdjustment.objects.select_for_update().select_related('employee').get(pk=adj.pk)
        if adj.status != 'pending':
            raise ValidationError("يمكن رفض الحركات قيد المراجعة فقط.")

        adj.status = 'rejected'
        adj.approved_by = actor
        adj.approved_at = timezone.now()
        adj.decision_notes = (decision_notes or '').strip()
        if adj.source_event_key:
            snap = dict(adj.rule_snapshot or {})
            snap.setdefault('original_source_event_key', adj.source_event_key)
            adj.rule_snapshot = snap
            adj.source_event_key = None
        adj.save(update_fields=['status', 'approved_by', 'approved_at', 'decision_notes', 'source_event_key', 'rule_snapshot', 'updated_at'])

        AuditLogService.log(
            action_type='HR_ADJUSTMENT_REJECTED',
            module='hr',
            actor=actor,
            record_id=adj.pk,
            record_name=adj.adjustment_number,
            reason=adj.decision_notes,
            new_values={'status': 'rejected'},
            description=f"رفض {adj.get_adjustment_type_display()} ({adj.adjustment_number})",
            request=request,
        )
        _emit_adj_notification(
            'hr.adjustment_rejected',
            adj,
            actor,
            title=f"تم رفض {adj.get_adjustment_type_display()} ({adj.adjustment_number})",
            body=f"تم رفض {adj.get_adjustment_type_display()} بقيمة {adj.amount:,.2f} {_curr()}. {adj.decision_notes}",
        )
        return adj

    @classmethod
    @transaction.atomic
    def delete_unapplied_adjustment(cls, adj: EmployeeAdjustment, *, actor, request=None) -> str:
        """Hard-delete an unlinked pending/rejected/cancelled adjustment safely."""
        adj = EmployeeAdjustment.objects.select_for_update().select_related('employee').get(pk=adj.pk)
        if adj.status in ('approved', 'applied') or adj.payroll_entry_id:
            raise ValidationError("لا يمكن حذف حركة معتمدة أو مدرجة في كشف مرتبات؛ يجب إلغاؤها أولاً إذا لم تُعتمد في كشف.")
        can_mgr = bool(
            actor
            and has_perm_or_admin(actor, 'hr:adjustments/approve')
            and can_user_access_object(actor, adj, 'manage')
        )
        is_owner_pending = bool(actor and adj.status == 'pending' and adj.created_by_id == actor.pk and has_perm_or_admin(actor, 'hr:adjustments/create'))
        if not (can_mgr or is_owner_pending):
            raise ValidationError("ليس لديك صلاحية حذف هذه الحركة.")
        num = adj.adjustment_number
        AuditLogService.log(
            action_type='HR_ADJUSTMENT_DELETED',
            module='hr',
            actor=actor,
            record_id=adj.pk,
            record_name=num,
            previous_values={'employee': adj.employee.employee_code, 'type': adj.adjustment_type, 'amount': str(adj.amount), 'status': adj.status},
            description=f"حذف حركة راتب غير مطبقة ({num})",
            request=request,
        )
        adj.delete()
        return num

    @classmethod
    @transaction.atomic
    def cancel_adjustment(
        cls,
        adj: EmployeeAdjustment,
        *,
        actor,
        reason: str = '',
        request=None,
    ) -> EmployeeAdjustment:
        adj = EmployeeAdjustment.objects.select_for_update().select_related('employee', 'payroll_entry__payroll_run').get(pk=adj.pk)
        if adj.status == 'applied' or (adj.payroll_entry_id and adj.payroll_entry.payroll_run.status != 'draft'):
            raise ValidationError("لا يمكن إلغاء حركة مدرجة بالفعل في كشف مرتبات معتمد.")
        if adj.status in ('cancelled', 'rejected'):
            raise ValidationError("الحركة ملغاة أو مرفوضة بالفعل.")

        is_owner_creator = bool(actor and adj.created_by_id == actor.pk and adj.status == 'pending')
        can_approve = bool(actor and has_perm_or_admin(actor, 'hr:adjustments/approve') and can_user_access_object(actor, adj, 'manage'))
        if not can_approve and not is_owner_creator:
            raise ValidationError("ليس لديك صلاحية إلغاء هذه الحركة.")

        draft_run = adj.payroll_entry.payroll_run if (adj.payroll_entry_id and adj.payroll_entry.payroll_run.status == 'draft') else None
        adj.status = 'cancelled'
        adj.payroll_entry = None
        if adj.source_event_key:
            snap = dict(adj.rule_snapshot or {})
            snap.setdefault('original_source_event_key', adj.source_event_key)
            adj.rule_snapshot = snap
            adj.source_event_key = None
        adj.cancelled_by = actor
        adj.cancelled_at = timezone.now()
        adj.cancellation_reason = (reason or '').strip()
        adj.save(update_fields=[
            'status', 'payroll_entry', 'source_event_key', 'rule_snapshot',
            'cancelled_by', 'cancelled_at', 'cancellation_reason', 'updated_at',
        ])

        if draft_run is not None:
            from hr.payroll_service import PayrollService
            PayrollService.sync_draft_run(draft_run, actor=actor, request=request)

        AuditLogService.log(
            action_type='HR_ADJUSTMENT_CANCELLED',
            module='hr',
            actor=actor,
            record_id=adj.pk,
            record_name=adj.adjustment_number,
            reason=adj.cancellation_reason,
            new_values={'status': 'cancelled'},
            description=f"إلغاء {adj.get_adjustment_type_display()} ({adj.adjustment_number})",
            request=request,
        )
        return adj

    @classmethod
    @transaction.atomic
    def bulk_approve(cls, adj_ids: List[int], *, actor, request=None) -> Tuple[int, int]:
        if not has_perm_or_admin(actor, 'hr:adjustments/approve'):
            raise ValidationError("ليس لديك صلاحية اعتماد الجزاءات والمكافآت.")
        approved = 0
        skipped = 0
        for adj in EmployeeAdjustment.objects.select_related('employee').filter(pk__in=adj_ids, status='pending'):
            if not can_user_access_object(actor, adj, 'approve'):
                skipped += 1
                continue
            try:
                cls.approve_adjustment(adj, actor=actor, decision_notes='اعتماد جماعي', request=request)
                approved += 1
            except ValidationError:
                skipped += 1
        return approved, skipped

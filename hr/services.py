import hashlib
from master_data.formatting import get_currency_symbol as _curr
from datetime import date, time
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from accounts.services import AuditLogService
from hr.models import (
    Administration,
    CompanyBranch,
    Department,
    Employee,
    EmployeeAdvance,
    EmployeeBranchAssignment,
    EmployeeBranchHistory,
    EmployeeDocument,
    EmployeeSalaryHistory,
    EmployeeStatusHistory,
    HRSettings,
    JobTitle,
    LeaveType,
    PayrollEntry,
    RoleSalaryDefault,
    WorkSchedule,
)
from inventory.models import InventoryStock, Warehouse
from master_data.media_service import validate_uploaded_file
from treasury.models import Vault

TWO_DP = Decimal('0.01')


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


class HRSeedService:
    @classmethod
    def ensure_defaults(cls):
        """Fast-path read check; only enters atomic write seeding when defaults are missing."""
        hr_settings = HRSettings.objects.filter(pk=1).first()
        if (
            hr_settings is not None
            and LeaveType.objects.filter(code='annual').exists()
            and WorkSchedule.objects.exists()
        ):
            return hr_settings
        return cls._seed_defaults_atomic()

    @classmethod
    @transaction.atomic
    def _seed_defaults_atomic(cls):
        """Idempotently seeds HRSettings, default LeaveTypes (provisional quotas), and default WorkSchedule."""
        hr_settings = HRSettings.get_settings()

        default_leave_types = [
            # (code, name, is_paid, quota, req_att, carry, max_consec, min_months, max_occ, count_wknd)
            ('annual', 'إجازة اعتيادي', True, hr_settings.default_annual_days, False, True, None, 0, None, False),
            ('casual', 'إجازة عارضة', True, hr_settings.default_casual_days, False, False, 2, 0, None, False),
            ('sick', 'إجازة مرضي', True, hr_settings.default_sick_days, True, False, None, 0, None, False),
            ('unpaid', 'إجازة بدون أجر', False, Decimal('0.0'), False, False, None, 0, None, False),
            ('exam', 'إجازة امتحانات دراسية', True, Decimal('0.0'), True, False, None, 0, None, False),
            ('paternity', 'إجازة أبوة (مولود جديد)', True, Decimal('1.0'), True, False, 1, 0, 3, False),
        ]
        for code, name, is_paid, quota, req_att, carry, max_c, min_m, max_occ, cnt_w in default_leave_types:
            LeaveType.objects.get_or_create(
                code=code,
                defaults={
                    'name': name,
                    'is_paid': is_paid,
                    'default_annual_quota': quota,
                    'requires_attachment': req_att,
                    'allow_carry_over': carry,
                    'max_consecutive_days': max_c,
                    'min_service_months_to_use': min_m,
                    'max_occurrences_career': max_occ,
                    'counts_weekends_and_holidays': cnt_w,
                    'is_active': True,
                },
            )

        WorkSchedule.objects.get_or_create(
            name='الدوام القياسي (09:00 - 17:00)',
            defaults={
                'start_time': time(9, 0),
                'end_time': time(17, 0),
                'grace_minutes': 15,
                'early_departure_grace_minutes': 15,
                'min_half_day_hours': Decimal('4.00'),
                'standard_work_hours': Decimal('8.00'),
                'require_gps': False,
                'is_default': True,
                'is_active': True,
            },
        )
        return hr_settings


class EmployeeService:
    @classmethod
    @transaction.atomic
    def _generate_next_employee_code(cls) -> str:
        """Concurrency-safe employee code generation via row-locked HRSettings sequence."""
        HRSettings.get_settings()
        cfg = HRSettings.objects.select_for_update().get(pk=1)
        next_seq = cfg.employee_code_seq + 1
        prefix = cfg.employee_code_prefix or 'EMP-'
        while Employee.objects.filter(employee_code=f"{prefix}{next_seq:04d}").exists():
            next_seq += 1
        cfg.employee_code_seq = next_seq
        cfg.save(update_fields=['employee_code_seq', 'updated_at'])
        return f"{prefix}{next_seq:04d}"

    @classmethod
    @transaction.atomic
    def create_employee(cls, *, actor, request=None, **data) -> Employee:
        HRSeedService.ensure_defaults()
        nid = (data.get('national_id') or '').strip()
        if nid:
            # Row-lock check for MySQL conditional uniqueness safety
            if Employee.objects.select_for_update().filter(national_id=nid).exists():
                raise ValidationError({'national_id': "الرقم القومي مسجل بالفعل لموظف آخر."})

        # Prevent duplicate employee-user linkage cleanly under row lock
        linked_user = data.get('user')
        linked_user_id = data.get('user_id') or (linked_user.pk if linked_user else None)
        if linked_user_id:
            if Employee.objects.select_for_update().filter(user_id=linked_user_id).exists():
                raise ValidationError({'user': "حساب المستخدم المحدد مرتبط بالفعل بملف موظف آخر."})

        employee_code = data.pop('employee_code', None) or cls._generate_next_employee_code()

        # Sync role from linked user when not explicitly provided (handles both user and user_id kwargs)
        if not data.get('role') and not data.get('role_id') and linked_user_id:
            if linked_user is None:
                from accounts.models import User as _User
                linked_user = _User.objects.filter(pk=linked_user_id).only('id', 'role_id').first()
            if linked_user and getattr(linked_user, 'role_id', None):
                data['role_id'] = linked_user.role_id

        # Apply RoleSalaryDefault when salary fields are omitted / zero
        role_id_eff = data.get('role_id') or (data.get('role').pk if data.get('role') else None)
        role_default = RoleSalaryDefault.objects.filter(role_id=role_id_eff).first() if role_id_eff else None

        raw_basic = data.get('basic_salary')
        raw_allow = data.get('default_allowances')
        raw_mob = data.get('default_mobile_deduction')
        raw_ins = data.get('default_insurance_deduction')

        if role_default and (raw_basic in (None, '', 0, Decimal('0'), Decimal('0.00'))):
            basic_salary = _q2(role_default.default_basic_salary)
            allowances = _q2(role_default.default_allowances) if raw_allow in (None, '', 0, Decimal('0'), Decimal('0.00')) else _q2(raw_allow)
            mob_ded = _q2(role_default.default_mobile_deduction) if raw_mob in (None, '', 0, Decimal('0'), Decimal('0.00')) else _q2(raw_mob)
            ins_ded = _q2(role_default.default_insurance_deduction) if raw_ins in (None, '', 0, Decimal('0'), Decimal('0.00')) else _q2(raw_ins)
        else:
            basic_salary = _q2(raw_basic or 0)
            allowances = _q2(raw_allow or 0)
            mob_ded = _q2(raw_mob or 0)
            ins_ded = _q2(raw_ins or 0)

        if basic_salary < 0 or allowances < 0 or mob_ded < 0 or ins_ded < 0:
            raise ValidationError("لا يمكن أن تكون قيم الراتب أو البدلات أو الاستقطاعات سالبة.")

        data['basic_salary'] = basic_salary
        data['default_allowances'] = allowances
        data['default_mobile_deduction'] = mob_ded
        data['default_insurance_deduction'] = ins_ded
        data['employee_code'] = employee_code
        data['created_by'] = actor

        emp = Employee(**data)
        emp.full_clean()
        emp.save()

        if emp.assigned_branch_id:
            EmployeeBranchAssignment.objects.get_or_create(
                employee=emp,
                branch_id=emp.assigned_branch_id,
                defaults={'is_primary': True, 'assigned_by': actor},
            )
            EmployeeBranchHistory.objects.create(
                employee=emp,
                previous_branch=None,
                new_branch_id=emp.assigned_branch_id,
                effective_date=emp.hiring_date or timezone.localdate(),
                reason='التعيين الأولي',
                changed_by=actor,
            )

        EmployeeSalaryHistory.objects.create(
            employee=emp,
            previous_basic_salary=Decimal('0.00'),
            new_basic_salary=emp.basic_salary,
            previous_allowances=Decimal('0.00'),
            new_allowances=emp.default_allowances,
            effective_date=emp.hiring_date or timezone.localdate(),
            reason='التعيين الأولي',
            changed_by=actor,
        )

        AuditLogService.log(
            action_type='EMPLOYEE_CREATED',
            module='hr',
            actor=actor,
            record_id=emp.pk,
            record_name=str(emp),
            new_values={'employee_code': emp.employee_code, 'full_name': emp.full_name, 'status': emp.employment_status},
            description=f"إنشاء ملف موظف جديد: {emp.employee_code} - {emp.full_name}",
            request=request,
        )
        try:
            from notifications.services import NotificationService
            NotificationService.emit(
                event_code='hr.employee_created',
                target_obj=emp,
                actor=actor,
                title=f"إضافة ملف موظف جديد ({emp.full_name})",
                body=f"تم إنشاء ملف الموظف {emp.full_name} ({emp.employee_code}).",
                dedupe_key=f"hr.employee_created:employee:{emp.pk}",
            )
        except Exception:
            pass
        return emp

    @classmethod
    @transaction.atomic
    def update_employee(cls, emp: Employee, *, actor, can_edit_salary: bool = False, salary_reason: str = '', request=None, **updates) -> Employee:
        emp = Employee.objects.select_for_update().get(pk=emp.pk)
        prev_basic = emp.basic_salary
        prev_allow = emp.default_allowances

        salary_fields = {'basic_salary', 'default_allowances', 'default_mobile_deduction', 'default_insurance_deduction'}
        if not can_edit_salary:
            for sf in salary_fields:
                updates.pop(sf, None)

        # Prevent silent employment_status bypass (must use change_status)
        updates.pop('employment_status', None)
        updates.pop('employee_code', None)

        for k, v in updates.items():
            if k in salary_fields:
                v = _q2(v)
                if v < Decimal('0.00'):
                    raise ValidationError("لا يمكن أن تكون قيم الراتب أو البدلات أو الاستقطاعات سالبة.")
            setattr(emp, k, v)

        emp.full_clean()
        emp.save()

        if can_edit_salary and (emp.basic_salary != prev_basic or emp.default_allowances != prev_allow):
            EmployeeSalaryHistory.objects.create(
                employee=emp,
                previous_basic_salary=prev_basic,
                new_basic_salary=emp.basic_salary,
                previous_allowances=prev_allow,
                new_allowances=emp.default_allowances,
                effective_date=timezone.localdate(),
                reason=salary_reason or 'تعديل الراتب / البدلات',
                changed_by=actor,
            )
            AuditLogService.log(
                action_type='EMPLOYEE_SALARY_CHANGED',
                module='hr',
                actor=actor,
                record_id=emp.pk,
                record_name=str(emp),
                previous_values={'basic_salary': str(prev_basic), 'allowances': str(prev_allow)},
                new_values={'basic_salary': str(emp.basic_salary), 'allowances': str(emp.default_allowances)},
                reason=salary_reason,
                description=f"تعديل راتب الموظف {emp.employee_code}",
                request=request,
            )
            try:
                from notifications.services import NotificationService
                NotificationService.emit(
                    event_code='hr.salary_changed',
                    target_obj=emp,
                    actor=actor,
                    title=f"تعديل راتب الموظف ({emp.full_name})",
                    body=f"تم تحديث راتب {emp.full_name} إلى {emp.basic_salary:,.2f} {_curr()} (بدلات: {emp.default_allowances:,.2f} {_curr()}).",
                    dedupe_key=f"hr.salary_changed:employee:{emp.pk}:{timezone.now().strftime('%Y%m%d%H%M')}",
                )
            except Exception:
                pass

        AuditLogService.log(
            action_type='EMPLOYEE_UPDATED',
            module='hr',
            actor=actor,
            record_id=emp.pk,
            record_name=str(emp),
            description=f"تحديث بيانات الموظف {emp.employee_code} - {emp.full_name}",
            request=request,
        )
        return emp

    @classmethod
    def get_offboarding_clearance_checklist(cls, emp: Employee) -> dict:
        """Returns live clearance obligations before dismissal/resignation."""
        open_advances = (
            EmployeeAdvance.objects.filter(employee=emp)
            .filter(
                Q(payout_mode='vault_disbursement', status__in=('disbursed', 'partially_repaid'))
                | Q(payout_mode='payroll_only', status__in=('approved', 'partially_repaid'))
            )
            .aggregate(total=Sum('remaining_amount'))['total']
            or Decimal('0.00')
        )
        unpaid_payroll = (
            PayrollEntry.objects.filter(
                employee=emp,
                payroll_run__status__in=('approved', 'partially_paid'),
                payment_status__in=('unpaid', 'partial'),
            )
            .aggregate(total=Sum('net_salary') - Sum('paid_amount'))['total']
            or Decimal('0.00')
        )
        rep_vault_balance = Decimal('0.00')
        rep_vault_name = ''
        warehouse_stock_qty = Decimal('0.00')
        warehouse_name = ''
        from master_data.module_registry import is_module_enabled
        if emp.user_id:
            if is_module_enabled('treasury'):
                vault = Vault.objects.filter(assigned_user_id=emp.user_id, is_active=True).first()
                if vault:
                    rep_vault_balance = vault.current_balance
                    rep_vault_name = vault.name
            if is_module_enabled('inventory'):
                wh = Warehouse.objects.filter(assigned_user_id=emp.user_id, is_active=True).first()
                if wh:
                    warehouse_name = wh.name
                    warehouse_stock_qty = (
                        InventoryStock.objects.filter(warehouse=wh).aggregate(q=Sum('qty_on_hand'))['q']
                        or Decimal('0.00')
                    )
        has_blockers = (
            open_advances > 0
            or rep_vault_balance != 0
            or warehouse_stock_qty > 0
            or unpaid_payroll > 0
        )
        return {
            'open_advances': open_advances,
            'unpaid_payroll': unpaid_payroll,
            'rep_vault_balance': rep_vault_balance,
            'rep_vault_name': rep_vault_name,
            'warehouse_stock_qty': warehouse_stock_qty,
            'warehouse_name': warehouse_name,
            'has_obligations': has_blockers,
        }

    @classmethod
    @transaction.atomic
    def change_status(
        cls,
        emp: Employee,
        *,
        new_status: str,
        actor,
        reason: str = '',
        effective_date: date = None,
        deactivate_linked_user: bool = False,
        request=None,
    ) -> Employee:
        emp = Employee.objects.select_for_update().get(pk=emp.pk)
        valid_statuses = {k for k, _ in Employee.STATUS_CHOICES}
        if new_status not in valid_statuses:
            raise ValidationError("حالة الموظف غير صالحة.")
        if new_status == emp.employment_status:
            raise ValidationError("حالة الموظف مطابقة للحالة الحالية بالفعل.")

        eff_date = effective_date or timezone.localdate()
        if new_status in ('dismissed', 'resigned') and not (reason or '').strip():
            raise ValidationError("يجب كتابة سبب الاستقالة أو الفصل.")

        prev_status = emp.employment_status
        emp.employment_status = new_status
        if new_status in ('dismissed', 'resigned'):
            emp.leaving_date = eff_date
            emp.leaving_reason = reason.strip()
        else:
            emp.leaving_date = None
            emp.leaving_reason = ''
        emp.save(update_fields=['employment_status', 'leaving_date', 'leaving_reason', 'updated_at'])

        EmployeeStatusHistory.objects.create(
            employee=emp,
            previous_status=prev_status,
            new_status=new_status,
            effective_date=eff_date,
            reason=reason.strip(),
            changed_by=actor,
        )

        # Never silently deactivate User; only when explicitly requested by actor with users:users/edit and never SuperAdmin
        user_deactivated = False
        if deactivate_linked_user and new_status in ('dismissed', 'resigned') and emp.user_id:
            from accounts.permissions import has_perm_or_admin
            if not (emp.user.is_superuser or getattr(emp.user, 'is_super_admin', False)):
                if actor and has_perm_or_admin(actor, 'users:users/edit'):
                    emp.user.is_active = False
                    emp.user.save(update_fields=['is_active'])
                    user_deactivated = True

        AuditLogService.log(
            action_type='EMPLOYEE_STATUS_CHANGED',
            module='hr',
            actor=actor,
            record_id=emp.pk,
            record_name=str(emp),
            previous_values={'employment_status': prev_status},
            new_values={'employment_status': new_status, 'effective_date': str(eff_date), 'user_deactivated': user_deactivated},
            reason=reason.strip(),
            description=f"تغيير حالة الموظف {emp.employee_code} من {prev_status} إلى {new_status}",
            request=request,
        )
        try:
            from notifications.services import NotificationService
            NotificationService.emit(
                event_code='hr.employee_status_changed',
                target_obj=emp,
                actor=actor,
                title=f"تغيير حالة الموظف ({emp.full_name})",
                body=f"تم تغيير حالة {emp.full_name} إلى ({emp.get_employment_status_display()}).",
                dedupe_key=f"hr.employee_status_changed:employee:{emp.pk}:{new_status}:{eff_date.isoformat()}",
            )
        except Exception:
            pass
        return emp

    @classmethod
    @transaction.atomic
    def update_status_history(
        cls,
        emp: Employee,
        history_id: int,
        *,
        actor,
        new_status: str,
        effective_date: date,
        reason: str = '',
        request=None,
    ) -> EmployeeStatusHistory:
        """
        Atomically edit an EmployeeStatusHistory record (latest or historical).
        - Validates chronological order against hiring_date and neighbor records.
        - Validates transition integrity (prev != new and next.new != new).
        - Propagates next_record.previous_status when editing a non-latest record.
        - Synchronizes Employee.employment_status / leaving_date / leaving_reason
          when editing the latest record (clearing leaving fields for non-termination statuses).
        - Never alters User.is_active as an incidental side effect.
        - Always writes SecurityAuditLog (EMPLOYEE_STATUS_HISTORY_UPDATED); emits
          `hr.employee_status_changed` ONLY when editing the latest record actually
          changes Employee.employment_status.
        """
        emp = Employee.objects.select_for_update().get(pk=emp.pk)
        records = list(
            EmployeeStatusHistory.objects.select_for_update()
            .filter(employee=emp)
            .order_by('effective_date', 'created_at', 'id')
        )
        idx = next((i for i, r in enumerate(records) if r.pk == history_id), None)
        if idx is None:
            raise ValidationError("سجل الحالة الوظيفية المطلوب غير موجود لهذا الموظف.")
        rec = records[idx]

        valid_statuses = {k for k, _ in Employee.STATUS_CHOICES}
        if new_status not in valid_statuses:
            raise ValidationError("حالة الموظف غير صالحة.")
        if not effective_date:
            raise ValidationError("تاريخ السريان مطلوب.")
        if emp.hiring_date and effective_date < emp.hiring_date:
            raise ValidationError("لا يمكن أن يسبق تاريخ سريان الحالة تاريخ تعيين الموظف.")

        clean_reason = (reason or '').strip()
        if new_status in ('dismissed', 'resigned') and not clean_reason:
            raise ValidationError("يجب كتابة سبب الاستقالة أو الفصل.")

        prev_rec = records[idx - 1] if idx > 0 else None
        next_rec = records[idx + 1] if idx + 1 < len(records) else None
        if prev_rec and effective_date < prev_rec.effective_date:
            raise ValidationError(
                f"تاريخ السريان ({effective_date}) لا يمكن أن يسبق تاريخ السجل السابق ({prev_rec.effective_date})."
            )
        if next_rec and effective_date > next_rec.effective_date:
            raise ValidationError(
                f"تاريخ السريان ({effective_date}) لا يمكن أن يتجاوز تاريخ السجل التالي ({next_rec.effective_date})."
            )

        expected_prev_status = prev_rec.new_status if prev_rec else rec.previous_status
        if new_status == expected_prev_status:
            raise ValidationError("الحالة الجديدة يجب أن تختلف عن الحالة السابقة لهذا السجل.")
        if next_rec and next_rec.new_status == new_status:
            raise ValidationError("لا يمكن اختيار حالة مطابقة للحالة الناتجة في السجل الزمني التالي.")

        # Clean no-op check
        if (
            rec.previous_status == expected_prev_status
            and rec.new_status == new_status
            and rec.effective_date == effective_date
            and rec.reason == clean_reason
        ):
            return rec

        prev_vals = {
            'history_id': rec.pk,
            'previous_status': rec.previous_status,
            'new_status': rec.new_status,
            'effective_date': str(rec.effective_date),
            'reason': rec.reason,
        }

        rec.previous_status = expected_prev_status
        rec.new_status = new_status
        rec.effective_date = effective_date
        rec.reason = clean_reason
        rec.save(update_fields=['previous_status', 'new_status', 'effective_date', 'reason'])

        propagated_next_id = None
        if next_rec and next_rec.previous_status != new_status:
            next_rec.previous_status = new_status
            next_rec.save(update_fields=['previous_status'])
            propagated_next_id = next_rec.pk

        is_latest = next_rec is None
        status_actually_changed = False
        if is_latest:
            status_actually_changed = (emp.employment_status != new_status)
            emp.employment_status = new_status
            if new_status in ('dismissed', 'resigned'):
                emp.leaving_date = effective_date
                emp.leaving_reason = clean_reason
            else:
                emp.leaving_date = None
                emp.leaving_reason = ''
            emp.save(update_fields=['employment_status', 'leaving_date', 'leaving_reason', 'updated_at'])

        AuditLogService.log(
            action_type='EMPLOYEE_STATUS_HISTORY_UPDATED',
            module='hr',
            actor=actor,
            record_id=emp.pk,
            record_name=str(emp),
            previous_values=prev_vals,
            new_values={
                'history_id': rec.pk,
                'previous_status': rec.previous_status,
                'new_status': rec.new_status,
                'effective_date': str(rec.effective_date),
                'reason': rec.reason,
                'is_latest': is_latest,
                'propagated_next_id': propagated_next_id,
            },
            reason=clean_reason,
            description=f"تعديل سجل الحالة الوظيفية #{rec.pk} للموظف {emp.employee_code}",
            request=request,
        )

        if is_latest and status_actually_changed:
            try:
                from notifications.services import NotificationService
                NotificationService.emit(
                    event_code='hr.employee_status_changed',
                    target_obj=emp,
                    actor=actor,
                    title=f"تغيير حالة الموظف ({emp.full_name})",
                    body=f"تم تحديث حالة {emp.full_name} إلى ({emp.get_employment_status_display()}).",
                    dedupe_key=f"hr.employee_status_changed:employee:{emp.pk}:hist_edit:{rec.pk}:{new_status}:{effective_date.isoformat()}",
                )
            except Exception:
                pass
        return rec

    @classmethod
    @transaction.atomic
    def change_branch(
        cls,
        emp: Employee,
        *,
        new_branch: CompanyBranch,
        effective_date: date = None,
        reason: str = '',
        actor,
        request=None,
    ) -> Employee:
        """Atomically changes an employee's assigned branch while preserving EmployeeBranchHistory & past attendance."""
        if not new_branch or not new_branch.is_active:
            raise ValidationError("الفرع المختار غير نشط أو غير صالح.")
        emp = Employee.objects.select_for_update().select_related('assigned_branch').get(pk=emp.pk)
        prev_branch = emp.assigned_branch
        if prev_branch and prev_branch.pk == new_branch.pk:
            return emp

        eff_date = effective_date or timezone.localdate()
        emp.assigned_branch = new_branch
        emp.save(update_fields=['assigned_branch', 'updated_at'])

        # Keep legacy EmployeeBranchAssignment primary flag synced cleanly without destructive loss
        EmployeeBranchAssignment.objects.filter(employee=emp, is_primary=True).update(is_primary=False)
        EmployeeBranchAssignment.objects.update_or_create(
            employee=emp,
            branch=new_branch,
            defaults={'is_primary': True, 'assigned_by': actor},
        )

        hist = EmployeeBranchHistory.objects.create(
            employee=emp,
            previous_branch=prev_branch,
            new_branch=new_branch,
            effective_date=eff_date,
            reason=(reason or 'تغيير الفرع المخصص').strip(),
            changed_by=actor,
        )
        AuditLogService.log(
            action_type='EMPLOYEE_BRANCH_CHANGED',
            module='hr',
            actor=actor,
            record_id=emp.pk,
            record_name=str(emp),
            previous_values={'branch': prev_branch.name if prev_branch else None},
            new_values={'branch': new_branch.name, 'effective_date': eff_date.isoformat()},
            reason=hist.reason,
            description=f"تغيير فرع الموظف {emp.full_name} إلى ({new_branch.name})",
            request=request,
        )
        try:
            from notifications.services import NotificationService
            NotificationService.emit(
                event_code='hr.branch_changed',
                target_obj=emp,
                actor=actor,
                title="تحديث الفرع المخصص لك",
                body=f"تم تغيير الفرع المخصص لك إلى ({new_branch.name}) اعتباراً من {eff_date}.",
                dedupe_key=f"hr.branch_changed:employee:{emp.pk}:hist:{hist.pk}",
            )
        except Exception:
            pass
        return emp

    @classmethod
    @transaction.atomic
    def update_branch_history(
        cls,
        emp: Employee,
        history_id: int,
        *,
        actor,
        new_branch: CompanyBranch,
        effective_date: date,
        reason: str = '',
        request=None,
    ) -> EmployeeBranchHistory:
        """
        Atomically edit an EmployeeBranchHistory record (latest or historical).
        - Validates chronological order against hiring_date and neighbor records.
        - Rejects assigning a different inactive branch (allows keeping unchanged historical inactive branch).
        - Propagates next_record.previous_branch when editing a non-latest record.
        - Synchronizes Employee.assigned_branch and primary EmployeeBranchAssignment when editing
          the latest record, while preserving historical AttendanceRecord / PayrollEntry / Incentive snapshots.
        - Always writes SecurityAuditLog (EMPLOYEE_BRANCH_HISTORY_UPDATED); emits `hr.branch_changed`
          ONLY when editing the latest record actually changes Employee.assigned_branch.
        """
        emp = Employee.objects.select_for_update().select_related('assigned_branch').get(pk=emp.pk)
        records = list(
            EmployeeBranchHistory.objects.select_for_update()
            .select_related('previous_branch', 'new_branch')
            .filter(employee=emp)
            .order_by('effective_date', 'created_at', 'id')
        )
        idx = next((i for i, r in enumerate(records) if r.pk == history_id), None)
        if idx is None:
            raise ValidationError("سجل تنقل الفرع المطلوب غير موجود لهذا الموظف.")
        rec = records[idx]

        if not new_branch:
            raise ValidationError("يرجى اختيار الفرع.")
        if new_branch.pk != rec.new_branch_id and not new_branch.is_active:
            raise ValidationError("الفرع المختار غير نشط ولا يمكن تعيينه.")
        if not effective_date:
            raise ValidationError("تاريخ السريان مطلوب.")
        if emp.hiring_date and effective_date < emp.hiring_date:
            raise ValidationError("لا يمكن أن يسبق تاريخ سريان النقل تاريخ تعيين الموظف.")

        prev_rec = records[idx - 1] if idx > 0 else None
        next_rec = records[idx + 1] if idx + 1 < len(records) else None
        if prev_rec and effective_date < prev_rec.effective_date:
            raise ValidationError(
                f"تاريخ السريان ({effective_date}) لا يمكن أن يسبق تاريخ السجل السابق ({prev_rec.effective_date})."
            )
        if next_rec and effective_date > next_rec.effective_date:
            raise ValidationError(
                f"تاريخ السريان ({effective_date}) لا يمكن أن يتجاوز تاريخ السجل التالي ({next_rec.effective_date})."
            )

        expected_prev_branch_id = prev_rec.new_branch_id if prev_rec else rec.previous_branch_id
        if expected_prev_branch_id and new_branch.pk == expected_prev_branch_id:
            raise ValidationError("الفرع الجديد يجب أن يختلف عن الفرع السابق لهذا السجل.")
        if next_rec and next_rec.new_branch_id == new_branch.pk:
            raise ValidationError("لا يمكن اختيار فرع مطابق للفرع الناتج في السجل الزمني التالي.")

        clean_reason = (reason or '').strip()[:255]
        # Clean no-op check
        if (
            rec.previous_branch_id == expected_prev_branch_id
            and rec.new_branch_id == new_branch.pk
            and rec.effective_date == effective_date
            and rec.reason == clean_reason
        ):
            return rec

        prev_vals = {
            'history_id': rec.pk,
            'previous_branch': rec.previous_branch.name if rec.previous_branch_id else None,
            'new_branch': rec.new_branch.name if rec.new_branch_id else None,
            'effective_date': str(rec.effective_date),
            'reason': rec.reason,
        }

        rec.previous_branch_id = expected_prev_branch_id
        rec.new_branch = new_branch
        rec.effective_date = effective_date
        rec.reason = clean_reason
        rec.save(update_fields=['previous_branch', 'new_branch', 'effective_date', 'reason'])

        propagated_next_id = None
        if next_rec and next_rec.previous_branch_id != new_branch.pk:
            next_rec.previous_branch = new_branch
            next_rec.save(update_fields=['previous_branch'])
            propagated_next_id = next_rec.pk

        is_latest = next_rec is None
        branch_actually_changed = False
        if is_latest:
            branch_actually_changed = (emp.assigned_branch_id != new_branch.pk)
            if branch_actually_changed:
                emp.assigned_branch = new_branch
                emp.save(update_fields=['assigned_branch', 'updated_at'])
            EmployeeBranchAssignment.objects.filter(employee=emp, is_primary=True).exclude(branch=new_branch).update(is_primary=False)
            EmployeeBranchAssignment.objects.update_or_create(
                employee=emp,
                branch=new_branch,
                defaults={'is_primary': True, 'assigned_by': actor},
            )

        AuditLogService.log(
            action_type='EMPLOYEE_BRANCH_HISTORY_UPDATED',
            module='hr',
            actor=actor,
            record_id=emp.pk,
            record_name=str(emp),
            previous_values=prev_vals,
            new_values={
                'history_id': rec.pk,
                'previous_branch_id': rec.previous_branch_id,
                'new_branch': new_branch.name,
                'effective_date': str(rec.effective_date),
                'reason': rec.reason,
                'is_latest': is_latest,
                'propagated_next_id': propagated_next_id,
            },
            reason=clean_reason,
            description=f"تعديل سجل تنقل الفرع #{rec.pk} للموظف {emp.full_name} إلى ({new_branch.name})",
            request=request,
        )

        if is_latest and branch_actually_changed:
            try:
                from notifications.services import NotificationService
                NotificationService.emit(
                    event_code='hr.branch_changed',
                    target_obj=emp,
                    actor=actor,
                    title="تحديث الفرع المخصص لك",
                    body=f"تم تحديث الفرع المخصص لك إلى ({new_branch.name}) اعتباراً من {effective_date}.",
                    dedupe_key=f"hr.branch_changed:employee:{emp.pk}:hist_edit:{rec.pk}:{new_branch.pk}:{effective_date.isoformat()}",
                )
            except Exception:
                pass
        return rec

    @classmethod
    @transaction.atomic
    def upload_document(
        cls,
        emp: Employee,
        *,
        uploaded_file,
        document_type: str,
        title: str,
        actor,
        issue_date: date = None,
        expiry_date: date = None,
        notes: str = '',
        replace_document: EmployeeDocument = None,
        request=None,
    ) -> EmployeeDocument:
        from django.core.files.base import ContentFile
        from master_data.media_service import optimize_image_bytes, record_r2_operation

        safe_name, detected_mime, raw_bytes = validate_uploaded_file(uploaded_file)
        final_bytes = optimize_image_bytes(raw_bytes, detected_mime)
        file_hash = hashlib.sha256(final_bytes).hexdigest()
        clean_file = ContentFile(final_bytes, name=safe_name)

        clean_title = (title or '').strip()[:200]
        clean_notes = (notes or '').strip()

        doc = EmployeeDocument(
            employee=emp,
            document_type=document_type,
            title=clean_title,
            file=clean_file,
            file_hash=file_hash,
            original_filename=safe_name[:255],
            mime_type=(detected_mime or '')[:100],
            file_size_bytes=len(final_bytes),
            issue_date=issue_date,
            expiry_date=expiry_date,
            is_current=True,
            is_archived=False,
            notes=clean_notes,
            uploaded_by=actor,
        )
        doc.save()
        doc.storage_key = doc.file.name
        doc.save(update_fields=['storage_key'])
        record_r2_operation(bytes_delta=len(final_bytes), objects_delta=1, class_a_ops=1)

        if replace_document is not None and replace_document.employee_id == emp.pk:
            replace_document.is_current = False
            replace_document.replaced_by = doc
            replace_document.save(update_fields=['is_current', 'replaced_by'])

        doc_display = doc.title or doc.original_filename or 'مستند'
        AuditLogService.log(
            action_type='EMPLOYEE_DOCUMENT_UPLOADED',
            module='hr',
            actor=actor,
            record_id=doc.pk,
            record_name=f"{emp.employee_code} - {doc_display}",
            new_values={'document_type': document_type, 'replaced_id': replace_document.pk if replace_document else None},
            description=f"رفع مستند ({doc.get_document_type_display()}) للموظف {emp.employee_code}",
            request=request,
        )
        return doc

    @classmethod
    @transaction.atomic
    def update_document(
        cls,
        doc: EmployeeDocument,
        *,
        actor,
        document_type: str = None,
        title: str = None,
        issue_date=...,
        expiry_date=...,
        notes: str = None,
        uploaded_file=None,
        request=None,
    ) -> EmployeeDocument:
        from accounts.permissions import can_user_access_object, has_perm_or_admin

        if not has_perm_or_admin(actor, 'hr:documents/manage'):
            raise ValidationError("ليس لديك صلاحية إدارة مستندات الموظفين.")
        doc = EmployeeDocument.objects.select_for_update().select_related('employee').get(pk=doc.pk)
        if not can_user_access_object(actor, doc.employee, 'manage'):
            raise ValidationError("المستند خارج نطاق الصلاحيات الخاص بك.")
        if doc.is_archived:
            raise ValidationError("لا يمكن تعديل مستند مؤرشف.")

        valid_types = {k for k, _ in EmployeeDocument.DOCUMENT_TYPES}
        final_type = document_type if document_type is not None else doc.document_type
        if final_type not in valid_types:
            raise ValidationError("نوع المستند غير صالح.")

        final_title = doc.title if title is None else (title or '').strip()[:200]
        final_issue = doc.issue_date if issue_date is ... else issue_date
        final_expiry = doc.expiry_date if expiry_date is ... else expiry_date
        final_notes = doc.notes if notes is None else (notes or '').strip()

        if final_issue and final_expiry and final_expiry < final_issue:
            raise ValidationError("تاريخ انتهاء المستند يجب أن يكون بعد أو يساوي تاريخ الإصدار.")

        if uploaded_file is not None:
            return cls.upload_document(
                doc.employee,
                uploaded_file=uploaded_file,
                document_type=final_type,
                title=final_title,
                actor=actor,
                issue_date=final_issue,
                expiry_date=final_expiry,
                notes=final_notes,
                replace_document=doc,
                request=request,
            )

        prev_vals = {
            'document_type': doc.document_type,
            'title': doc.title,
            'issue_date': str(doc.issue_date) if doc.issue_date else None,
            'expiry_date': str(doc.expiry_date) if doc.expiry_date else None,
            'notes': doc.notes,
        }
        doc.document_type = final_type
        doc.title = final_title
        doc.issue_date = final_issue
        doc.expiry_date = final_expiry
        doc.notes = final_notes
        doc.save(update_fields=['document_type', 'title', 'issue_date', 'expiry_date', 'notes'])

        doc_display = doc.title or doc.original_filename or 'مستند'
        AuditLogService.log(
            action_type='EMPLOYEE_DOCUMENT_UPDATED',
            module='hr',
            actor=actor,
            record_id=doc.pk,
            record_name=f"{doc.employee.employee_code} - {doc_display}",
            previous_values=prev_vals,
            new_values={
                'document_type': doc.document_type,
                'title': doc.title,
                'issue_date': str(doc.issue_date) if doc.issue_date else None,
                'expiry_date': str(doc.expiry_date) if doc.expiry_date else None,
                'notes': doc.notes,
            },
            description=f"تحديث بيانات مستند ({doc.get_document_type_display()}) للموظف {doc.employee.employee_code}",
            request=request,
        )
        return doc

    @classmethod
    @transaction.atomic
    def archive_document(cls, doc: EmployeeDocument, *, actor, reason: str = '', request=None) -> EmployeeDocument:
        from accounts.permissions import can_user_access_object, has_perm_or_admin

        if not has_perm_or_admin(actor, 'hr:documents/manage'):
            raise ValidationError("ليس لديك صلاحية أرشفة مستندات الموظفين.")
        doc = EmployeeDocument.objects.select_for_update().select_related('employee').get(pk=doc.pk)
        if not can_user_access_object(actor, doc.employee, 'manage'):
            raise ValidationError("المستند خارج نطاق الصلاحيات الخاص بك.")
        if doc.is_archived:
            raise ValidationError("المستند مؤرشف بالفعل.")

        doc.is_archived = True
        doc.is_current = False
        doc.save(update_fields=['is_archived', 'is_current'])

        doc_display = doc.title or doc.original_filename or 'مستند'
        AuditLogService.log(
            action_type='EMPLOYEE_DOCUMENT_ARCHIVED',
            module='hr',
            actor=actor,
            record_id=doc.pk,
            record_name=f"{doc.employee.employee_code} - {doc_display}",
            previous_values={'is_archived': False, 'is_current': True},
            new_values={'is_archived': True, 'is_current': False},
            reason=(reason or '').strip(),
            description=f"أرشفة مستند ({doc.get_document_type_display()}) للموظف {doc.employee.employee_code}",
            request=request,
        )
        return doc

    @classmethod
    def get_employee_delete_blockers(cls, emp: Employee) -> list:
        """Returns list of Arabic labels for any operational/financial records preventing hard deletion."""
        from django.db.models import Q
        from accounting.models import ExpenseVoucher
        from hr.models import EndOfServiceSettlement, MeetingAttendance

        blockers = []
        if emp.attendance_records.exists():
            blockers.append("سجلات حضور وانصراف")
        if emp.attendance_exceptions.exists():
            blockers.append("طلبات استثناء حضور")
        if emp.leave_requests.exists():
            blockers.append("طلبات إجازات")
        if emp.leave_balances.filter(Q(used_days__gt=Decimal('0')) | Q(pending_days__gt=Decimal('0'))).exists():
            blockers.append("أرصدة إجازات مستخدمة أو معلقة")
        if emp.advances.exists():
            blockers.append("سلف وقروض")
        if emp.adjustments.exists():
            blockers.append("جزاءات أو مكافآت أو بدلات")
        if emp.payroll_entries.exists():
            blockers.append("كشوف مرتبات")
        if emp.incentive_awards.exists():
            blockers.append("حوافز مبيعات")
        if EndOfServiceSettlement.objects.filter(employee=emp).exists():
            blockers.append("تسويات نهاية خدمة")
        if ExpenseVoucher.objects.filter(employee=emp).exists():
            blockers.append("سندات مصروفات")
        if MeetingAttendance.objects.filter(employee=emp).exists():
            blockers.append("سجلات حضور اجتماعات")
        if Employee.objects.filter(direct_manager=emp).exists():
            blockers.append("موظفون تابعون له كمدير مباشر")
        return blockers

    @classmethod
    def can_safely_delete_employee(cls, emp: Employee) -> bool:
        return len(cls.get_employee_delete_blockers(emp)) == 0

    @classmethod
    @transaction.atomic
    def delete_employee_if_unused(cls, emp: Employee, *, actor, reason: str = '', request=None) -> dict:
        from accounts.permissions import can_user_access_object, has_perm_or_admin

        if not has_perm_or_admin(actor, 'hr:employees/delete'):
            raise ValidationError("ليس لديك صلاحية حذف ملفات الموظفين.")
        emp = Employee.objects.select_for_update().get(pk=emp.pk)
        if not can_user_access_object(actor, emp, 'manage'):
            raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")
        blockers = cls.get_employee_delete_blockers(emp)
        if blockers:
            raise ValidationError(
                f"لا يمكن حذف الموظف ({emp.full_name}) لوجود سجلات مرتبطة به: {'، '.join(blockers)}. "
                "يرجى استخدام تغيير الحالة الوظيفية (فصل / استقالة) بدلاً من الحذف."
            )

        snapshot = {
            'id': emp.pk,
            'employee_code': emp.employee_code,
            'full_name': emp.full_name,
            'employment_status': emp.employment_status,
            'user_id': emp.user_id,
            'assigned_branch_id': emp.assigned_branch_id,
        }
        emp_pk, emp_code, emp_name = emp.pk, emp.employee_code, emp.full_name
        # Never delete linked accounts.User — only delete the Employee profile
        emp.delete()
        AuditLogService.log(
            action_type='EMPLOYEE_DELETED',
            module='hr',
            actor=actor,
            record_id=emp_pk,
            record_name=f"{emp_code} - {emp_name}",
            previous_values=snapshot,
            reason=(reason or '').strip(),
            description=f"حذف ملف الموظف ({emp_code} - {emp_name}) لعدم وجود أي حركات مرتبطة به",
            request=request,
        )
        return snapshot

    @classmethod
    @transaction.atomic
    def delete_latest_branch_history(cls, emp: Employee, history_id: int, *, actor, reason: str = '', request=None) -> dict:
        from accounts.permissions import can_user_access_object, has_perm_or_admin

        if not has_perm_or_admin(actor, 'hr:employees/change_branch'):
            raise ValidationError("ليس لديك صلاحية حذف سجل تنقلات الفروع.")
        emp = Employee.objects.select_for_update().get(pk=emp.pk)
        if not can_user_access_object(actor, emp, 'manage'):
            raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")
        latest = (
            EmployeeBranchHistory.objects.select_for_update()
            .filter(employee=emp)
            .order_by('-effective_date', '-id')
            .first()
        )
        if not latest or latest.pk != int(history_id):
            raise ValidationError("يمكن حذف أحدث سجل تنقل فرع فقط للحفاظ على تسلسل التواريخ وسلامة السجل.")

        snapshot = {
            'history_id': latest.pk,
            'effective_date': str(latest.effective_date),
            'previous_branch_id': latest.previous_branch_id,
            'new_branch_id': latest.new_branch_id,
            'reason': latest.reason,
        }
        fallback_branch = latest.previous_branch
        latest.delete()
        remaining_latest = (
            EmployeeBranchHistory.objects.select_for_update()
            .filter(employee=emp)
            .order_by('-effective_date', '-id')
            .first()
        )
        restored_branch = remaining_latest.new_branch if remaining_latest else fallback_branch
        emp.assigned_branch = restored_branch
        emp.save(update_fields=['assigned_branch', 'updated_at'])
        EmployeeBranchAssignment.objects.filter(employee=emp).update(is_primary=False)
        if restored_branch:
            EmployeeBranchAssignment.objects.update_or_create(
                employee=emp,
                branch=restored_branch,
                defaults={'is_primary': True},
            )

        AuditLogService.log(
            action_type='EMPLOYEE_BRANCH_HISTORY_DELETED',
            module='hr',
            actor=actor,
            record_id=emp.pk,
            record_name=emp.employee_code,
            previous_values=snapshot,
            new_values={'assigned_branch_id': emp.assigned_branch_id},
            reason=(reason or '').strip(),
            description=f"حذف أحدث سجل تنقل فرع للموظف {emp.employee_code} وإعادة احتساب الفرع الحالي",
            request=request,
        )
        return snapshot

    @classmethod
    @transaction.atomic
    def delete_latest_status_history(cls, emp: Employee, history_id: int, *, actor, reason: str = '', request=None) -> dict:
        from accounts.permissions import can_user_access_object, has_perm_or_admin

        if not has_perm_or_admin(actor, 'hr:employees/change_status'):
            raise ValidationError("ليس لديك صلاحية حذف سجل تغييرات الحالة الوظيفية.")
        emp = Employee.objects.select_for_update().get(pk=emp.pk)
        if not can_user_access_object(actor, emp, 'manage'):
            raise ValidationError("الموظف خارج نطاق الصلاحيات الخاص بك.")
        latest = (
            EmployeeStatusHistory.objects.select_for_update()
            .filter(employee=emp)
            .order_by('-effective_date', '-id')
            .first()
        )
        if not latest or latest.pk != int(history_id):
            raise ValidationError("يمكن حذف أحدث سجل تغيير حالة وظيفية فقط للحفاظ على تسلسل التواريخ وسلامة السجل.")

        snapshot = {
            'history_id': latest.pk,
            'effective_date': str(latest.effective_date),
            'previous_status': latest.previous_status,
            'new_status': latest.new_status,
            'reason': latest.reason,
        }
        fallback_status = latest.previous_status or 'active'
        latest.delete()
        remaining_latest = (
            EmployeeStatusHistory.objects.select_for_update()
            .filter(employee=emp)
            .order_by('-effective_date', '-id')
            .first()
        )
        restored_status = remaining_latest.new_status if remaining_latest else fallback_status
        emp.employment_status = restored_status
        if restored_status in ('dismissed', 'resigned'):
            emp.leaving_date = remaining_latest.effective_date if remaining_latest else emp.leaving_date
            emp.leaving_reason = remaining_latest.reason if remaining_latest else emp.leaving_reason
        else:
            emp.leaving_date = None
            emp.leaving_reason = ''
        emp.save(update_fields=['employment_status', 'leaving_date', 'leaving_reason', 'updated_at'])

        AuditLogService.log(
            action_type='EMPLOYEE_STATUS_HISTORY_DELETED',
            module='hr',
            actor=actor,
            record_id=emp.pk,
            record_name=emp.employee_code,
            previous_values=snapshot,
            new_values={'employment_status': emp.employment_status},
            reason=(reason or '').strip(),
            description=f"حذف أحدث سجل تغيير حالة وظيفية للموظف {emp.employee_code} وإعادة احتساب الحالة ({emp.get_employment_status_display()})",
            request=request,
        )
        return snapshot

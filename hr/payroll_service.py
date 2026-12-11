import calendar
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Sum
from django.utils import timezone

from accounts.services import AuditLogService
from accounting.posting_service import AccountingPostingService, FiscalPeriodService
from hr.attendance_service import AttendanceService
from hr.models import (
    Employee,
    EmployeeAdvance,
    EmployeeAdvanceInstallment,
    EndOfServiceSettlement,
    LeaveRequest,
    PayrollDisbursement,
    PayrollEntry,
    PayrollRun,
)
from treasury.models import Vault, VaultTransaction

TWO_DP = Decimal('0.01')


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _next_seq_number(model_cls, field_name: str, prefix: str) -> str:
    last_val = (
        model_cls.objects.select_for_update()
        .filter(**{f"{field_name}__startswith": prefix})
        .aggregate(m=Max(field_name))['m']
    )
    seq = 1
    if last_val:
        try:
            seq = int(last_val.split('-')[-1]) + 1
        except (ValueError, IndexError):
            seq = model_cls.objects.filter(**{f"{field_name}__startswith": prefix}).count() + 1
    return f"{prefix}{seq:04d}"


class EmployeeAdvanceService:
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
        reason: str = '',
        actor,
        request=None,
    ) -> EmployeeAdvance:
        amount = _q2(amount)
        if amount <= Decimal('0.00'):
            raise ValidationError("قيمة السلفة يجب أن تكون أكبر من صفر.")
        if installments_count < 1 or installments_count > 60:
            raise ValidationError("عدد الأقساط يجب أن يكون بين 1 و 60 شهراً.")

        adv_date = advance_date or timezone.localdate()
        s_year = start_year or adv_date.year
        s_month = start_month or adv_date.month
        monthly = _q2(amount / Decimal(installments_count))

        adv_num = _next_seq_number(EmployeeAdvance, 'advance_number', f"ADV-{adv_date.year}-")
        adv = EmployeeAdvance.objects.create(
            advance_number=adv_num,
            employee=employee,
            advance_date=adv_date,
            amount=amount,
            installments_count=installments_count,
            monthly_installment=monthly,
            start_year=s_year,
            start_month=s_month,
            repaid_amount=Decimal('0.00'),
            remaining_amount=amount,
            reason=(reason or '').strip(),
            status='pending',
            created_by=actor,
        )
        AuditLogService.log(
            action_type='ADVANCE_REQUESTED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            new_values={'employee': employee.employee_code, 'amount': str(amount), 'installments': installments_count},
            description=f"طلب سلفة {adv.advance_number} للموظف {employee.full_name} بقيمة {amount:,.2f} ج.م",
            request=request,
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
        request=None,
    ) -> EmployeeAdvance:
        adv = EmployeeAdvance.objects.select_for_update().select_related('employee').get(pk=advance.pk)
        if adv.status not in ('pending', 'approved'):
            raise ValidationError("لا يمكن صرف هذه السلفة في حالتها الحالية.")
        d_date = disburse_date or timezone.localdate()
        FiscalPeriodService.assert_period_open(d_date)

        vault = Vault.objects.select_for_update().get(pk=vault.pk)
        if not vault.is_active:
            raise ValidationError("الخزنة المختارة غير مفعلة.")
        if vault.current_balance < adv.amount:
            raise ValidationError(
                f"رصيد الخزنة ({vault.name}: {vault.current_balance:,.2f} ج.م) لا يكفي لصرف السلفة ({adv.amount:,.2f} ج.م)."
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

        settings_obj = AccountingPostingService.get_settings()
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

        adv.vault = vault
        adv.vault_transaction = vtx
        adv.journal_entry = je
        adv.approved_by = actor
        adv.disbursed_at = timezone.now()
        adv.status = 'disbursed'
        adv.save(update_fields=['vault', 'vault_transaction', 'journal_entry', 'approved_by', 'disbursed_at', 'status'])

        AuditLogService.log(
            action_type='ADVANCE_DISBURSED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            new_values={'vault': vault.name, 'amount': str(adv.amount), 'journal': je.entry_number},
            description=f"اعتماد وصرف سلفة {adv.advance_number} للموظف {adv.employee.full_name}",
            request=request,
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
        if adv.status not in ('disbursed', 'partially_repaid'):
            raise ValidationError("لا يمكن سداد سلفة غير مصروفة أو مسددة بالكامل.")
        amount = _q2(amount)
        if amount <= Decimal('0.00') or amount > adv.remaining_amount:
            raise ValidationError(f"قيمة السداد يجب أن تكون بين 0.01 و {adv.remaining_amount:,.2f} ج.م.")
        p_date = payment_date or timezone.localdate()
        FiscalPeriodService.assert_period_open(p_date)

        vault = Vault.objects.select_for_update().get(pk=vault.pk)
        prev_bal = vault.current_balance
        vault.current_balance = _q2(prev_bal + amount)
        vault.save(update_fields=['current_balance'])
        VaultTransaction.objects.create(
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

        settings_obj = AccountingPostingService.get_settings()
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
            action_type='ADVANCE_DISBURSED',
            module='hr',
            actor=actor,
            record_id=adv.pk,
            record_name=adv.advance_number,
            new_values={'cash_repayment': str(amount), 'remaining_amount': str(adv.remaining_amount), 'vault': vault.name},
            reason=notes,
            description=f"سداد نقدي لسلفة {adv.advance_number} للموظف {adv.employee.full_name} بمبلغ {amount:,.2f} ج.م",
            request=request,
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
        if month < 1 or month > 12:
            raise ValidationError("الشهر غير صالح.")
        if PayrollRun.objects.select_for_update().filter(year=year, month=month).exclude(status='reversed').exists():
            raise ValidationError(f"يوجد كشف مرتبات مسجل بالفعل لشهر {year}-{month:02d}.")

        last_day = calendar.monthrange(year, month)[1]
        p_start = date(year, month, 1)
        p_end = date(year, month, last_day)
        fiscal_period = FiscalPeriodService.assert_period_open(p_end)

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
            notes=notes,
            created_by=actor,
        )

        # Eligible employees: active or on_leave hired on or before period_end
        employees = Employee.objects.filter(
            employment_status__in=('active', 'on_leave'),
            hiring_date__lte=p_end,
        ).select_related('user').order_by('employee_code')

        for emp in employees:
            # Due advance installments for this year/month
            due_adv = (
                EmployeeAdvanceInstallment.objects.filter(
                    advance__employee=emp,
                    advance__status__in=('disbursed', 'partially_repaid'),
                    year=year,
                    month=month,
                    status='pending',
                ).aggregate(t=Sum('scheduled_amount'))['t']
                or Decimal('0.00')
            )

            # Attendance & unpaid leave transparent snapshot (strictly clipped to payroll period)
            att_summary = AttendanceService.get_monthly_summary(emp, year, month)
            from hr.leave_service import LeaveService
            unpaid_lrs = LeaveRequest.objects.filter(
                employee=emp,
                status='approved',
                leave_type__is_paid=False,
                start_date__lte=p_end,
                end_date__gte=p_start,
            )
            unpaid_days = Decimal('0.0')
            for ulr in unpaid_lrs:
                clipped_start = max(ulr.start_date, p_start)
                clipped_end = min(ulr.end_date, p_end)
                if clipped_end >= clipped_start:
                    unpaid_days += LeaveService.calculate_working_days(clipped_start, clipped_end)
            daily_rate = _q2(emp.basic_salary / Decimal('30')) if emp.basic_salary > 0 else Decimal('0.00')
            unpaid_ded = _q2(daily_rate * (unpaid_days + Decimal(att_summary['absent_days'])))

            # Link rep custody vault if exists (does not auto-deduct without HR/Finance confirmation, shows live balance)
            custody_vault = None
            if emp.user_id:
                custody_vault = (
                    Vault.objects.filter(assigned_user_id=emp.user_id, is_rep_vault=True, is_active=True)
                    .order_by('-current_balance', 'id')
                    .first()
                )

            entry = PayrollEntry(
                payroll_run=run,
                employee=emp,
                basic_salary=emp.basic_salary,
                allowances=emp.default_allowances,
                overtime=Decimal('0.00'),
                incentives_bonuses=Decimal('0.00'),
                mobile_deduction=emp.default_mobile_deduction,
                insurance_deduction=emp.default_insurance_deduction,
                other_deductions=unpaid_ded,
                collection_custody_deduction=Decimal('0.00'),
                advance_deduction=_q2(due_adv),
                payout_method=emp.payout_method,
                payout_reference=f"{emp.payout_bank_name} {emp.payout_account_ref}".strip(),
                custody_vault=custody_vault,
                unpaid_leave_days=unpaid_days,
                absent_days=att_summary['absent_days'],
                overtime_minutes=att_summary['total_overtime_minutes'],
            )
            entry.recalculate_totals()
            entry.save()

        cls._refresh_run_totals(run)
        return run

    @classmethod
    @transaction.atomic
    def update_payroll_entry(cls, entry: PayrollEntry, *, actor, **updates) -> PayrollEntry:
        entry = PayrollEntry.objects.select_for_update().select_related('payroll_run').get(pk=entry.pk)
        if entry.payroll_run.status != 'draft':
            raise ValidationError("لا يمكن تعديل قسيمة راتب بعد اعتماد كشف المرتبات.")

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

        entry.recalculate_totals()
        if entry.net_salary < 0:
            raise ValidationError(f"صافي راتب الموظف ({entry.employee.full_name}) لا يمكن أن يكون سالباً.")
        entry.save()
        cls._refresh_run_totals(entry.payroll_run)
        return entry

    @classmethod
    @transaction.atomic
    def approve_payroll_run(cls, run: PayrollRun, *, actor, request=None) -> PayrollRun:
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
                if vault.current_balance < entry.collection_custody_deduction:
                    raise ValidationError(
                        f"رصيد عهدة المندوب ({vault.name}: {vault.current_balance:,.2f}) أقل من خصم عهدة التحصيلات ({entry.collection_custody_deduction:,.2f})."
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

            # 2. Employee Advance Deduction (Col M) -> settle open advances FIFO
            if entry.advance_deduction > Decimal('0.00'):
                rem_ded = entry.advance_deduction
                open_advs = list(
                    EmployeeAdvance.objects.select_for_update()
                    .filter(employee=entry.employee, status__in=('disbursed', 'partially_repaid'))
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

            tot_salary_expense += _q2(entry.gross_earnings - entry.other_deductions)
            tot_mobile += entry.mobile_deduction
            tot_insurance += entry.insurance_deduction
            tot_custody += entry.collection_custody_deduction
            tot_advances += entry.advance_deduction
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
            new_values={'total_gross': str(run.total_gross), 'total_net': str(run.total_net), 'journal': je.entry_number},
            description=f"اعتماد وترحيل كشف المرتبات {run.run_code} بصافي {run.total_net:,.2f} ج.م",
            request=request,
        )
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
        request=None,
    ) -> PayrollDisbursement:
        entry = PayrollEntry.objects.select_for_update().select_related('payroll_run', 'employee').get(pk=entry.pk)
        run = PayrollRun.objects.select_for_update().get(pk=entry.payroll_run_id)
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
        if vault.current_balance < amount:
            raise ValidationError(
                f"رصيد الخزنة ({vault.name}: {vault.current_balance:,.2f}) لا يكفي لصرف مبلغ ({amount:,.2f})."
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
            new_values={'amount': str(amount), 'vault': vault.name, 'journal': je.entry_number},
            description=f"صرف راتب {entry.employee.full_name} بمبلغ {amount:,.2f} ج.م من {vault.name}",
            request=request,
        )
        return disb

    @classmethod
    @transaction.atomic
    def reverse_disbursement(cls, disb: PayrollDisbursement, *, actor, reason: str = '', request=None) -> PayrollDisbursement:
        disb = PayrollDisbursement.objects.select_for_update().select_related('payroll_entry', 'payroll_entry__payroll_run', 'vault').get(pk=disb.pk)
        if disb.is_reversed:
            raise ValidationError("سند صرف الراتب معكوس بالفعل.")
        FiscalPeriodService.assert_period_open(timezone.localdate())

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
            AccountingPostingService.reverse_journal_entry(disb.journal_entry, user=actor, reason=reason, request=request)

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
        return disb

    @classmethod
    @transaction.atomic
    def reverse_payroll_run(cls, run: PayrollRun, *, actor, reason: str = '', request=None) -> PayrollRun:
        run = PayrollRun.objects.select_for_update().get(pk=run.pk)
        if run.status == 'reversed':
            raise ValidationError("كشف المرتبات معكوس بالفعل.")
        if PayrollDisbursement.objects.filter(payroll_entry__payroll_run=run, is_reversed=False).exists():
            raise ValidationError("لا يمكن عكس كشف مرتبات به سندات صرف نشطة. يرجى عكس سندات الصرف أولاً.")
        FiscalPeriodService.assert_period_open(timezone.localdate())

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

            # Restore deducted advance installments
            for inst in entry.advance_installments.select_for_update().select_related('advance'):
                adv = EmployeeAdvance.objects.select_for_update().get(pk=inst.advance_id)
                restored = inst.paid_amount
                inst.paid_amount = Decimal('0.00')
                inst.status = 'pending'
                inst.payroll_entry = None
                inst.save(update_fields=['paid_amount', 'status', 'payroll_entry'])
                adv.repaid_amount = max(Decimal('0.00'), _q2(adv.repaid_amount - restored))
                adv.remaining_amount = _q2(adv.amount - adv.repaid_amount)
                adv.status = 'disbursed' if adv.repaid_amount <= 0 else 'partially_repaid'
                adv.save(update_fields=['repaid_amount', 'remaining_amount', 'status'])

        if run.accrual_journal_entry_id and run.accrual_journal_entry.status == 'posted':
            AccountingPostingService.reverse_journal_entry(run.accrual_journal_entry, user=actor, reason=reason, request=request)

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
        eos.save()

        gross_ent = _q2(eos.prorated_salary + eos.leave_encashment + eos.other_entitlements - eos.other_deductions)
        acc_cfg = AccountingPostingService.get_settings()
        lines_data = []
        if gross_ent > 0:
            lines_data.append({'account': acc_cfg.salaries_expense_account or '6100', 'debit': gross_ent, 'credit': Decimal('0.00'), 'employee': employee})
        if eos.advance_recovery > 0:
            open_advs = list(
                EmployeeAdvance.objects.select_for_update()
                .filter(employee=employee, status__in=('disbursed', 'partially_repaid'))
                .order_by('advance_date', 'id')
            )
            total_open_adv = sum((a.remaining_amount for a in open_advs), Decimal('0.00'))
            if eos.advance_recovery > total_open_adv:
                raise ValidationError(
                    f"قيمة استرداد السلف ({eos.advance_recovery:,.2f}) تتجاوز رصيد السلف المفتوحة ({total_open_adv:,.2f})."
                )
            rem_rec = eos.advance_recovery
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
                rem_rec = _q2(rem_rec - apply_amt)
            lines_data.append({'account': acc_cfg.employee_advances_account or '1400', 'debit': Decimal('0.00'), 'credit': eos.advance_recovery, 'employee': employee})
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
            if rep_vault.current_balance < eos.custody_recovery:
                raise ValidationError(
                    f"رصيد عهدة المندوب ({rep_vault.current_balance:,.2f}) أقل من قيمة تسوية العهدة ({eos.custody_recovery:,.2f})."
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
                if vault.current_balance < eos.net_settlement:
                    raise ValidationError("رصيد الخزنة لا يكفي لصرف تسوية نهاية الخدمة.")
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

        if len(lines_data) >= 2:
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

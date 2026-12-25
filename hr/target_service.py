"""
Role-Based Sales Targets & Incentives Service (`hr.RoleSalesTargetRule` & `hr.EmployeeIncentiveAward`).

Confirmed Business Decision A5:
- Qualifying orders: ALL non-cancelled and non-rejected `SalesOrder` records (`exclude(status__in=['cancelled', 'rejected'])`),
  measured by `order_date` in `[period_start, period_end]`.
- Net of qualifying returns (`SalesReturnOrder` with `status__in=['approved', 'delivered', 'settled']`,
  measured by `order_date` in `[period_start, period_end]`), attributed to the original representative via
  `Coalesce('sales_order__created_by_id', 'created_by_id')`.
- Always computed live from SQL operational records (zero duplicated sales totals).
- Explicit confirmation required before pushing incentives to Payroll (`hr:targets/apply_payroll`),
  with strict duplicate-period payout prevention.
"""

from datetime import date
from master_data.formatting import get_currency_symbol as _curr
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.permissions import can_user_access_object, get_scoped_queryset, has_perm_or_admin
from accounts.services import AuditLogService
from hr.models import (
    Employee,
    EmployeeIncentiveAward,
    PayrollRun,
    RoleSalesTargetRule,
)
from sales.models import SalesOrder, SalesReturnOrder

ZERO = Decimal('0.00')
TWO_DP = Decimal('0.01')


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


class TargetIncentiveService:
    @classmethod
    def _next_award_number(cls, year: int) -> str:
        prefix = f"INC-{year}-"
        last_val = (
            EmployeeIncentiveAward.objects.select_for_update()
            .filter(award_number__startswith=prefix)
            .aggregate(m=Max('award_number'))['m']
        )
        seq = 1
        if last_val:
            try:
                seq = int(last_val.split('-')[-1]) + 1
            except (ValueError, IndexError):
                seq = EmployeeIncentiveAward.objects.filter(award_number__startswith=prefix).count() + 1
        return f"{prefix}{seq:04d}"

    @classmethod
    def get_active_rules_for_period(cls, period_start: date, period_end: date, role_id: Optional[int] = None):
        qs = (
            RoleSalesTargetRule.objects.select_related('role')
            .filter(is_active=True, effective_from__lte=period_end)
            .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=period_start))
            .order_by('role__display_name', '-effective_from', '-id')
        )
        if role_id:
            qs = qs.filter(role_id=role_id)
        return qs

    @classmethod
    def _evaluate_rule(
        cls,
        rule: RoleSalesTargetRule,
        actual_count: int,
        actual_net_sales: Decimal,
    ) -> Tuple[bool, Decimal, Decimal]:
        """Returns (is_eligible, achievement_pct, incentive_amount)."""
        t_cnt = int(rule.target_orders_count or 0)
        t_val = _q2(rule.target_orders_value)

        cnt_met = (t_cnt > 0 and actual_count >= t_cnt) or (t_cnt == 0 and actual_count > 0)
        val_met = (t_val > ZERO and actual_net_sales >= t_val) or (t_val == ZERO and actual_net_sales > ZERO)

        cnt_pct = _q2((Decimal(actual_count) / Decimal(t_cnt)) * Decimal('100')) if t_cnt > 0 else ZERO
        val_pct = _q2((actual_net_sales / t_val) * Decimal('100')) if t_val > ZERO else ZERO

        if rule.metric_mode == 'order_count':
            eligible = t_cnt > 0 and actual_count >= t_cnt
            ach_pct = cnt_pct
        elif rule.metric_mode == 'order_value':
            eligible = t_val > ZERO and actual_net_sales >= t_val
            ach_pct = val_pct
        elif rule.metric_mode == 'both_required':
            eligible = (t_cnt > 0 and actual_count >= t_cnt) and (t_val > ZERO and actual_net_sales >= t_val)
            ach_pct = min(cnt_pct, val_pct) if (t_cnt > 0 and t_val > ZERO) else max(cnt_pct, val_pct)
        else:  # 'either'
            eligible = (t_cnt > 0 and actual_count >= t_cnt) or (t_val > ZERO and actual_net_sales >= t_val)
            ach_pct = max(cnt_pct, val_pct)

        if not eligible:
            return False, ach_pct, ZERO

        if rule.incentive_calc_type == 'fixed_amount':
            inc = _q2(rule.incentive_value)
        elif rule.incentive_calc_type == 'percent_of_sales':
            inc = _q2(actual_net_sales * (_q2(rule.incentive_value) / Decimal('100')))
        elif rule.incentive_calc_type == 'percent_of_excess':
            excess = max(ZERO, actual_net_sales - t_val)
            inc = _q2(excess * (_q2(rule.incentive_value) / Decimal('100')))
        else:
            inc = ZERO

        if rule.max_incentive_cap is not None and inc > rule.max_incentive_cap:
            inc = _q2(rule.max_incentive_cap)
        return True, ach_pct, max(ZERO, inc)

    @classmethod
    def calculate_achievements(
        cls,
        user,
        *,
        period_start: date,
        period_end: date,
        role_id: Optional[int] = None,
        role_ids: Optional[List[int]] = None,
        area_ids: Optional[List[int]] = None,
        brick_ids: Optional[List[int]] = None,
        branch_id: Optional[int] = None,
        branch_ids: Optional[List[int]] = None,
        rule_id: Optional[int] = None,
        rule_ids: Optional[List[int]] = None,
        employee_id: Optional[int] = None,
    ) -> Dict:
        eff_role_ids = list(role_ids or [])
        if role_id and role_id not in eff_role_ids:
            eff_role_ids.append(role_id)
        eff_branch_ids = list(branch_ids or [])
        if branch_id and branch_id not in eff_branch_ids:
            eff_branch_ids.append(branch_id)
        eff_rule_ids = list(rule_ids or [])
        if rule_id and rule_id not in eff_rule_ids:
            eff_rule_ids.append(rule_id)

        rules_qs = cls.get_active_rules_for_period(
            period_start, period_end,
            role_id=eff_role_ids[0] if len(eff_role_ids) == 1 else None,
        )
        if len(eff_role_ids) > 1:
            rules_qs = rules_qs.filter(role_id__in=eff_role_ids)
        if eff_rule_ids:
            rules_qs = rules_qs.filter(pk__in=eff_rule_ids)
        rules_list = list(rules_qs)

        # Latest active rule per role_id (unless explicit rule_id selected)
        rule_by_role: Dict[int, RoleSalesTargetRule] = {}
        for r in rules_list:
            if r.role_id not in rule_by_role:
                rule_by_role[r.role_id] = r

        emp_qs = get_scoped_queryset(
            Employee.objects.filter(employment_status='active').select_related('user', 'user__role', 'role', 'assigned_branch', 'region', 'brick'),
            user, 'employee', 'view'
        )
        if employee_id:
            emp_qs = emp_qs.filter(pk=employee_id)
        if eff_role_ids:
            emp_qs = emp_qs.filter(Q(role_id__in=eff_role_ids) | Q(user__role_id__in=eff_role_ids))
        if area_ids:
            emp_qs = emp_qs.filter(Q(region_id__in=area_ids) | Q(assigned_branch__area_id__in=area_ids))
        if brick_ids:
            emp_qs = emp_qs.filter(Q(brick_id__in=brick_ids) | Q(assigned_branch__brick_id__in=brick_ids))
        if eff_branch_ids:
            emp_qs = emp_qs.filter(assigned_branch_id__in=eff_branch_ids)

        employees = list(emp_qs.order_by('employee_code'))
        matched_pairs = []
        user_ids = []
        for emp in employees:
            eff_role_id = emp.role_id or (emp.user.role_id if emp.user_id else None)
            rule = rule_by_role.get(eff_role_id)
            if not rule:
                continue
            matched_pairs.append((emp, rule))
            if emp.user_id:
                user_ids.append(emp.user_id)

        # Two single-pass SQL aggregations scoped strictly by eligible HR employees' user_ids
        # (HR Managers with hr:targets/view do NOT need sales module view scope to calculate HR incentives)
        from master_data.module_registry import is_module_enabled
        orders_map: Dict[int, Dict] = {}
        returns_map: Dict[int, Decimal] = {}
        if user_ids and is_module_enabled('sales'):
            so_qs = SalesOrder.objects.exclude(status__in=['cancelled', 'rejected']).filter(
                order_date__gte=period_start,
                order_date__lte=period_end,
                created_by_id__in=user_ids,
            )
            for row in so_qs.values('created_by_id').annotate(cnt=Count('id'), gross=Sum('grand_total')):
                orders_map[row['created_by_id']] = {
                    'cnt': int(row['cnt'] or 0),
                    'gross': _q2(row['gross']),
                }

            ret_qs = (
                SalesReturnOrder.objects.filter(
                    SalesOrder.eligible_return_q(),
                    order_date__gte=period_start,
                    order_date__lte=period_end,
                )
                .annotate(attr_user_id=Coalesce('sales_order__created_by_id', 'created_by_id'))
                .filter(attr_user_id__in=user_ids)
            )
            for row in ret_qs.values('attr_user_id').annotate(ret_total=Sum('grand_total')):
                returns_map[row['attr_user_id']] = _q2(row['ret_total'])

        # Existing non-cancelled awards for this exact period
        emp_ids = [e.pk for e, _ in matched_pairs]
        existing_awards: Dict[Tuple[int, int], EmployeeIncentiveAward] = {}
        if emp_ids:
            for aw in EmployeeIncentiveAward.objects.filter(
                employee_id__in=emp_ids,
                period_start=period_start,
                period_end=period_end,
            ).exclude(status='cancelled').select_related('payroll_entry__payroll_run'):
                existing_awards[(aw.employee_id, aw.target_rule_id)] = aw

        rows = []
        eligible_count = 0
        awarded_count = 0
        total_eligible_incentive = ZERO

        for emp, rule in matched_pairs:
            o_info = orders_map.get(emp.user_id, {'cnt': 0, 'gross': ZERO}) if emp.user_id else {'cnt': 0, 'gross': ZERO}
            gross = o_info['gross']
            ret_val = returns_map.get(emp.user_id, ZERO) if emp.user_id else ZERO
            net_sales = max(ZERO, _q2(gross - ret_val)) if rule.deduct_returns else gross
            cnt = o_info['cnt']

            is_eligible, ach_pct, calc_inc = cls._evaluate_rule(rule, cnt, net_sales)
            existing = existing_awards.get((emp.pk, rule.pk))
            if is_eligible:
                eligible_count += 1
                total_eligible_incentive += calc_inc
            if existing:
                awarded_count += 1

            rows.append({
                'employee': emp,
                'rule': rule,
                'actual_orders_count': cnt,
                'orders_count': cnt,
                'actual_gross_sales': gross,
                'actual_returns_value': ret_val,
                'actual_net_sales': net_sales,
                'net_orders_value': net_sales,
                'target_orders_count': rule.target_orders_count,
                'target_orders_value': rule.target_orders_value,
                'achievement_pct': ach_pct,
                'is_eligible': is_eligible,
                'achieved': is_eligible,
                'calculated_incentive': calc_inc,
                'incentive_amount': calc_inc,
                'existing_award': existing,
                'already_awarded': existing is not None,
                'can_apply': bool(is_eligible and calc_inc > ZERO and existing is None),
            })

        return {
            'rules': rules_list,
            'rows': rows,
            'eligible_count': eligible_count,
            'achieved_count': eligible_count,
            'awarded_count': awarded_count,
            'total_eligible_incentive': total_eligible_incentive,
        }

    @classmethod
    @transaction.atomic
    def apply_incentives_to_payroll(
        cls,
        *,
        actor,
        employee_ids: List[int],
        period_start: date,
        period_end: date,
        payroll_year: int,
        payroll_month: int,
        rule_id: Optional[int] = None,
        notes: str = '',
        request=None,
    ) -> Tuple[List[EmployeeIncentiveAward], List[str]]:
        if not has_perm_or_admin(actor, 'hr:targets/apply_payroll'):
            raise ValidationError("ليس لديك صلاحية اعتماد وإدراج حوافز الأهداف في المرتبات.")
        if not employee_ids:
            raise ValidationError("يرجى اختيار موظف واحد على الأقل.")

        from hr.models import PayrollRun
        finalized_run = PayrollRun.objects.filter(
            year=payroll_year,
            month=payroll_month,
            status__in=('approved', 'partially_paid', 'paid'),
        ).first()
        if finalized_run:
            raise ValidationError(
                f"كشف مرتبات {payroll_year}-{payroll_month:02d} ({finalized_run.run_code}) معتمد/مصروف بالفعل ولا يمكن إضافة حوافز إليه. يرجى اختيار شهر مرتب مفتوح."
            )

        calc = cls.calculate_achievements(
            actor,
            period_start=period_start,
            period_end=period_end,
            rule_id=rule_id,
        )
        row_by_emp = {r['employee'].pk: r for r in calc['rows']}

        created_awards: List[EmployeeIncentiveAward] = []
        skipped_msgs: List[str] = []

        for eid in employee_ids:
            row = row_by_emp.get(int(eid))
            if not row:
                skipped_msgs.append(f"الموظف #{eid} غير مؤهل أو خارج نطاقك.")
                continue
            emp = row['employee']
            rule = row['rule']
            if not can_user_access_object(actor, emp, 'manage'):
                skipped_msgs.append(f"{emp.full_name}: خارج نطاق الإدارة.")
                continue
            if not row['is_eligible'] or row['calculated_incentive'] <= ZERO:
                skipped_msgs.append(f"{emp.full_name}: لم يحقق الهدف المطلوب.")
                continue

            # Row-locked overlapping-period duplicate-payout guard
            dup = (
                EmployeeIncentiveAward.objects.select_for_update()
                .filter(
                    employee=emp,
                    target_rule=rule,
                    period_start__lte=period_end,
                    period_end__gte=period_start,
                )
                .exclude(status='cancelled')
                .exists()
            )
            if dup:
                skipped_msgs.append(f"{emp.full_name}: تم صرف/اعتماد حافز لفترة متداخلة مسبقاً.")
                continue

            eff_role = emp.role or (emp.user.role if emp.user_id else None)
            award = EmployeeIncentiveAward.objects.create(
                award_number=cls._next_award_number(payroll_year),
                employee=emp,
                target_rule=rule,
                period_start=period_start,
                period_end=period_end,
                payroll_year=payroll_year,
                payroll_month=payroll_month,
                role_snapshot=eff_role,
                branch_snapshot=emp.assigned_branch,
                target_orders_count_snapshot=rule.target_orders_count,
                actual_orders_count=row['actual_orders_count'],
                target_orders_value_snapshot=rule.target_orders_value,
                actual_gross_sales=row['actual_gross_sales'],
                actual_returns_value=row['actual_returns_value'],
                actual_net_sales=row['actual_net_sales'],
                achievement_pct=row['achievement_pct'],
                incentive_amount=row['calculated_incentive'],
                rule_snapshot={
                    'rule_name': rule.name,
                    'metric_mode': rule.metric_mode,
                    'incentive_calc_type': rule.incentive_calc_type,
                    'incentive_value': str(rule.incentive_value),
                    'deduct_returns': rule.deduct_returns,
                },
                status='confirmed',
                confirmed_by=actor,
                confirmed_at=timezone.now(),
                notes=(notes or '').strip(),
            )
            created_awards.append(award)

            AuditLogService.log(
                action_type='HR_INCENTIVE_APPLIED',
                module='hr',
                actor=actor,
                record_id=award.pk,
                record_name=award.award_number,
                new_values={
                    'employee': emp.employee_code,
                    'payroll_period': f"{payroll_year}-{payroll_month:02d}",
                    'incentive_amount': str(award.incentive_amount),
                },
                description=f"اعتماد حافز تحقيق هدف ({award.award_number}) للموظف {emp.full_name} بقيمة {award.incentive_amount:,.2f} {_curr()} لراتب {payroll_year}-{payroll_month:02d}",
                request=request,
            )
            try:
                from notifications.services import NotificationService
                NotificationService.emit(
                    event_code='hr.incentive_applied_to_payroll',
                    target_obj=award,
                    actor=actor,
                    title=f"اعتماد حافز تحقيق الهدف ({award.award_number})",
                    body=f"تم اعتماد حافز مبيعات بقيمة {award.incentive_amount:,.2f} {_curr()} لإدراجه في كشف مرتبات {payroll_year}-{payroll_month:02d}.",
                    dedupe_key=f"hr.incentive_applied_to_payroll:{award.pk}",
                )
            except Exception:
                pass

        # If a draft PayrollRun already exists for (payroll_year, payroll_month), auto-sync it cleanly
        if created_awards:
            draft_run = PayrollRun.objects.filter(year=payroll_year, month=payroll_month, status='draft').first()
            if draft_run:
                from hr.payroll_service import PayrollService
                PayrollService.sync_draft_run(draft_run, actor=actor)

        return created_awards, skipped_msgs

    @classmethod
    @transaction.atomic
    def cancel_award(
        cls,
        award: EmployeeIncentiveAward,
        *,
        actor,
        reason: str = '',
        request=None,
    ) -> EmployeeIncentiveAward:
        if not has_perm_or_admin(actor, 'hr:targets/apply_payroll'):
            raise ValidationError("ليس لديك صلاحية إلغاء حوافز الأهداف.")
        aw = EmployeeIncentiveAward.objects.select_for_update().select_related(
            'employee', 'target_rule', 'payroll_entry__payroll_run'
        ).get(pk=award.pk)
        if not can_user_access_object(actor, aw, 'manage'):
            raise ValidationError("حافز الهدف خارج نطاق الصلاحيات الخاص بك.")
        if aw.status == 'cancelled':
            raise ValidationError("حافز الهدف ملغى بالفعل.")
        if aw.status == 'applied' or (aw.payroll_entry_id and aw.payroll_entry.payroll_run.status != 'draft'):
            raise ValidationError("لا يمكن إلغاء حافز هدف مدرج بالفعل في كشف مرتبات معتمد.")

        draft_run = aw.payroll_entry.payroll_run if (aw.payroll_entry_id and aw.payroll_entry.payroll_run.status == 'draft') else None
        clean_reason = (reason or '').strip()
        prev_status = aw.status
        aw.status = 'cancelled'
        aw.payroll_entry = None
        if clean_reason:
            aw.notes = f"{aw.notes}\nإلغاء: {clean_reason}".strip() if aw.notes else f"إلغاء: {clean_reason}"
        aw.save(update_fields=['status', 'payroll_entry', 'notes'])

        if draft_run is not None:
            from hr.payroll_service import PayrollService
            PayrollService.sync_draft_run(draft_run, actor=actor, request=request)

        AuditLogService.log(
            action_type='HR_INCENTIVE_CANCELLED',
            module='hr',
            actor=actor,
            record_id=aw.pk,
            record_name=aw.award_number,
            previous_values={'status': prev_status, 'amount': str(aw.incentive_amount)},
            new_values={'status': 'cancelled'},
            reason=clean_reason,
            description=f"إلغاء حافز هدف مبيعات ({aw.award_number}) للموظف {aw.employee.full_name} بقيمة {aw.incentive_amount:,.2f} {_curr()}",
            request=request,
        )
        return aw

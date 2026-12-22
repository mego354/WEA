"""
Views for Role-Based Sales Targets & Payroll Incentives (`/hr/targets/*`).
"""

from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import Role
from accounts.permissions import get_scoped_queryset, has_perm_or_admin, require_permission
from accounts.services import AuditLogService
from hr.models import CompanyBranch, EmployeeIncentiveAward, RoleSalesTargetRule
from hr.target_service import TargetIncentiveService
from master_data.date_filter_utils import resolve_date_range
from master_data.filter_utils import resolve_scoped_area_brick_filters
from master_data.validation_utils import parse_decimal_input


@require_permission('hr:targets/view')
def targets_list(request):
    today = timezone.localdate()
    start_date, end_date, preset, start_str, end_str = resolve_date_range(request, default_preset='this_month')
    if not start_date:
        start_date = date(today.year, today.month, 1)
    if not end_date:
        end_date = today

    selected_area_ids, selected_brick_ids, _, _ = resolve_scoped_area_brick_filters(request, 'hr')
    role_id = int(request.GET['role']) if request.GET.get('role', '').isdigit() else None
    branch_id = int(request.GET['branch']) if request.GET.get('branch', '').isdigit() else None
    rule_id = int(request.GET['rule']) if request.GET.get('rule', '').isdigit() else None
    search = request.GET.get('search', '').strip()

    calc = TargetIncentiveService.calculate_achievements(
        request.user,
        period_start=start_date,
        period_end=end_date,
        role_id=role_id,
        area_ids=selected_area_ids or None,
        brick_ids=selected_brick_ids or None,
        branch_id=branch_id,
        rule_id=rule_id,
    )
    if search:
        s_low = search.lower()
        calc['rows'] = [
            r for r in calc['rows']
            if s_low in (r['employee'].full_name or '').lower()
            or s_low in (r['employee'].employee_code or '').lower()
            or s_low in (r['rule'].name or '').lower()
        ]
        calc['achieved_count'] = sum(1 for r in calc['rows'] if r['achieved'])
        calc['eligible_count'] = sum(1 for r in calc['rows'] if r['incentive_amount'] > 0)
        calc['total_eligible_incentive'] = sum((r['incentive_amount'] for r in calc['rows']), Decimal('0.00'))
    recent_awards = get_scoped_queryset(
        EmployeeIncentiveAward.objects.select_related('employee', 'target_rule', 'payroll_entry__payroll_run'),
        request.user, 'employeeincentiveaward', 'view'
    )[:30]

    from master_data.filter_utils import build_active_filters
    tgt_extra_chips = []
    if role_id and str(role_id).isdigit():
        r_obj = Role.objects.filter(pk=int(role_id)).first()
        if r_obj:
            tgt_extra_chips.append({'label': 'الدور', 'value': r_obj.display_name, 'param': 'role', 'remove_value': ''})
    if branch_id and str(branch_id).isdigit():
        b_obj = CompanyBranch.objects.filter(pk=int(branch_id)).first()
        if b_obj:
            tgt_extra_chips.append({'label': 'الفرع', 'value': b_obj.name, 'param': 'branch', 'remove_value': ''})
    if rule_id and str(rule_id).isdigit():
        rl_obj = RoleSalesTargetRule.objects.filter(pk=int(rule_id)).first()
        if rl_obj:
            tgt_extra_chips.append({'label': 'القاعدة', 'value': rl_obj.name, 'param': 'rule', 'remove_value': ''})
    active_filters = build_active_filters(
        search=search,
        date_preset=preset or '',
        default_date_preset='this_month',
        start_str=start_date.isoformat() if start_date else '',
        end_str=end_date.isoformat() if end_date else '',
        start_param='start_date',
        end_param='end_date',
        extra_chips=tgt_extra_chips,
    )
    return render(request, 'hr/targets_list.html', {
        'calc': calc,
        'search': search,
        'active_filters': active_filters,
        'rows': calc['rows'],
        'rules': calc['rules'],
        'all_rules': RoleSalesTargetRule.objects.select_related('role').order_by('role__display_name', '-effective_from'),
        'recent_awards': recent_awards,
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'branches': CompanyBranch.objects.filter(is_active=True).order_by('name'),
        'start_date': start_date,
        'end_date': end_date,
        'preset': preset,
        'selected_role': role_id,
        'selected_branch': branch_id,
        'selected_rule': rule_id,
        'payroll_year': end_date.year,
        'payroll_month': end_date.month,
        'metric_modes': RoleSalesTargetRule.METRIC_MODES,
        'calc_types': RoleSalesTargetRule.INCENTIVE_CALC_TYPES,
        'period_types': RoleSalesTargetRule.PERIOD_TYPES,
        'can_manage_rules': has_perm_or_admin(request.user, 'hr:targets/manage'),
        'can_apply_payroll': has_perm_or_admin(request.user, 'hr:targets/apply_payroll'),
        'today': today,
    })


@require_permission(['hr:targets/manage', 'settings:hr/manage'])
def target_rule_create(request):
    if request.method == 'POST':
        return target_rule_save(request)
    return render(request, 'hr/target_rule_form.html', {
        'is_edit': False,
        'rule': None,
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'metric_modes': RoleSalesTargetRule.METRIC_MODES,
        'calc_types': RoleSalesTargetRule.INCENTIVE_CALC_TYPES,
        'period_types': RoleSalesTargetRule.PERIOD_TYPES,
        'today': timezone.localdate(),
    })


@require_permission(['hr:targets/manage', 'settings:hr/manage'])
def target_rule_edit(request, pk):
    rule = get_object_or_404(RoleSalesTargetRule, pk=pk)
    if request.method == 'POST':
        post_copy = request.POST.copy()
        post_copy['rule_id'] = str(rule.pk)
        request.POST = post_copy
        return target_rule_save(request)
    return render(request, 'hr/target_rule_form.html', {
        'is_edit': True,
        'rule': rule,
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'metric_modes': RoleSalesTargetRule.METRIC_MODES,
        'calc_types': RoleSalesTargetRule.INCENTIVE_CALC_TYPES,
        'period_types': RoleSalesTargetRule.PERIOD_TYPES,
        'today': timezone.localdate(),
    })


@require_POST
@require_permission(['hr:targets/manage', 'settings:hr/manage'])
def target_rule_save(request):
    from hr.views import _safe_redirect
    raw_next = request.POST.get('next', '')
    try:
        rule_id = request.POST.get('rule_id')
        role = get_object_or_404(Role, pk=request.POST.get('role'))
        name = (request.POST.get('name') or '').strip()
        if not name:
            raise ValidationError("اسم قاعدة الهدف مطلوب.")
        eff_from = date.fromisoformat(request.POST.get('effective_from') or str(timezone.localdate()))
        eff_to_raw = (request.POST.get('effective_to') or '').strip()
        eff_to = date.fromisoformat(eff_to_raw) if eff_to_raw else None
        if eff_to and eff_to < eff_from:
            raise ValidationError("تاريخ الانتهاء يجب أن يكون بعد أو يساوي تاريخ البداية.")

        metric_mode = request.POST.get('metric_mode', 'order_value')
        if metric_mode not in dict(RoleSalesTargetRule.METRIC_MODES):
            raise ValidationError("معيار احتساب الهدف غير صالح.")
        incentive_calc_type = request.POST.get('incentive_calc_type', 'fixed_amount')
        if incentive_calc_type not in dict(RoleSalesTargetRule.INCENTIVE_CALC_TYPES):
            raise ValidationError("نوع احتساب الحافز غير صالح.")
        period_type = request.POST.get('period_type', 'monthly')
        if period_type not in dict(RoleSalesTargetRule.PERIOD_TYPES):
            raise ValidationError("دورية الهدف غير صالحة.")

        target_val = parse_decimal_input(request.POST.get('target_orders_value') or '0', required=False, default=Decimal('0.00'))
        incentive_val = parse_decimal_input(request.POST.get('incentive_value') or '0', required=False, default=Decimal('0.00'))
        cap_raw = (request.POST.get('max_incentive_cap') or '').strip()
        cap_val = parse_decimal_input(cap_raw, required=False) if cap_raw else None
        if target_val < Decimal('0.00') or incentive_val < Decimal('0.00') or (cap_val is not None and cap_val < Decimal('0.00')):
            raise ValidationError("لا يمكن أن تكون قيم الهدف أو الحافز أو الحد الأقصى سالبة.")

        data = {
            'name': name,
            'role': role,
            'period_type': period_type,
            'metric_mode': metric_mode,
            'target_orders_count': max(0, int(request.POST.get('target_orders_count') or 0)),
            'target_orders_value': target_val,
            'deduct_returns': request.POST.get('deduct_returns') == 'on',
            'incentive_calc_type': incentive_calc_type,
            'incentive_value': incentive_val,
            'max_incentive_cap': cap_val,
            'effective_from': eff_from,
            'effective_to': eff_to,
            'is_active': request.POST.get('is_active') == 'on',
            'notes': (request.POST.get('notes') or '').strip(),
        }
        if rule_id:
            rule = get_object_or_404(RoleSalesTargetRule, pk=rule_id)
            for k, v in data.items():
                setattr(rule, k, v)
            rule.save()
            messages.success(request, f"تم تحديث قاعدة الهدف ({rule.name}).")
        else:
            data['created_by'] = request.user
            rule = RoleSalesTargetRule.objects.create(**data)
            messages.success(request, f"تم إنشاء قاعدة الهدف ({rule.name}) لدور ({role.display_name}).")
        AuditLogService.log(
            action_type='HR_TARGET_RULE_SAVED',
            module='hr',
            actor=request.user,
            record_id=rule.pk,
            record_name=rule.name,
            new_values={'role': role.name, 'metric_mode': rule.metric_mode, 'incentive_value': str(rule.incentive_value)},
            description=f"حفظ قاعدة هدف مبيعات ({rule.name}) لدور {role.display_name}",
            request=request,
        )
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, raw_next, 'hr_targets_list')


@require_POST
@require_permission('hr:targets/apply_payroll')
def targets_apply_to_payroll(request):
    from hr.views import _safe_redirect
    raw_next = request.POST.get('next', '')
    try:
        emp_ids = [int(x) for x in request.POST.getlist('employee_ids') if str(x).isdigit()]
        period_start = date.fromisoformat(request.POST['period_start'])
        period_end = date.fromisoformat(request.POST['period_end'])
        payroll_year = int(request.POST.get('payroll_year') or period_end.year)
        payroll_month = int(request.POST.get('payroll_month') or period_end.month)
        rule_id = int(request.POST['rule_id']) if request.POST.get('rule_id', '').isdigit() else None
        notes = request.POST.get('notes', '')

        created, skipped = TargetIncentiveService.apply_incentives_to_payroll(
            actor=request.user,
            employee_ids=emp_ids,
            period_start=period_start,
            period_end=period_end,
            payroll_year=payroll_year,
            payroll_month=payroll_month,
            rule_id=rule_id,
            notes=notes,
            request=request,
        )
        if created:
            total_inc = sum((a.incentive_amount for a in created), Decimal('0.00'))
            messages.success(
                request,
                f"تم اعتماد وإدراج {len(created)} حافز بإجمالي {total_inc:,.2f} ج.م لراتب {payroll_year}-{payroll_month:02d}."
            )
        if skipped:
            messages.warning(request, " | ".join(skipped[:5]))
        if not created and not skipped:
            messages.warning(request, "لم يتم تحديد موظفين مؤهلين لإدراج الحوافز.")
    except (ValidationError, ValueError, KeyError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, raw_next, 'hr_targets_list')


@require_POST
@require_permission(['hr:targets/manage', 'settings:hr/manage'])
def target_rule_delete(request, pk):
    from django.db.models.deletion import ProtectedError
    from hr.views import _safe_redirect
    rule = get_object_or_404(RoleSalesTargetRule, pk=pk)
    raw_next = request.POST.get('next', '')
    if EmployeeIncentiveAward.objects.filter(target_rule=rule).exists():
        rule.is_active = False
        rule.save(update_fields=['is_active', 'updated_at'])
        AuditLogService.log(
            action_type='HR_SETTINGS_UPDATED',
            module='hr',
            actor=request.user,
            record_id=rule.pk,
            record_name=rule.name,
            description=f"تعطيل قاعدة الهدف ({rule.name}) بدلاً من حذفها لوجود حوافز تاريخية مرتبطة بها",
            request=request,
        )
        messages.warning(request, f"تم تعطيل قاعدة الهدف ({rule.name}) بدلاً من حذفها حفاظاً على سجل الحوافز المصروفة.")
    else:
        try:
            r_name, r_pk = rule.name, rule.pk
            rule.delete()
            AuditLogService.log(
                action_type='HR_SETTINGS_UPDATED',
                module='hr',
                actor=request.user,
                record_id=r_pk,
                record_name=r_name,
                description=f"حذف قاعدة هدف مبيعات غير مستخدمة ({r_name})",
                request=request,
            )
            messages.success(request, f"تم حذف قاعدة الهدف ({r_name}) بنجاح.")
        except ProtectedError:
            rule.is_active = False
            rule.save(update_fields=['is_active', 'updated_at'])
            messages.warning(request, f"تم تعطيل قاعدة الهدف ({rule.name}) لوجود سجلات مرتبطة بها.")
    return _safe_redirect(request, raw_next, 'hr_targets_list')


@require_POST
@require_permission('hr:targets/apply_payroll')
def incentive_award_cancel(request, pk):
    from hr.views import _safe_redirect
    scoped = get_scoped_queryset(EmployeeIncentiveAward.objects.select_related('employee'), request.user, 'employeeincentiveaward', 'manage')
    award = get_object_or_404(scoped, pk=pk)
    raw_next = request.POST.get('next', '')
    try:
        TargetIncentiveService.cancel_award(
            award,
            actor=request.user,
            reason=(request.POST.get('reason') or '').strip(),
            request=request,
        )
        messages.success(request, f"تم إلغاء حافز الهدف ({award.award_number}) بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _safe_redirect(request, raw_next, 'hr_targets_list')

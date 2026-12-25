"""
Web-based HR Settings Hub (`/settings/hr/`):
  - General HR, Vacation Policy, Attendance GPS & Meeting Defaults (`HRSettings`)
  - Vacation Types (`LeaveType`) including separate vs deduct-from-parent configuration
  - Experience / Age / Disability Effective-Dated Entitlement Rules (`LeaveEntitlementRule`)
  - Public Holidays (`PublicHoliday`)
  - Work Schedules (`WorkSchedule`)
  - Company Branches & Geofences (`CompanyBranch`)
"""

from datetime import date, time
from master_data.formatting import get_currency_symbol as _curr
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import Role
from accounts.permissions import require_permission
from accounts.services import AuditLogService
from hr.models import (
    Administration,
    AttendancePenaltyRule,
    AttendanceRecord,
    CompanyBranch,
    Department,
    Employee,
    HRSettings,
    JobTitle,
    LeaveEntitlementRule,
    LeaveType,
    PublicHoliday,
    RoleSalaryDefault,
    RoleSalesTargetRule,
    WorkSchedule,
)
from hr.services import HRSeedService
from master_data.gps_utils import validate_gps_coordinates
from master_data.models import Area
from master_data.services import SettingsService
from master_data.validation_utils import parse_decimal_input


@require_permission('settings:hr/manage')
def hr_settings_view(request):
    hr_cfg = HRSeedService.ensure_defaults()
    tab = request.GET.get('tab', 'general')

    if request.method == 'POST':
        section = request.POST.get('section', 'general')
        try:
            if section == 'general':
                prev_gen = {
                    'weekend_days': hr_cfg.weekend_days,
                    'allow_self_leave_approval': hr_cfg.allow_self_leave_approval,
                    'max_future_booking_days': hr_cfg.max_future_booking_days,
                    'allow_complementary_half_day_overlap': hr_cfg.allow_complementary_half_day_overlap,
                    'lock_paid_leaves_in_finalized_payroll': hr_cfg.lock_paid_leaves_in_finalized_payroll,
                    'require_rejection_reason': hr_cfg.require_rejection_reason,
                    'require_cancellation_reason': hr_cfg.require_cancellation_reason,
                    'apply_rule_changes_to_pending_requests': hr_cfg.apply_rule_changes_to_pending_requests,
                    'sick_leave_default_paid_pct': str(hr_cfg.sick_leave_default_paid_pct),
                }
                weekends = [int(x) for x in request.POST.getlist('weekend_days') if str(x).isdigit()]
                if weekends:
                    hr_cfg.weekend_days = weekends
                hr_cfg.bracket_change_policy = request.POST.get('bracket_change_policy', hr_cfg.bracket_change_policy)
                hr_cfg.proration_rounding = request.POST.get('proration_rounding', hr_cfg.proration_rounding)
                # Global Configurable Vacation Policies
                hr_cfg.allow_self_leave_approval = request.POST.get('allow_self_leave_approval') == 'on'
                max_fut_raw = (request.POST.get('max_future_booking_days') or '').strip()
                if max_fut_raw:
                    max_fut_val = int(max_fut_raw)
                    if max_fut_val < 0:
                        raise ValidationError("الحد الأقصى للتقديم المسبق للإجازة لا يمكن أن يكون سالباً.")
                    hr_cfg.max_future_booking_days = max_fut_val
                else:
                    hr_cfg.max_future_booking_days = None
                hr_cfg.allow_complementary_half_day_overlap = request.POST.get('allow_complementary_half_day_overlap') == 'on'
                hr_cfg.lock_paid_leaves_in_finalized_payroll = request.POST.get('lock_paid_leaves_in_finalized_payroll') == 'on'
                hr_cfg.require_rejection_reason = request.POST.get('require_rejection_reason') == 'on'
                hr_cfg.require_cancellation_reason = request.POST.get('require_cancellation_reason') == 'on'
                hr_cfg.apply_rule_changes_to_pending_requests = request.POST.get('apply_rule_changes_to_pending_requests') == 'on'
                sick_pct_raw = (request.POST.get('sick_leave_default_paid_pct') or '').strip()
                if sick_pct_raw:
                    sick_pct_val = parse_decimal_input(sick_pct_raw, required=False, default=Decimal('100.00'))
                    if sick_pct_val < Decimal('0.00') or sick_pct_val > Decimal('100.00'):
                        raise ValidationError("نسبة أجر الإجازة المرضية الافتراضية يجب أن تكون بين 0 و 100%.")
                    hr_cfg.sick_leave_default_paid_pct = sick_pct_val

                hr_cfg.attendance_gps_verification_enabled = request.POST.get('attendance_gps_verification_enabled') == 'on'
                policy_val = request.POST.get('attendance_branch_validation_policy', 'assigned_branch_only')
                if policy_val in ('assigned_branch_only', 'any_company_branch'):
                    hr_cfg.attendance_branch_validation_policy = policy_val
                hr_cfg.default_attendance_gps_tolerance_m = max(
                    10, int(request.POST.get('default_attendance_gps_tolerance_m') or 150)
                )
                hr_cfg.attendance_gps_bypass_reason_mandatory = request.POST.get('attendance_gps_bypass_reason_mandatory') == 'on'
                hr_cfg.max_advance_percentage_of_salary = max(
                    Decimal('0.00'), parse_decimal_input(request.POST.get('max_advance_percentage_of_salary') or '100.00', required=False, default=Decimal('100.00'))
                )
                hr_cfg.allow_multiple_active_advances = request.POST.get('allow_multiple_active_advances') == 'on'
                hr_cfg.default_meeting_grace_minutes = max(0, int(request.POST.get('default_meeting_grace_minutes') or 10))
                hr_cfg.default_meeting_checkin_open_before_minutes = max(
                    0, int(request.POST.get('default_meeting_checkin_open_before_minutes') or 15)
                )
                hr_cfg.meeting_allow_checkin_full_duration = request.POST.get('meeting_allow_checkin_full_duration') == 'on'
                mtg_close_raw = (request.POST.get('default_meeting_checkin_close_after_minutes') or '').strip()
                if mtg_close_raw:
                    mtg_close_val = int(mtg_close_raw)
                    if mtg_close_val < 1:
                        raise ValidationError("مدة إغلاق تسجيل حضور الاجتماع بعد البداية يجب أن تكون دقيقة واحدة على الأقل.")
                    hr_cfg.default_meeting_checkin_close_after_minutes = mtg_close_val
                else:
                    hr_cfg.default_meeting_checkin_close_after_minutes = None
                hr_cfg.default_meeting_location_mode = request.POST.get('default_meeting_location_mode', 'branch')
                hr_cfg.default_meeting_reminder_minutes = max(1, int(request.POST.get('default_meeting_reminder_minutes') or 15))
                # Shift Attendance Window & Shared Grace/Lateness Calculation Mode
                hr_cfg.shift_enforce_checkin_window = request.POST.get('shift_enforce_checkin_window') == 'on'
                shift_open_raw = (request.POST.get('shift_checkin_open_before_minutes') or '').strip()
                hr_cfg.shift_checkin_open_before_minutes = max(0, int(shift_open_raw)) if shift_open_raw else 0
                late_calc_mode = request.POST.get('late_minutes_calculation_mode', 'from_start')
                if late_calc_mode in dict(HRSettings.LATE_MINUTES_CALC_MODES):
                    hr_cfg.late_minutes_calculation_mode = late_calc_mode
                # Configurable HR Working Period / Payroll Cycle
                use_custom_wp = request.POST.get('use_custom_working_period') == 'on'
                wp_start = int(request.POST.get('working_period_start_day') or 1)
                if wp_start < 1 or wp_start > 28:
                    raise ValidationError("يوم بداية فترة العمل الشهرية يجب أن يكون بين 1 و 28.")
                wp_label_mode = request.POST.get('working_period_label_mode', 'end_month')
                if wp_label_mode not in ('end_month', 'start_month'):
                    wp_label_mode = 'end_month'
                hr_cfg.use_custom_working_period = use_custom_wp
                hr_cfg.working_period_start_day = wp_start if use_custom_wp else 1
                hr_cfg.working_period_label_mode = wp_label_mode
                # Automatic Absence Detection settings
                hr_cfg.auto_absence_detection_enabled = request.POST.get('auto_absence_detection_enabled') == 'on'
                hr_cfg.auto_absence_skip_pending_leave = request.POST.get('auto_absence_skip_pending_leave') == 'on'
                hr_cfg.auto_absence_grace_hours_after_shift = max(
                    0, min(24, int(request.POST.get('auto_absence_grace_hours_after_shift') or 2))
                )
                hr_cfg.save()
                AuditLogService.log(
                    action_type='HR_SETTINGS_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=hr_cfg.pk,
                    record_name='HRSettings',
                    previous_values=prev_gen,
                    new_values={
                        'weekend_days': hr_cfg.weekend_days,
                        'allow_self_leave_approval': hr_cfg.allow_self_leave_approval,
                        'max_future_booking_days': hr_cfg.max_future_booking_days,
                        'allow_complementary_half_day_overlap': hr_cfg.allow_complementary_half_day_overlap,
                        'lock_paid_leaves_in_finalized_payroll': hr_cfg.lock_paid_leaves_in_finalized_payroll,
                        'require_rejection_reason': hr_cfg.require_rejection_reason,
                        'require_cancellation_reason': hr_cfg.require_cancellation_reason,
                        'apply_rule_changes_to_pending_requests': hr_cfg.apply_rule_changes_to_pending_requests,
                        'sick_leave_default_paid_pct': str(hr_cfg.sick_leave_default_paid_pct),
                        'use_custom_working_period': hr_cfg.use_custom_working_period,
                        'working_period_start_day': hr_cfg.working_period_start_day,
                        'working_period_label_mode': hr_cfg.working_period_label_mode,
                        'auto_absence_detection_enabled': hr_cfg.auto_absence_detection_enabled,
                        'meeting_allow_checkin_full_duration': hr_cfg.meeting_allow_checkin_full_duration,
                        'default_meeting_grace_minutes': hr_cfg.default_meeting_grace_minutes,
                        'default_meeting_checkin_close_after_minutes': hr_cfg.default_meeting_checkin_close_after_minutes,
                        'shift_enforce_checkin_window': hr_cfg.shift_enforce_checkin_window,
                        'shift_checkin_open_before_minutes': hr_cfg.shift_checkin_open_before_minutes,
                        'late_minutes_calculation_mode': hr_cfg.late_minutes_calculation_mode,
                    },
                    description='تحديث إعدادات الموارد البشرية العامة وسياسات الإجازات والحضور وفترة العمل',
                    request=request,
                )
                messages.success(request, "تم حفظ إعدادات الموارد البشرية بنجاح.")
                return redirect(f"{reverse('hr_settings')}?tab=general")

            elif section == 'penalties_settings':
                hr_cfg.auto_penalties_enabled = request.POST.get('auto_penalties_enabled') == 'on'
                def_st = request.POST.get('auto_penalty_default_status', 'pending')
                if def_st in ('pending', 'approved'):
                    hr_cfg.auto_penalty_default_status = def_st
                sal_basis = request.POST.get('auto_penalty_salary_basis', 'basic_only')
                if sal_basis in ('basic_only', 'basic_plus_allowances'):
                    hr_cfg.auto_penalty_salary_basis = sal_basis
                daily_cap_raw = (request.POST.get('auto_penalty_daily_cap_amount') or '').strip()
                hr_cfg.auto_penalty_daily_cap_amount = (
                    max(Decimal('0.00'), parse_decimal_input(daily_cap_raw, required=False))
                    if daily_cap_raw else None
                )
                monthly_cap_raw = (request.POST.get('auto_penalty_monthly_cap_days') or '').strip()
                hr_cfg.auto_penalty_monthly_cap_days = (
                    max(Decimal('0.00'), parse_decimal_input(monthly_cap_raw, required=False))
                    if monthly_cap_raw else None
                )
                hr_cfg.auto_penalty_replace_base_absence_deduction = (
                    request.POST.get('auto_penalty_replace_base_absence_deduction') == 'on'
                )
                hr_cfg.save()
                AuditLogService.log(
                    action_type='HR_SETTINGS_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=hr_cfg.pk,
                    record_name='HRSettings.penalties',
                    new_values={
                        'auto_penalties_enabled': hr_cfg.auto_penalties_enabled,
                        'auto_penalty_default_status': hr_cfg.auto_penalty_default_status,
                        'auto_penalty_salary_basis': hr_cfg.auto_penalty_salary_basis,
                        'auto_penalty_replace_base_absence_deduction': hr_cfg.auto_penalty_replace_base_absence_deduction,
                    },
                    description='تحديث إعدادات الجزاءات التلقائية للحضور والاجتماعات',
                    request=request,
                )
                messages.success(request, "تم حفظ إعدادات الجزاءات التلقائية بنجاح.")
                return redirect(f"{reverse('hr_settings')}?tab=penalties")

            elif section == 'penalty_rule_save':
                pr_id = (request.POST.get('pr_id') or '').strip()
                name = (request.POST.get('name') or '').strip()
                category = (request.POST.get('category') or '').strip()
                calc_type = (request.POST.get('calc_type') or '').strip()
                if not name:
                    raise ValidationError("اسم قاعدة الجزاء مطلوب.")
                if category not in dict(AttendancePenaltyRule.CATEGORY_CHOICES):
                    raise ValidationError("تصنيف قاعدة الجزاء غير صالح.")
                if calc_type not in dict(AttendancePenaltyRule.CALC_TYPE_CHOICES):
                    raise ValidationError("طريقة حساب الجزاء غير صالحة.")
                min_late = max(0, int(request.POST.get('min_late_minutes') or 0))
                max_late_raw = (request.POST.get('max_late_minutes') or '').strip()
                max_late = int(max_late_raw) if max_late_raw.isdigit() else None
                if max_late is not None and max_late < min_late:
                    raise ValidationError("الحد الأقصى لدقائق التأخير يجب أن يكون أكبر من أو يساوي الحد الأدنى.")
                occ_from = max(1, int(request.POST.get('occurrence_from') or 1))
                occ_to_raw = (request.POST.get('occurrence_to') or '').strip()
                occ_to = int(occ_to_raw) if occ_to_raw.isdigit() else None
                if occ_to is not None and occ_to < occ_from:
                    raise ValidationError("الحد الأقصى لعدد مرات التكرار يجب أن يكون أكبر من أو يساوي البداية.")
                val = parse_decimal_input(request.POST.get('value') or '0', required=False, default=Decimal('0.00'))
                if val < 0:
                    raise ValidationError("قيمة الجزاء لا يمكن أن تكون سالبة.")
                max_amt_raw = (request.POST.get('max_amount') or '').strip()
                max_amt = parse_decimal_input(max_amt_raw, required=False) if max_amt_raw else None
                if max_amt is not None and max_amt < 0:
                    raise ValidationError("الحد الأقصى لمبلغ الجزاء لا يمكن أن يكون سالباً.")
                eff_from = date.fromisoformat(request.POST.get('effective_from') or str(timezone.localdate()))
                eff_to_raw = (request.POST.get('effective_to') or '').strip()
                eff_to = date.fromisoformat(eff_to_raw) if eff_to_raw else None
                if eff_to and eff_to < eff_from:
                    raise ValidationError("تاريخ انتهاء السريان يجب أن يكون بعد أو يساوي تاريخ البداية.")
                priority = int(request.POST.get('priority') or 10)
                is_active = request.POST.get('is_active') == 'on'
                role_ids = [int(r) for r in request.POST.getlist('applies_to_roles') if str(r).isdigit()]

                pr_data = {
                    'name': name,
                    'category': category,
                    'is_active': is_active,
                    'min_late_minutes': min_late,
                    'max_late_minutes': max_late,
                    'occurrence_from': occ_from,
                    'occurrence_to': occ_to,
                    'calc_type': calc_type,
                    'value': val,
                    'max_amount': max_amt,
                    'priority': priority,
                    'effective_from': eff_from,
                    'effective_to': eff_to,
                    'notes': (request.POST.get('notes') or '').strip(),
                }
                if pr_id.isdigit():
                    pr = get_object_or_404(AttendancePenaltyRule, pk=int(pr_id))
                    for k, v in pr_data.items():
                        setattr(pr, k, v)
                    pr.save()
                else:
                    pr = AttendancePenaltyRule.objects.create(**pr_data)
                pr.applies_to_roles.set(role_ids)
                AuditLogService.log(
                    action_type='HR_SETTINGS_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=pr.pk,
                    record_name=pr.name,
                    new_values={'category': category, 'calc_type': calc_type, 'value': str(val), 'is_active': is_active},
                    description=f"حفظ قاعدة الجزاء التلقائي ({pr.name})",
                    request=request,
                )
                messages.success(request, f"تم حفظ قاعدة الجزاء ({pr.name}) بنجاح.")
                return redirect(f"{reverse('hr_settings')}?tab=penalties")

            elif section == 'penalty_rule_delete':
                pr = get_object_or_404(AttendancePenaltyRule, pk=request.POST.get('pr_id'))
                pr_pk, pr_name = pr.pk, pr.name
                pr.delete()
                AuditLogService.log(
                    action_type='HR_SETTINGS_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=pr_pk,
                    record_name=pr_name,
                    description=f"حذف قاعدة الجزاء التلقائي ({pr_name})",
                    request=request,
                )
                messages.success(request, f"تم حذف قاعدة الجزاء ({pr_name}) بنجاح.")
                return redirect(f"{reverse('hr_settings')}?tab=penalties")

            elif section == 'leave_type_save':
                lt_id = (request.POST.get('lt_id') or '').strip()
                code = (request.POST.get('code') or '').strip().lower()
                name = (request.POST.get('name') or '').strip()
                if not code or not name:
                    raise ValidationError("كود واسم نوع الإجازة مطلوبان.")
                dup_qs = LeaveType.objects.filter(code=code)
                if lt_id.isdigit():
                    dup_qs = dup_qs.exclude(pk=int(lt_id))
                if dup_qs.exists():
                    raise ValidationError(f"كود نوع الإجازة ({code}) مستخدم بالفعل لنوع إجازة آخر.")

                parent_raw = (request.POST.get('deducts_from_parent_type') or '').strip()
                parent_id = int(parent_raw) if parent_raw.isdigit() else None
                if lt_id.isdigit() and parent_id:
                    if int(lt_id) == parent_id:
                        raise ValidationError("لا يمكن ربط نوع الإجازة بخصم من نفسه.")
                    # Multi-hop circular chain detection (A -> B -> ... -> A)
                    visited = {int(lt_id)}
                    curr = LeaveType.objects.filter(pk=parent_id).only('id', 'deducts_from_parent_type_id').first()
                    while curr is not None:
                        if curr.pk in visited:
                            raise ValidationError("توجد علاقة دائرية غير صالحة في ربط الخصم من رصيد نوع إجازة آخر.")
                        visited.add(curr.pk)
                        if not curr.deducts_from_parent_type_id:
                            break
                        curr = LeaveType.objects.filter(pk=curr.deducts_from_parent_type_id).only('id', 'deducts_from_parent_type_id').first()

                def _opt_nonneg_int(field_key, label_ar):
                    raw = (request.POST.get(field_key) or '').strip()
                    if not raw:
                        return None
                    try:
                        val = int(raw)
                    except ValueError:
                        raise ValidationError(f"قيمة ({label_ar}) يجب أن تكون رقماً صحيحاً.")
                    if val < 0:
                        raise ValidationError(f"لا يمكن أن تكون قيمة ({label_ar}) سالبة.")
                    return val

                def _opt_nonneg_dec(field_key, label_ar):
                    raw = (request.POST.get(field_key) or '').strip()
                    if not raw:
                        return None
                    val = parse_decimal_input(raw, required=False)
                    if val is None:
                        raise ValidationError(f"قيمة ({label_ar}) غير صالحة.")
                    if val < Decimal('0.0'):
                        raise ValidationError(f"لا يمكن أن تكون قيمة ({label_ar}) سالبة.")
                    return val

                default_quota = parse_decimal_input(request.POST.get('default_annual_quota') or '0', required=False, default=Decimal('0.0'))
                if default_quota < Decimal('0.0'):
                    raise ValidationError("الرصيد السنوي الافتراضي لا يمكن أن يكون سالباً.")
                min_days_req = _opt_nonneg_dec('min_days_per_request', 'الحد الأدنى لمدة الطلب')
                max_consec = _opt_nonneg_int('max_consecutive_days', 'الحد الأقصى المتصل')
                if min_days_req is not None and max_consec is not None and min_days_req > Decimal(str(max_consec)):
                    raise ValidationError("الحد الأدنى لمدة الطلب يجب أن يكون أقل من أو يساوي الحد الأقصى المتصل.")
                min_notice = _opt_nonneg_int('min_notice_days', 'الحد الأدنى للإشعار المسبق') or 0
                max_backdate = _opt_nonneg_int('max_backdate_days', 'الحد الأقصى للأثر الرجعي')
                att_after = _opt_nonneg_dec('attachment_required_after_days', 'إلزام المرفق بعد أيام')
                max_neg = _opt_nonneg_dec('max_negative_balance_days', 'الحد الأقصى للرصيد السالب')
                max_carry = _opt_nonneg_dec('max_carryover_days', 'حد الترحيل')
                min_svc_m = _opt_nonneg_int('min_service_months_to_use', 'أدنى أشهر خدمة') or 0
                max_occ = _opt_nonneg_int('max_occurrences_career', 'حد مرات الاستخدام بالخدمة')
                max_req_yr = _opt_nonneg_int('max_requests_per_year', 'الحد الأقصى لعدد الطلبات سنوياً')

                is_paid = request.POST.get('is_paid') == 'on'
                paid_pct_raw = (request.POST.get('paid_percentage') or '').strip()
                if is_paid:
                    paid_pct = parse_decimal_input(paid_pct_raw or '100.00', required=False, default=Decimal('100.00'))
                    if paid_pct < Decimal('0.00') or paid_pct > Decimal('100.00'):
                        raise ValidationError("نسبة الأجر المدفوع يجب أن تكون بين 0 و 100%.")
                else:
                    paid_pct = Decimal('0.00')

                accrual_mode = (request.POST.get('accrual_mode') or 'annual_grant').strip()
                if accrual_mode not in dict(LeaveType.ACCRUAL_MODES):
                    accrual_mode = 'annual_grant'

                defaults = {
                    'code': code,
                    'name': name,
                    'is_paid': is_paid,
                    'paid_percentage': paid_pct,
                    'default_annual_quota': default_quota,
                    'accrual_mode': accrual_mode,
                    'requires_attachment': request.POST.get('requires_attachment') == 'on',
                    'attachment_required_after_days': att_after,
                    'requires_reason': request.POST.get('requires_reason') == 'on',
                    'allow_carry_over': request.POST.get('allow_carry_over') == 'on',
                    'max_carryover_days': max_carry,
                    'allow_half_day': request.POST.get('allow_half_day') == 'on',
                    'min_days_per_request': min_days_req,
                    'max_consecutive_days': max_consec,
                    'min_notice_days': min_notice,
                    'allow_backdated_requests': request.POST.get('allow_backdated_requests') == 'on',
                    'max_backdate_days': max_backdate,
                    'allow_negative_balance': request.POST.get('allow_negative_balance') == 'on',
                    'max_negative_balance_days': max_neg,
                    'max_requests_per_year': max_req_yr,
                    'counts_weekends_and_holidays': request.POST.get('counts_weekends_and_holidays') == 'on',
                    'deducts_from_parent_type_id': parent_id,
                    'min_service_months_to_use': min_svc_m,
                    'max_occurrences_career': max_occ,
                    'is_active': request.POST.get('is_active') == 'on',
                }
                prev_vals = {}
                if lt_id.isdigit():
                    lt = get_object_or_404(LeaveType, pk=int(lt_id))
                    prev_vals = {
                        'code': lt.code, 'name': lt.name, 'is_paid': lt.is_paid,
                        'paid_percentage': str(lt.paid_percentage), 'accrual_mode': lt.accrual_mode,
                        'allow_half_day': lt.allow_half_day, 'min_notice_days': lt.min_notice_days,
                        'allow_backdated_requests': lt.allow_backdated_requests,
                        'allow_negative_balance': lt.allow_negative_balance, 'is_active': lt.is_active,
                    }
                    for k, v in defaults.items():
                        setattr(lt, k, v)
                    lt.save()
                    messages.success(request, f"تم تحديث نوع الإجازة ({lt.name}).")
                else:
                    lt = LeaveType.objects.create(**defaults)
                    messages.success(request, f"تم إنشاء نوع الإجازة ({lt.name}).")
                AuditLogService.log(
                    action_type='LEAVE_RULE_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=lt.pk,
                    record_name=lt.code,
                    previous_values=prev_vals,
                    new_values={
                        'code': lt.code, 'name': lt.name, 'is_paid': lt.is_paid,
                        'paid_percentage': str(lt.paid_percentage), 'accrual_mode': lt.accrual_mode,
                        'allow_half_day': lt.allow_half_day, 'min_notice_days': lt.min_notice_days,
                        'allow_backdated_requests': lt.allow_backdated_requests,
                        'allow_negative_balance': lt.allow_negative_balance, 'is_active': lt.is_active,
                    },
                    description=f"حفظ نوع الإجازة وقيوده: {lt.name}",
                    request=request,
                )
                return redirect(f"{reverse('hr_settings')}?tab=leave_types")

            elif section == 'leave_type_toggle':
                lt = get_object_or_404(LeaveType, pk=request.POST.get('lt_id'))
                prev_active = lt.is_active
                lt.is_active = not lt.is_active
                lt.save(update_fields=['is_active'])
                AuditLogService.log(
                    action_type='LEAVE_RULE_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=lt.pk,
                    record_name=lt.code,
                    previous_values={'is_active': prev_active},
                    new_values={'is_active': lt.is_active},
                    description=f"{'تفعيل' if lt.is_active else 'تعطيل'} نوع الإجازة ({lt.name})",
                    request=request,
                )
                messages.success(request, f"تم {'تفعيل' if lt.is_active else 'تعطيل'} نوع الإجازة ({lt.name}).")
                return redirect(f"{reverse('hr_settings')}?tab=leave_types")

            elif section == 'apply_egypt_law_14_2025_preset':
                with transaction.atomic():
                    annual_lt, _ = LeaveType.objects.get_or_create(
                        code='annual',
                        defaults={'name': 'إجازة اعتيادية (سنوية)', 'is_paid': True, 'default_annual_quota': Decimal('21.0'), 'allow_carry_over': True},
                    )
                    eff_date = date(2025, 9, 1)
                    preset_rules = [
                        ('السنة الأولى (قانون العمل 14 لسنة 2025 - مادة 124)', Decimal('0.00'), Decimal('1.00'), None, False, Decimal('15.0'), 10),
                        ('من السنة الثانية حتى أقل من 10 سنوات (مادة 124)', Decimal('1.00'), Decimal('10.00'), None, False, Decimal('21.0'), 20),
                        ('10 سنوات خدمة فأكثر (مادة 124)', Decimal('10.00'), None, None, False, Decimal('30.0'), 30),
                        ('سن 50 عاماً فأكثر (مادة 124)', Decimal('0.00'), None, 50, False, Decimal('30.0'), 40),
                        ('الأشخاص ذوو الإعاقة (مادة 124)', Decimal('0.00'), None, None, True, Decimal('45.0'), 50),
                    ]
                    for r_name, min_y, max_y, min_age, disab, days_val, prio in preset_rules:
                        LeaveEntitlementRule.objects.update_or_create(
                            leave_type=annual_lt,
                            name=r_name,
                            defaults={
                                'min_service_years': min_y,
                                'max_service_years': max_y,
                                'min_age_years': min_age,
                                'requires_disability_flag': disab,
                                'annual_days': days_val,
                                'prorate_on_join': True,
                                'effective_from': eff_date,
                                'priority': prio,
                                'is_active': True,
                            },
                        )
                    # Ensure statutory leave types exist as configurable records (without mutating existing casual pool choice)
                    LeaveType.objects.get_or_create(
                        code='maternity',
                        defaults={
                            'name': 'إجازة وضع (مادة 54)',
                            'is_paid': True,
                            'default_annual_quota': Decimal('120.0'),
                            'requires_attachment': True,
                            'counts_weekends_and_holidays': True,
                            'max_occurrences_career': 3,
                            'is_active': True,
                        },
                    )
                    LeaveType.objects.get_or_create(
                        code='pilgrimage',
                        defaults={
                            'name': 'إجازة حج / زيارة بيت المقدس (مادة 130)',
                            'is_paid': True,
                            'default_annual_quota': Decimal('30.0'),
                            'requires_attachment': True,
                            'counts_weekends_and_holidays': True,
                            'min_service_months_to_use': 60,
                            'max_occurrences_career': 1,
                            'is_active': True,
                        },
                    )
                AuditLogService.log(
                    action_type='LEAVE_RULE_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=annual_lt.pk,
                    record_name='egypt_law_14_2025_preset',
                    description='تطبيق قالب قواعد قانون العمل المصري رقم 14 لسنة 2025 القابل للتعديل (بدون تعديل الأرصدة التاريخية)',
                    request=request,
                )
                messages.success(request, "تم تحميل قواعد استحقاق قانون العمل المصري رقم 14 لسنة 2025 بنجاح (قابلة للتعديل بالكامل ولم تتأثر الأرصدة التاريخية).")
                return redirect(f"{reverse('hr_settings')}?tab=rules")

            elif section == 'rule_save':
                rule_id = request.POST.get('rule_id')
                lt = get_object_or_404(LeaveType, pk=request.POST.get('leave_type'))
                name = (request.POST.get('name') or '').strip()
                if not name:
                    raise ValidationError("اسم قاعدة الاستحقاق مطلوب.")
                min_y = parse_decimal_input(request.POST.get('min_service_years') or '0', required=False, default=Decimal('0.00'))
                max_y_raw = (request.POST.get('max_service_years') or '').strip()
                max_y = parse_decimal_input(max_y_raw, required=False) if max_y_raw else None
                if max_y is not None and max_y <= min_y:
                    raise ValidationError("الحد الأقصى لسنوات الخبرة يجب أن يكون أكبر من الحد الأدنى.")
                eff_from = date.fromisoformat(request.POST.get('effective_from') or str(timezone.localdate()))
                eff_to_raw = (request.POST.get('effective_to') or '').strip()
                eff_to = date.fromisoformat(eff_to_raw) if eff_to_raw else None
                if eff_to and eff_to < eff_from:
                    raise ValidationError("تاريخ انتهاء السريان يجب أن يكون بعد أو يساوي تاريخ البداية.")

                data = {
                    'leave_type': lt,
                    'name': name,
                    'min_service_years': min_y,
                    'max_service_years': max_y,
                    'min_age_years': int(request.POST['min_age_years']) if request.POST.get('min_age_years') else None,
                    'requires_disability_flag': request.POST.get('requires_disability_flag') == 'on',
                    'annual_days': parse_decimal_input(request.POST.get('annual_days') or '0', required=True),
                    'prorate_on_join': request.POST.get('prorate_on_join') == 'on',
                    'effective_from': eff_from,
                    'effective_to': eff_to,
                    'priority': int(request.POST.get('priority') or 10),
                    'is_active': request.POST.get('is_active') == 'on',
                }
                if rule_id:
                    rule = get_object_or_404(LeaveEntitlementRule, pk=rule_id)
                    for k, v in data.items():
                        setattr(rule, k, v)
                    rule.save()
                    messages.success(request, f"تم تحديث قاعدة الاستحقاق ({rule.name}).")
                else:
                    rule = LeaveEntitlementRule.objects.create(**data)
                    messages.success(request, f"تم إضافة قاعدة الاستحقاق ({rule.name}).")
                AuditLogService.log(
                    action_type='LEAVE_RULE_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=rule.pk,
                    record_name=rule.name,
                    description=f"حفظ قاعدة استحقاق إجازة: {rule}",
                    request=request,
                )
                return redirect(f"{reverse('hr_settings')}?tab=rules")

            elif section == 'holiday_save':
                h_id = (request.POST.get('holiday_id') or '').strip()
                h_name = (request.POST.get('name') or '').strip()
                h_date = date.fromisoformat(request.POST['date'])
                if not h_name:
                    raise ValidationError("اسم العطلة الرسمية مطلوب.")
                if h_id.isdigit():
                    hol = get_object_or_404(PublicHoliday, pk=int(h_id))
                    if PublicHoliday.objects.filter(date=h_date).exclude(pk=hol.pk).exists():
                        raise ValidationError(f"توجد عطلة رسمية أخرى مسجلة بتاريخ {h_date}.")
                    prev_vals = {'name': hol.name, 'date': hol.date.isoformat()}
                    hol.name = h_name
                    hol.date = h_date
                    hol.save()
                    AuditLogService.log(
                        action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                        record_id=hol.pk, record_name=hol.name,
                        previous_values=prev_vals,
                        new_values={'name': hol.name, 'date': hol.date.isoformat()},
                        description=f"تحديث العطلة الرسمية ({hol.name} - {hol.date})", request=request,
                    )
                    messages.success(request, f"تم تحديث العطلة الرسمية ({hol.name} - {hol.date}).")
                else:
                    if PublicHoliday.objects.filter(date=h_date).exists():
                        raise ValidationError(f"توجد عطلة رسمية مسجلة بالفعل بتاريخ {h_date}.")
                    hol = PublicHoliday.objects.create(date=h_date, name=h_name)
                    AuditLogService.log(
                        action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                        record_id=hol.pk, record_name=hol.name,
                        new_values={'name': hol.name, 'date': hol.date.isoformat()},
                        description=f"إضافة عطلة رسمية ({hol.name} - {hol.date})", request=request,
                    )
                    messages.success(request, f"تم حفظ العطلة الرسمية ({hol.name} - {hol.date}).")
                return redirect(f"{reverse('hr_settings')}?tab=holidays")

            elif section == 'holiday_delete':
                hol = get_object_or_404(PublicHoliday, pk=request.POST.get('holiday_id'))
                h_pk, h_name, h_date = hol.pk, hol.name, hol.date.isoformat()
                hol.delete()
                AuditLogService.log(
                    action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                    record_id=h_pk, record_name=h_name,
                    previous_values={'name': h_name, 'date': h_date},
                    description=f"حذف العطلة الرسمية ({h_name} - {h_date})", request=request,
                )
                messages.success(request, f"تم حذف العطلة الرسمية ({h_name}).")
                return redirect(f"{reverse('hr_settings')}?tab=holidays")

            elif section == 'schedule_save':
                from hr.schedule_service import WorkScheduleService
                ws_id = request.POST.get('ws_id')
                existing_ws = get_object_or_404(WorkSchedule, pk=ws_id) if ws_id else None
                s_name = (request.POST.get('name') or '').strip()
                s_start = time.fromisoformat(request.POST['start_time'])
                s_end = time.fromisoformat(request.POST['end_time'])
                raw_days = [int(x) for x in request.POST.getlist('working_days') if str(x).isdigit()]
                break_min = int(request.POST.get('break_minutes') or 0)
                is_overnight = request.POST.get('is_overnight') == 'on'
                clean_days = WorkScheduleService.validate_schedule_data(
                    name=s_name,
                    start_time=s_start,
                    end_time=s_end,
                    working_days=raw_days or [6, 0, 1, 2, 3],
                    break_minutes=break_min,
                    is_overnight=is_overnight,
                )
                default_half = existing_ws.min_half_day_hours if existing_ws else Decimal('4.00')
                raw_half = (request.POST.get('min_half_day_hours') or '').strip()
                min_half_val = parse_decimal_input(raw_half, required=False, default=default_half) if raw_half else default_half
                if min_half_val < Decimal('0.50') or min_half_val > Decimal('24.00'):
                    raise ValidationError("الحد الأدنى لنصف اليوم يجب أن يكون بين 0.5 و 24 ساعة.")
                ws_data = {
                    'name': s_name,
                    'start_time': s_start,
                    'end_time': s_end,
                    'working_days': clean_days,
                    'break_minutes': break_min,
                    'is_overnight': is_overnight,
                    'grace_minutes': int(request.POST.get('grace_minutes') or 15),
                    'early_departure_grace_minutes': int(request.POST.get('early_departure_grace_minutes') or 15),
                    'min_half_day_hours': min_half_val,
                    'standard_work_hours': parse_decimal_input(request.POST.get('standard_work_hours') or '8.00', required=False, default=Decimal('8.00')),
                    'require_gps': request.POST.get('require_gps') == 'on',
                    'is_default': request.POST.get('is_default') == 'on',
                    'is_active': request.POST.get('is_active') == 'on',
                }
                if existing_ws:
                    ws = existing_ws
                    for k, v in ws_data.items():
                        setattr(ws, k, v)
                    ws.save()
                else:
                    ws = WorkSchedule.objects.create(**ws_data)
                if ws.is_default:
                    WorkSchedule.objects.exclude(pk=ws.pk).update(is_default=False)
                AuditLogService.log(
                    action_type='HR_SETTINGS_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=ws.pk,
                    record_name=ws.name,
                    new_values={'working_days': clean_days, 'break_minutes': break_min, 'min_half_day_hours': str(min_half_val), 'is_overnight': is_overnight, 'is_active': ws.is_active},
                    description=f"حفظ جدول العمل ({ws.name})",
                    request=request,
                )
                messages.success(request, f"تم حفظ جدول العمل ({ws.name}).")
                return redirect(f"{reverse('hr_settings')}?tab=schedules")

            elif section == 'schedule_toggle':
                ws = get_object_or_404(WorkSchedule, pk=request.POST.get('ws_id'))
                prev_active = ws.is_active
                ws.is_active = not ws.is_active
                if not ws.is_active and ws.is_default:
                    ws.is_default = False
                ws.save(update_fields=['is_active', 'is_default'])
                AuditLogService.log(
                    action_type='HR_SETTINGS_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=ws.pk,
                    record_name=ws.name,
                    previous_values={'is_active': prev_active},
                    new_values={'is_active': ws.is_active, 'is_default': ws.is_default},
                    description=f"{'تفعيل' if ws.is_active else 'تعطيل'} جدول العمل ({ws.name})",
                    request=request,
                )
                messages.success(request, f"تم {'تفعيل' if ws.is_active else 'تعطيل'} جدول العمل ({ws.name}).")
                return redirect(f"{reverse('hr_settings')}?tab=schedules")

            elif section == 'schedule_delete':
                from django.db import transaction
                from hr.models import EmployeeWorkScheduleHistory
                from hr.schedule_service import WorkScheduleService
                ws = get_object_or_404(WorkSchedule, pk=request.POST.get('ws_id'))
                reassign_raw = (request.POST.get('reassign_to') or '').strip()
                if reassign_raw.isdigit():
                    target_ws = WorkSchedule.objects.filter(pk=int(reassign_raw)).exclude(pk=ws.pk).first()
                    if not target_ws:
                        raise ValidationError("جدول العمل البديل المختار غير صالح.")
                    with transaction.atomic():
                        ws_pk, ws_name = ws.pk, ws.name
                        Employee.objects.filter(work_schedule=ws).update(work_schedule=target_ws)
                        EmployeeWorkScheduleHistory.objects.filter(schedule=ws).update(schedule=target_ws)
                        AttendanceRecord.objects.filter(schedule=ws).update(schedule=target_ws)
                        ws.delete()
                        AuditLogService.log(
                            action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                            record_id=ws_pk, record_name=ws_name,
                            new_values={'deleted': True, 'reassigned_to': target_ws.name},
                            description=f"نقل السجلات إلى ({target_ws.name}) وحذف جدول العمل ({ws_name}) نهائياً",
                            request=request,
                        )
                    messages.success(request, f"تم نقل السجلات إلى ({target_ws.name}) وحذف جدول العمل ({ws_name}) نهائياً.")
                else:
                    WorkScheduleService.delete_schedule(ws, actor=request.user, request=request)
                    messages.success(request, f"تم حذف جدول العمل ({ws.name}).")
                return redirect(f"{reverse('hr_settings')}?tab=schedules")

            elif section == 'branch_save':
                br_id = request.POST.get('branch_id')
                code = (request.POST.get('code') or '').strip().upper()
                name = (request.POST.get('name') or '').strip()
                if not code or not name:
                    raise ValidationError("كود واسم الفرع مطلوبان.")
                lat_d, lng_d = validate_gps_coordinates(request.POST.get('latitude'), request.POST.get('longitude'))
                tol_raw = (request.POST.get('gps_tolerance_meters') or '').strip()
                br_data = {
                    'code': code,
                    'name': name,
                    'area_id': request.POST.get('area') or None,
                    'brick_id': request.POST.get('brick') or None,
                    'address': (request.POST.get('address') or '').strip(),
                    'latitude': lat_d,
                    'longitude': lng_d,
                    'gps_tolerance_meters': int(tol_raw) if tol_raw else None,
                    'is_active': request.POST.get('is_active') == 'on',
                }
                if br_id:
                    br = get_object_or_404(CompanyBranch, pk=br_id)
                    company_prof = SettingsService.get_company_profile(force_refresh=True)
                    if not br_data['is_active'] and company_prof.default_branch_id == br.pk:
                        raise ValidationError(
                            f"لا يمكن تعطيل الفرع ({br.name}) لأنه محدد حالياً كفرع افتراضي للشركة. يرجى تغيير أو إزالة الفرع الافتراضي من إعدادات بيانات الشركة أولاً."
                        )
                    for k, v in br_data.items():
                        setattr(br, k, v)
                    br.save()
                    AuditLogService.log(
                        action_type='BRANCH_UPDATED', module='hr', actor=request.user,
                        record_id=br.pk, record_name=br.code, description=f"تحديث فرع {br.name}", request=request,
                    )
                    messages.success(request, f"تم تحديث فرع ({br.name}).")
                else:
                    br = CompanyBranch.objects.create(**br_data)
                    AuditLogService.log(
                        action_type='BRANCH_CREATED', module='hr', actor=request.user,
                        record_id=br.pk, record_name=br.code, description=f"إنشاء فرع {br.name}", request=request,
                    )
                    messages.success(request, f"تم إنشاء فرع ({br.name}).")
                return redirect(f"{reverse('hr_settings')}?tab=branches")

            elif section == 'branch_delete':
                from django.db import transaction
                from django.db.models.deletion import ProtectedError
                from hr.models import AttendanceExceptionRequest, EmployeeBranchAssignment, EmployeeBranchHistory, EmployeeIncentiveAward, PayrollEntry
                br = get_object_or_404(CompanyBranch, pk=request.POST.get('branch_id'))
                company_prof = SettingsService.get_company_profile(force_refresh=True)
                if company_prof.default_branch_id == br.pk:
                    raise ValidationError(
                        f"لا يمكن حذف أو تعطيل الفرع ({br.name}) لأنه محدد حالياً كفرع افتراضي للشركة. يرجى تغيير أو إزالة الفرع الافتراضي من إعدادات بيانات الشركة أولاً."
                    )
                reassign_raw = (request.POST.get('reassign_to') or '').strip()
                has_refs = (
                    Employee.objects.filter(assigned_branch=br).exists()
                    or EmployeeBranchHistory.objects.filter(Q(previous_branch=br) | Q(new_branch=br)).exists()
                    or AttendanceRecord.objects.filter(check_in_branch=br).exists()
                    or AttendanceRecord.objects.filter(check_out_branch=br).exists()
                    or AttendanceRecord.objects.filter(assigned_branch_snapshot=br).exists()
                    or br.employee_assignments.exists()
                    or br.meetings.exists()
                )
                if has_refs and reassign_raw.isdigit():
                    target_br = CompanyBranch.objects.filter(pk=int(reassign_raw)).exclude(pk=br.pk).first()
                    if not target_br:
                        raise ValidationError("الفرع البديل المختار غير صالح.")
                    with transaction.atomic():
                        br_pk, br_name, br_code = br.pk, br.name, br.code
                        Employee.objects.filter(assigned_branch=br).update(assigned_branch=target_br)
                        # Deduplicate EmployeeBranchAssignment unique_together(employee, branch)
                        existing_emp_ids = set(
                            EmployeeBranchAssignment.objects.filter(branch=target_br).values_list('employee_id', flat=True)
                        )
                        EmployeeBranchAssignment.objects.filter(branch=br, employee_id__in=existing_emp_ids).delete()
                        EmployeeBranchAssignment.objects.filter(branch=br).update(branch=target_br)
                        EmployeeBranchHistory.objects.filter(previous_branch=br).update(previous_branch=target_br)
                        EmployeeBranchHistory.objects.filter(new_branch=br).update(new_branch=target_br)
                        AttendanceRecord.objects.filter(check_in_branch=br).update(check_in_branch=target_br)
                        AttendanceRecord.objects.filter(check_out_branch=br).update(check_out_branch=target_br)
                        AttendanceRecord.objects.filter(assigned_branch_snapshot=br).update(assigned_branch_snapshot=target_br)
                        AttendanceExceptionRequest.objects.filter(nearest_branch=br).update(nearest_branch=target_br)
                        br.meetings.update(branch=target_br)
                        PayrollEntry.objects.filter(branch_snapshot=br).update(branch_snapshot=target_br)
                        EmployeeIncentiveAward.objects.filter(branch_snapshot=br).update(branch_snapshot=target_br)
                        br.delete()
                        AuditLogService.log(
                            action_type='BRANCH_DELETED', module='hr', actor=request.user,
                            record_id=br_pk, record_name=br_code,
                            new_values={'deleted': True, 'reassigned_to': target_br.name},
                            description=f"نقل سجلات الفرع ({br_name}) إلى ({target_br.name}) وحذفه نهائياً", request=request,
                        )
                    messages.success(request, f"تم نقل السجلات إلى ({target_br.name}) وحذف الفرع ({br_name}) نهائياً.")
                elif has_refs:
                    br.is_active = False
                    br.save(update_fields=['is_active', 'updated_at'])
                    AuditLogService.log(
                        action_type='BRANCH_UPDATED', module='hr', actor=request.user,
                        record_id=br.pk, record_name=br.code,
                        description=f"تعطيل فرع ({br.name}) بدلاً من الحذف للحفاظ على سجلات الحضور والموظفين التاريخية",
                        request=request,
                    )
                    messages.warning(request, f"تم تعطيل الفرع ({br.name}) بدلاً من حذفه نهائياً للحفاظ على السجلات التاريخية المرتبطة به.")
                else:
                    try:
                        br_name = br.name
                        br_code = br.code
                        br.delete()
                        AuditLogService.log(
                            action_type='BRANCH_DELETED', module='hr', actor=request.user,
                            record_name=br_code, description=f"حذف فرع غير مرتبط ({br_name})", request=request,
                        )
                        messages.success(request, f"تم حذف الفرع ({br_name}) نهائياً.")
                    except ProtectedError:
                        br.is_active = False
                        br.save(update_fields=['is_active', 'updated_at'])
                        messages.warning(request, f"تم تعطيل الفرع ({br.name}) بدلاً من حذفه لارتباطه بسجلات قائمة.")
                return redirect(f"{reverse('hr_settings')}?tab=branches")

            elif section == 'role_salary_save':
                role = get_object_or_404(Role, pk=request.POST.get('role'))
                basic_val = parse_decimal_input(request.POST.get('default_basic_salary') or '0', required=False, default=Decimal('0.00'))
                allow_val = parse_decimal_input(request.POST.get('default_allowances') or '0', required=False, default=Decimal('0.00'))
                mob_val = parse_decimal_input(request.POST.get('default_mobile_deduction') or '0', required=False, default=Decimal('0.00'))
                ins_val = parse_decimal_input(request.POST.get('default_insurance_deduction') or '0', required=False, default=Decimal('0.00'))
                if basic_val < 0 or allow_val < 0 or mob_val < 0 or ins_val < 0:
                    raise ValidationError("لا يمكن إدخال قيم رواتب أو بدلات سالبة.")
                rsd, _ = RoleSalaryDefault.objects.update_or_create(
                    role=role,
                    defaults={
                        'default_basic_salary': basic_val,
                        'default_allowances': allow_val,
                        'default_mobile_deduction': mob_val,
                        'default_insurance_deduction': ins_val,
                        'updated_by': request.user,
                    },
                )
                AuditLogService.log(
                    action_type='ROLE_SALARY_DEFAULT_UPDATED', module='hr', actor=request.user,
                    record_id=rsd.pk, record_name=role.name,
                    new_values={'basic': str(basic_val), 'allowances': str(allow_val)},
                    description=f"تحديث الراتب الافتراضي لدور ({role.display_name}): أساسي {basic_val:,.2f} {_curr()}",
                    request=request,
                )
                messages.success(request, f"تم حفظ الراتب الافتراضي لدور ({role.display_name}) دون تعديل رواتب الموظفين الحاليين أو الكشوف السابقة.")
                return redirect(f"{reverse('hr_settings')}?tab=salaries")

            elif section == 'leave_type_delete':
                from django.db import transaction
                from django.db.models.deletion import ProtectedError
                from hr.models import LeaveBalance, LeaveBalanceLedger, LeaveRequest
                lt = get_object_or_404(LeaveType, pk=request.POST.get('lt_id'))
                reassign_raw = (request.POST.get('reassign_to') or '').strip()
                has_refs = (
                    LeaveBalance.objects.filter(leave_type=lt).exists()
                    or LeaveRequest.objects.filter(leave_type=lt).exists()
                    or LeaveEntitlementRule.objects.filter(leave_type=lt).exists()
                    or LeaveType.objects.filter(deducts_from_parent_type=lt).exists()
                )
                if has_refs and reassign_raw.isdigit():
                    target_lt = LeaveType.objects.filter(pk=int(reassign_raw)).exclude(pk=lt.pk).first()
                    if not target_lt:
                        raise ValidationError("نوع الإجازة البديل المختار غير صالح.")
                    with transaction.atomic():
                        lt_name, lt_code, lt_pk = lt.name, lt.code, lt.pk
                        LeaveRequest.objects.filter(leave_type=lt).update(leave_type=target_lt)
                        LeaveEntitlementRule.objects.filter(leave_type=lt).update(leave_type=target_lt)
                        LeaveType.objects.filter(deducts_from_parent_type=lt).update(deducts_from_parent_type=target_lt)
                        for bal in list(LeaveBalance.objects.filter(leave_type=lt)):
                            existing_target = LeaveBalance.objects.filter(
                                employee=bal.employee, leave_type=target_lt, year=bal.year
                            ).first()
                            if existing_target:
                                existing_target.used_days += bal.used_days
                                existing_target.pending_days += bal.pending_days
                                existing_target.carried_over_days += bal.carried_over_days
                                existing_target.adjustment_days += bal.adjustment_days
                                existing_target.save(update_fields=['used_days', 'pending_days', 'carried_over_days', 'adjustment_days', 'updated_at'])
                                LeaveBalanceLedger.objects.filter(balance=bal).update(balance=existing_target, leave_type=target_lt)
                                bal.delete()
                            else:
                                LeaveBalanceLedger.objects.filter(balance=bal).update(leave_type=target_lt)
                                bal.leave_type = target_lt
                                bal.save(update_fields=['leave_type'])
                        LeaveBalanceLedger.objects.filter(leave_type=lt).update(leave_type=target_lt)
                        lt.delete()
                        AuditLogService.log(
                            action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                            record_id=lt_pk, record_name=lt_code,
                            new_values={'deleted': True, 'reassigned_to': target_lt.name},
                            description=f"نقل سجلات نوع الإجازة ({lt_name}) إلى ({target_lt.name}) وحذفه نهائياً",
                            request=request,
                        )
                    messages.success(request, f"تم نقل السجلات إلى ({target_lt.name}) وحذف نوع الإجازة ({lt_name}) نهائياً.")
                elif has_refs:
                    lt.is_active = False
                    lt.save(update_fields=['is_active'])
                    AuditLogService.log(
                        action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                        record_id=lt.pk, record_name=lt.code,
                        description=f"تعطيل نوع الإجازة ({lt.name}) بدلاً من حذفه لوجود أرصدة أو طلبات مرتبطة به",
                        request=request,
                    )
                    messages.warning(request, f"تم تعطيل نوع الإجازة ({lt.name}) بدلاً من حذفه حفاظاً على الأرصدة والطلبات التاريخية.")
                else:
                    try:
                        lt_name, lt_code, lt_pk = lt.name, lt.code, lt.pk
                        lt.delete()
                        AuditLogService.log(
                            action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                            record_id=lt_pk, record_name=lt_code,
                            description=f"حذف نوع الإجازة غير المستخدم ({lt_name})",
                            request=request,
                        )
                        messages.success(request, f"تم حذف نوع الإجازة ({lt_name}) نهائياً.")
                    except ProtectedError:
                        lt.is_active = False
                        lt.save(update_fields=['is_active'])
                        messages.warning(request, f"تم تعطيل نوع الإجازة ({lt.name}) لوجود سجلات مرتبطة به.")
                return redirect(f"{reverse('hr_settings')}?tab=leave_types")

            elif section == 'rule_delete':
                from django.db.models.deletion import ProtectedError
                rl = get_object_or_404(LeaveEntitlementRule, pk=request.POST.get('rule_id'))
                try:
                    rl_name, rl_pk = rl.name, rl.pk
                    rl.delete()
                    AuditLogService.log(
                        action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                        record_id=rl_pk, record_name=rl_name,
                        description=f"حذف قاعدة استحقاق الإجازة ({rl_name})",
                        request=request,
                    )
                    messages.success(request, f"تم حذف قاعدة الاستحقاق ({rl_name}) بنجاح.")
                except ProtectedError:
                    rl.is_active = False
                    rl.save(update_fields=['is_active'])
                    messages.warning(request, f"تم تعطيل قاعدة الاستحقاق ({rl.name}) لارتباطها بسجلات تاريخية.")
                return redirect(f"{reverse('hr_settings')}?tab=rules")

            elif section == 'role_salary_delete':
                rsd = get_object_or_404(RoleSalaryDefault, pk=request.POST.get('rsd_id'))
                role_lbl, rsd_pk = rsd.role.display_name, rsd.pk
                rsd.delete()
                AuditLogService.log(
                    action_type='ROLE_SALARY_DEFAULT_UPDATED', module='hr', actor=request.user,
                    record_id=rsd_pk, record_name=role_lbl,
                    description=f"حذف الراتب الافتراضي لدور ({role_lbl}) دون التأثير على الموظفين الحاليين أو الكشوف السابقة",
                    request=request,
                )
                messages.success(request, f"تم حذف الراتب الافتراضي لدور ({role_lbl}) بنجاح.")
                return redirect(f"{reverse('hr_settings')}?tab=salaries")

            elif section == 'target_rule_delete':
                from django.db import transaction
                from django.db.models.deletion import ProtectedError
                from hr.models import EmployeeIncentiveAward
                tr = get_object_or_404(RoleSalesTargetRule, pk=request.POST.get('tr_id'))
                reassign_raw = (request.POST.get('reassign_to') or '').strip()
                has_refs = EmployeeIncentiveAward.objects.filter(target_rule=tr).exists()
                if has_refs and reassign_raw.isdigit():
                    target_tr = RoleSalesTargetRule.objects.filter(pk=int(reassign_raw)).exclude(pk=tr.pk).first()
                    if not target_tr:
                        raise ValidationError("قاعدة الهدف البديلة المختارة غير صالحة.")
                    with transaction.atomic():
                        tr_name, tr_pk = tr.name, tr.pk
                        EmployeeIncentiveAward.objects.filter(target_rule=tr).update(target_rule=target_tr)
                        tr.delete()
                        AuditLogService.log(
                            action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                            record_id=tr_pk, record_name=tr_name,
                            new_values={'deleted': True, 'reassigned_to': target_tr.name},
                            description=f"نقل الحوافز إلى ({target_tr.name}) وحذف قاعدة الهدف ({tr_name}) نهائياً",
                            request=request,
                        )
                    messages.success(request, f"تم نقل الحوافز إلى ({target_tr.name}) وحذف قاعدة الهدف ({tr_name}) نهائياً.")
                elif has_refs:
                    tr.is_active = False
                    tr.save(update_fields=['is_active'])
                    AuditLogService.log(
                        action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                        record_id=tr.pk, record_name=tr.name,
                        description=f"تعطيل قاعدة الهدف ({tr.name}) بدلاً من حذفها لوجود حوافز تاريخية مرتبطة بها",
                        request=request,
                    )
                    messages.warning(request, f"تم تعطيل قاعدة الهدف ({tr.name}) بدلاً من حذفها حفاظاً على سجل الحوافز المصروفة.")
                else:
                    try:
                        tr_name, tr_pk = tr.name, tr.pk
                        tr.delete()
                        AuditLogService.log(
                            action_type='HR_SETTINGS_UPDATED', module='hr', actor=request.user,
                            record_id=tr_pk, record_name=tr_name,
                            description=f"حذف قاعدة هدف مبيعات غير مستخدمة ({tr_name})",
                            request=request,
                        )
                        messages.success(request, f"تم حذف قاعدة الهدف ({tr_name}) نهائياً.")
                    except ProtectedError:
                        tr.is_active = False
                        tr.save(update_fields=['is_active'])
                        messages.warning(request, f"تم تعطيل قاعدة الهدف ({tr.name}) لوجود سجلات مرتبطة بها.")
                return redirect(f"{reverse('hr_settings')}?tab=targets")

            elif section == 'administration_save':
                adm_id = (request.POST.get('adm_id') or '').strip()
                code = (request.POST.get('code') or '').strip().upper()
                name = (request.POST.get('name') or '').strip()
                order = int(request.POST.get('display_order') or 0)
                is_active = request.POST.get('is_active') == 'on'
                if not code or not name:
                    raise ValidationError("كود واسم الإدارة مطلوبان.")
                if adm_id.isdigit():
                    adm = get_object_or_404(Administration, pk=int(adm_id))
                    if Administration.objects.filter(Q(code=code) | Q(name=name)).exclude(pk=adm.pk).exists():
                        raise ValidationError("كود أو اسم الإدارة مستخدم بالفعل.")
                    adm.code, adm.name, adm.display_order, adm.is_active = code, name, order, is_active
                    adm.save()
                    messages.success(request, f"تم تحديث الإدارة ({adm.name}).")
                else:
                    if Administration.objects.filter(Q(code=code) | Q(name=name)).exists():
                        raise ValidationError("كود أو اسم الإدارة مستخدم بالفعل.")
                    adm = Administration.objects.create(code=code, name=name, display_order=order, is_active=is_active)
                    messages.success(request, f"تم إضافة الإدارة ({adm.name}).")
                AuditLogService.log(
                    action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                    record_id=adm.pk, record_name=adm.code,
                    new_values={'entity': 'Administration', 'name': adm.name, 'is_active': adm.is_active},
                    description=f"حفظ الإدارة ({adm.name})", request=request,
                )
                return redirect(f"{reverse('hr_settings')}?tab=org")

            elif section == 'administration_delete':
                from django.db import transaction
                from django.db.models.deletion import ProtectedError
                adm = get_object_or_404(Administration, pk=request.POST.get('adm_id'))
                reassign_raw = (request.POST.get('reassign_to') or '').strip()
                force_del = request.POST.get('force_delete') == '1'
                has_depts = adm.departments.exists()
                has_emps = Employee.objects.filter(administration=adm).exists()
                if (has_depts or has_emps) and (reassign_raw.isdigit() or force_del):
                    target_adm = Administration.objects.filter(pk=int(reassign_raw)).exclude(pk=adm.pk).first() if reassign_raw.isdigit() else None
                    if has_depts and not target_adm:
                        raise ValidationError("توجد أقسام تابعة لهذه الإدارة؛ يرجى اختيار إدارة بديلة لنقل الأقسام إليها قبل الحذف.")
                    with transaction.atomic():
                        adm_pk, adm_code, adm_name = adm.pk, adm.code, adm.name
                        if target_adm:
                            adm.departments.update(administration=target_adm)
                            Employee.objects.filter(administration=adm).update(administration=target_adm)
                        else:
                            Employee.objects.filter(administration=adm).update(administration=None)
                        adm.delete()
                        AuditLogService.log(
                            action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                            record_id=adm_pk, record_name=adm_code,
                            new_values={'deleted': True, 'reassigned_to': target_adm.name if target_adm else None},
                            description=f"حذف الإدارة ({adm_name}) نهائياً", request=request,
                        )
                    messages.success(request, f"تم حذف الإدارة ({adm_name}) نهائياً.")
                elif has_depts or has_emps:
                    adm.is_active = False
                    adm.save(update_fields=['is_active'])
                    AuditLogService.log(
                        action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                        record_id=adm.pk, record_name=adm.code,
                        description=f"تعطيل الإدارة ({adm.name}) لارتباطها بأقسام أو موظفين", request=request,
                    )
                    messages.warning(request, f"تم تعطيل الإدارة ({adm.name}) بدلاً من حذفها لارتباطها بأقسام أو موظفين.")
                else:
                    try:
                        adm_pk, adm_code, adm_name = adm.pk, adm.code, adm.name
                        adm.delete()
                        AuditLogService.log(
                            action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                            record_id=adm_pk, record_name=adm_code,
                            description=f"حذف الإدارة غير المستخدمة ({adm_name})", request=request,
                        )
                        messages.success(request, f"تم حذف الإدارة ({adm_name}) نهائياً.")
                    except ProtectedError:
                        adm.is_active = False
                        adm.save(update_fields=['is_active'])
                        messages.warning(request, f"تم تعطيل الإدارة ({adm.name}) لوجود سجلات مرتبطة بها.")
                return redirect(f"{reverse('hr_settings')}?tab=org")

            elif section == 'department_save':
                dept_id = (request.POST.get('dept_id') or '').strip()
                code = (request.POST.get('code') or '').strip().upper()
                name = (request.POST.get('name') or '').strip()
                adm = get_object_or_404(Administration, pk=request.POST.get('administration'))
                order = int(request.POST.get('display_order') or 0)
                is_active = request.POST.get('is_active') == 'on'
                if not code or not name:
                    raise ValidationError("كود واسم القسم مطلوبان.")
                if dept_id.isdigit():
                    dept = get_object_or_404(Department, pk=int(dept_id))
                    if Department.objects.filter(code=code).exclude(pk=dept.pk).exists():
                        raise ValidationError("كود القسم مستخدم بالفعل.")
                    if Department.objects.filter(administration=adm, name=name).exclude(pk=dept.pk).exists():
                        raise ValidationError("يوجد قسم بنفس الاسم داخل نفس الإدارة.")
                    dept.code, dept.name, dept.administration, dept.display_order, dept.is_active = code, name, adm, order, is_active
                    dept.save()
                    messages.success(request, f"تم تحديث القسم ({dept.name}).")
                else:
                    if Department.objects.filter(code=code).exists():
                        raise ValidationError("كود القسم مستخدم بالفعل.")
                    if Department.objects.filter(administration=adm, name=name).exists():
                        raise ValidationError("يوجد قسم بنفس الاسم داخل نفس الإدارة.")
                    dept = Department.objects.create(code=code, name=name, administration=adm, display_order=order, is_active=is_active)
                    messages.success(request, f"تم إضافة القسم ({dept.name}).")
                AuditLogService.log(
                    action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                    record_id=dept.pk, record_name=dept.code,
                    new_values={'entity': 'Department', 'name': dept.name, 'administration': adm.name, 'is_active': dept.is_active},
                    description=f"حفظ القسم ({dept.name})", request=request,
                )
                return redirect(f"{reverse('hr_settings')}?tab=org")

            elif section == 'department_delete':
                from django.db import transaction
                from django.db.models.deletion import ProtectedError
                dept = get_object_or_404(Department, pk=request.POST.get('dept_id'))
                reassign_raw = (request.POST.get('reassign_to') or '').strip()
                force_del = request.POST.get('force_delete') == '1'
                has_emps = Employee.objects.filter(department=dept).exists()
                if has_emps and (reassign_raw.isdigit() or force_del):
                    target_dept = Department.objects.filter(pk=int(reassign_raw)).exclude(pk=dept.pk).first() if reassign_raw.isdigit() else None
                    with transaction.atomic():
                        d_pk, d_code, d_name = dept.pk, dept.code, dept.name
                        Employee.objects.filter(department=dept).update(department=target_dept)
                        dept.delete()
                        AuditLogService.log(
                            action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                            record_id=d_pk, record_name=d_code,
                            new_values={'deleted': True, 'reassigned_to': target_dept.name if target_dept else None},
                            description=f"حذف القسم ({d_name}) نهائياً", request=request,
                        )
                    messages.success(request, f"تم حذف القسم ({d_name}) نهائياً.")
                elif has_emps:
                    dept.is_active = False
                    dept.save(update_fields=['is_active'])
                    AuditLogService.log(
                        action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                        record_id=dept.pk, record_name=dept.code,
                        description=f"تعطيل القسم ({dept.name}) لارتباطه بموظفين", request=request,
                    )
                    messages.warning(request, f"تم تعطيل القسم ({dept.name}) بدلاً من حذفه لارتباطه بموظفين.")
                else:
                    try:
                        d_pk, d_code, d_name = dept.pk, dept.code, dept.name
                        dept.delete()
                        AuditLogService.log(
                            action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                            record_id=d_pk, record_name=d_code,
                            description=f"حذف القسم غير المستخدم ({d_name})", request=request,
                        )
                        messages.success(request, f"تم حذف القسم ({d_name}) نهائياً.")
                    except ProtectedError:
                        dept.is_active = False
                        dept.save(update_fields=['is_active'])
                        messages.warning(request, f"تم تعطيل القسم ({dept.name}) لوجود سجلات مرتبطة بها.")
                return redirect(f"{reverse('hr_settings')}?tab=org")

            elif section == 'job_title_save':
                jt_id = (request.POST.get('jt_id') or '').strip()
                title = (request.POST.get('title') or '').strip()
                title_en = (request.POST.get('title_en') or '').strip()
                job_family = (request.POST.get('job_family') or '').strip()
                is_active = request.POST.get('is_active') == 'on'
                if not title:
                    raise ValidationError("المسمى الوظيفي مطلوب.")
                if jt_id.isdigit():
                    jt = get_object_or_404(JobTitle, pk=int(jt_id))
                    if JobTitle.objects.filter(title=title).exclude(pk=jt.pk).exists():
                        raise ValidationError("المسمى الوظيفي مسجل بالفعل.")
                    jt.title, jt.title_en, jt.job_family, jt.is_active = title, title_en, job_family, is_active
                    jt.save()
                    messages.success(request, f"تم تحديث المسمى الوظيفي ({jt.title}).")
                else:
                    if JobTitle.objects.filter(title=title).exists():
                        raise ValidationError("المسمى الوظيفي مسجل بالفعل.")
                    jt = JobTitle.objects.create(title=title, title_en=title_en, job_family=job_family, is_active=is_active)
                    messages.success(request, f"تم إضافة المسمى الوظيفي ({jt.title}).")
                AuditLogService.log(
                    action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                    record_id=jt.pk, record_name=jt.title,
                    new_values={'entity': 'JobTitle', 'title': jt.title, 'is_active': jt.is_active},
                    description=f"حفظ المسمى الوظيفي ({jt.title})", request=request,
                )
                return redirect(f"{reverse('hr_settings')}?tab=org")

            elif section == 'job_title_delete':
                from django.db import transaction
                from django.db.models.deletion import ProtectedError
                jt = get_object_or_404(JobTitle, pk=request.POST.get('jt_id'))
                reassign_raw = (request.POST.get('reassign_to') or '').strip()
                force_del = request.POST.get('force_delete') == '1'
                has_emps = Employee.objects.filter(job_title=jt).exists()
                if has_emps and (reassign_raw.isdigit() or force_del):
                    target_jt = JobTitle.objects.filter(pk=int(reassign_raw)).exclude(pk=jt.pk).first() if reassign_raw.isdigit() else None
                    with transaction.atomic():
                        j_pk, j_title = jt.pk, jt.title
                        Employee.objects.filter(job_title=jt).update(job_title=target_jt)
                        jt.delete()
                        AuditLogService.log(
                            action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                            record_id=j_pk, record_name=j_title,
                            new_values={'deleted': True, 'reassigned_to': target_jt.title if target_jt else None},
                            description=f"حذف المسمى الوظيفي ({j_title}) نهائياً", request=request,
                        )
                    messages.success(request, f"تم حذف المسمى الوظيفي ({j_title}) نهائياً.")
                elif has_emps:
                    jt.is_active = False
                    jt.save(update_fields=['is_active'])
                    AuditLogService.log(
                        action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                        record_id=jt.pk, record_name=jt.title,
                        description=f"تعطيل المسمى الوظيفي ({jt.title}) لارتباطه بموظفين", request=request,
                    )
                    messages.warning(request, f"تم تعطيل المسمى الوظيفي ({jt.title}) بدلاً من حذفه لارتباطه بموظفين.")
                else:
                    try:
                        j_pk, j_title = jt.pk, jt.title
                        jt.delete()
                        AuditLogService.log(
                            action_type='ORG_STRUCTURE_UPDATED', module='hr', actor=request.user,
                            record_id=j_pk, record_name=j_title,
                            description=f"حذف المسمى الوظيفي غير المستخدم ({j_title})", request=request,
                        )
                        messages.success(request, f"تم حذف المسمى الوظيفي ({j_title}) نهائياً.")
                    except ProtectedError:
                        jt.is_active = False
                        jt.save(update_fields=['is_active'])
                        messages.warning(request, f"تم تعطيل المسمى الوظيفي ({jt.title}) لوجود سجلات مرتبطة به.")
                return redirect(f"{reverse('hr_settings')}?tab=org")

        except (ValidationError, ValueError, KeyError) as exc:
            err_msg = ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
            if request.POST.get('_from_item_form') == '1':
                raise ValidationError(err_msg)
            messages.error(request, err_msg)

    weekday_choices = [
        (0, 'الإثنين'), (1, 'الثلاثاء'), (2, 'الأربعاء'),
        (3, 'الخميس'), (4, 'الجمعة'), (5, 'السبت'), (6, 'الأحد'),
    ]
    company_prof = SettingsService.get_company_profile()
    from hr.period_service import WorkingPeriodService
    wp_preview = WorkingPeriodService.preview_upcoming_periods(count=4)
    wp_end_day = WorkingPeriodService.get_derived_end_day(hr_cfg.working_period_start_day)
    return render(request, 'hr/settings_hr.html', {
        'tab': tab,
        'hr_cfg': hr_cfg,
        'wp_preview': wp_preview,
        'wp_end_day': wp_end_day,
        'weekday_choices': weekday_choices,
        'leave_types': LeaveType.objects.select_related('deducts_from_parent_type').order_by('id'),
        'entitlement_rules': LeaveEntitlementRule.objects.select_related('leave_type').order_by('leave_type_id', '-priority', 'min_service_years'),
        'holidays': PublicHoliday.objects.order_by('-date')[:100],
        'schedules': WorkSchedule.objects.order_by('-is_default', 'name'),
        'branches': CompanyBranch.objects.select_related('area', 'brick').order_by('name'),
        'default_branch_id': company_prof.default_branch_id if company_prof else None,
        'administrations': Administration.objects.order_by('display_order', 'name'),
        'departments': Department.objects.select_related('administration').order_by('administration__display_order', 'display_order', 'name'),
        'job_titles': JobTitle.objects.order_by('title'),
        'governorates': Area.objects.filter(parent__isnull=True).order_by('name'),
        'bricks': Area.objects.filter(parent__isnull=False).select_related('parent').order_by('parent__name', 'name'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'role_salaries': RoleSalaryDefault.objects.select_related('role').order_by('role__display_name'),
        'target_rules': RoleSalesTargetRule.objects.select_related('role').order_by('role__display_name', '-effective_from'),
        'penalty_rules': AttendancePenaltyRule.objects.prefetch_related('applies_to_roles').order_by('category', '-priority', 'min_late_minutes'),
        'active_penalty_rules_count': AttendancePenaltyRule.objects.filter(is_active=True).count(),
        'penalty_categories': AttendancePenaltyRule.CATEGORY_CHOICES,
        'penalty_calc_types': AttendancePenaltyRule.CALC_TYPE_CHOICES,
        'metric_modes': RoleSalesTargetRule.METRIC_MODES,
        'calc_types': RoleSalesTargetRule.INCENTIVE_CALC_TYPES,
        'period_types': RoleSalesTargetRule.PERIOD_TYPES,
        'today': timezone.localdate(),
    })


@require_permission('settings:hr/manage')
def hr_settings_item_form(request, entity, pk=None):
    """Dedicated Create/Edit page for HR Settings entities (leave_types, rules, holidays, schedules, branches, salaries, org, penalty_rules)."""
    HRSeedService.ensure_defaults()
    hr_cfg = HRSettings.get_settings()
    valid_entities = {
        'leave_types': ('نوع إجازة', LeaveType, 'leave_types'),
        'rules': ('قاعدة استحقاق إجازة', LeaveEntitlementRule, 'rules'),
        'holidays': ('عطلة رسمية', PublicHoliday, 'holidays'),
        'schedules': ('جدول عمل', WorkSchedule, 'schedules'),
        'branches': ('فرع شركة', CompanyBranch, 'branches'),
        'salaries': ('راتب افتراضي للدور', RoleSalaryDefault, 'salaries'),
        'administrations': ('إدارة', Administration, 'org'),
        'departments': ('قسم', Department, 'org'),
        'job_titles': ('مسمى وظيفي', JobTitle, 'org'),
        'penalty_rules': ('قاعدة جزاء تلقائي', AttendancePenaltyRule, 'penalties'),
    }
    if entity not in valid_entities:
        return redirect('hr_settings')

    entity_label, model_cls, back_tab = valid_entities[entity]
    obj = get_object_or_404(model_cls, pk=pk) if pk else None
    form_data = None
    status_code = 200

    if request.method == 'POST':
        entity_save_map = {
            'leave_types': ('leave_type_save', 'lt_id'),
            'rules': ('rule_save', 'rule_id'),
            'holidays': ('holiday_save', 'holiday_id'),
            'schedules': ('schedule_save', 'ws_id'),
            'branches': ('branch_save', 'branch_id'),
            'salaries': ('role_salary_save', None),
            'administrations': ('administration_save', 'adm_id'),
            'departments': ('department_save', 'dept_id'),
            'job_titles': ('job_title_save', 'jt_id'),
            'penalty_rules': ('penalty_rule_save', 'pr_id'),
        }
        post_copy = request.POST.copy()
        post_copy['_from_item_form'] = '1'
        default_sec, pk_field = entity_save_map[entity]
        if not post_copy.get('section'):
            post_copy['section'] = default_sec
        if obj is not None and pk_field and not post_copy.get(pk_field):
            post_copy[pk_field] = str(obj.pk)
        request.POST = post_copy
        try:
            return hr_settings_view(request)
        except (ValidationError, ValueError, KeyError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
            form_data = request.POST
            status_code = 400

    weekday_choices = [
        (6, 'الأحد'), (0, 'الإثنين'), (1, 'الثلاثاء'), (2, 'الأربعاء'),
        (3, 'الخميس'), (4, 'الجمعة'), (5, 'السبت'),
    ]
    return render(request, 'hr/settings_item_form.html', {
        'entity': entity,
        'entity_label': entity_label,
        'back_tab': back_tab,
        'is_edit': obj is not None,
        'obj': obj,
        'form_data': form_data,
        'hr_cfg': hr_cfg,
        'weekday_choices': weekday_choices,
        'leave_types': LeaveType.objects.order_by('id'),
        'accrual_modes': LeaveType.ACCRUAL_MODES,
        'administrations': Administration.objects.order_by('display_order', 'name'),
        'governorates': Area.objects.filter(parent__isnull=True).order_by('name'),
        'bricks': Area.objects.filter(parent__isnull=False).select_related('parent').order_by('parent__name', 'name'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'penalty_categories': AttendancePenaltyRule.CATEGORY_CHOICES,
        'penalty_calc_types': AttendancePenaltyRule.CALC_TYPE_CHOICES,
        'selected_role_ids': set(obj.applies_to_roles.values_list('pk', flat=True)) if (entity == 'penalty_rules' and obj) else set(),
        'today': timezone.localdate(),
    }, status=status_code)

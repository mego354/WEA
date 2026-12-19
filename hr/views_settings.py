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
    AttendanceRecord,
    CompanyBranch,
    Employee,
    HRSettings,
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
from master_data.validation_utils import parse_decimal_input


@require_permission('settings:hr/manage')
def hr_settings_view(request):
    hr_cfg = HRSeedService.ensure_defaults()
    tab = request.GET.get('tab', 'general')

    if request.method == 'POST':
        section = request.POST.get('section', 'general')
        try:
            if section == 'general':
                weekends = [int(x) for x in request.POST.getlist('weekend_days') if str(x).isdigit()]
                if weekends:
                    hr_cfg.weekend_days = weekends
                hr_cfg.bracket_change_policy = request.POST.get('bracket_change_policy', hr_cfg.bracket_change_policy)
                hr_cfg.proration_rounding = request.POST.get('proration_rounding', hr_cfg.proration_rounding)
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
                hr_cfg.default_meeting_location_mode = request.POST.get('default_meeting_location_mode', 'branch')
                hr_cfg.default_meeting_reminder_minutes = max(1, int(request.POST.get('default_meeting_reminder_minutes') or 15))
                hr_cfg.save()
                AuditLogService.log(
                    action_type='SETTINGS_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=hr_cfg.pk,
                    record_name='HRSettings',
                    description='تحديث إعدادات الموارد البشرية العامة وسياسات الإجازات والحضور والاجتماعات',
                    request=request,
                )
                messages.success(request, "تم حفظ إعدادات الموارد البشرية بنجاح.")
                return redirect(f"{reverse('hr_settings')}?tab=general")

            elif section == 'leave_type_save':
                lt_id = request.POST.get('lt_id')
                code = (request.POST.get('code') or '').strip().lower()
                name = (request.POST.get('name') or '').strip()
                if not code or not name:
                    raise ValidationError("كود واسم نوع الإجازة مطلوبان.")
                parent_id = request.POST.get('deducts_from_parent_type') or None
                if lt_id and parent_id and str(lt_id) == str(parent_id):
                    raise ValidationError("لا يمكن ربط نوع الإجازة بخصم من نفسه.")

                defaults = {
                    'code': code,
                    'name': name,
                    'is_paid': request.POST.get('is_paid') == 'on',
                    'default_annual_quota': parse_decimal_input(request.POST.get('default_annual_quota') or '0', required=False, default=Decimal('0.0')),
                    'requires_attachment': request.POST.get('requires_attachment') == 'on',
                    'allow_carry_over': request.POST.get('allow_carry_over') == 'on',
                    'max_carryover_days': parse_decimal_input(request.POST.get('max_carryover_days'), required=False) if request.POST.get('max_carryover_days') else None,
                    'max_consecutive_days': int(request.POST['max_consecutive_days']) if request.POST.get('max_consecutive_days') else None,
                    'counts_weekends_and_holidays': request.POST.get('counts_weekends_and_holidays') == 'on',
                    'deducts_from_parent_type_id': int(parent_id) if parent_id else None,
                    'min_service_months_to_use': int(request.POST.get('min_service_months_to_use') or 0),
                    'max_occurrences_career': int(request.POST['max_occurrences_career']) if request.POST.get('max_occurrences_career') else None,
                    'is_active': request.POST.get('is_active') == 'on',
                }
                if lt_id:
                    lt = get_object_or_404(LeaveType, pk=lt_id)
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
                    description=f"حفظ نوع الإجازة: {lt.name}",
                    request=request,
                )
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
                h_name = (request.POST.get('name') or '').strip()
                h_date = date.fromisoformat(request.POST['date'])
                if not h_name:
                    raise ValidationError("اسم العطلة الرسمية مطلوب.")
                PublicHoliday.objects.update_or_create(date=h_date, defaults={'name': h_name})
                messages.success(request, f"تم حفظ العطلة الرسمية ({h_name} - {h_date}).")
                return redirect(f"{reverse('hr_settings')}?tab=holidays")

            elif section == 'holiday_delete':
                PublicHoliday.objects.filter(pk=request.POST.get('holiday_id')).delete()
                messages.success(request, "تم حذف العطلة الرسمية.")
                return redirect(f"{reverse('hr_settings')}?tab=holidays")

            elif section == 'schedule_save':
                from hr.schedule_service import WorkScheduleService
                ws_id = request.POST.get('ws_id')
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
                ws_data = {
                    'name': s_name,
                    'start_time': s_start,
                    'end_time': s_end,
                    'working_days': clean_days,
                    'break_minutes': break_min,
                    'is_overnight': is_overnight,
                    'grace_minutes': int(request.POST.get('grace_minutes') or 15),
                    'early_departure_grace_minutes': int(request.POST.get('early_departure_grace_minutes') or 15),
                    'min_half_day_hours': parse_decimal_input(request.POST.get('min_half_day_hours') or '4.00', required=False, default=Decimal('4.00')),
                    'standard_work_hours': parse_decimal_input(request.POST.get('standard_work_hours') or '8.00', required=False, default=Decimal('8.00')),
                    'require_gps': request.POST.get('require_gps') == 'on',
                    'is_default': request.POST.get('is_default') == 'on',
                    'is_active': request.POST.get('is_active') == 'on',
                }
                if ws_id:
                    ws = get_object_or_404(WorkSchedule, pk=ws_id)
                    for k, v in ws_data.items():
                        setattr(ws, k, v)
                    ws.save()
                else:
                    ws = WorkSchedule.objects.create(**ws_data)
                if ws.is_default:
                    WorkSchedule.objects.exclude(pk=ws.pk).update(is_default=False)
                AuditLogService.log(
                    action_type='SETTINGS_UPDATED',
                    module='hr',
                    actor=request.user,
                    record_id=ws.pk,
                    record_name=ws.name,
                    new_values={'working_days': clean_days, 'break_minutes': break_min, 'is_overnight': is_overnight, 'is_active': ws.is_active},
                    description=f"حفظ جدول العمل ({ws.name})",
                    request=request,
                )
                messages.success(request, f"تم حفظ جدول العمل ({ws.name}).")
                return redirect(f"{reverse('hr_settings')}?tab=schedules")

            elif section == 'schedule_toggle':
                ws = get_object_or_404(WorkSchedule, pk=request.POST.get('ws_id'))
                ws.is_active = not ws.is_active
                if not ws.is_active and ws.is_default:
                    ws.is_default = False
                ws.save(update_fields=['is_active', 'is_default'])
                messages.success(request, f"تم {'تفعيل' if ws.is_active else 'تعطيل'} جدول العمل ({ws.name}).")
                return redirect(f"{reverse('hr_settings')}?tab=schedules")

            elif section == 'schedule_delete':
                from hr.schedule_service import WorkScheduleService
                ws = get_object_or_404(WorkSchedule, pk=request.POST.get('ws_id'))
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
                from django.db.models.deletion import ProtectedError
                from hr.models import EmployeeBranchHistory
                br = get_object_or_404(CompanyBranch, pk=request.POST.get('branch_id'))
                has_refs = (
                    Employee.objects.filter(assigned_branch=br).exists()
                    or EmployeeBranchHistory.objects.filter(Q(previous_branch=br) | Q(new_branch=br)).exists()
                    or AttendanceRecord.objects.filter(check_in_branch=br).exists()
                    or AttendanceRecord.objects.filter(check_out_branch=br).exists()
                    or AttendanceRecord.objects.filter(assigned_branch_snapshot=br).exists()
                    or br.employee_assignments.exists()
                    or br.meetings.exists()
                )
                if has_refs:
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
                    description=f"تحديث الراتب الافتراضي لدور ({role.display_name}): أساسي {basic_val:,.2f} ج.م",
                    request=request,
                )
                messages.success(request, f"تم حفظ الراتب الافتراضي لدور ({role.display_name}) دون تعديل رواتب الموظفين الحاليين أو الكشوف السابقة.")
                return redirect(f"{reverse('hr_settings')}?tab=salaries")

            elif section == 'leave_type_delete':
                from django.db.models.deletion import ProtectedError
                from hr.models import LeaveBalance, LeaveRequest
                lt = get_object_or_404(LeaveType, pk=request.POST.get('lt_id'))
                has_refs = (
                    LeaveBalance.objects.filter(leave_type=lt).exists()
                    or LeaveRequest.objects.filter(leave_type=lt).exists()
                    or LeaveEntitlementRule.objects.filter(leave_type=lt).exists()
                    or LeaveType.objects.filter(deducts_from_parent_type=lt).exists()
                )
                if has_refs:
                    lt.is_active = False
                    lt.save(update_fields=['is_active'])
                    AuditLogService.log(
                        action_type='SETTINGS_UPDATED', module='hr', actor=request.user,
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
                            action_type='SETTINGS_UPDATED', module='hr', actor=request.user,
                            record_id=lt_pk, record_name=lt_code,
                            description=f"حذف نوع الإجازة غير المستخدم ({lt_name})",
                            request=request,
                        )
                        messages.success(request, f"تم حذف نوع الإجازة ({lt_name}) بنجاح.")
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
                        action_type='SETTINGS_UPDATED', module='hr', actor=request.user,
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
                from django.db.models.deletion import ProtectedError
                from hr.models import EmployeeIncentiveAward
                tr = get_object_or_404(RoleSalesTargetRule, pk=request.POST.get('tr_id'))
                if EmployeeIncentiveAward.objects.filter(target_rule=tr).exists():
                    tr.is_active = False
                    tr.save(update_fields=['is_active'])
                    AuditLogService.log(
                        action_type='SETTINGS_UPDATED', module='hr', actor=request.user,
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
                            action_type='SETTINGS_UPDATED', module='hr', actor=request.user,
                            record_id=tr_pk, record_name=tr_name,
                            description=f"حذف قاعدة هدف مبيعات غير مستخدمة ({tr_name})",
                            request=request,
                        )
                        messages.success(request, f"تم حذف قاعدة الهدف ({tr_name}) بنجاح.")
                    except ProtectedError:
                        tr.is_active = False
                        tr.save(update_fields=['is_active'])
                        messages.warning(request, f"تم تعطيل قاعدة الهدف ({tr.name}) لوجود سجلات مرتبطة بها.")
                return redirect(f"{reverse('hr_settings')}?tab=targets")

        except (ValidationError, ValueError, KeyError) as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))

    weekday_choices = [
        (0, 'الإثنين'), (1, 'الثلاثاء'), (2, 'الأربعاء'),
        (3, 'الخميس'), (4, 'الجمعة'), (5, 'السبت'), (6, 'الأحد'),
    ]
    return render(request, 'hr/settings_hr.html', {
        'tab': tab,
        'hr_cfg': hr_cfg,
        'weekday_choices': weekday_choices,
        'leave_types': LeaveType.objects.select_related('deducts_from_parent_type').order_by('id'),
        'entitlement_rules': LeaveEntitlementRule.objects.select_related('leave_type').order_by('leave_type_id', '-priority', 'min_service_years'),
        'holidays': PublicHoliday.objects.order_by('-date')[:100],
        'schedules': WorkSchedule.objects.order_by('-is_default', 'name'),
        'branches': CompanyBranch.objects.select_related('area', 'brick').order_by('name'),
        'governorates': Area.objects.filter(parent__isnull=True).order_by('name'),
        'bricks': Area.objects.filter(parent__isnull=False).select_related('parent').order_by('parent__name', 'name'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'role_salaries': RoleSalaryDefault.objects.select_related('role').order_by('role__display_name'),
        'target_rules': RoleSalesTargetRule.objects.select_related('role').order_by('role__display_name', '-effective_from'),
        'metric_modes': RoleSalesTargetRule.METRIC_MODES,
        'calc_types': RoleSalesTargetRule.INCENTIVE_CALC_TYPES,
        'period_types': RoleSalesTargetRule.PERIOD_TYPES,
        'today': timezone.localdate(),
    })


@require_permission('settings:hr/manage')
def hr_settings_item_form(request, entity, pk=None):
    """Dedicated Create/Edit page for HR Settings entities (leave_types, rules, holidays, schedules, branches, salaries)."""
    HRSeedService.ensure_defaults()
    hr_cfg = HRSettings.get_settings()
    valid_entities = {
        'leave_types': ('نوع إجازة', LeaveType, 'leave_types'),
        'rules': ('قاعدة استحقاق إجازة', LeaveEntitlementRule, 'rules'),
        'holidays': ('عطلة رسمية', PublicHoliday, 'holidays'),
        'schedules': ('جدول عمل', WorkSchedule, 'schedules'),
        'branches': ('فرع شركة', CompanyBranch, 'branches'),
        'salaries': ('راتب افتراضي للدور', RoleSalaryDefault, 'salaries'),
    }
    if entity not in valid_entities:
        return redirect('hr_settings')

    entity_label, model_cls, back_tab = valid_entities[entity]
    obj = get_object_or_404(model_cls, pk=pk) if pk else None

    if request.method == 'POST':
        # Delegate to existing validated save logic in hr_settings_view by forwarding POST
        return hr_settings_view(request)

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
        'hr_cfg': hr_cfg,
        'weekday_choices': weekday_choices,
        'leave_types': LeaveType.objects.order_by('id'),
        'governorates': Area.objects.filter(parent__isnull=True).order_by('name'),
        'bricks': Area.objects.filter(parent__isnull=False).select_related('parent').order_by('parent__name', 'name'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'today': timezone.localdate(),
    })

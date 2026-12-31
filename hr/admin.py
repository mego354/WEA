from django import forms
from django.contrib import admin
from master_data.admin_mixins import (
    ControlledServiceDeleteAdminMixin,
    ImmutableAdminMixin,
    ProtectedMasterAdminMixin,
    SafeCascadeAdminMixin,
    SingletonSettingsAdminMixin,
)
from hr.models import (
    Administration,
    AttendanceCorrectionLog,
    AttendanceExceptionRequest,
    AttendancePenaltyRule,
    AttendanceRecord,
    CompanyBranch,
    CompanyPolicyCategory,
    CompanyPolicyItem,
    CompanyPolicyRevision,
    Department,
    Employee,
    EmployeeAdjustment,
    EmployeeAdvance,
    EmployeeAdvanceInstallment,
    EmployeeBranchAssignment,
    EmployeeBranchHistory,
    EmployeeDocument,
    EmployeeIncentiveAward,
    EmployeeSalaryHistory,
    EmployeeStatusHistory,
    EmployeeWorkScheduleHistory,
    EndOfServiceSettlement,
    HRSettings,
    JobTitle,
    LeaveApprovalLog,
    LeaveBalance,
    LeaveBalanceLedger,
    LeaveEntitlementRule,
    LeaveRequest,
    LeaveType,
    Meeting,
    MeetingAttendance,
    MeetingAttendanceLog,
    PayrollDisbursement,
    PayrollEntry,
    PayrollRun,
    PublicHoliday,
    RoleSalaryDefault,
    RoleSalesTargetRule,
    WorkSchedule,
)


@admin.register(Administration)
class AdministrationAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('code', 'name', 'display_order', 'is_active')
    search_fields = ('code', 'name')


@admin.register(Department)
class DepartmentAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('code', 'name', 'administration', 'manager', 'is_active')
    list_filter = ('administration', 'is_active')
    search_fields = ('code', 'name')


@admin.register(JobTitle)
class JobTitleAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'title_en', 'job_family', 'is_active')
    search_fields = ('title', 'title_en', 'job_family')


@admin.register(WorkSchedule)
class WorkScheduleAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'start_time', 'end_time', 'break_minutes', 'is_overnight', 'grace_minutes', 'require_gps', 'is_default', 'is_active')
    list_filter = ('is_active', 'is_overnight', 'require_gps', 'is_default')
    search_fields = ('name',)


@admin.register(EmployeeWorkScheduleHistory)
class EmployeeWorkScheduleHistoryAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'schedule', 'effective_from', 'effective_to', 'assigned_by', 'created_at')
    list_filter = ('schedule', 'effective_from')
    search_fields = ('employee__employee_code', 'employee__full_name', 'schedule__name')


@admin.register(HRSettings)
class HRSettingsAdmin(SingletonSettingsAdminMixin, admin.ModelAdmin):
    list_display = (
        'id', 'employee_code_prefix', 'meeting_allow_checkin_full_duration',
        'shift_enforce_checkin_window', 'late_minutes_calculation_mode',
        'use_custom_working_period', 'working_period_start_day',
        'auto_absence_detection_enabled', 'auto_penalties_enabled',
    )
    readonly_fields = ('employee_code_seq', 'updated_at')


@admin.register(AttendancePenaltyRule)
class AttendancePenaltyRuleAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = (
        'name', 'category', 'min_late_minutes', 'max_late_minutes',
        'occurrence_from', 'occurrence_to', 'calc_type', 'value', 'priority', 'is_active',
    )
    list_filter = ('category', 'calc_type', 'is_active')
    search_fields = ('name', 'notes')


@admin.register(Employee)
class EmployeeAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('employee_code', 'full_name', 'department', 'job_title', 'region', 'employment_status', 'user')
    list_filter = ('employment_status', 'administration', 'department', 'region')
    search_fields = ('employee_code', 'full_name', 'full_name_en', 'mobile')
    readonly_fields = (
        'basic_salary', 'default_allowances', 'default_mobile_deduction',
        'default_insurance_deduction', 'employment_status', 'assigned_branch',
        'created_at', 'updated_at',
    )


@admin.register(EmployeeDocument)
class EmployeeDocumentAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'document_type', 'display_title', 'issue_date', 'expiry_date', 'is_current', 'is_archived')
    list_filter = ('document_type', 'is_current', 'is_archived')
    search_fields = ('employee__employee_code', 'employee__full_name', 'title', 'original_filename', 'notes')

    @admin.display(description="العنوان")
    def display_title(self, obj):
        return obj.title or obj.original_filename or '-'

    def perform_service_delete(self, request, obj):
        from hr.services import EmployeeService
        EmployeeService.archive_document(obj, actor=request.user, reason='أرشفة من لوحة الإدارة', request=request)


@admin.register(EmployeeStatusHistory)
class EmployeeStatusHistoryAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'previous_status', 'new_status', 'effective_date', 'changed_by', 'created_at')


@admin.register(EmployeeSalaryHistory)
class EmployeeSalaryHistoryAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'previous_basic_salary', 'new_basic_salary', 'effective_date', 'changed_by')


@admin.register(PublicHoliday)
class PublicHolidayAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'date', 'year')
    list_filter = ('year',)


@admin.register(LeaveType)
class LeaveTypeAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = (
        'code', 'name', 'is_paid', 'paid_percentage', 'default_annual_quota',
        'accrual_mode', 'allow_half_day', 'min_notice_days', 'allow_negative_balance',
        'requires_attachment', 'allow_carry_over', 'is_active',
    )
    list_filter = ('is_active', 'is_paid', 'accrual_mode', 'allow_half_day', 'allow_negative_balance')


@admin.register(LeaveBalance)
class LeaveBalanceAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'leave_type', 'year', 'entitled_days', 'carried_over_days', 'adjustment_days', 'used_days', 'pending_days')
    list_filter = ('year', 'leave_type')
    search_fields = ('employee__employee_code', 'employee__full_name')


@admin.register(LeaveRequest)
class LeaveRequestAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('request_number', 'employee', 'leave_type', 'start_date', 'end_date', 'is_half_day', 'days_count', 'status', 'override_used')
    list_filter = ('status', 'leave_type', 'is_half_day', 'override_used')
    search_fields = ('request_number', 'employee__employee_code', 'employee__full_name', 'reason', 'override_reason')
    readonly_fields = ('request_number', 'status', 'days_count', 'approved_by', 'approved_at', 'policy_snapshot', 'override_used', 'override_reason', 'created_at')

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        if obj and obj.status != 'pending':
            for f in ('employee', 'leave_type', 'start_date', 'end_date', 'is_half_day', 'half_day_period'):
                if f not in base:
                    base.append(f)
        return tuple(base)

    def perform_service_delete(self, request, obj):
        from hr.leave_service import LeaveService
        LeaveService.cancel_request(obj, request.user, reason='إلغاء من لوحة الإدارة')


@admin.register(LeaveApprovalLog)
class LeaveApprovalLogAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('leave_request', 'action', 'actor', 'status_before', 'status_after', 'is_self_approval', 'created_at')


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = (
        'employee', 'work_date', 'check_in_at', 'check_out_at', 'status',
        'late_minutes', 'overtime_minutes', 'gps_verification_status', 'gps_integrity_status',
        'is_manual_correction', 'is_auto_detected',
    )
    list_filter = ('status', 'work_date', 'is_manual_correction', 'is_auto_detected', 'gps_verification_status', 'gps_integrity_status')
    search_fields = ('employee__employee_code', 'employee__full_name')
    readonly_fields = (
        'check_in_at', 'check_out_at', 'check_in_lat', 'check_in_lng',
        'check_out_lat', 'check_out_lng', 'check_in_branch', 'check_out_branch',
        'assigned_branch_snapshot', 'check_in_distance_m', 'check_out_distance_m',
        'check_in_branch_name_snapshot', 'check_in_branch_lat_snapshot',
        'check_in_branch_lng_snapshot', 'check_in_tolerance_m_snapshot',
        'check_out_branch_name_snapshot', 'check_out_branch_lat_snapshot',
        'check_out_branch_lng_snapshot', 'check_out_tolerance_m_snapshot',
        'check_in_accuracy_m', 'check_out_accuracy_m', 'gps_verification_status',
        'check_out_gps_verification_status', 'gps_integrity_status', 'gps_suspicion_signals',
        'status', 'worked_minutes', 'late_minutes', 'early_departure_minutes', 'overtime_minutes',
        'is_manual_correction', 'is_auto_detected', 'is_approved', 'approved_by',
        'schedule_name_snapshot', 'schedule_start_time_snapshot', 'schedule_end_time_snapshot',
        'schedule_break_minutes_snapshot', 'schedule_standard_hours_snapshot',
        'schedule_grace_minutes_snapshot', 'schedule_early_grace_minutes_snapshot',
        'schedule_min_half_day_hours_snapshot', 'schedule_is_overnight_snapshot',
        'schedule_working_days_snapshot',
    )

    def perform_service_delete(self, request, obj):
        from hr.attendance_service import AttendanceService
        AttendanceService.delete_manual_record(obj, actor=request.user, reason='حذف سجل يدوي من لوحة الإدارة', request=request)


@admin.register(AttendanceCorrectionLog)
class AttendanceCorrectionLogAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('attendance', 'actor', 'reason', 'created_at')


@admin.register(EmployeeAdvance)
class EmployeeAdvanceAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('advance_number', 'employee', 'amount', 'repaid_amount', 'remaining_amount', 'installments_count', 'payout_mode', 'status')
    list_filter = ('status', 'payout_mode')
    search_fields = ('advance_number', 'employee__employee_code', 'employee__full_name')
    readonly_fields = (
        'advance_number', 'employee', 'amount', 'repaid_amount', 'remaining_amount',
        'monthly_installment', 'payout_mode', 'vault', 'vault_transaction',
        'journal_entry', 'status', 'approved_by', 'approved_at', 'disbursed_at',
        'rejected_by', 'rejected_at', 'cancelled_by', 'cancelled_at', 'created_by', 'created_at',
    )

    def has_add_permission(self, request):
        return False

    def perform_service_delete(self, request, obj):
        from accounts.permissions import has_explicit_role_permission
        from hr.payroll_service import EmployeeAdvanceService
        can_exceed = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')
        EmployeeAdvanceService.delete_advance(
            obj,
            actor=request.user,
            reason='حذف من لوحة الإدارة',
            allow_negative_vault_balance=can_exceed,
            request=request,
        )


@admin.register(EmployeeAdvanceInstallment)
class EmployeeAdvanceInstallmentAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('advance', 'year', 'month', 'scheduled_amount', 'paid_amount', 'status')
    list_filter = ('status', 'year', 'month')


@admin.register(PayrollRun)
class PayrollRunAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('run_code', 'year', 'month', 'period_start', 'period_end', 'total_gross', 'total_deductions', 'total_net', 'total_paid', 'remaining_display', 'status')
    list_filter = ('status', 'year')
    search_fields = ('run_code',)
    readonly_fields = (
        'run_code', 'period_start', 'period_end', 'status', 'total_gross', 'total_deductions', 'total_net',
        'total_paid', 'accrual_journal_entry', 'approved_by', 'approved_at',
    )

    @admin.display(description="المتبقي")
    def remaining_display(self, obj):
        return f"{obj.remaining_amount:,.2f} ج.م"

    def has_add_permission(self, request):
        return False

    def perform_service_delete(self, request, obj):
        from hr.payroll_service import PayrollService
        PayrollService.delete_payroll_run(obj, actor=request.user, reason='حذف من لوحة الإدارة', request=request)


@admin.register(PayrollEntry)
class PayrollEntryAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = (
        'payroll_run', 'employee', 'basic_salary', 'allowances',
        'allowance_adjustments_amount', 'rewards_amount', 'penalties_amount',
        'gross_earnings', 'total_deductions', 'net_salary', 'paid_amount',
        'remaining_display', 'payment_status',
    )
    list_filter = ('payment_status',)
    search_fields = ('payroll_run__run_code', 'employee__employee_code', 'employee__full_name')

    @admin.display(description="المتبقي")
    def remaining_display(self, obj):
        return f"{obj.remaining_to_pay:,.2f} ج.م"


@admin.register(PayrollDisbursement)
class PayrollDisbursementAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('payroll_entry', 'vault', 'payment_date', 'amount', 'payment_method', 'is_reversed')


@admin.register(EndOfServiceSettlement)
class EndOfServiceSettlementAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('settlement_number', 'employee', 'settlement_date', 'net_settlement', 'status')


class CompanyBranchAdminForm(forms.ModelForm):
    class Meta:
        model = CompanyBranch
        fields = '__all__'

    def clean_is_active(self):
        is_active = self.cleaned_data.get('is_active')
        if self.instance and self.instance.pk and not is_active:
            from master_data.services import SettingsService
            prof = SettingsService.get_company_profile(force_refresh=True)
            if prof and prof.default_branch_id == self.instance.pk:
                raise forms.ValidationError(
                    "لا يمكن تعطيل الفرع الافتراضي للشركة قبل تغييره من إعدادات بيانات الشركة."
                )
        return is_active


@admin.register(CompanyBranch)
class CompanyBranchAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    form = CompanyBranchAdminForm
    list_display = ('code', 'name', 'area', 'latitude', 'longitude', 'gps_tolerance_meters', 'is_company_default', 'is_active')
    list_filter = ('area', 'is_active')
    search_fields = ('code', 'name', 'address')

    @admin.display(boolean=True, description="الفرع الافتراضي")
    def is_company_default(self, obj):
        from master_data.services import SettingsService
        prof = SettingsService.get_company_profile()
        return bool(prof and prof.default_branch_id == obj.pk)

    def delete_model(self, request, obj):
        from django.contrib import messages as dj_messages
        from master_data.services import SettingsService
        prof = SettingsService.get_company_profile(force_refresh=True)
        if prof and prof.default_branch_id == obj.pk:
            dj_messages.error(request, f"لا يمكن حذف الفرع ({obj.name}) لأنه محدد حالياً كفرع افتراضي للشركة.")
            return
        super().delete_model(request, obj)


@admin.register(EmployeeBranchAssignment)
class EmployeeBranchAssignmentAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'branch', 'is_primary', 'assigned_by', 'assigned_at')
    list_filter = ('branch', 'is_primary')
    search_fields = ('employee__employee_code', 'employee__full_name', 'branch__name')


@admin.register(LeaveEntitlementRule)
class LeaveEntitlementRuleAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('leave_type', 'name', 'min_service_years', 'max_service_years', 'annual_days', 'effective_from', 'effective_to', 'priority', 'is_active')
    list_filter = ('leave_type', 'is_active', 'requires_disability_flag')
    search_fields = ('name',)


@admin.register(LeaveBalanceLedger)
class LeaveBalanceLedgerAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'leave_type', 'year', 'entry_type', 'delta_days', 'balance_after', 'actor', 'created_at')
    list_filter = ('year', 'leave_type', 'entry_type')
    search_fields = ('employee__employee_code', 'employee__full_name', 'reason')


@admin.register(AttendanceExceptionRequest)
class AttendanceExceptionRequestAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('request_number', 'employee', 'work_date', 'action_type', 'failure_code', 'status', 'reviewed_by', 'created_at')
    list_filter = ('status', 'action_type', 'failure_code', 'work_date')
    search_fields = ('request_number', 'employee__employee_code', 'employee__full_name', 'employee_reason')


@admin.register(Meeting)
class MeetingAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('meeting_number', 'title', 'meeting_date', 'start_time', 'end_time', 'location_mode', 'status', 'organizer')
    list_filter = ('status', 'location_mode', 'meeting_date')
    search_fields = ('meeting_number', 'title', 'location_name')
    readonly_fields = ('meeting_number', 'status', 'reminder_sent_at', 'absences_finalized_at')

    def perform_service_delete(self, request, obj):
        from hr.meeting_service import MeetingService
        MeetingService.delete_unused_meeting(obj, actor=request.user, reason='حذف من لوحة الإدارة', request=request)


@admin.register(MeetingAttendance)
class MeetingAttendanceAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('meeting', 'employee', 'status', 'checked_in_at', 'late_minutes', 'gps_verification_status', 'is_manual_override', 'override_reason')
    list_filter = ('status', 'gps_verification_status', 'is_manual_override')
    search_fields = ('meeting__meeting_number', 'meeting__title', 'employee__employee_code', 'employee__full_name', 'override_reason')


@admin.register(MeetingAttendanceLog)
class MeetingAttendanceLogAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('meeting_attendance', 'actor', 'previous_status', 'new_status', 'reason', 'created_at')


@admin.register(EmployeeBranchHistory)
class EmployeeBranchHistoryAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'previous_branch', 'new_branch', 'effective_date', 'changed_by', 'created_at')
    list_filter = ('new_branch', 'effective_date')
    search_fields = ('employee__employee_code', 'employee__full_name', 'reason')


@admin.register(RoleSalaryDefault)
class RoleSalaryDefaultAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('role', 'default_basic_salary', 'default_allowances', 'default_mobile_deduction', 'default_insurance_deduction', 'updated_at')


@admin.register(EmployeeAdjustment)
class EmployeeAdjustmentAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('adjustment_number', 'employee', 'adjustment_type', 'amount', 'effective_date', 'target_payroll_year', 'target_payroll_month', 'status', 'payroll_entry')
    list_filter = ('adjustment_type', 'status', 'effective_date', 'target_payroll_year', 'target_payroll_month')
    search_fields = ('adjustment_number', 'employee__employee_code', 'employee__full_name', 'reason')
    readonly_fields = ('adjustment_number', 'status', 'payroll_entry', 'approved_by', 'approved_at')

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        if obj and obj.status != 'pending':
            for f in ('employee', 'adjustment_type', 'amount', 'effective_date', 'target_payroll_year', 'target_payroll_month', 'reason'):
                if f not in base:
                    base.append(f)
        return tuple(base)

    def perform_service_delete(self, request, obj):
        from hr.adjustment_service import AdjustmentService
        AdjustmentService.cancel_adjustment(obj, actor=request.user, reason='إلغاء من لوحة الإدارة', request=request)


@admin.register(RoleSalesTargetRule)
class RoleSalesTargetRuleAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'role', 'period_type', 'metric_mode', 'target_orders_count', 'target_orders_value', 'incentive_calc_type', 'incentive_value', 'is_active')
    list_filter = ('role', 'period_type', 'metric_mode', 'is_active')


@admin.register(EmployeeIncentiveAward)
class EmployeeIncentiveAwardAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('award_number', 'employee', 'target_rule', 'payroll_year', 'payroll_month', 'achievement_pct', 'incentive_amount', 'status')
    list_filter = ('status', 'payroll_year', 'payroll_month')
    search_fields = ('award_number', 'employee__employee_code', 'employee__full_name')
    readonly_fields = (
        'award_number', 'employee', 'target_rule', 'period_start', 'period_end',
        'payroll_year', 'payroll_month', 'incentive_amount', 'status', 'payroll_entry',
        'confirmed_by', 'confirmed_at',
    )

    def has_add_permission(self, request):
        return False

    def perform_service_delete(self, request, obj):
        from hr.target_service import TargetIncentiveService
        TargetIncentiveService.cancel_award(obj, actor=request.user, reason='إلغاء من لوحة الإدارة', request=request)


@admin.register(CompanyPolicyCategory)
class CompanyPolicyCategoryAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'icon', 'display_order', 'is_active')


@admin.register(CompanyPolicyItem)
class CompanyPolicyItemAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('code', 'title', 'category', 'version', 'is_active', 'updated_at')
    list_filter = ('category', 'is_active')
    search_fields = ('code', 'title', 'content')


@admin.register(CompanyPolicyRevision)
class CompanyPolicyRevisionAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('policy_item', 'version', 'action', 'changed_by', 'created_at')
    list_filter = ('action',)

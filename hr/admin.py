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
    AttendanceRecord,
    Department,
    Employee,
    EmployeeAdvance,
    EmployeeAdvanceInstallment,
    EmployeeDocument,
    EmployeeSalaryHistory,
    EmployeeStatusHistory,
    EndOfServiceSettlement,
    HRSettings,
    JobTitle,
    LeaveApprovalLog,
    LeaveBalance,
    LeaveRequest,
    LeaveType,
    PayrollDisbursement,
    PayrollEntry,
    PayrollRun,
    PublicHoliday,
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
    list_display = ('name', 'start_time', 'end_time', 'grace_minutes', 'require_gps', 'is_default', 'is_active')


@admin.register(HRSettings)
class HRSettingsAdmin(SingletonSettingsAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'employee_code_prefix', 'quotas_confirmed', 'attendance_policy_confirmed', 'allow_self_leave_approval')


@admin.register(Employee)
class EmployeeAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('employee_code', 'full_name', 'department', 'job_title', 'region', 'employment_status', 'user')
    list_filter = ('employment_status', 'administration', 'department', 'region')
    search_fields = ('employee_code', 'full_name', 'full_name_en', 'mobile')


@admin.register(EmployeeDocument)
class EmployeeDocumentAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'document_type', 'title', 'expiry_date', 'is_current', 'is_archived')
    list_filter = ('document_type', 'is_current', 'is_archived')
    search_fields = ('employee__employee_code', 'employee__full_name', 'title')

    def perform_service_delete(self, request, obj):
        obj.is_archived = True
        obj.is_current = False
        obj.save(update_fields=['is_archived', 'is_current'])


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
    list_display = ('code', 'name', 'is_paid', 'default_annual_quota', 'requires_attachment', 'allow_carry_over', 'is_active')


@admin.register(LeaveBalance)
class LeaveBalanceAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'leave_type', 'year', 'entitled_days', 'carried_over_days', 'used_days', 'pending_days')
    list_filter = ('year', 'leave_type')


@admin.register(LeaveRequest)
class LeaveRequestAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('request_number', 'employee', 'leave_type', 'start_date', 'end_date', 'days_count', 'status')
    list_filter = ('status', 'leave_type')

    def perform_service_delete(self, request, obj):
        from hr.leave_service import LeaveService
        LeaveService.cancel_request(obj, request.user, reason='إلغاء من لوحة الإدارة')


@admin.register(LeaveApprovalLog)
class LeaveApprovalLogAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('leave_request', 'action', 'actor', 'status_before', 'status_after', 'is_self_approval', 'created_at')


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('employee', 'work_date', 'check_in_at', 'check_out_at', 'status', 'late_minutes', 'overtime_minutes', 'is_manual_correction')
    list_filter = ('status', 'work_date', 'is_manual_correction')


@admin.register(AttendanceCorrectionLog)
class AttendanceCorrectionLogAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('attendance', 'actor', 'reason', 'created_at')


@admin.register(EmployeeAdvance)
class EmployeeAdvanceAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('advance_number', 'employee', 'amount', 'installments_count', 'remaining_amount', 'status')
    list_filter = ('status',)


@admin.register(EmployeeAdvanceInstallment)
class EmployeeAdvanceInstallmentAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('advance', 'year', 'month', 'scheduled_amount', 'paid_amount', 'status')
    list_filter = ('status', 'year', 'month')


@admin.register(PayrollRun)
class PayrollRunAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('run_code', 'year', 'month', 'total_gross', 'total_deductions', 'total_net', 'total_paid', 'status')
    list_filter = ('status', 'year')

    def perform_service_delete(self, request, obj):
        if obj.status != 'draft':
            from django.core.exceptions import ValidationError
            raise ValidationError("يمكن حذف كشوف المرتبات في حالة المسودة فقط.")
        obj.delete()


@admin.register(PayrollEntry)
class PayrollEntryAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('payroll_run', 'employee', 'basic_salary', 'gross_earnings', 'total_deductions', 'net_salary', 'paid_amount', 'payment_status')
    list_filter = ('payment_status',)


@admin.register(PayrollDisbursement)
class PayrollDisbursementAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('payroll_entry', 'vault', 'payment_date', 'amount', 'payment_method', 'is_reversed')


@admin.register(EndOfServiceSettlement)
class EndOfServiceSettlementAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('settlement_number', 'employee', 'settlement_date', 'net_settlement', 'status')

from django.contrib import admin
from master_data.admin_mixins import (
    ImmutableAdminMixin,
    ProtectedMasterAdminMixin,
    SingletonSettingsAdminMixin,
)
from accounting.models import (
    Account,
    AccountingSettings,
    ExpenseVoucher,
    FiscalPeriod,
    FiscalYear,
    JournalEntry,
    JournalEntryLine,
    RevenueVoucher,
    VendorBill,
)


@admin.register(Account)
class AccountAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('code', 'name', 'name_en', 'account_type', 'normal_balance', 'is_control_account', 'is_active')
    list_filter = ('account_type', 'is_control_account', 'is_system', 'is_active')
    search_fields = ('code', 'name', 'name_en')
    ordering = ('code',)
    readonly_fields = ('is_system', 'is_control_account')

    def get_readonly_fields(self, request, obj=None):
        ro = list(super().get_readonly_fields(request, obj))
        if obj and obj.is_system:
            ro.extend(['code', 'account_type', 'normal_balance'])
        return tuple(ro)

    def get_custom_delete_blocker(self, request, obj):
        if obj and obj.is_system:
            return f"لا يمكن حذف حساب النظام الأساسي ({obj.code} - {obj.name})."
        return None


@admin.register(AccountingSettings)
class AccountingSettingsAdmin(SingletonSettingsAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'auto_post_operational_entries', 'payroll_expense_presentation', 'cutover_date', 'updated_at')


@admin.register(FiscalYear)
class FiscalYearAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'start_date', 'end_date', 'is_closed', 'closed_by', 'closed_at')
    list_filter = ('is_closed',)
    readonly_fields = ('is_closed', 'closed_by', 'closed_at')


@admin.register(FiscalPeriod)
class FiscalPeriodAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('fiscal_year', 'year', 'month', 'start_date', 'end_date', 'status', 'closed_by')
    list_filter = ('status', 'year')
    readonly_fields = ('status', 'closed_by', 'closed_at')


class JournalEntryLineInline(admin.TabularInline):
    model = JournalEntryLine
    extra = 0
    can_delete = False
    readonly_fields = ('line_order', 'account', 'debit', 'credit', 'description', 'area', 'contact', 'vault', 'employee', 'department')

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(JournalEntry)
class JournalEntryAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('entry_number', 'entry_date', 'source_type', 'total_debit', 'total_credit', 'status', 'posted_by')
    list_filter = ('status', 'source_type', 'entry_date')
    search_fields = ('entry_number', 'description', 'reference')
    inlines = [JournalEntryLineInline]


@admin.register(JournalEntryLine)
class JournalEntryLineAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('journal_entry', 'line_order', 'account', 'debit', 'credit', 'description')
    list_filter = ('account',)
    search_fields = ('journal_entry__entry_number', 'account__code', 'account__name', 'description')


@admin.register(ExpenseVoucher)
class ExpenseVoucherAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('voucher_number', 'expense_date', 'expense_type', 'gl_account', 'supplier', 'customer', 'amount', 'payment_mode', 'area', 'brick', 'responsible_user', 'status')
    list_filter = ('status', 'payment_mode', 'expense_type', 'area')
    search_fields = ('voucher_number', 'description', 'reference_number', 'supplier__name', 'customer__name')
    raw_id_fields = ('supplier', 'customer', 'journal_entry', 'vault_transaction')


@admin.register(RevenueVoucher)
class RevenueVoucherAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('voucher_number', 'revenue_date', 'gl_account', 'amount', 'vault', 'status')
    list_filter = ('status',)
    search_fields = ('voucher_number', 'description')


@admin.register(VendorBill)
class VendorBillAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('bill_number', 'bill_date', 'supplier', 'expense_type', 'amount', 'status')
    list_filter = ('status', 'expense_type')
    search_fields = ('bill_number', 'supplier__name', 'supplier_invoice_ref', 'description')

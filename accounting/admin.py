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
    VaultReconciliation,
    VendorBill,
)


@admin.register(Account)
class AccountAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('code', 'name', 'name_en', 'account_type', 'normal_balance', 'is_control_account', 'is_active')
    list_filter = ('account_type', 'is_control_account', 'is_system', 'is_active')
    search_fields = ('code', 'name', 'name_en')
    ordering = ('code',)


@admin.register(AccountingSettings)
class AccountingSettingsAdmin(SingletonSettingsAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'auto_post_operational_entries', 'payroll_expense_presentation', 'cutover_date', 'updated_at')


@admin.register(FiscalYear)
class FiscalYearAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'start_date', 'end_date', 'is_closed', 'closed_by', 'closed_at')
    list_filter = ('is_closed',)


@admin.register(FiscalPeriod)
class FiscalPeriodAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('fiscal_year', 'year', 'month', 'start_date', 'end_date', 'status', 'closed_by')
    list_filter = ('status', 'year')


class JournalEntryLineInline(admin.TabularInline):
    model = JournalEntryLine
    extra = 0
    can_delete = False
    readonly_fields = ('line_order', 'account', 'debit', 'credit', 'description', 'area', 'contact', 'vault')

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
    list_display = ('voucher_number', 'expense_date', 'expense_type', 'gl_account', 'amount', 'payment_mode', 'status')
    list_filter = ('status', 'payment_mode', 'expense_type')
    search_fields = ('voucher_number', 'description', 'reference_number')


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


@admin.register(VaultReconciliation)
class VaultReconciliationAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('vault', 'reconciliation_date', 'system_balance', 'statement_balance', 'difference', 'status')
    list_filter = ('status', 'reconciliation_date')

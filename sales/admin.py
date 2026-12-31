from django.contrib import admin
from django.utils.html import format_html
from django.utils import timezone
from .models import (
    CustomerAccount, CustomerTransaction, SalesOrder,
    SalesOrderItem, Collection, SalesReturnOrder, SalesReturnOrderItem
)
from master_data.admin_mixins import ControlledServiceDeleteAdminMixin, ImmutableAdminMixin


class SalesOrderItemInline(admin.TabularInline):
    model = SalesOrderItem
    extra = 0
    fields = ('product', 'quantity', 'unit_price', 'discount_percentage', 'discount_amount', 'tax_percentage', 'subtotal')
    readonly_fields = ('product', 'quantity', 'unit_price', 'discount_percentage', 'discount_amount', 'tax_percentage', 'subtotal')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class SalesReturnOrderItemInline(admin.TabularInline):
    model = SalesReturnOrderItem
    extra = 0
    fields = ('product', 'quantity', 'unit_price', 'discount_percentage', 'tax_percentage', 'condition', 'subtotal', 'batch_number', 'expiry_date')
    readonly_fields = ('product', 'quantity', 'unit_price', 'discount_percentage', 'tax_percentage', 'condition', 'subtotal', 'batch_number', 'expiry_date')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SalesOrder)
class SalesOrderAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    def perform_service_delete(self, request, obj):
        from sales.services import SalesOrderService
        SalesOrderService.delete_order(obj, request.user)
    list_display = (
        'order_number', 'invoice_number', 'customer', 'source_warehouse', 'order_date',
        'status_badge', 'payment_status_badge', 'grand_total_display', 'created_by',
        'approved_by', 'approved_at'
    )
    list_select_related = ('customer', 'source_warehouse', 'created_by', 'approved_by')
    raw_id_fields = ('customer', 'delivery_address', 'memo')
    list_filter = ('status', 'payment_status', 'source_warehouse', 'order_date')
    search_fields = ('order_number', 'invoice_number', 'serial_num', 'customer__name', 'customer__code', 'notes')
    date_hierarchy = 'order_date'
    inlines = [SalesOrderItemInline]
    readonly_fields = (
        'serial_num', 'order_number', 'invoice_number', 'invoice_date', 'customer', 'delivery_address', 'source_warehouse',
        'order_date', 'delivery_date', 'due_date', 'status', 'payment_status', 'memo',
        'stock_posted', 'stock_posted_at', 'financial_posted', 'financial_posted_at', 'posting_policy_snapshot',
        'subtotal', 'items_discount_total', 'custom_discount_percentage', 'custom_discount_amount',
        'tax_amount', 'shipping_fees', 'grand_total',
        'approved_by', 'approved_at', 'rejection_reason', 'created_by', 'created_at', 'updated_at',
    )
    actions = ['approve_selected_orders']

    def has_add_permission(self, request):
        return False

    fieldsets = (
        ('معلومات أمر البيع', {
            'fields': ('serial_num', 'order_number', 'invoice_number', 'invoice_date', 'customer', 'delivery_address', 'source_warehouse', 'order_date', 'delivery_date', 'status', 'payment_status')
        }),
        ('الربط المخزني والمالي', {
            'fields': (
                'memo', 'stock_posted', 'stock_posted_at', 'financial_posted', 'financial_posted_at',
                'posting_policy_snapshot',
                'subtotal', 'items_discount_total', 'custom_discount_percentage', 'custom_discount_amount',
                'tax_amount', 'shipping_fees', 'grand_total',
            )
        }),
        ('الاعتماد والملاحظات', {
            'fields': ('approved_by', 'approved_at', 'rejection_reason', 'notes', 'created_by', 'created_at', 'updated_at')
        }),
    )

    def status_badge(self, obj):
        mapping = {
            'approved': 'admin-pill-success',
            'manager_approval': 'admin-pill-success',
            'delivered': 'admin-pill-info',
            'invoiced': 'admin-pill-purple',
            'preparing': 'admin-pill-info',
            'pending': 'admin-pill-warning',
            'rejected': 'admin-pill-danger',
            'cancelled': 'admin-pill-neutral',
        }
        cls = mapping.get(obj.status, 'admin-pill-neutral')
        return format_html('<span class="admin-pill {}">{}</span>', cls, obj.status_display_ar)
    status_badge.short_description = "الحالة"

    def payment_status_badge(self, obj):
        ps_mapping = {
            'paid': 'admin-pill-success',
            'partial': 'admin-pill-info',
            'credit': 'admin-pill-warning',
            'returned': 'admin-pill-danger',
        }
        cls = ps_mapping.get(obj.payment_status, 'admin-pill-neutral')
        return format_html('<span class="admin-pill {}">{}</span>', cls, obj.payment_status_display_ar)
    payment_status_badge.short_description = "حالة السداد"

    def grand_total_display(self, obj):
        return f"{obj.grand_total:,.2f} ج.م"
    grand_total_display.short_description = "إجمالي القيمة"

    @admin.action(description="اعتماد أوامر البيع المحددة")
    def approve_selected_orders(self, request, queryset):
        from sales.services import SalesOrderService
        approved = 0
        for order in queryset.filter(status='pending'):
            try:
                SalesOrderService.approve_order(order, request.user)
                approved += 1
            except Exception:
                continue
        self.message_user(request, f"تم اعتماد {approved} أمر بيع بنجاح.")


@admin.register(SalesOrderItem)
class SalesOrderItemAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('order', 'product', 'quantity', 'unit_price', 'subtotal')
    list_filter = ('order__status', 'order__source_warehouse')
    search_fields = ('product__name', 'order__order_number')


@admin.register(Collection)
class CollectionAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = (
        'serial_num', 'customer', 'vault', 'amount_display', 'collection_date',
        'payment_method_badge', 'status_badge', 'created_by',
    )
    list_select_related = ('customer', 'vault', 'created_by', 'sales_order')
    raw_id_fields = ('customer', 'sales_order')
    list_filter = ('is_reversed', 'payment_method', 'vault', 'collection_date')
    search_fields = ('serial_num', 'customer__name', 'customer__code', 'notes')
    date_hierarchy = 'collection_date'
    readonly_fields = (
        'serial_num', 'customer', 'sales_order', 'is_reversed', 'reversed_at',
        'reversed_by', 'reversal_reason', 'created_by', 'updated_by', 'created_at', 'updated_at',
    )

    fieldsets = (
        ('البيانات الأساسية (غير قابلة للتعديل بعد الإنشاء)', {
            'fields': ('serial_num', 'customer', 'sales_order')
        }),
        ('بيانات التحصيل القابلة للتعديل', {
            'fields': ('amount', 'vault', 'collection_date', 'due_date', 'payment_method', 'notes')
        }),
        ('حالة العكس والتدقيق', {
            'fields': ('is_reversed', 'reversed_at', 'reversed_by', 'reversal_reason', 'created_by', 'updated_by', 'created_at', 'updated_at')
        }),
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.is_reversed:
            return False
        return super().has_change_permission(request, obj=obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_reversed:
            return False
        return super().has_delete_permission(request, obj=obj)

    def save_model(self, request, obj, form, change):
        from django.contrib import messages
        from django.core.exceptions import ValidationError
        from sales.services import CollectionService
        if not change:
            messages.error(request, "يجب إنشاء سندات التحصيل من واجهة النظام لضمان سلامة الخزن وحسابات العملاء.")
            return
        try:
            CollectionService.update_collection(
                obj,
                request.user,
                amount=form.cleaned_data.get('amount'),
                collection_date=form.cleaned_data.get('collection_date'),
                vault=form.cleaned_data.get('vault'),
                payment_method=form.cleaned_data.get('payment_method'),
                notes=form.cleaned_data.get('notes'),
                due_date=form.cleaned_data.get('due_date'),
                reason='[Django Admin] تعديل سند تحصيل',
                request=request,
            )
        except ValidationError as exc:
            msg = '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
            messages.error(request, f"تعذر تعديل سند التحصيل #{obj.serial_num}: {msg}")

    def perform_service_delete(self, request, obj):
        from sales.services import CollectionService
        CollectionService.reverse_collection(
            obj,
            request.user,
            reason='[Django Admin] حذف وعكس سند التحصيل',
            action_label='delete',
            request=request,
        )

    def amount_display(self, obj):
        return f"{obj.amount:,.2f} ج.م"
    amount_display.short_description = "المبلغ المحصل"

    def payment_method_badge(self, obj):
        if obj.payment_method == 'cash':
            return format_html('<span class="admin-pill admin-pill-success">نقدي</span>')
        if obj.payment_method == 'bank_transfer':
            return format_html('<span class="admin-pill admin-pill-purple">تحويل بنكي</span>')
        return format_html('<span class="admin-pill admin-pill-info">شيك</span>')
    payment_method_badge.short_description = "طريقة الدفع"

    def status_badge(self, obj):
        if obj.is_reversed:
            return format_html('<span class="admin-pill admin-pill-danger">معكوس / ملغي</span>')
        return format_html('<span class="admin-pill admin-pill-success">نشط</span>')
    status_badge.short_description = "الحالة"


@admin.register(CustomerAccount)
class CustomerAccountAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('customer', 'credit_limit_display', 'current_balance_display', 'overdue_balance_display', 'last_transaction_date')
    search_fields = ('customer__name', 'customer__code')

    def credit_limit_display(self, obj):
        return f"{obj.credit_limit:,.2f} ج.م"
    credit_limit_display.short_description = "حد الائتمان"

    def current_balance_display(self, obj):
        return f"{obj.current_balance:,.2f} ج.م"
    current_balance_display.short_description = "الرصيد المستحق"

    def overdue_balance_display(self, obj):
        return f"{obj.overdue_balance:,.2f} ج.م"
    overdue_balance_display.short_description = "المتأخرات"


@admin.register(CustomerTransaction)
class CustomerTransactionAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = (
        'serial', 'account', 'transaction_type_badge', 'reason',
        'transaction_date', 'debit_display', 'credit_display', 'running_balance_display'
    )
    list_select_related = ('account__customer', 'created_by')
    raw_id_fields = ('account',)
    list_filter = ('transaction_type', 'reason', 'transaction_date')
    search_fields = ('account__customer__name', 'serial', 'description')
    date_hierarchy = 'transaction_date'

    def transaction_type_badge(self, obj):
        if obj.transaction_type == 'debit':
            return format_html('<span class="admin-pill admin-pill-danger">مدين (فاتورة)</span>')
        return format_html('<span class="admin-pill admin-pill-success">دائن (سداد)</span>')
    transaction_type_badge.short_description = "نوع القيد"

    def debit_display(self, obj):
        return f"{obj.debit:,.2f} ج.م"
    debit_display.short_description = "مدين"

    def credit_display(self, obj):
        return f"{obj.credit:,.2f} ج.م"
    credit_display.short_description = "دائن"

    def running_balance_display(self, obj):
        return f"{obj.running_balance:,.2f} ج.م"
    running_balance_display.short_description = "الرصيد بعد القيد"


@admin.register(SalesReturnOrder)
class SalesReturnOrderAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    def perform_service_delete(self, request, obj):
        from sales.services import SalesReturnOrderService
        SalesReturnOrderService.delete_return_order(obj, request.user)
    list_display = ('order_number', 'credit_note_number', 'customer', 'target_warehouse', 'order_date', 'status', 'grand_total', 'created_by')
    list_filter = ('status', 'target_warehouse', 'order_date')
    search_fields = ('order_number', 'credit_note_number', 'customer__name')
    date_hierarchy = 'order_date'
    inlines = [SalesReturnOrderItemInline]
    readonly_fields = (
        'serial_num', 'order_number', 'credit_note_number', 'credit_note_date', 'sales_order', 'customer', 'target_warehouse',
        'order_date', 'status', 'memo', 'stock_posted', 'stock_posted_at',
        'financial_posted', 'financial_posted_at', 'posting_policy_snapshot',
        'subtotal', 'discount_total', 'tax_amount', 'grand_total',
        'approved_by', 'approved_at', 'created_by', 'updated_by', 'created_at', 'updated_at',
    )

    def has_add_permission(self, request):
        return False


@admin.register(SalesReturnOrderItem)
class SalesReturnOrderItemAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('order', 'product', 'quantity', 'unit_price', 'subtotal')
    search_fields = ('product__name', 'order__order_number')

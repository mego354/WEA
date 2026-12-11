from django.contrib import admin
from django.utils.html import format_html
from django.utils import timezone
from .models import PurchaseOrder, PurchaseOrderItem, PurchaseReturnOrder, PurchaseReturnOrderItem
from master_data.admin_mixins import ControlledServiceDeleteAdminMixin, ImmutableAdminMixin


class PurchaseOrderItemInline(admin.TabularInline):
    model = PurchaseOrderItem
    extra = 0
    fields = ('item_order', 'product', 'quantity', 'unit_price', 'discount_percentage', 'discount_amount', 'tax_percentage', 'subtotal', 'total_price')
    readonly_fields = ('item_order', 'product', 'quantity', 'unit_price', 'discount_percentage', 'discount_amount', 'tax_percentage', 'subtotal', 'total_price')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class PurchaseReturnOrderItemInline(admin.TabularInline):
    model = PurchaseReturnOrderItem
    extra = 0
    fields = ('item_order', 'product', 'quantity', 'unit_price', 'tax_percentage', 'subtotal', 'total_price', 'product_batch_number', 'product_expiry_date')
    readonly_fields = ('item_order', 'product', 'quantity', 'unit_price', 'tax_percentage', 'subtotal', 'total_price', 'product_batch_number', 'product_expiry_date')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    def perform_service_delete(self, request, obj):
        from purchases.services import PurchaseOrderService
        PurchaseOrderService.delete_order(obj, request.user)
    list_display = (
        'order_number', 'supplier', 'target_warehouse', 'order_date',
        'status_badge', 'grand_total_display', 'items_count',
        'created_by', 'approved_by', 'approved_at'
    )
    list_filter = ('status', 'target_warehouse', 'order_date', 'is_hold', 'is_canceled')
    search_fields = ('order_number', 'serial_num', 'supplier__name', 'supplier__code', 'notes')
    date_hierarchy = 'order_date'
    inlines = [PurchaseOrderItemInline]
    readonly_fields = (
        'serial_num', 'order_number', 'supplier', 'target_warehouse', 'order_date',
        'expected_delivery_date', 'due_date', 'status', 'payment_status', 'delivery_address',
        'memo', 'stocked_at', 'invoiced_at',
        'stock_posted', 'stock_posted_at', 'financial_posted', 'financial_posted_at', 'posting_policy_snapshot',
        'items_count', 'items_quantity',
        'subtotal', 'items_discount_total', 'custom_discount_percentage', 'custom_discount_amount',
        'tax_amount', 'shipping_fees', 'grand_total', 'approved_by', 'approved_at',
        'rejection_reason', 'created_by', 'updated_by', 'created_at', 'updated_at',
    )
    actions = ['approve_selected_orders', 'mark_as_hold']

    def has_add_permission(self, request):
        return False

    fieldsets = (
        ('بيانات أمر الشراء', {
            'fields': ('serial_num', 'order_number', 'supplier', 'target_warehouse', 'order_date', 'expected_delivery_date', 'status', 'is_hold')
        }),
        ('التوصيل والاستلام', {
            'fields': (
                'delivery_address', 'delivery_agent', 'delivery_time', 'memo', 'stocked_at', 'invoiced_at',
                'stock_posted', 'stock_posted_at', 'financial_posted', 'financial_posted_at', 'posting_policy_snapshot',
            )
        }),
        ('القيم المالية والخصومات', {
            'fields': ('items_count', 'items_quantity', 'subtotal', 'items_discount_total', 'custom_discount_percentage', 'custom_discount_amount', 'tax_amount', 'shipping_fees', 'grand_total')
        }),
        ('الاعتماد والملاحظات', {
            'fields': ('approved_by', 'approved_at', 'rejection_reason', 'notes', 'created_by', 'updated_by', 'created_at', 'updated_at')
        }),
    )

    def status_badge(self, obj):
        mapping = {
            'approved': 'admin-pill-success',
            'picked': 'admin-pill-info',
            'settled': 'admin-pill-purple',
            'pending': 'admin-pill-warning',
            'rejected': 'admin-pill-danger',
            'cancelled': 'admin-pill-neutral',
        }
        cls = mapping.get(obj.status, 'admin-pill-neutral')
        return format_html('<span class="admin-pill {}">{}</span>', cls, obj.get_status_display())
    status_badge.short_description = "الحالة"

    def grand_total_display(self, obj):
        return f"{obj.grand_total:,.2f} ج.م"
    grand_total_display.short_description = "المبلغ الإجمالي"

    @admin.action(description="اعتماد أوامر الشراء المحددة")
    def approve_selected_orders(self, request, queryset):
        from purchases.services import PurchaseOrderService
        approved = 0
        for order in queryset.filter(status='pending'):
            try:
                PurchaseOrderService.approve_order(order, request.user)
                approved += 1
            except Exception:
                continue
        self.message_user(request, f"تم اعتماد {approved} أمر شراء بنجاح.")

    @admin.action(description="تعليق أوامر الشراء المحددة (Hold)")
    def mark_as_hold(self, request, queryset):
        from accounts.services import AuditLogService
        updated = 0
        for order in queryset.filter(is_hold=False):
            order.is_hold = True
            order.updated_by = request.user
            order.save(update_fields=['is_hold', 'updated_by', 'updated_at'])
            AuditLogService.log(
                action_type='PURCHASE_ORDER_UPDATED',
                module='purchases',
                actor=request.user,
                record_id=order.pk,
                record_name=order.order_number,
                previous_values={'is_hold': False},
                new_values={'is_hold': True, 'source': 'django_admin'},
                description=f"تعليق أمر الشراء {order.order_number} من لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تم تعليق {updated} أمر شراء بنجاح.")


@admin.register(PurchaseOrderItem)
class PurchaseOrderItemAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('order', 'product', 'quantity', 'unit_price', 'total_price', 'product_batch_number', 'product_expiry_date')
    list_filter = ('order__status', 'order__target_warehouse')
    search_fields = ('product__name', 'order__order_number', 'product_batch_number')


@admin.register(PurchaseReturnOrder)
class PurchaseReturnOrderAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    def perform_service_delete(self, request, obj):
        from purchases.services import PurchaseReturnOrderService
        PurchaseReturnOrderService.delete_return_order(obj, request.user)
    list_display = ('order_number', 'supplier', 'warehouse', 'order_date', 'status_badge', 'grand_total_display', 'created_by')
    list_filter = ('status', 'warehouse', 'order_date')
    search_fields = ('order_number', 'supplier__name')
    date_hierarchy = 'order_date'
    inlines = [PurchaseReturnOrderItemInline]
    readonly_fields = (
        'serial_num', 'order_number', 'purchase_order', 'supplier', 'warehouse', 'order_date',
        'status', 'memo', 'stock_posted', 'stock_posted_at',
        'financial_posted', 'financial_posted_at', 'posting_policy_snapshot',
        'items_count', 'items_quantity', 'subtotal', 'tax_amount', 'grand_total',
        'approved_by', 'approved_at', 'created_by', 'updated_by', 'created_at', 'updated_at',
    )

    def has_add_permission(self, request):
        return False

    def status_badge(self, obj):
        mapping = {
            'approved': 'admin-pill-success',
            'delivered': 'admin-pill-info',
            'settled': 'admin-pill-purple',
            'pending': 'admin-pill-warning',
            'cancelled': 'admin-pill-danger',
        }
        cls = mapping.get(obj.status, 'admin-pill-neutral')
        return format_html('<span class="admin-pill {}">{}</span>', cls, obj.get_status_display())
    status_badge.short_description = "الحالة"

    def grand_total_display(self, obj):
        return f"{obj.grand_total:,.2f} ج.م"
    grand_total_display.short_description = "إجمالي المرتجع"


@admin.register(PurchaseReturnOrderItem)
class PurchaseReturnOrderItemAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('return_order', 'product', 'quantity', 'unit_price', 'total_price')
    search_fields = ('product__name', 'return_order__order_number')

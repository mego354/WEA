from django.contrib import admin
from django.utils.html import format_html
from .models import Warehouse, InventoryStock, InventoryLot, InventoryMemo, InventoryMemoItem
from master_data.admin_mixins import (
    ProtectedMasterAdminMixin,
    ControlledServiceDeleteAdminMixin,
    ImmutableAdminMixin,
)


class InventoryLotInline(admin.TabularInline):
    model = InventoryLot
    extra = 1


class InventoryMemoItemInline(admin.TabularInline):
    model = InventoryMemoItem
    extra = 1


@admin.register(Warehouse)
class WarehouseAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    def get_custom_delete_blocker(self, request, obj):
        if obj.stocks.filter(qty_on_hand__gt=0).exists():
            return f"لا يمكن حذف المخزن '{obj.name}' لوجود رصيد فعلي موجب بالمخزن."
        if obj.memos.exists():
            return f"لا يمكن حذف المخزن '{obj.name}' لوجود أذون مخزنية مسجلة عليه."
        return ''
    list_display = ('code', 'name', 'is_main_badge', 'manager', 'is_active_badge', 'stocks_count', 'created_at')
    list_filter = ('is_main', 'is_active')
    search_fields = ('name', 'code', 'address')

    def is_main_badge(self, obj):
        if obj.is_main:
            return format_html('<span class="admin-pill admin-pill-purple">رئيسي</span>')
        return format_html('<span class="admin-pill admin-pill-neutral">فرعي</span>')
    is_main_badge.short_description = "نوع المخزن"

    def is_active_badge(self, obj):
        if obj.is_active:
            return format_html('<span class="admin-pill admin-pill-success">نشط</span>')
        return format_html('<span class="admin-pill admin-pill-danger">معطل</span>')
    is_active_badge.short_description = "الحالة"

    def stocks_count(self, obj):
        return obj.stocks.count()
    stocks_count.short_description = "عدد الأصناف"


@admin.register(InventoryStock)
class InventoryStockAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = (
        'product', 'warehouse', 'qty_on_hand', 'qty_reserved',
        'qty_available_display', 'product_cost_display', 'total_cost_display', 'updated_at'
    )
    list_filter = ('warehouse', 'product__category')
    search_fields = ('product__name', 'product__sku_code', 'warehouse__name')
    inlines = [InventoryLotInline]

    def qty_available_display(self, obj):
        return f"{obj.qty_available:,.2f}"
    qty_available_display.short_description = "الكمية المتاحة"

    def product_cost_display(self, obj):
        return f"{obj.product_cost:,.2f} ج.م"
    product_cost_display.short_description = "متوسط التكلفة"

    def total_cost_display(self, obj):
        return f"{obj.total_cost:,.2f} ج.م"
    total_cost_display.short_description = "إجمالي القيمة"


@admin.register(InventoryLot)
class InventoryLotAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('stock', 'batch_number', 'expiry_date', 'quantity')
    list_filter = ('expiry_date', 'stock__warehouse')
    search_fields = ('batch_number', 'stock__product__name')


@admin.register(InventoryMemo)
class InventoryMemoAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    list_display = (
        'memo_number', 'memo_type_badge', 'source_badge', 'warehouse',
        'statement', 'status_badge', 'applied_at', 'created_by',
    )
    list_select_related = (
        'warehouse', 'created_by', 'reversed_by',
        'sales_order', 'sales_return_order', 'purchase_order', 'purchase_return_order',
    )
    list_filter = ('memo_type', 'status', 'warehouse')
    search_fields = ('memo_number', 'statement', 'notes')
    inlines = [InventoryMemoItemInline]
    date_hierarchy = 'created_at'
    actions = ['reverse_selected_memos']
    readonly_fields = (
        'memo_number', 'memo_type', 'status', 'applied_at',
        'reversed_at', 'reversed_by', 'reversal_reason',
        'created_by', 'updated_by', 'created_at', 'updated_at',
    )

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related(
            'outward_transfer_requests', 'inward_transfer_requests'
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        if obj is not None and (obj.is_system_generated or obj.status == 'cancelled'):
            return False
        return super().has_change_permission(request, obj=obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_system_generated:
            return False
        return super().has_delete_permission(request, obj=obj)

    def save_model(self, request, obj, form, change):
        # Defer persistence to save_related() so header + inline items reconcile
        # atomically through InventoryMemoService.update_memo().
        if change:
            request._pending_memo_header = {
                'warehouse': form.cleaned_data.get('warehouse', obj.warehouse),
                'statement': form.cleaned_data.get('statement', obj.statement),
                'notes': form.cleaned_data.get('notes', obj.notes),
            }

    def save_related(self, request, form, formsets, change):
        from django.contrib import messages
        from django.core.exceptions import ValidationError
        from inventory.services import InventoryMemoService

        if not change:
            return
        obj = form.instance
        pending_header = getattr(request, '_pending_memo_header', None) or {
            'warehouse': obj.warehouse,
            'statement': obj.statement,
            'notes': obj.notes,
        }
        items_data = []
        for fs in formsets:
            if fs.model is InventoryMemoItem:
                for inline_form in fs.forms:
                    cd = getattr(inline_form, 'cleaned_data', None) or {}
                    if not cd or cd.get('DELETE'):
                        continue
                    product = cd.get('product')
                    quantity = cd.get('quantity')
                    if product is None or quantity is None:
                        continue
                    items_data.append({
                        'product': product,
                        'quantity': quantity,
                        'unit_cost': cd.get('unit_cost'),
                        'batch_number': cd.get('batch_number') or '',
                        'expiry_date': cd.get('expiry_date') or None,
                    })
        try:
            InventoryMemoService.update_memo(
                obj,
                warehouse=pending_header['warehouse'],
                statement=pending_header['statement'],
                items_data=items_data,
                notes=pending_header['notes'],
                user=request.user,
                reason='[Django Admin] تعديل إذن مخزني يدوي',
                enforce_profile_batch=True,
                request=request,
            )
        except ValidationError as exc:
            msg = '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
            messages.error(request, f"تعذر تعديل الإذن المخزني {obj.memo_number}: {msg}")

    def perform_service_delete(self, request, obj):
        from inventory.services import InventoryMemoService
        InventoryMemoService.delete_memo(
            obj,
            request.user,
            reason='[Django Admin] حذف إذن مخزني يدوي',
            request=request,
        )

    @admin.action(description="عكس وإلغاء الأذونات المخزنية اليدوية المحددة")
    def reverse_selected_memos(self, request, queryset):
        from django.contrib import messages
        from django.core.exceptions import ValidationError
        from inventory.services import InventoryMemoService

        reversed_count = 0
        errors = []
        for memo in queryset:
            try:
                InventoryMemoService.reverse_memo(
                    memo,
                    request.user,
                    reason='[Django Admin] عكس إذن مخزني يدوي',
                    request=request,
                )
                reversed_count += 1
            except ValidationError as exc:
                msg = '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
                errors.append(f"{memo.memo_number}: {msg}")
        if reversed_count:
            messages.success(request, f"تم عكس وإلغاء {reversed_count} إذن مخزني يدوي بنجاح.")
        if errors:
            messages.error(request, "تعذر عكس بعض الأذونات: " + " | ".join(errors[:5]))

    def memo_type_badge(self, obj):
        if obj.memo_type == 'inward':
            return format_html('<span class="admin-pill admin-pill-success">إذن إضافة</span>')
        return format_html('<span class="admin-pill admin-pill-danger">إذن صرف</span>')
    memo_type_badge.short_description = "نوع الإذن"

    def source_badge(self, obj):
        label = obj.linked_source_label
        if label:
            return format_html('<span class="admin-pill admin-pill-info">{}</span>', label)
        return format_html('<span class="admin-pill admin-pill-neutral">يدوي</span>')
    source_badge.short_description = "المصدر"

    def status_badge(self, obj):
        mapping = {
            'applied': 'admin-pill-success',
            'draft': 'admin-pill-warning',
            'cancelled': 'admin-pill-danger',
        }
        cls = mapping.get(obj.status, 'admin-pill-neutral')
        return format_html('<span class="admin-pill {}">{}</span>', cls, obj.get_status_display())
    status_badge.short_description = "الحالة"


@admin.register(InventoryMemoItem)
class InventoryMemoItemAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('memo', 'product', 'quantity', 'unit_cost', 'batch_number', 'expiry_date')
    list_filter = ('memo__memo_type', 'memo__warehouse')
    search_fields = ('product__name', 'memo__memo_number', 'batch_number')

from .models import ProductTransferRequest, ProductTransferRequestItem


class ProductTransferRequestItemInline(admin.TabularInline):
    model = ProductTransferRequestItem
    extra = 0
    fields = ('product', 'requested_quantity', 'approved_quantity', 'transferred_quantity', 'batch_number', 'expiry_date')


@admin.register(ProductTransferRequest)
class ProductTransferRequestAdmin(ControlledServiceDeleteAdminMixin, admin.ModelAdmin):
    def perform_service_delete(self, request, obj):
        from django.core.exceptions import ValidationError
        if obj.status in ('transferred', 'executed'):
            raise ValidationError("لا يمكن حذف تحويل مخزني تم تنفيذه ونقل بضاعته بالفعل. استخدم الإلغاء/العكس بدلاً من الحذف.")
        obj.delete()
    list_display = (
        'reference_number', 'requesting_user', 'source_warehouse',
        'destination_warehouse', 'status_badge', 'created_at', 'approved_by', 'executed_by'
    )
    list_filter = ('status', 'source_warehouse', 'destination_warehouse')
    search_fields = ('reference_number', 'requesting_user__username', 'notes')
    date_hierarchy = 'created_at'
    inlines = [ProductTransferRequestItemInline]
    readonly_fields = ('reference_number', 'outward_memo', 'inward_memo', 'created_at', 'updated_at')

    def status_badge(self, obj):
        mapping = {
            'transferred': 'admin-pill-success',
            'approved': 'admin-pill-info',
            'pending': 'admin-pill-warning',
            'rejected': 'admin-pill-danger',
            'cancelled': 'admin-pill-neutral',
        }
        cls = mapping.get(obj.status, 'admin-pill-neutral')
        return format_html('<span class="admin-pill {}">{}</span>', cls, obj.get_status_display())
    status_badge.short_description = "الحالة"


@admin.register(ProductTransferRequestItem)
class ProductTransferRequestItemAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('request', 'product', 'requested_quantity', 'approved_quantity', 'transferred_quantity')
    list_filter = ('request__status',)
    search_fields = ('product__name', 'request__reference_number')

from django.contrib import admin
from django.utils.html import format_html
from .models import (
    Area, CompanyProfile, LocationSettings, SalesSettings,
    PurchaseSettings, ExpenseType, TicketType, ApprovalRequestType,
    AgreementType, DataSyncConfig, ERPAttachment, R2StorageConfig,
    PendingStorageDeletion, AccountTypeReportGroup,
    ContactSpecialty, ContactAccountType, ClassificationMigrationBackup,
)
from .admin_mixins import (
    ImmutableAdminMixin,
    SafeCascadeAdminMixin,
    ProtectedMasterAdminMixin,
    SingletonSettingsAdminMixin,
)


@admin.register(Area)
class AreaAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('code', 'name', 'area_type_badge', 'is_company_area', 'parent', 'assigned_users_count', 'contacts_count', 'created_at')
    list_filter = ('area_type',)
    search_fields = ('code', 'name')
    ordering = ('code',)

    def area_type_badge(self, obj):
        if obj.area_type == 'governorate':
            return format_html('<span class="admin-pill admin-pill-info">محافظة</span>')
        return format_html('<span class="admin-pill admin-pill-neutral">منطقة فرعية</span>')
    area_type_badge.short_description = "نوع المنطقة"

    def assigned_users_count(self, obj):
        return obj.assigned_users.count()
    assigned_users_count.short_description = "المستخدمين"

    def contacts_count(self, obj):
        return obj.contacts.count()
    contacts_count.short_description = "جهات الاتصال"


@admin.register(CompanyProfile)
class CompanyProfileAdmin(SingletonSettingsAdminMixin, admin.ModelAdmin):
    list_display = ('logo_thumbnail', 'company_name', 'default_branch', 'phone', 'email', 'commercial_registry', 'tax_id', 'currency', 'use_batch_number', 'use_expiry_date')
    readonly_fields = ('logo_preview',)
    exclude = ('roles_can_stock_in', 'roles_can_stock_out', 'roles_can_transfer')

    def _safe_logo_url(self, obj):
        if not obj or not getattr(obj, 'logo', None) or not getattr(obj.logo, 'name', ''):
            return ''
        try:
            return obj.logo.url or ''
        except Exception:
            return ''

    def logo_thumbnail(self, obj):
        url = self._safe_logo_url(obj)
        if not url:
            return format_html('<span class="admin-pill admin-pill-neutral">بدون شعار</span>')
        return format_html(
            '<img src="{}" alt="{}" style="height:28px;max-width:48px;object-fit:contain;border-radius:6px;background:#fff;border:1px solid #e2e8f0;padding:2px;" />',
            url,
            obj.company_name or 'Logo',
        )
    logo_thumbnail.short_description = "الشعار"

    def logo_preview(self, obj):
        url = self._safe_logo_url(obj)
        if not url:
            return format_html('<span class="admin-pill admin-pill-neutral">لا يوجد شعار مرفوع حالياً</span>')
        return format_html(
            '<div style="display:inline-flex;align-items:center;justify-content:center;padding:8px;background:#fff;border:1px solid #e2e8f0;border-radius:10px;">'
            '<img src="{}" alt="{}" style="max-height:72px;max-width:180px;object-fit:contain;" />'
            '</div>',
            url,
            obj.company_name or 'Logo',
        )
    logo_preview.short_description = "معاينة الشعار الحالي"

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        from master_data.services import SettingsService
        from master_data.pdf_core import clear_logo_cache
        SettingsService.clear_cache('company_profile')
        clear_logo_cache()

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'default_branch':
            from hr.models import CompanyBranch
            kwargs['queryset'] = CompanyBranch.objects.filter(is_active=True).order_by('name')
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_add_permission(self, request):
        return not CompanyProfile.objects.exists()


@admin.register(LocationSettings)
class LocationSettingsAdmin(SingletonSettingsAdminMixin, admin.ModelAdmin):
    list_display = (
        'tolerance_display', 'max_verified_accuracy', 'verify_visits_badge',
        'notify_on_gps_bypass_start_unplanned', 'notify_on_gps_bypass_start_planned',
        'notify_on_gps_bypass_end', 'duplicate_visit_window_days',
        'notify_on_duplicate_visit_confirmed', 'bypass_reason_mandatory',
        'require_manager_approval_for_visits', 'suggested_products_count',
    )
    filter_horizontal = ('suggested_products',)
    exclude = ('roles_can_bypass_distance_creation', 'roles_can_bypass_distance_ending')

    def tolerance_display(self, obj):
        return f"{obj.tolerance} متر"
    tolerance_display.short_description = "نطاق السماحية الجغرافية"

    def verify_visits_badge(self, obj):
        if obj.verify_visits:
            return format_html('<span class="admin-pill admin-pill-success">مفعل</span>')
        return format_html('<span class="admin-pill admin-pill-neutral">معطل</span>')
    verify_visits_badge.short_description = "التحقق الجغرافي"

    def suggested_products_count(self, obj):
        return obj.suggested_products.count()
    suggested_products_count.short_description = "المنتجات المقترحة"

    def has_add_permission(self, request):
        return not LocationSettings.objects.exists()


@admin.register(SalesSettings)
class SalesSettingsAdmin(SingletonSettingsAdminMixin, admin.ModelAdmin):
    list_display = (
        'tax_mode', 'default_packaging_unit', 'require_manager_approval',
        'apply_stock_on_submission', 'apply_financial_on_submission',
        'allow_all_users_to_create'
    )

    def has_add_permission(self, request):
        return not SalesSettings.objects.exists()


@admin.register(PurchaseSettings)
class PurchaseSettingsAdmin(SingletonSettingsAdminMixin, admin.ModelAdmin):
    list_display = (
        'tax_mode', 'default_packaging_unit', 'require_manager_approval',
        'apply_stock_on_submission', 'apply_financial_on_submission',
        'allow_all_users_to_create'
    )

    def has_add_permission(self, request):
        return not PurchaseSettings.objects.exists()


@admin.register(ExpenseType)
class ExpenseTypeAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'name_en', 'category_badge', 'gl_account', 'display_order', 'unit', 'is_active_badge')
    list_filter = ('category', 'is_active')
    search_fields = ('name', 'name_en')

    def category_badge(self, obj):
        if obj.category == 'visit':
            return format_html('<span class="admin-pill admin-pill-purple">زيارات ميدانية</span>')
        return format_html('<span class="admin-pill admin-pill-neutral">مصروفات عامة</span>')
    category_badge.short_description = "تصنيف المصروف"

    def is_active_badge(self, obj):
        if obj.is_active:
            return format_html('<span class="admin-pill admin-pill-success">نشط</span>')
        return format_html('<span class="admin-pill admin-pill-danger">معطل</span>')
    is_active_badge.short_description = "الحالة"


@admin.register(TicketType)
class TicketTypeAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'is_default', 'is_active')
    list_filter = ('is_default', 'is_active')
    search_fields = ('name',)


@admin.register(ApprovalRequestType)
class ApprovalRequestTypeAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'is_default', 'is_active')
    list_filter = ('is_default', 'is_active')
    search_fields = ('name',)


# Note: master_data.AgreementType (superseded by activities.AgreementType) and
# DataSyncConfig (legacy placeholder) are intentionally unregistered from Django Admin
# while their historical DB rows remain preserved.


@admin.register(ERPAttachment)
class ERPAttachmentAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('original_filename', 'content_type', 'object_id', 'mime_type', 'size_display', 'uploaded_by', 'created_at')
    list_filter = ('content_type', 'mime_type', 'is_public', 'created_at')
    search_fields = ('original_filename', 'title', 'storage_key', 'file_hash')
    readonly_fields = ('storage_key', 'file_hash', 'mime_type', 'file_size_bytes', 'uploaded_by', 'created_at')
    date_hierarchy = 'created_at'


@admin.register(R2StorageConfig)
class R2StorageConfigAdmin(SingletonSettingsAdminMixin, admin.ModelAdmin):
    list_display = (
        'storage_mode_badge', 'metrics_month', 'tracked_objects_count',
        'tracked_storage_bytes', 'current_month_class_a_ops', 'current_month_class_b_ops', 'updated_at',
    )
    readonly_fields = (
        'storage_mode_badge', 'tracked_storage_bytes', 'tracked_objects_count',
        'current_month_class_a_ops', 'current_month_class_b_ops', 'metrics_month', 'updated_at', 'updated_by',
    )

    def storage_mode_badge(self, obj):
        from django.conf import settings as django_settings
        if getattr(django_settings, 'R2_ENABLED', False):
            return format_html('<span class="admin-pill admin-pill-success">Cloudflare R2 (Active)</span>')
        return format_html('<span class="admin-pill admin-pill-warning">Local Dev Mode</span>')
    storage_mode_badge.short_description = "مزود التخزين"

    def has_add_permission(self, request):
        return not R2StorageConfig.objects.exists()


@admin.register(PendingStorageDeletion)
class PendingStorageDeletionAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('storage_key', 'attempts', 'last_error', 'created_at', 'last_attempt_at')
    search_fields = ('storage_key', 'last_error')
    readonly_fields = ('storage_key', 'attempts', 'last_error', 'created_at', 'last_attempt_at')
    actions = ['retry_pending_deletions']

    @admin.action(description='إعادة محاولة الحذف الفعلي من التخزين للعناصر المحددة')
    def retry_pending_deletions(self, request, queryset):
        from django.contrib import messages as admin_messages
        from master_data.media_service import _execute_physical_delete
        count = 0
        for item in queryset[:100]:
            _execute_physical_delete(item.storage_key)
            count += 1
        remaining = PendingStorageDeletion.objects.count()
        self.message_user(
            request,
            f"تمت معالجة {count} عنصر. المتبقي في طابور الحذف: {remaining}.",
            level=admin_messages.SUCCESS if remaining == 0 else admin_messages.WARNING,
        )


@admin.register(AccountTypeReportGroup)
class AccountTypeReportGroupAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('display_order', 'name', 'code', 'account_types_display', 'default_selected', 'is_active', 'updated_at')
    list_filter = ('is_active', 'default_selected')
    list_editable = ('default_selected',)
    search_fields = ('name', 'code')
    ordering = ('display_order', 'id')

    def account_types_display(self, obj):
        return ", ".join(obj.account_types or []) or "—"
    account_types_display.short_description = "أنواع الحسابات"


@admin.register(ContactSpecialty)
class ContactSpecialtyAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('display_order', 'name', 'display_name_ar', 'contacts_count_display', 'is_active_badge', 'updated_at')
    list_filter = ('is_active',)
    search_fields = ('name', 'display_name_ar')
    ordering = ('display_order', 'name', 'id')

    def contacts_count_display(self, obj):
        from contacts.models import Contact
        return Contact.objects.filter(specialty__iexact=obj.name).count()
    contacts_count_display.short_description = "عدد جهات الاتصال"

    def is_active_badge(self, obj):
        if obj.is_active:
            return format_html('<span class="admin-pill admin-pill-success">مفعل</span>')
        return format_html('<span class="admin-pill admin-pill-neutral">معطل</span>')
    is_active_badge.short_description = "الحالة"

    def save_model(self, request, obj, form, change):
        from master_data.classification_service import create_classification, update_classification
        if change and obj.pk:
            existing = ContactSpecialty.objects.get(pk=obj.pk)
            update_classification(
                'specialty',
                existing,
                name=obj.name,
                display_name_ar=obj.display_name_ar,
                display_order=obj.display_order,
                is_active=obj.is_active,
                actor=request.user,
                request=request,
            )
        else:
            created = create_classification(
                'specialty',
                name=obj.name,
                display_name_ar=obj.display_name_ar,
                display_order=obj.display_order,
                is_active=obj.is_active,
                actor=request.user,
                request=request,
            )
            obj.pk = created.pk

    def delete_model(self, request, obj):
        from django.contrib import messages
        from django.core.exceptions import ValidationError
        from master_data.classification_service import delete_classification
        try:
            delete_classification('specialty', obj, actor=request.user, request=request)
        except ValidationError as ve:
            messages.error(request, " ".join(ve.messages))


@admin.register(ContactAccountType)
class ContactAccountTypeAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('display_order', 'name', 'display_name_ar', 'contacts_count_display', 'is_active_badge', 'updated_at')
    list_filter = ('is_active',)
    search_fields = ('name', 'display_name_ar')
    ordering = ('display_order', 'name', 'id')

    def contacts_count_display(self, obj):
        from contacts.models import Contact
        return Contact.objects.filter(account_type__iexact=obj.name).count()
    contacts_count_display.short_description = "عدد جهات الاتصال"

    def is_active_badge(self, obj):
        if obj.is_active:
            return format_html('<span class="admin-pill admin-pill-success">مفعل</span>')
        return format_html('<span class="admin-pill admin-pill-neutral">معطل</span>')
    is_active_badge.short_description = "الحالة"

    def save_model(self, request, obj, form, change):
        from master_data.classification_service import create_classification, update_classification
        if change and obj.pk:
            existing = ContactAccountType.objects.get(pk=obj.pk)
            update_classification(
                'account_type',
                existing,
                name=obj.name,
                display_name_ar=obj.display_name_ar,
                display_order=obj.display_order,
                is_active=obj.is_active,
                actor=request.user,
                request=request,
            )
        else:
            created = create_classification(
                'account_type',
                name=obj.name,
                display_name_ar=obj.display_name_ar,
                display_order=obj.display_order,
                is_active=obj.is_active,
                actor=request.user,
                request=request,
            )
            obj.pk = created.pk

    def delete_model(self, request, obj):
        from django.contrib import messages
        from django.core.exceptions import ValidationError
        from master_data.classification_service import delete_classification
        try:
            delete_classification('account_type', obj, actor=request.user, request=request)
        except ValidationError as ve:
            messages.error(request, " ".join(ve.messages))


@admin.register(ClassificationMigrationBackup)
class ClassificationMigrationBackupAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('batch_id', 'entity_type', 'record_id', 'field_name', 'old_value', 'new_value', 'created_at')
    list_filter = ('batch_id', 'entity_type', 'field_name')
    search_fields = ('record_id', 'old_value', 'new_value')
    readonly_fields = ('batch_id', 'entity_type', 'record_id', 'field_name', 'old_value', 'new_value', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

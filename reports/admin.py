from django.contrib import admin
from master_data.admin_mixins import ProtectedMasterAdminMixin, SafeCascadeAdminMixin
from .models import CoachingEvaluation, CustomerCall, ReportDefinition, SalesTarget


@admin.register(ReportDefinition)
class ReportDefinitionAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'slug', 'is_builtin', 'is_active', 'display_order', 'default_export_format', 'updated_at')
    list_filter = ('is_builtin', 'is_active', 'default_export_format')
    search_fields = ('name', 'slug', 'description')
    ordering = ('display_order', 'id')
    readonly_fields = ('is_builtin', 'created_by', 'updated_by', 'created_at', 'updated_at')

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_builtin:
            return False
        return super().has_delete_permission(request, obj=obj)

    def save_model(self, request, obj, form, change):
        if not obj.pk:
            obj.created_by = request.user
        obj.updated_by = request.user
        obj.full_clean()
        super().save_model(request, obj, form, change)


@admin.register(SalesTarget)
class SalesTargetAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('user', 'year', 'month', 'target_sales_amount', 'target_collections_amount', 'target_visits_count')
    list_filter = ('year', 'month', 'area')
    search_fields = ('user__name', 'user__username', 'area__name')


@admin.register(CustomerCall)
class CustomerCallAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('contact', 'performed_by', 'call_date', 'purpose', 'outcome', 'duration_minutes')
    list_filter = ('purpose', 'outcome', 'call_date')
    search_fields = ('contact__name', 'performed_by__name', 'notes')


@admin.register(CoachingEvaluation)
class CoachingEvaluationAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('rep', 'manager', 'customer', 'date', 'overall_score')
    list_filter = ('date', 'manager')
    search_fields = ('rep__name', 'customer__name', 'manager__name')

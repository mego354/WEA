from django.contrib import admin
from django.utils.html import format_html
from django.utils import timezone
from .models import (
    AgreementType, AgreementPositionOption, AgreementFieldSetting, Agreement,
    AgreementProductItem, VisitTemplate,
    VisitTemplateQuestion, PlannedVisitDay, PlannedVisitItem,
    VisitPlan, VisitPlanEditRequest, Visit, VisitSampleItem, VisitExpense,
    ApprovalAuditLog, AgendaTodo
)
from master_data.admin_mixins import (
    SafeCascadeAdminMixin,
    ProtectedMasterAdminMixin,
    ImmutableAdminMixin,
)


@admin.register(AgreementType)
class AgreementTypeAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'display_name_ar', 'agreements_count', 'is_active_badge')
    list_filter = ('is_active',)
    search_fields = ('name', 'display_name_ar')

    def agreements_count(self, obj):
        return obj.agreements.count()
    agreements_count.short_description = "عدد الاتفاقيات"

    def is_active_badge(self, obj):
        if obj.is_active:
            return format_html('<span style="color:#059669; font-weight:bold;">● نشط</span>')
        return format_html('<span style="color:#dc2626; font-weight:bold;">○ غير نشط</span>')
    is_active_badge.short_description = "الحالة"


@admin.register(AgreementPositionOption)
class AgreementPositionOptionAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'code', 'order', 'agreements_count', 'is_active_badge', 'updated_at')
    list_filter = ('is_active',)
    search_fields = ('name', 'code')
    ordering = ('order', 'id')

    def agreements_count(self, obj):
        return obj.agreements.count()
    agreements_count.short_description = "عدد الاتفاقيات"

    def is_active_badge(self, obj):
        if obj.is_active:
            return format_html('<span style="color:#059669; font-weight:bold;">● نشط</span>')
        return format_html('<span style="color:#dc2626; font-weight:bold;">○ معطل</span>')
    is_active_badge.short_description = "الحالة"


@admin.register(AgreementFieldSetting)
class AgreementFieldSettingAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = ('field_key', 'label_ar', 'is_enabled', 'is_required', 'is_core', 'order', 'updated_at')
    list_filter = ('is_enabled', 'is_required', 'is_core')
    search_fields = ('field_key', 'label_ar')
    ordering = ('order', 'id')

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return ('field_key', 'is_core', 'updated_by', 'updated_at')
        return ('updated_by', 'updated_at')

    def save_model(self, request, obj, form, change):
        if obj.is_core:
            obj.is_enabled = True
            obj.is_required = True
        elif not obj.is_enabled:
            obj.is_required = False
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


class AgreementProductItemInline(admin.TabularInline):
    model = AgreementProductItem
    extra = 0
    fields = ('order', 'product', 'quantity', 'product_name_snapshot', 'product_sku_snapshot', 'product_unit_snapshot')
    readonly_fields = ('product_name_snapshot', 'product_sku_snapshot', 'product_unit_snapshot')
    ordering = ('order', 'id')


@admin.register(Agreement)
class AgreementAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = (
        'serial_num', 'title', 'type', 'position', 'clients_summary',
        'products_count', 'amount_display', 'status_badge', 'date', 'created_by',
    )
    list_filter = ('status', 'type', 'position', 'date')
    search_fields = (
        'title', 'serial_num', 'customer__name', 'customer__code',
        'related_contacts__name', 'related_contacts__code', 'description',
    )
    date_hierarchy = 'date'
    filter_horizontal = ('related_contacts',)
    inlines = [AgreementProductItemInline]
    readonly_fields = ('position_label_snapshot', 'created_at', 'updated_at')
    actions = ['mark_as_done', 'mark_as_new']

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('type', 'position', 'customer', 'created_by').prefetch_related('related_contacts', 'product_items')

    def clients_summary(self, obj):
        contacts = obj.all_contacts
        if not contacts:
            return '—'
        if len(contacts) == 1:
            return contacts[0].name
        return f"{contacts[0].name} (+{len(contacts) - 1})"
    clients_summary.short_description = "العملاء"

    def products_count(self, obj):
        return obj.product_items.count()
    products_count.short_description = "المنتجات"

    def amount_display(self, obj):
        return f"{obj.amount:,.2f} ج.م"
    amount_display.short_description = "المبلغ"

    def status_badge(self, obj):
        colors = {
            'new': ('#b45309', '#fef3c7', 'جديدة'),
            'approved': ('#059669', '#d1fae5', 'منجزة'),
            'disapproved': ('#b45309', '#fef3c7', 'جديدة'),
            'done': ('#059669', '#d1fae5', 'منجزة'),
        }
        text_color, bg_color, label = colors.get(obj.status, ('#475569', '#f1f5f9', obj.status))
        return format_html(
            '<span style="background-color:{}; color:{}; padding:3px 10px; border-radius:12px; font-weight:600; font-size:12px;">{}</span>',
            bg_color, text_color, label
        )
    status_badge.short_description = "الحالة"

    def save_model(self, request, obj, form, change):
        if change and 'position' in form.changed_data:
            obj.position_label_snapshot = obj.position.name if obj.position_id and obj.position else ''
        elif not change and obj.position_id and not obj.position_label_snapshot:
            obj.position_label_snapshot = obj.position.name
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        obj = form.instance
        rel = list(obj.related_contacts.all())
        if rel and (not obj.customer_id or all(c.pk != obj.customer_id for c in rel)):
            obj.customer = rel[0]
            obj.save(update_fields=['customer'])
        elif not rel and obj.customer_id:
            obj.related_contacts.add(obj.customer_id)

    def mark_as_done(self, request, queryset):
        from accounts.services import AuditLogService
        now = timezone.now()
        updated = 0
        for ag in queryset:
            prev = ag.status
            if prev == 'done':
                continue
            ag.status = 'done'
            ag.approved_by = request.user
            ag.approved_at = now
            ag.updated_by = request.user
            ag.save(update_fields=['status', 'approved_by', 'approved_at', 'updated_by', 'updated_at'])
            AuditLogService.log(
                action_type='AGREEMENT_APPROVED',
                module='activities',
                actor=request.user,
                record_id=ag.pk,
                record_name=f"اتفاقية #{ag.serial_num}",
                previous_values={'status': prev},
                new_values={'status': 'done'},
                description=f"إنجاز الاتفاقية #{ag.serial_num} عبر لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تم إنجاز {updated} اتفاقية بنجاح.")
    mark_as_done.short_description = "إنجاز الاتفاقيات المحددة"

    def mark_as_new(self, request, queryset):
        from accounts.services import AuditLogService
        updated = 0
        for ag in queryset:
            prev = ag.status
            if prev == 'new':
                continue
            ag.status = 'new'
            ag.approved_by = None
            ag.approved_at = None
            ag.updated_by = request.user
            ag.save(update_fields=['status', 'approved_by', 'approved_at', 'updated_by', 'updated_at'])
            AuditLogService.log(
                action_type='AGREEMENT_STATUS_CHANGED',
                module='activities',
                actor=request.user,
                record_id=ag.pk,
                record_name=f"اتفاقية #{ag.serial_num}",
                previous_values={'status': prev},
                new_values={'status': 'new'},
                description=f"إعادة فتح الاتفاقية #{ag.serial_num} عبر لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تم إعادة فتح {updated} اتفاقية بنجاح.")
    mark_as_new.short_description = "إعادة فتح الاتفاقيات المحددة (جديدة)"


class VisitTemplateQuestionInline(admin.TabularInline):
    model = VisitTemplateQuestion
    extra = 0
    fields = ('order', 'text_ar', 'question_type', 'system_key', 'stage', 'is_required', 'is_active')
    ordering = ('order',)


@admin.register(VisitTemplate)
class VisitTemplateAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = (
        'name', 'display_name_ar', 'questions_count', 'allow_unplanned',
        'has_special_location_settings', 'special_tolerance', 'active_badge'
    )
    list_filter = ('active', 'allow_unplanned', 'has_special_location_settings', 'enable_product_detailing')
    search_fields = ('name', 'display_name_ar', 'display_name_en')
    filter_horizontal = ('restricted_roles', 'suggested_products')
    inlines = [VisitTemplateQuestionInline]

    def questions_count(self, obj):
        return obj.questions.count()
    questions_count.short_description = "عدد الأسئلة"

    def active_badge(self, obj):
        if obj.active:
            return format_html('<span style="color:#059669; font-weight:bold;">● نشط</span>')
        return format_html('<span style="color:#dc2626; font-weight:bold;">○ غير نشط</span>')
    active_badge.short_description = "الحالة"


@admin.register(VisitTemplateQuestion)
class VisitTemplateQuestionAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('template', 'order', 'text_ar', 'question_type', 'system_key', 'stage', 'is_required', 'restrict_products', 'is_conditional', 'is_active')
    list_filter = ('template', 'question_type', 'system_key', 'stage', 'is_required', 'restrict_products', 'is_active')
    search_fields = ('text_ar', 'text_en', 'template__name', 'template__display_name_ar')
    filter_horizontal = ('allowed_products',)
    ordering = ('template', 'order')


class PlannedVisitItemInline(admin.TabularInline):
    model = PlannedVisitItem
    extra = 0
    fields = ('order', 'contact', 'template', 'is_executed', 'visit', 'notes')
    readonly_fields = ('visit', 'is_executed')


@admin.register(PlannedVisitDay)
class PlannedVisitDayAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('assignee', 'date', 'status_badge', 'items_count', 'created_by', 'created_at')
    list_filter = ('status', 'date', 'assignee')
    search_fields = ('assignee__username', 'assignee__first_name', 'assignee__last_name')
    date_hierarchy = 'date'
    inlines = [PlannedVisitItemInline]

    def items_count(self, obj):
        return obj.items.count()
    items_count.short_description = "عدد الزيارات المخططة"

    def status_badge(self, obj):
        colors = {
            'new': ('#0284c7', '#e0f2fe', 'جديد'),
            'completed': ('#059669', '#d1fae5', 'مكتمل'),
            'cancelled': ('#dc2626', '#fee2e2', 'ملغي'),
        }
        text_color, bg_color, label = colors.get(obj.status, ('#475569', '#f1f5f9', obj.status))
        return format_html(
            '<span style="background-color:{}; color:{}; padding:3px 10px; border-radius:12px; font-weight:600; font-size:12px;">{}</span>',
            bg_color, text_color, label
        )
    status_badge.short_description = "الحالة"


@admin.register(PlannedVisitItem)
class PlannedVisitItemAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('plan_day', 'order', 'contact', 'template', 'is_executed_badge', 'visit')
    list_filter = ('is_executed', 'plan_day__date', 'template')
    search_fields = ('contact__name', 'contact__code', 'plan_day__assignee__username')

    def is_executed_badge(self, obj):
        if obj.is_executed:
            return format_html('<span style="color:#059669; font-weight:bold;">✓ منفذة</span>')
        return format_html('<span style="color:#eab308; font-weight:bold;">⏳ قيد الانتظار</span>')
    is_executed_badge.short_description = "التنفيذ"


class VisitSampleItemInline(admin.TabularInline):
    model = VisitSampleItem
    extra = 0
    fields = ('product', 'quantity', 'notes')


class VisitExpenseInline(admin.TabularInline):
    model = VisitExpense
    extra = 0
    fields = ('expense_type', 'amount', 'notes')


@admin.register(Visit)
class VisitAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    list_display = (
        'serial_num', 'contact', 'owner', 'template', 'date', 'time',
        'status_badge', 'approval_badge', 'location_status_badge',
        'distance', 'allowed_distance', 'requires_approval_due_to_distance',
        'waiting_for_reapproval', 'is_successful', 'outcome_eligibility', 'doubled', 'edited_by_creator'
    )
    list_filter = (
        'status', 'approval_status', 'is_planned', 'doubled', 'edited_by_creator',
        'is_successful', 'outcome_eligibility', 'location_verified', 'requires_approval_due_to_distance',
        'waiting_for_reapproval', 'gps_integrity_status', 'template', 'date'
    )
    search_fields = (
        'serial_num', 'contact__name', 'contact__code',
        'owner__username', 'owner__first_name', 'owner__last_name'
    )
    date_hierarchy = 'date'
    filter_horizontal = ('detailed_products',)
    readonly_fields = (
        'created_at', 'updated_at', 'started_at', 'ended_at',
        'edited_by_creator', 'last_edited_by', 'last_edited_at',
        'duration', 'contact_address_title', 'contact_address_text',
        'customer_latitude_snapshot', 'customer_longitude_snapshot',
        'gps_integrity_status', 'gps_integrity_checked_at',
        'gps_suspicion_signals', 'gps_suspicion_reason',
        'gps_integrity_context', 'gps_detector_version',
        'outcome_eligibility',
    )
    inlines = [VisitSampleItemInline, VisitExpenseInline]
    actions = ['approve_selected_visits', 'disapprove_selected_visits']

    fieldsets = (
        ('معلومات الزيارة الأساسية', {
            'fields': (
                ('serial_num', 'date', 'time', 'visit_time'),
                ('contact', 'template', 'owner'),
                ('status', 'approval_status', 'is_planned'),
                ('requires_approval_due_to_distance', 'waiting_for_reapproval'),
            )
        }),
        ('النتائج والاستبيان', {
            'fields': (
                ('is_successful', 'outcome_eligibility', 'doubled', 'mode'),
                ('plan',),
                'detailed_products',
                'questionnaire_answers',
            )
        }),
        ('التحقق والموقع الجغرافي', {
            'fields': (
                ('contact_address',),
                ('contact_address_title', 'contact_address_text'),
                ('latitude', 'longitude'),
                ('device_accuracy', 'distance', 'allowed_distance', 'distance_discrepancy'),
                ('location_verified', 'location_status', 'verification_status'),
                ('customer_latitude_snapshot', 'customer_longitude_snapshot'),
                ('gps_forced_start', 'gps_forced_end'),
                ('gps_forced_start_by', 'gps_forced_start_at'),
                ('gps_forced_end_by', 'gps_forced_end_at'),
            )
        }),
        ('التجاوز والاعتماد الإداري', {
            'fields': (
                ('bypassed_by', 'bypassed_at'),
                'bypass_reason',
                ('approved_by', 'approved_at'),
                'approval_notes',
            )
        }),
        ('نزاهة الموقع واكتشاف التلاعب (GBS)', {
            'classes': ('collapse',),
            'fields': (
                ('gps_integrity_status', 'gps_integrity_checked_at', 'gps_detector_version'),
                'gps_suspicion_reason',
                'gps_suspicion_signals',
                'gps_integrity_context',
            )
        }),
        ('أوقات النظام والتدقيق', {
            'classes': ('collapse',),
            'fields': (
                ('started_at', 'ended_at', 'duration'),
                ('created_by', 'created_at', 'updated_at'),
                ('edited_by_creator', 'last_edited_by', 'last_edited_at'),
            )
        }),
    )

    def save_model(self, request, obj, form, change):
        if change and form.changed_data:
            obj.last_edited_by = request.user
            obj.last_edited_at = timezone.now()
            if obj.created_by_id and request.user.id == obj.created_by_id:
                obj.edited_by_creator = True
        super().save_model(request, obj, form, change)

    def status_badge(self, obj):
        colors = {
            'planned': ('#0284c7', '#e0f2fe', 'مخططة'),
            'started': ('#d97706', '#fef3c7', 'بدأت'),
            'finished': ('#059669', '#d1fae5', 'مكتملة'),
            'cancelled': ('#dc2626', '#fee2e2', 'ملغاة'),
        }
        text_color, bg_color, label = colors.get(obj.status, ('#475569', '#f1f5f9', obj.status))
        return format_html(
            '<span style="background-color:{}; color:{}; padding:3px 8px; border-radius:10px; font-weight:600; font-size:11px;">{}</span>',
            bg_color, text_color, label
        )
    status_badge.short_description = "الحالة"

    def approval_badge(self, obj):
        colors = {
            'pending': ('#d97706', '#fef3c7', 'قيد الانتظار'),
            'approved': ('#059669', '#d1fae5', 'معتمدة'),
            'disapproved': ('#dc2626', '#fee2e2', 'مرفوضة'),
        }
        text_color, bg_color, label = colors.get(obj.approval_status, ('#475569', '#f1f5f9', obj.approval_status))
        return format_html(
            '<span style="background-color:{}; color:{}; padding:3px 8px; border-radius:10px; font-weight:600; font-size:11px;">{}</span>',
            bg_color, text_color, label
        )
    approval_badge.short_description = "الاعتماد"

    def location_status_badge(self, obj):
        if obj.location_verified:
            return format_html('<span style="color:#059669; font-weight:bold;">✓ محقق</span>')
        return format_html('<span style="color:#dc2626; font-weight:bold;">⚠ غير محقق</span>')
    location_status_badge.short_description = "الموقع"

    def approve_selected_visits(self, request, queryset):
        from accounts.permissions import has_perm_or_admin
        from accounts.services import AuditLogService
        from django.contrib import messages
        if not has_perm_or_admin(request.user, 'activities:visits/approve'):
            self.message_user(request, "ليس لديك صلاحية اعتماد الزيارات.", level=messages.ERROR)
            return
        now = timezone.now()
        updated = 0
        for visit in queryset.exclude(approval_status='approved'):
            prev_status = visit.approval_status
            visit.approval_status = 'approved'
            visit.approved_by = request.user
            visit.approved_at = now
            visit.waiting_for_reapproval = False
            visit.save(update_fields=['approval_status', 'approved_by', 'approved_at', 'waiting_for_reapproval'])
            ApprovalAuditLog.objects.create(
                record_type='visit',
                visit=visit,
                actor=request.user,
                action='approved',
                status_before=prev_status,
                status_after='approved',
                reason="اعتماد من لوحة الإدارة (Django Admin)",
            )
            AuditLogService.log(
                action_type='VISIT_APPROVED',
                module='visits',
                actor=request.user,
                record_id=visit.pk,
                record_name=f"Visit #{visit.serial_num}",
                previous_values={'approval_status': prev_status},
                new_values={'approval_status': 'approved', 'source': 'django_admin'},
                description=f"اعتماد الزيارة #{visit.serial_num} من لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تم اعتماد {updated} زيارة بنجاح مع تسجيل التدقيق.")
    approve_selected_visits.short_description = "اعتماد الزيارات المحددة"

    def disapprove_selected_visits(self, request, queryset):
        from accounts.permissions import has_perm_or_admin
        from accounts.services import AuditLogService
        from django.contrib import messages
        if not has_perm_or_admin(request.user, 'activities:visits/approve'):
            self.message_user(request, "ليس لديك صلاحية رفض الزيارات.", level=messages.ERROR)
            return
        now = timezone.now()
        updated = 0
        for visit in queryset.exclude(approval_status='disapproved'):
            prev_status = visit.approval_status
            visit.approval_status = 'disapproved'
            visit.approved_by = request.user
            visit.approved_at = now
            visit.save(update_fields=['approval_status', 'approved_by', 'approved_at'])
            ApprovalAuditLog.objects.create(
                record_type='visit',
                visit=visit,
                actor=request.user,
                action='rejected',
                status_before=prev_status,
                status_after='disapproved',
                reason="رفض من لوحة الإدارة (Django Admin)",
            )
            AuditLogService.log(
                action_type='VISIT_DISAPPROVED',
                module='visits',
                actor=request.user,
                record_id=visit.pk,
                record_name=f"Visit #{visit.serial_num}",
                previous_values={'approval_status': prev_status},
                new_values={'approval_status': 'disapproved', 'source': 'django_admin'},
                description=f"رفض الزيارة #{visit.serial_num} من لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تم رفض {updated} زيارة مع تسجيل التدقيق.")
    disapprove_selected_visits.short_description = "رفض الزيارات المحددة"


@admin.register(VisitPlan)
class VisitPlanAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = (
        'plan_id', 'assignee', 'date', 'approval_status_badge',
        'edit_status_badge', 'editing_by', 'revision', 'copied_from',
        'created_by', 'created_at'
    )
    list_filter = ('approval_status', 'edit_status', 'date')
    search_fields = ('plan_id', 'assignee__username', 'assignee__name', 'comment')
    readonly_fields = ('created_at', 'updated_at', 'editing_started_at', 'revision')

    def delete_model(self, request, obj):
        from django.core.exceptions import PermissionDenied
        if obj.visits.filter(status__in=['started', 'finished']).exists():
            raise PermissionDenied("لا يمكن حذف خطة تحتوي على زيارات بدأت أو انتهت بالفعل.")
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        from django.core.exceptions import PermissionDenied
        if Visit.objects.filter(plan__in=queryset, status__in=['started', 'finished']).exists():
            raise PermissionDenied("لا يمكن حذف خطط تحتوي على زيارات بدأت أو انتهت بالفعل.")
        super().delete_queryset(request, queryset)

    def approval_status_badge(self, obj):
        colors = {
            'pending': ('#d97706', '#fef3c7', 'قيد الاعتماد'),
            'approved': ('#059669', '#d1fae5', 'معتمدة'),
            'disapproved': ('#dc2626', '#fee2e2', 'مرفوضة'),
        }
        text_color, bg_color, label = colors.get(obj.approval_status, ('#475569', '#f1f5f9', obj.approval_status))
        return format_html(
            '<span style="background-color:{}; color:{}; padding:3px 8px; border-radius:10px; font-weight:600; font-size:11px;">{}</span>',
            bg_color, text_color, label
        )
    approval_status_badge.short_description = "حالة الاعتماد"

    def edit_status_badge(self, obj):
        if obj.edit_status == 'editing':
            return format_html(
                '<span style="background-color:#e0e7ff; color:#4338ca; padding:3px 8px; border-radius:10px; font-weight:600; font-size:11px;">قيد التعديل</span>'
            )
        return format_html(
            '<span style="background-color:#f1f5f9; color:#475569; padding:3px 8px; border-radius:10px; font-weight:600; font-size:11px;">نشطة</span>'
        )
    edit_status_badge.short_description = "حالة التعديل"


@admin.register(VisitPlanEditRequest)
class VisitPlanEditRequestAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'plan', 'requested_by', 'status_badge', 'reviewed_by', 'created_at', 'reviewed_at')
    list_select_related = ('plan', 'requested_by', 'reviewed_by')
    list_filter = ('status', 'created_at')
    search_fields = ('plan__plan_id', 'requested_by__username', 'request_reason', 'decision_notes')
    date_hierarchy = 'created_at'

    def status_badge(self, obj):
        colors = {
            'pending': ('#d97706', '#fef3c7', 'قيد المراجعة'),
            'approved': ('#059669', '#d1fae5', 'تمت الموافقة'),
            'rejected': ('#dc2626', '#fee2e2', 'مرفوض'),
            'cancelled': ('#475569', '#f1f5f9', 'ملغي'),
        }
        text_color, bg_color, label = colors.get(obj.status, ('#475569', '#f1f5f9', obj.status))
        return format_html(
            '<span style="background-color:{}; color:{}; padding:3px 8px; border-radius:10px; font-weight:600; font-size:11px;">{}</span>',
            bg_color, text_color, label
        )
    status_badge.short_description = "الحالة"


@admin.register(ApprovalAuditLog)
class ApprovalAuditLogAdmin(ImmutableAdminMixin, admin.ModelAdmin):
    list_display = ('created_at', 'record_type_badge', 'action_badge', 'actor', 'target_object', 'status_before', 'status_after', 'ip_address')
    list_filter = ('record_type', 'action', 'created_at')
    search_fields = ('actor__username', 'reason', 'ip_address', 'status_before', 'status_after')
    date_hierarchy = 'created_at'

    # Read-only audit log for security compliance
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def record_type_badge(self, obj):
        colors = {
            'visit': ('#2563eb', '#dbeafe', 'زيارة'),
            'sales_order': ('#059669', '#d1fae5', 'أمر بيع'),
            'purchase_order': ('#7c3aed', '#ede9fe', 'أمر شراء'),
        }
        text_color, bg_color, label = colors.get(obj.record_type, ('#475569', '#f1f5f9', obj.record_type))
        return format_html(
            '<span style="background-color:{}; color:{}; padding:2px 8px; border-radius:10px; font-weight:600; font-size:11px;">{}</span>',
            bg_color, text_color, label
        )
    record_type_badge.short_description = "نوع السجل"

    def action_badge(self, obj):
        colors = {
            'created': ('#2563eb', '#dbeafe', 'إنشاء'),
            'approved': ('#059669', '#d1fae5', 'اعتماد'),
            'rejected': ('#dc2626', '#fee2e2', 'رفض'),
            'submitted': ('#0284c7', '#e0f2fe', 'تقديم'),
            'resubmitted': ('#d97706', '#fef3c7', 'إعادة تقديم'),
            'edited_reapproval_required': ('#b45309', '#fef3c7', 'تعديل يتطلب إعادة اعتماد'),
            'distance_bypass': ('#7c3aed', '#ede9fe', 'تجاوز مسافة'),
            'distance_exception_requested': ('#d97706', '#ffedd5', 'طلب استثناء مسافة'),
            'cancelled': ('#dc2626', '#fee2e2', 'إلغاء'),
            'status_changed': ('#475569', '#f1f5f9', 'تغيير حالة'),
            'sent_to_agenda': ('#0891b2', '#cffafe', 'إرسال للأجندة'),
        }
        text_color, bg_color, label = colors.get(obj.action, ('#475569', '#f1f5f9', obj.action))
        return format_html(
            '<span style="background-color:{}; color:{}; padding:2px 8px; border-radius:10px; font-weight:600; font-size:11px;">{}</span>',
            bg_color, text_color, label
        )
    action_badge.short_description = "الإجراء"

    def target_object(self, obj):
        if obj.visit:
            return f"زيارة #{obj.visit.serial_num}"
        if obj.sales_order:
            return f"أمر بيع #{obj.sales_order.order_number}"
        if obj.purchase_order:
            return f"أمر شراء #{obj.purchase_order.order_number}"
        return "-"
    target_object.short_description = "الهدف"


@admin.register(AgendaTodo)
class AgendaTodoAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'user', 'date', 'is_completed_badge', 'created_at')
    list_filter = ('is_completed', 'date', 'user')
    search_fields = ('title', 'user__username', 'user__first_name')
    date_hierarchy = 'date'
    actions = ['mark_as_completed', 'mark_as_pending']

    def is_completed_badge(self, obj):
        if obj.is_completed:
            return format_html('<span style="color:#059669; font-weight:bold;">✓ مكتملة</span>')
        return format_html('<span style="color:#eab308; font-weight:bold;">⏳ قيد التنفيذ</span>')
    is_completed_badge.short_description = "الحالة"

    def mark_as_completed(self, request, queryset):
        updated = queryset.update(is_completed=True)
        self.message_user(request, f"تم تحديد {updated} مهمة كمكتملة.")
    mark_as_completed.short_description = "تحديد المهام المحددة كمكتملة"

    def mark_as_pending(self, request, queryset):
        updated = queryset.update(is_completed=False)
        self.message_user(request, f"تم تحديد {updated} مهمة كقيد التنفيذ.")
    mark_as_pending.short_description = "تحديد المهام المحددة كقيد التنفيذ"

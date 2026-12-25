from django import forms
from django.contrib import admin, messages
from django.db import models
from django.utils.html import format_html
from .models import (
    Contact, ContactAddress, ContactComment,
    ContactAttachment, ContactTodo, ContactActivity, ContactCommunicationMethod
)
from master_data.admin_mixins import ProtectedMasterAdminMixin, SafeCascadeAdminMixin


class ContactAdminForm(forms.ModelForm):
    specialty = forms.ChoiceField(required=False, label="التخصص")
    account_type = forms.ChoiceField(required=False, label="نوع الاكونت")

    class Meta:
        model = Contact
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from master_data.services import SettingsService

        spec_names = SettingsService.get_specialty_names(active_only=True)
        at_names = SettingsService.get_account_type_names(active_only=True)

        spec_choices = [('', '---------')] + [(s, s) for s in spec_names]
        at_choices = [('', '---------')] + [(a, a) for a in at_names]

        if self.instance and self.instance.pk:
            if self.instance.specialty and self.instance.specialty not in spec_names:
                spec_choices.append((self.instance.specialty, f"{self.instance.specialty} (غير مفعل)"))
            if self.instance.account_type and self.instance.account_type not in at_names:
                at_choices.append((self.instance.account_type, f"{self.instance.account_type} (غير مفعل)"))

        self.fields['specialty'].choices = spec_choices
        self.fields['account_type'].choices = at_choices

        from master_data.models import Area
        if 'area' in self.fields:
            gov_qs = Area.objects.filter(parent__isnull=True).order_by('name')
            if self.instance and self.instance.pk and self.instance.area_id:
                gov_qs = Area.objects.filter(
                    models.Q(parent__isnull=True) | models.Q(pk=self.instance.area_id)
                ).order_by('name')
            self.fields['area'].queryset = gov_qs
        if 'brick' in self.fields:
            brick_qs = Area.objects.filter(parent__isnull=False).order_by('name')
            if self.instance and self.instance.pk and self.instance.brick_id:
                brick_qs = Area.objects.filter(
                    models.Q(parent__isnull=False) | models.Q(pk=self.instance.brick_id)
                ).order_by('name')
            self.fields['brick'].queryset = brick_qs

    def clean_specialty(self):
        from master_data.classification_service import validate_specialty
        val = self.cleaned_data.get('specialty', '')
        curr = self.instance.specialty if (self.instance and self.instance.pk) else None
        return validate_specialty(val, allow_blank=True, current_value=curr)

    def clean_account_type(self):
        from master_data.classification_service import validate_account_type
        val = self.cleaned_data.get('account_type', '')
        curr = self.instance.account_type if (self.instance and self.instance.pk) else None
        return validate_account_type(val, allow_blank=True, current_value=curr)


class ContactCommunicationMethodInline(admin.TabularInline):
    model = ContactCommunicationMethod
    extra = 1
    fields = ('method_type', 'value', 'label', 'is_primary')


class ContactAddressAdminForm(forms.ModelForm):
    class Meta:
        model = ContactAddress
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from master_data.models import Area
        if 'area' in self.fields:
            gov_qs = Area.objects.filter(parent__isnull=True).order_by('name')
            if self.instance and self.instance.pk and self.instance.area_id:
                gov_qs = Area.objects.filter(
                    models.Q(parent__isnull=True) | models.Q(pk=self.instance.area_id)
                ).order_by('name')
            self.fields['area'].queryset = gov_qs
        if 'brick' in self.fields:
            brick_qs = Area.objects.filter(parent__isnull=False).order_by('name')
            if self.instance and self.instance.pk and self.instance.brick_id:
                brick_qs = Area.objects.filter(
                    models.Q(parent__isnull=False) | models.Q(pk=self.instance.brick_id)
                ).order_by('name')
            self.fields['brick'].queryset = brick_qs


class ContactAddressInlineFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        for form in self.forms:
            if not getattr(form, 'cleaned_data', None):
                continue
            if form.cleaned_data.get('DELETE') and form.instance.pk and form.instance.is_main:
                raise forms.ValidationError("لا يمكن حذف العنوان الرئيسي لجهة الاتصال.")


class ContactAddressInline(admin.TabularInline):
    model = ContactAddress
    form = ContactAddressAdminForm
    formset = ContactAddressInlineFormSet
    extra = 1
    fields = ('title', 'is_main', 'area', 'brick', 'sub_area', 'street_address', 'latitude', 'longitude')

    def has_delete_permission(self, request, obj=None):
        from accounts.permissions import has_perm_or_admin
        if not super().has_delete_permission(request, obj):
            return False
        return has_perm_or_admin(request.user, 'contacts:contacts/delete_address')


class ContactCommentInline(admin.TabularInline):
    model = ContactComment
    extra = 0
    fields = ('author', 'text', 'created_at')
    readonly_fields = ('created_at',)


class ContactTodoInline(admin.TabularInline):
    model = ContactTodo
    extra = 0
    fields = ('title', 'is_completed', 'due_date', 'created_by')


@admin.register(Contact)
class ContactAdmin(ProtectedMasterAdminMixin, admin.ModelAdmin):
    form = ContactAdminForm
    list_display = (
        'serial_num', 'name', 'gold_badge', 'contact_type_badge', 'business_relation_badges',
        'account_type', 'area', 'brick', 'mobile', 'credit_limit_display',
        'status_badge', 'created_at'
    )
    list_filter = ('contact_type', 'is_customer', 'is_supplier', 'is_gold', 'status', 'area', 'brick', 'account_type', 'is_kol')
    search_fields = ('name', 'serial_num', 'code', 'mobile', 'phone', 'email', 'tax_id', 'contact_person')
    filter_horizontal = ('assigned_team',)
    raw_id_fields = ('parent_org', 'created_by')
    inlines = [ContactCommunicationMethodInline, ContactAddressInline, ContactCommentInline, ContactTodoInline]
    date_hierarchy = 'created_at'
    actions = ['mark_customer', 'mark_lead', 'mark_inactive', 'mark_gold', 'unmark_gold']

    fieldsets = (
        ('المعلومات الأساسية', {
            'fields': ('serial_num', 'name', 'contact_type', 'is_customer', 'is_supplier', 'is_other', 'status', 'area', 'brick', 'code', 'location_coords_display')
        }),
        ('بيانات التواصل', {
            'fields': ('mobile', 'phone', 'email', 'website', 'contact_person', 'job_title', 'visit_timing')
        }),
        ('بيانات تصنيف العميل والحد الائتماني', {
            'fields': ('account_type', 'customer_category', 'specialty', 'is_kol', 'is_gold', 'credit_limit', 'credit_period_days')
        }),
        ('البيانات الضريبية والتجارية', {
            'fields': ('tax_id', 'tax_card', 'commercial_registry')
        }),
        ('فريق العمل والمؤسسة التابعة', {
            'fields': ('parent_org', 'assigned_team', 'created_by', 'notes', 'custom_values')
        }),
    )
    readonly_fields = ('serial_num', 'location_coords_display')

    def get_readonly_fields(self, request, obj=None):
        ro = list(super().get_readonly_fields(request, obj))
        from accounts.permissions import has_perm_or_admin
        if not has_perm_or_admin(request.user, 'contacts:contacts/manage_gold') and 'is_gold' not in ro:
            ro.append('is_gold')
        return tuple(ro)

    def gold_badge(self, obj):
        if obj.is_gold:
            return format_html('<span class="admin-pill admin-pill-warning">★ Gold</span>')
        return "—"
    gold_badge.short_description = "Gold"

    def location_coords_display(self, obj):
        if obj.latitude is not None and obj.longitude is not None:
            return f"{obj.latitude}, {obj.longitude}"
        return "غير محدد"
    location_coords_display.short_description = "إحداثيات GPS (العنوان الرئيسي)"

    def contact_type_badge(self, obj):
        if obj.contact_type == 'organization':
            return format_html('<span class="admin-pill admin-pill-info">منشأة / صيدلية</span>')
        return format_html('<span class="admin-pill admin-pill-neutral">فرد / طبيب</span>')
    contact_type_badge.short_description = "نوع الحساب"

    def business_relation_badges(self, obj):
        badges = []
        if obj.is_customer:
            badges.append('<span class="admin-pill admin-pill-success">عميل</span>')
        if obj.is_supplier:
            badges.append('<span class="admin-pill admin-pill-purple">مورد</span>')
        if not badges:
            badges.append('<span class="admin-pill admin-pill-neutral">أخرى</span>')
        return format_html(" ".join(badges))
    business_relation_badges.short_description = "العلاقة التجارية"

    def status_badge(self, obj):
        mapping = {
            'customer': ('admin-pill-success', 'Customer'),
            'lead': ('admin-pill-warning', 'Lead'),
            'inactive': ('admin-pill-danger', 'Inactive'),
        }
        cls, label = mapping.get(obj.status, ('admin-pill-neutral', obj.status_label))
        return format_html('<span class="admin-pill {}">{}</span>', cls, label)
    status_badge.short_description = "الحالة"

    def credit_limit_display(self, obj):
        return f"{obj.credit_limit:,.2f} ج.م"
    credit_limit_display.short_description = "حد الائتمان"

    @admin.action(description="تعيين الحالة إلى Customer")
    def mark_customer(self, request, queryset):
        from accounts.services import AuditLogService
        updated = 0
        for c in queryset.exclude(status='customer'):
            old_status = c.status
            c.status = 'customer'
            c.save(update_fields=['status', 'updated_at'])
            AuditLogService.log(
                action_type='CONTACT_UPDATED',
                module='contacts',
                actor=request.user,
                record_id=c.pk,
                record_name=c.name,
                previous_values={'status': old_status},
                new_values={'status': 'customer', 'source': 'django_admin'},
                description=f"تعيين حالة جهة الاتصال '{c.name}' إلى customer من لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تم تحديث {updated} جهة اتصال إلى Customer.")

    @admin.action(description="تعيين الحالة إلى Lead")
    def mark_lead(self, request, queryset):
        from accounts.services import AuditLogService
        updated = 0
        for c in queryset.exclude(status='lead'):
            old_status = c.status
            c.status = 'lead'
            c.save(update_fields=['status', 'updated_at'])
            AuditLogService.log(
                action_type='CONTACT_UPDATED',
                module='contacts',
                actor=request.user,
                record_id=c.pk,
                record_name=c.name,
                previous_values={'status': old_status},
                new_values={'status': 'lead', 'source': 'django_admin'},
                description=f"تعيين حالة جهة الاتصال '{c.name}' إلى lead من لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تم تحديث {updated} جهة اتصال إلى Lead.")

    @admin.action(description="تعيين الحالة إلى Inactive")
    def mark_inactive(self, request, queryset):
        from accounts.services import AuditLogService
        updated = 0
        for c in queryset.exclude(status='inactive'):
            old_status = c.status
            c.status = 'inactive'
            c.save(update_fields=['status', 'updated_at'])
            AuditLogService.log(
                action_type='CONTACT_UPDATED',
                module='contacts',
                actor=request.user,
                record_id=c.pk,
                record_name=c.name,
                previous_values={'status': old_status},
                new_values={'status': 'inactive', 'source': 'django_admin'},
                description=f"تعيين حالة جهة الاتصال '{c.name}' إلى inactive من لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تم تحديث {updated} جهة اتصال إلى Inactive.")

    def delete_model(self, request, obj):
        from django.contrib import messages
        from django.core.exceptions import ValidationError
        from contacts.services import delete_contact_safely
        try:
            delete_contact_safely(obj, user=request.user, request=request)
        except ValidationError as exc:
            msg = ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
            self.message_user(request, msg, level=messages.ERROR)

    def delete_queryset(self, request, queryset):
        from django.contrib import messages
        from django.core.exceptions import ValidationError
        from contacts.services import delete_contact_safely
        deleted_count = 0
        for obj in queryset:
            try:
                delete_contact_safely(obj, user=request.user, request=request)
                deleted_count += 1
            except ValidationError as exc:
                msg = ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
                self.message_user(request, msg, level=messages.ERROR)
        if deleted_count:
            self.message_user(request, f"تم حذف {deleted_count} جهة اتصال بنجاح.")

    @admin.action(description="تعيين كعميل ذهبي (Gold)")
    def mark_gold(self, request, queryset):
        from accounts.permissions import has_perm_or_admin
        from accounts.services import AuditLogService
        from django.contrib import messages
        if not has_perm_or_admin(request.user, 'contacts:contacts/manage_gold'):
            self.message_user(request, "ليس لديك صلاحية إدارة تصنيف العملاء الذهبيين (Gold).", level=messages.ERROR)
            return
        updated = 0
        for c in queryset.filter(is_gold=False):
            c.is_gold = True
            c.save(update_fields=['is_gold', 'updated_at'])
            AuditLogService.log(
                action_type='CONTACT_GOLD_UPDATED',
                module='contacts',
                actor=request.user,
                record_id=c.pk,
                record_name=c.name,
                previous_values={'is_gold': False},
                new_values={'is_gold': True, 'source': 'django_admin'},
                description=f"تصنيف '{c.name}' كعميل ذهبي (Gold) من لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تم تصنيف {updated} جهة اتصال كـ Gold.")

    @admin.action(description="إزالة تصنيف العميل الذهبي (Gold)")
    def unmark_gold(self, request, queryset):
        from accounts.permissions import has_perm_or_admin
        from accounts.services import AuditLogService
        from django.contrib import messages
        if not has_perm_or_admin(request.user, 'contacts:contacts/manage_gold'):
            self.message_user(request, "ليس لديك صلاحية إدارة تصنيف العملاء الذهبيين (Gold).", level=messages.ERROR)
            return
        updated = 0
        for c in queryset.filter(is_gold=True):
            c.is_gold = False
            c.save(update_fields=['is_gold', 'updated_at'])
            AuditLogService.log(
                action_type='CONTACT_GOLD_UPDATED',
                module='contacts',
                actor=request.user,
                record_id=c.pk,
                record_name=c.name,
                previous_values={'is_gold': True},
                new_values={'is_gold': False, 'source': 'django_admin'},
                description=f"إزالة تصنيف Gold من '{c.name}' عبر لوحة الإدارة",
                request=request,
            )
            updated += 1
        self.message_user(request, f"تمت إزالة تصنيف Gold من {updated} جهة اتصال.")


@admin.register(ContactAddress)
class ContactAddressAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    form = ContactAddressAdminForm
    list_display = ('title', 'contact', 'is_main', 'area', 'brick', 'sub_area', 'latitude', 'longitude', 'map_link')
    list_filter = ('is_main', 'area', 'brick')
    search_fields = ('title', 'contact__name', 'street_address')

    def has_delete_permission(self, request, obj=None):
        from accounts.permissions import has_perm_or_admin
        if not super().has_delete_permission(request, obj):
            return False
        if not has_perm_or_admin(request.user, 'contacts:contacts/delete_address'):
            return False
        if obj is not None and obj.is_main:
            return False
        return True

    def delete_model(self, request, obj):
        if obj.is_main:
            self.message_user(
                request,
                "لا يمكن حذف العنوان الرئيسي لجهة الاتصال.",
                level=messages.ERROR,
            )
            return
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        main_qs = queryset.filter(is_main=True)
        non_main_qs = queryset.filter(is_main=False)
        if main_qs.exists():
            self.message_user(
                request,
                "لا يمكن حذف العناوين الرئيسية؛ تم تخطي العناوين الرئيسية وحذف العناوين الفرعية فقط.",
                level=messages.ERROR,
            )
        if non_main_qs.exists():
            super().delete_queryset(request, non_main_qs)

    def map_link(self, obj):
        if obj.latitude is not None and obj.longitude is not None:
            return format_html(
                '<a href="https://maps.google.com/?q={},{}" target="_blank" rel="noopener">Google Maps</a>',
                obj.latitude, obj.longitude
            )
        return "—"
    map_link.short_description = "الخريطة"


@admin.register(ContactComment)
class ContactCommentAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('contact', 'author', 'text_short', 'created_at')
    list_filter = ('created_at',)
    search_fields = ('text', 'contact__name', 'author__username')

    def text_short(self, obj):
        return obj.text[:50] + "..." if len(obj.text) > 50 else obj.text
    text_short.short_description = "التعليق"


@admin.register(ContactAttachment)
class ContactAttachmentAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('filename', 'contact', 'uploaded_by', 'created_at')
    search_fields = ('filename', 'contact__name')


@admin.register(ContactTodo)
class ContactTodoAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'contact', 'is_completed_badge', 'due_date', 'created_by')
    list_filter = ('is_completed', 'due_date')
    search_fields = ('title', 'contact__name')

    def is_completed_badge(self, obj):
        if obj.is_completed:
            return format_html('<span class="admin-pill admin-pill-success">مكتملة</span>')
        return format_html('<span class="admin-pill admin-pill-warning">معلقة</span>')
    is_completed_badge.short_description = "الحالة"


@admin.register(ContactActivity)
class ContactActivityAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'contact', 'activity_type', 'performed_by', 'start_time', 'created_at')
    list_filter = ('activity_type', 'created_at')
    search_fields = ('title', 'contact__name', 'notes')


@admin.register(ContactCommunicationMethod)
class ContactCommunicationMethodAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('contact', 'method_type', 'value', 'label', 'is_primary', 'created_at')
    list_filter = ('method_type', 'is_primary')
    search_fields = ('value', 'label', 'contact__name')

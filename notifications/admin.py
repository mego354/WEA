from datetime import timedelta

from django.contrib import admin, messages
from django.utils import timezone

from master_data.admin_mixins import SafeCascadeAdminMixin
from .fcm_provider import FCMProvider
from .models import RoleNotificationRule, Notification, NotificationDevice, PushDeliveryAttempt


class StaleDeviceListFilter(admin.SimpleListFilter):
    title = 'حالة النشاط الزمني'
    parameter_name = 'staleness'

    def lookups(self, request, model_admin):
        return [
            ('stale_30d', 'غير نشط منذ أكثر من 30 يوماً'),
            ('failing', 'لديه إخفاقات متتالية (>0)'),
        ]

    def queryset(self, request, queryset):
        if self.value() == 'stale_30d':
            cutoff = timezone.now() - timedelta(days=30)
            return queryset.filter(last_seen_at__lt=cutoff)
        if self.value() == 'failing':
            return queryset.filter(failure_count__gt=0)
        return queryset


@admin.register(RoleNotificationRule)
class RoleNotificationRuleAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('role', 'event_code', 'is_enabled', 'delivery_mode', 'same_area_only', 'include_record_owner', 'include_actor', 'updated_at')
    list_filter = ('role', 'is_enabled', 'delivery_mode', 'same_area_only')
    search_fields = ('event_code', 'role__display_name', 'role__name')
    filter_horizontal = ('specific_users',)


@admin.register(Notification)
class NotificationAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'recipient', 'event_code', 'module', 'severity', 'route_key', 'title', 'is_read', 'created_at')
    list_filter = ('module', 'severity', 'is_read', 'created_at')
    search_fields = ('title', 'body', 'event_code', 'route_key', 'recipient__username', 'recipient__name')
    readonly_fields = ('created_at', 'read_at')
    date_hierarchy = 'created_at'


@admin.register(NotificationDevice)
class NotificationDeviceAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = (
        'id', 'user', 'platform', 'provider', 'masked_token_col', 'device_uid',
        'device_name', 'app_id', 'is_active', 'failure_count', 'deactivated_reason',
        'last_seen_at', 'last_push_success_at', 'last_push_attempt_at',
    )
    list_filter = ('platform', 'provider', 'is_active', StaleDeviceListFilter)
    search_fields = ('user__username', 'user__name', 'device_uid', 'device_name', 'app_id', 'deactivated_reason')
    readonly_fields = (
        'masked_token_col', 'last_seen_at', 'created_at',
        'last_push_attempt_at', 'last_push_success_at', 'last_push_error',
    )
    actions = ['deactivate_selected_devices']

    def masked_token_col(self, obj):
        return obj.masked_token
    masked_token_col.short_description = 'رمز الجهاز (مقنّع)'

    @admin.action(description='إلغاء تفعيل الأجهزة المحددة بأمان')
    def deactivate_selected_devices(self, request, queryset):
        updated = queryset.filter(is_active=True).update(
            is_active=False,
            deactivated_reason='admin_deactivated',
        )
        self.message_user(request, f"تم إلغاء تفعيل {updated} جهاز.", level=messages.SUCCESS)


@admin.register(PushDeliveryAttempt)
class PushDeliveryAttemptAdmin(SafeCascadeAdminMixin, admin.ModelAdmin):
    list_display = (
        'id', 'notification_id', 'recipient', 'device', 'provider', 'status',
        'attempt_count', 'next_retry_at', 'opened_at', 'error_code', 'created_at',
    )
    list_filter = ('status', 'provider', 'created_at')
    search_fields = ('recipient__username', 'recipient__name', 'target_url', 'error_code', 'provider_message_id', 'idempotency_key')
    readonly_fields = (
        'created_at', 'updated_at', 'last_attempt_at', 'locked_at',
        'opened_at', 'idempotency_key', 'payload_snapshot',
    )
    date_hierarchy = 'created_at'
    actions = ['retry_selected_deliveries']

    @admin.action(description='إعادة محاولة الإرسال للسجلات المؤهلة (Pending / Retrying / Failed / Dead Letter)')
    def retry_selected_deliveries(self, request, queryset):
        eligible = queryset.filter(
            status__in=('pending', 'retrying', 'failed', 'dead_letter'),
            device__is_active=True,
        ).select_related('device', 'device__user', 'notification')
        retried = 0
        succeeded = 0
        for attempt in eligible[:50]:
            if attempt.status == 'dead_letter':
                attempt.attempt_count = 0
                attempt.status = 'retrying'
                attempt.next_retry_at = timezone.now()
                attempt.save(update_fields=['attempt_count', 'status', 'next_retry_at', 'updated_at'])
            res = FCMProvider.dispatch_queued_attempt(attempt)
            retried += 1
            if res.get('success'):
                succeeded += 1
        self.message_user(
            request,
            f"تمت معالجة {retried} محاولة (تم القبول من FCM: {succeeded}).",
            level=messages.SUCCESS if succeeded else messages.WARNING,
        )

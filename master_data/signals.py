"""
Post-delete signals for unified media lifecycle cleanup (R2 / local storage).
Ensures deleting a parent record cleans up its ERPAttachments and FileField/ImageField objects
only AFTER the database transaction commits and only when reference count == 0.
"""

from django.contrib.contenttypes.models import ContentType
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from master_data.media_service import schedule_storage_deletion


_ATTACHMENT_CAPABLE_MODELS = {
    ('sales', 'salesorder'),
    ('sales', 'salesreturnorder'),
    ('sales', 'collection'),
    ('purchases', 'purchaseorder'),
    ('purchases', 'purchasereturnorder'),
    ('treasury', 'vendorpayment'),
    ('treasury', 'vaulttransaction'),
    ('inventory', 'inventorymemo'),
    ('inventory', 'producttransferrequest'),
    ('contacts', 'contact'),
    ('activities', 'visit'),
    ('activities', 'agreement'),
    ('accounting', 'expensevoucher'),
}


@receiver(post_delete)
def cleanup_erp_attachments_on_parent_delete(sender, instance, **kwargs):
    from master_data.models import ERPAttachment, CompanyProfile

    app_label = getattr(sender._meta, 'app_label', '')
    if app_label not in {'sales', 'purchases', 'inventory', 'treasury', 'contacts', 'catalog', 'accounts', 'master_data', 'activities', 'hr', 'accounting'}:
        return
    if sender is ERPAttachment:
        key = instance.storage_key or (instance.file.name if instance.file else '')
        if key:
            schedule_storage_deletion(key, size_bytes=instance.file_size_bytes or 0)
        return

    # Clean up direct ImageField/FileField on specific models (including legacy attachment models)
    model_name = sender._meta.model_name
    if app_label == 'catalog' and model_name == 'product':
        if getattr(instance, 'thumbnail', None) and instance.thumbnail.name:
            schedule_storage_deletion(instance.thumbnail.name)
    elif sender is CompanyProfile:
        if getattr(instance, 'logo', None) and instance.logo.name:
            schedule_storage_deletion(instance.logo.name)
    elif app_label == 'accounts' and model_name == 'user':
        if getattr(instance, 'avatar', None) and instance.avatar.name:
            schedule_storage_deletion(instance.avatar.name)
    elif (app_label == 'contacts' and model_name == 'contactattachment') or (
        app_label == 'purchases' and model_name == 'purchaseorderattachment'
    ):
        if getattr(instance, 'file', None) and instance.file.name:
            schedule_storage_deletion(instance.file.name)
    elif app_label == 'hr' and model_name == 'employee':
        if getattr(instance, 'photo', None) and instance.photo.name:
            schedule_storage_deletion(instance.photo.name)
    elif app_label == 'hr' and model_name == 'employeedocument':
        key = getattr(instance, 'storage_key', '') or (instance.file.name if getattr(instance, 'file', None) else '')
        if key:
            schedule_storage_deletion(key, size_bytes=getattr(instance, 'file_size_bytes', 0) or 0)
    elif app_label == 'hr' and model_name == 'leaverequest':
        if getattr(instance, 'attachment', None) and instance.attachment.name:
            schedule_storage_deletion(instance.attachment.name)

    # Clean up any GenericForeignKey ERPAttachments ONLY for attachment-capable models.
    # Deleting each ERPAttachment triggers the sender is ERPAttachment branch above once (no double-scheduling).
    if instance.pk is not None and (app_label, model_name) in _ATTACHMENT_CAPABLE_MODELS:
        ct = ContentType.objects.get_for_model(sender, for_concrete_model=False)
        for att in ERPAttachment.objects.filter(content_type=ct, object_id=instance.pk):
            att.delete()


@receiver(post_save)
def invalidate_company_branding_caches_on_save(sender, instance, **kwargs):
    """Ensure CompanyProfile changes (via Settings or Django Admin) immediately clear Settings & PDF logo caches."""
    if getattr(sender._meta, 'app_label', '') == 'master_data' and getattr(sender._meta, 'model_name', '') == 'companyprofile':
        try:
            from master_data.services import SettingsService
            SettingsService.clear_cache('company_profile')
        except Exception:
            pass
        try:
            from master_data.pdf_core import clear_logo_cache
            clear_logo_cache()
        except Exception:
            pass

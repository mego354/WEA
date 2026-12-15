"""
Lightweight Company Lists (Internal Rules & Policies) Service with immutable revision history.
"""

from typing import List, Optional

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from accounts.permissions import has_perm_or_admin
from accounts.services import AuditLogService
from hr.models import CompanyPolicyCategory, CompanyPolicyItem, CompanyPolicyRevision


class CompanyPolicyService:
    @classmethod
    def ensure_default_categories(cls):
        defaults = [
            ('قواعد الحضور والانصراف', 'schedule', 10),
            ('لوائح الإجازات والاستئذان', 'event_available', 20),
            ('سياسات السلف والجزاءات والمكافآت', 'payments', 30),
            ('لوائح المبيعات والسلوك المهني', 'verified', 40),
        ]
        for title, icon, order in defaults:
            CompanyPolicyCategory.objects.get_or_create(
                title=title,
                defaults={'icon': icon, 'display_order': order, 'is_active': True},
            )

    @classmethod
    def get_visible_items_queryset(cls, user, include_archived: bool = False):
        qs = CompanyPolicyItem.objects.select_related('category', 'created_by', 'updated_by').prefetch_related('visible_to_roles')
        can_manage = has_perm_or_admin(user, 'hr:company_lists/manage')
        if not (include_archived and can_manage):
            qs = qs.filter(is_active=True, category__is_active=True)
        if can_manage or getattr(user, 'is_super_admin', False) or getattr(user, 'is_superuser', False):
            return qs
        role_id = getattr(user, 'role_id', None)
        if role_id:
            return qs.filter(Q(visible_to_roles__isnull=True) | Q(visible_to_roles__id=role_id)).distinct()
        return qs.filter(visible_to_roles__isnull=True).distinct()

    @classmethod
    @transaction.atomic
    def create_item(
        cls,
        *,
        category: CompanyPolicyCategory,
        code: str,
        title: str,
        content: str,
        visible_role_ids: Optional[List[int]] = None,
        display_order: int = 0,
        actor,
        request=None,
    ) -> CompanyPolicyItem:
        code_clean = (code or '').strip().upper()
        title_clean = (title or '').strip()
        content_clean = (content or '').strip()
        if not code_clean or not title_clean or not content_clean:
            raise ValidationError("الكود وعنوان اللائحة والنص حقول مطلوبة.")
        if CompanyPolicyItem.objects.filter(code=code_clean).exists():
            raise ValidationError(f"كود اللائحة ({code_clean}) مستخدم بالفعل.")

        item = CompanyPolicyItem.objects.create(
            category=category,
            code=code_clean,
            title=title_clean,
            content=content_clean,
            display_order=int(display_order or 0),
            version=1,
            is_active=True,
            created_by=actor,
            updated_by=actor,
        )
        if visible_role_ids:
            item.visible_to_roles.set(visible_role_ids)

        CompanyPolicyRevision.objects.create(
            policy_item=item,
            version=1,
            action='created',
            new_title=item.title,
            new_content=item.content,
            change_reason='إنشاء بند جديد',
            changed_by=actor,
        )
        AuditLogService.log(
            action_type='COMPANY_POLICY_CREATED',
            module='hr',
            actor=actor,
            record_id=item.pk,
            record_name=item.code,
            new_values={'title': item.title, 'category': category.title},
            description=f"إضافة لائحة شركة ({item.code} - {item.title})",
            request=request,
        )
        return item

    @classmethod
    @transaction.atomic
    def update_item(
        cls,
        item: CompanyPolicyItem,
        *,
        category: Optional[CompanyPolicyCategory] = None,
        title: str,
        content: str,
        visible_role_ids: Optional[List[int]] = None,
        display_order: Optional[int] = None,
        change_reason: str = '',
        actor,
        request=None,
    ) -> CompanyPolicyItem:
        item = CompanyPolicyItem.objects.select_for_update().get(pk=item.pk)
        title_clean = (title or '').strip()
        content_clean = (content or '').strip()
        if not title_clean or not content_clean:
            raise ValidationError("عنوان اللائحة والنص مطلوبان.")

        prev_title = item.title
        prev_content = item.content
        if category is not None:
            item.category = category
        item.title = title_clean
        item.content = content_clean
        if display_order is not None:
            item.display_order = int(display_order or 0)
        item.version += 1
        item.updated_by = actor
        item.save()

        if visible_role_ids is not None:
            item.visible_to_roles.set(visible_role_ids)

        CompanyPolicyRevision.objects.create(
            policy_item=item,
            version=item.version,
            action='updated',
            previous_title=prev_title,
            new_title=item.title,
            previous_content=prev_content,
            new_content=item.content,
            change_reason=(change_reason or 'تحديث اللائحة').strip(),
            changed_by=actor,
        )
        AuditLogService.log(
            action_type='COMPANY_POLICY_UPDATED',
            module='hr',
            actor=actor,
            record_id=item.pk,
            record_name=item.code,
            previous_values={'title': prev_title, 'version': item.version - 1},
            new_values={'title': item.title, 'version': item.version},
            reason=change_reason,
            description=f"تحديث لائحة شركة ({item.code} - الإصدار {item.version})",
            request=request,
        )
        return item

    @classmethod
    @transaction.atomic
    def toggle_archive_item(
        cls,
        item: CompanyPolicyItem,
        *,
        reason: str = '',
        actor,
        request=None,
    ) -> CompanyPolicyItem:
        item = CompanyPolicyItem.objects.select_for_update().get(pk=item.pk)
        item.is_active = not item.is_active
        item.version += 1
        item.updated_by = actor
        item.save(update_fields=['is_active', 'version', 'updated_by', 'updated_at'])

        act = 'restored' if item.is_active else 'archived'
        CompanyPolicyRevision.objects.create(
            policy_item=item,
            version=item.version,
            action=act,
            previous_title=item.title,
            new_title=item.title,
            previous_content=item.content,
            new_content=item.content,
            change_reason=(reason or ('إعادة تفعيل' if item.is_active else 'أرشفة البند')).strip(),
            changed_by=actor,
        )
        AuditLogService.log(
            action_type='COMPANY_POLICY_UPDATED',
            module='hr',
            actor=actor,
            record_id=item.pk,
            record_name=item.code,
            new_values={'is_active': item.is_active, 'version': item.version},
            reason=reason,
            description=f"{'إعادة تفعيل' if item.is_active else 'أرشفة'} لائحة شركة ({item.code})",
            request=request,
        )
        return item

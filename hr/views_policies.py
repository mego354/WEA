"""
Views for Company Lists — Categorized Editable Internal Rules & Policies (`/hr/company-lists/*`).
"""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.models import Role
from accounts.permissions import has_perm_or_admin, require_permission
from hr.models import CompanyPolicyCategory, CompanyPolicyItem
from hr.policy_service import CompanyPolicyService


@require_permission('hr:company_lists/view')
def company_lists_view(request):
    CompanyPolicyService.ensure_default_categories()
    can_manage = has_perm_or_admin(request.user, 'hr:company_lists/manage')
    show_archived = can_manage and request.GET.get('show_archived') == '1'
    selected_cat = request.GET.get('category', '').strip()
    search = request.GET.get('search', '').strip()

    items_qs = CompanyPolicyService.get_visible_items_queryset(request.user, include_archived=show_archived)
    if selected_cat.isdigit():
        items_qs = items_qs.filter(category_id=int(selected_cat))
    if search:
        items_qs = items_qs.filter(
            Q(code__icontains=search) | Q(title__icontains=search) | Q(content__icontains=search)
        )

    categories = CompanyPolicyCategory.objects.filter(is_active=True).order_by('display_order', 'title')
    return render(request, 'hr/company_lists.html', {
        'categories': categories,
        'items': items_qs.order_by('category__display_order', 'display_order', 'code'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'selected_cat': selected_cat,
        'search': search,
        'show_archived': show_archived,
        'can_manage': can_manage,
    })


@require_POST
@require_permission('hr:company_lists/manage')
def company_list_item_save(request):
    try:
        item_id = request.POST.get('item_id')
        cat = get_object_or_404(CompanyPolicyCategory, pk=request.POST.get('category'))
        role_ids = [int(x) for x in request.POST.getlist('visible_to_roles') if str(x).isdigit()]
        if item_id:
            item = get_object_or_404(CompanyPolicyItem, pk=item_id)
            CompanyPolicyService.update_item(
                item,
                category=cat,
                title=request.POST.get('title', ''),
                content=request.POST.get('content', ''),
                visible_role_ids=role_ids,
                display_order=int(request.POST.get('display_order') or 0),
                change_reason=request.POST.get('change_reason', ''),
                actor=request.user,
                request=request,
            )
            messages.success(request, f"تم تحديث اللائحة ({item.code}) وحفظ الإصدار الجديد في السجل.")
        else:
            item = CompanyPolicyService.create_item(
                category=cat,
                code=request.POST.get('code', ''),
                title=request.POST.get('title', ''),
                content=request.POST.get('content', ''),
                visible_role_ids=role_ids,
                display_order=int(request.POST.get('display_order') or 0),
                actor=request.user,
                request=request,
            )
            messages.success(request, f"تم إضافة اللائحة ({item.code} - {item.title}) بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_company_lists')


@require_POST
@require_permission('hr:company_lists/manage')
def company_list_category_save(request):
    title = (request.POST.get('title') or '').strip()
    icon = (request.POST.get('icon') or 'policy').strip()
    order = int(request.POST.get('display_order') or 0)
    if not title:
        messages.error(request, "اسم التصنيف مطلوب.")
    else:
        CompanyPolicyCategory.objects.update_or_create(
            title=title,
            defaults={'icon': icon, 'display_order': order, 'is_active': True},
        )
        messages.success(request, f"تم حفظ التصنيف ({title}).")
    return redirect('hr_company_lists')


@require_POST
@require_permission('hr:company_lists/manage')
def company_list_item_toggle(request, pk):
    item = get_object_or_404(CompanyPolicyItem, pk=pk)
    CompanyPolicyService.toggle_archive_item(
        item, reason=request.POST.get('reason', ''), actor=request.user, request=request
    )
    messages.success(request, f"تم {'إعادة تفعيل' if item.is_active else 'أرشفة'} اللائحة ({item.code}).")
    return redirect('hr_company_lists')


@require_permission('hr:company_lists/view')
def company_list_item_revisions_api(request, pk):
    visible_qs = CompanyPolicyService.get_visible_items_queryset(request.user, include_archived=True)
    item = get_object_or_404(visible_qs, pk=pk)
    revs = [
        {
            'version': r.version,
            'action': r.get_action_display(),
            'title': r.new_title,
            'previous_title': r.previous_title,
            'content': r.new_content,
            'change_reason': r.change_reason,
            'changed_by': (r.changed_by.name or r.changed_by.username) if r.changed_by else 'النظام',
            'created_at': r.created_at.strftime('%Y-%m-%d %H:%M'),
        }
        for r in item.revisions.select_related('changed_by').all()[:30]
    ]
    return JsonResponse({'ok': True, 'code': item.code, 'title': item.title, 'revisions': revs})

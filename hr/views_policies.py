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
    from master_data.filter_utils import build_active_filters, parse_multi_int
    CompanyPolicyService.ensure_default_categories()
    can_manage = has_perm_or_admin(request.user, 'hr:company_lists/manage')
    show_archived = can_manage and request.GET.get('show_archived') == '1'
    raw_cat_ids = parse_multi_int(request.GET, 'category')
    selected_cat = str(raw_cat_ids[0]) if len(raw_cat_ids) == 1 else ''
    search = request.GET.get('search', '').strip()

    items_qs = CompanyPolicyService.get_visible_items_queryset(request.user, include_archived=show_archived)
    categories_list = list(CompanyPolicyCategory.objects.filter(is_active=True).order_by('display_order', 'title'))
    cat_map = {c.id: c for c in categories_list}
    selected_cat_ids = []
    if raw_cat_ids:
        all_cat_map = {c.id: c for c in CompanyPolicyCategory.objects.filter(pk__in=raw_cat_ids)}
        selected_cat_ids = [cid for cid in raw_cat_ids if cid in all_cat_map]
        if selected_cat_ids:
            items_qs = items_qs.filter(category_id__in=selected_cat_ids)
        else:
            items_qs = items_qs.none()
        cat_map.update(all_cat_map)
    if search:
        items_qs = items_qs.filter(
            Q(code__icontains=search) | Q(title__icontains=search) | Q(content__icontains=search)
        )

    pol_extra_chips = []
    for cid in selected_cat_ids:
        if cid in cat_map:
            pol_extra_chips.append({'label': 'التصنيف', 'value': cat_map[cid].title, 'param': 'category', 'remove_value': str(cid)})
    if show_archived:
        pol_extra_chips.append({'label': 'عرض المؤرشف', 'value': 'نعم', 'param': 'show_archived', 'remove_value': ''})
    active_filters = build_active_filters(search=search, extra_chips=pol_extra_chips)
    return render(request, 'hr/company_lists.html', {
        'categories': categories_list,
        'category_options': [{'value': str(c.id), 'label': c.title} for c in categories_list],
        'active_filters': active_filters,
        'items': items_qs.order_by('category__display_order', 'display_order', 'code'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
        'selected_cat': selected_cat,
        'selected_cat_ids': [str(x) for x in selected_cat_ids],
        'search': search,
        'show_archived': show_archived,
        'can_manage': can_manage,
    })


@require_permission('hr:company_lists/manage')
def company_list_item_create(request):
    if request.method == 'POST':
        return company_list_item_save(request)
    CompanyPolicyService.ensure_default_categories()
    return render(request, 'hr/policy_item_form.html', {
        'is_edit': False,
        'item': None,
        'selected_role_ids': [],
        'categories': CompanyPolicyCategory.objects.filter(is_active=True).order_by('display_order', 'title'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
    })


@require_permission('hr:company_lists/manage')
def company_list_item_edit(request, pk):
    item = get_object_or_404(CompanyPolicyItem.objects.prefetch_related('visible_to_roles'), pk=pk)
    if request.method == 'POST':
        post_copy = request.POST.copy()
        post_copy['item_id'] = str(item.pk)
        request.POST = post_copy
        return company_list_item_save(request)
    return render(request, 'hr/policy_item_form.html', {
        'is_edit': True,
        'item': item,
        'selected_role_ids': list(item.visible_to_roles.values_list('pk', flat=True)),
        'categories': CompanyPolicyCategory.objects.filter(is_active=True).order_by('display_order', 'title'),
        'roles': Role.objects.filter(is_active=True).order_by('display_name'),
    })


@require_permission('hr:company_lists/manage')
def company_list_categories_view(request):
    from django.db.models import Count
    CompanyPolicyService.ensure_default_categories()
    categories = CompanyPolicyCategory.objects.annotate(
        items_count=Count('items'),
    ).order_by('display_order', 'title')
    return render(request, 'hr/policy_categories.html', {
        'categories': categories,
    })


@require_permission('hr:company_lists/manage')
def company_list_category_create(request):
    if request.method == 'POST':
        return company_list_category_save(request)
    return render(request, 'hr/policy_category_form.html', {'is_edit': False, 'cat': None})


@require_permission('hr:company_lists/manage')
def company_list_category_edit(request, pk):
    cat = get_object_or_404(CompanyPolicyCategory, pk=pk)
    if request.method == 'POST':
        post_copy = request.POST.copy()
        post_copy['cat_id'] = str(cat.pk)
        request.POST = post_copy
        return company_list_category_save(request)
    return render(request, 'hr/policy_category_form.html', {'is_edit': True, 'cat': cat})


@require_POST
@require_permission('hr:company_lists/manage')
def company_list_category_toggle(request, pk):
    cat = get_object_or_404(CompanyPolicyCategory, pk=pk)
    CompanyPolicyService.toggle_category(cat, actor=request.user, request=request)
    messages.success(request, f"تم {'تفعيل' if cat.is_active else 'تعطيل'} التصنيف ({cat.title}).")
    return redirect('hr_policy_categories')


@require_POST
@require_permission('hr:company_lists/manage')
def company_list_category_delete(request, pk):
    cat = get_object_or_404(CompanyPolicyCategory, pk=pk)
    try:
        title = cat.title
        CompanyPolicyService.delete_category(cat, actor=request.user, request=request)
        messages.success(request, f"تم حذف التصنيف ({title}) بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_policy_categories')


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
    cat_id = (request.POST.get('cat_id') or '').strip()
    title = (request.POST.get('title') or '').strip()
    icon = (request.POST.get('icon') or 'policy').strip()
    is_active = request.POST.get('is_active') == 'on'
    try:
        order = int(request.POST.get('display_order') or 0)
        if cat_id.isdigit():
            cat = get_object_or_404(CompanyPolicyCategory, pk=int(cat_id))
            CompanyPolicyService.update_category(
                cat, title=title, icon=icon, display_order=order, is_active=is_active,
                actor=request.user, request=request,
            )
            messages.success(request, f"تم تحديث التصنيف ({cat.title}) بنجاح.")
        else:
            cat = CompanyPolicyService.create_category(
                title=title, icon=icon, display_order=order,
                actor=request.user, request=request,
            )
            messages.success(request, f"تم إضافة التصنيف ({cat.title}) بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('hr_policy_categories')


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
    include_archived = has_perm_or_admin(request.user, 'hr:company_lists/manage')
    visible_qs = CompanyPolicyService.get_visible_items_queryset(request.user, include_archived=include_archived)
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

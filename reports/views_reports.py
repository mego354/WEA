"""
Views for the redesigned Commercial ERP/CRM Reports System & Global Reports Settings.

- `/reports/` (`reports_hub`): Shortcut gallery of active global `ReportDefinition`s.
- `/reports/<slug>/` (`report_detail`): Dynamic scoped report runner.
- `/reports/<slug>/export/` (`report_export`): Unified PDF & Excel export with audit logging.
- `/settings/reports/` (`reports_settings_*`): Global admin CRUD & configuration for report definitions.
"""

import re
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from accounts.permissions import get_scoped_queryset, has_perm_or_admin, render_forbidden_response, require_permission
from accounts.services import AuditLogService
from contacts.models import Contact
from master_data.excel_utils import export_structured_report_excel
from master_data.pdf_builder import pdf_http_response, render_report_payload_to_pdf
from reports.engine import execute_report
from reports.filter_registry import FILTER_REGISTRY, normalize_filter_config
from reports.models import ReportDefinition
from reports.section_registry import (
    SECTION_MAP,
    SECTION_REGISTRY,
    is_section_module_enabled,
    normalize_enabled_sections,
    user_can_access_section,
)
from reports.visit_analytics import ACTIVE_ELIGIBLE_ACCOUNT_Q, UNCLASSIFIED_GROUP_CODE


MAX_EXPORT_RANGE_DAYS = 732


# ==============================================================================
# 1. REPORTS HUB & DYNAMIC REPORT RUNNER
# ==============================================================================

def _report_accessible_to_user(user, rdef) -> bool:
    """
    A report definition is accessible iff its module-enabled sections are non-empty
    AND — for dedicated commercial/financial ERP reports (`category == 'commercial'`) —
    the user holds permission for at least one module-enabled section.
    Multi-section field/account reports continue rendering per-section restricted cards
    via `execute_section()` without leaking any unauthorized rows.
    """
    secs = [sk for sk in (rdef.enabled_sections or []) if sk in SECTION_MAP]
    if not secs:
        return True
    module_enabled = [sk for sk in secs if is_section_module_enabled(sk)]
    if not module_enabled:
        return False
    if all(SECTION_MAP[sk].get('category') == 'commercial' for sk in module_enabled):
        return any(user_can_access_section(user, sk) for sk in module_enabled)
    return True


@login_required
@require_permission('reports:hub/view')
def reports_hub(request):
    """
    Display active global report shortcuts (built-in + admin-created custom reports)
    filtered strictly by module entitlements and user section permissions.
    """
    active_defs = [
        r for r in ReportDefinition.objects.filter(is_active=True).order_by('display_order', 'id')
        if _report_accessible_to_user(request.user, r)
    ]
    builtin_reports = [r for r in active_defs if r.is_builtin]
    custom_reports = [r for r in active_defs if not r.is_builtin]

    context = {
        'builtin_reports': builtin_reports,
        'custom_reports': custom_reports,
        'total_reports': len(active_defs),
        'can_manage_reports': has_perm_or_admin(request.user, 'settings:reports/manage'),
        'can_export_reports': has_perm_or_admin(request.user, 'reports:hub/export'),
        'can_view_performance': has_perm_or_admin(request.user, 'performance:overview/view'),
    }
    return render(request, 'reports/reports_hub.html', context)


@login_required
@require_permission('reports:hub/view')
def reports_contacts_search_api(request):
    """
    Strictly scoped live customer/lead search for report customer inputs.
    Reuses the exact same `ACTIVE_ELIGIBLE_ACCOUNT_Q` + `get_scoped_queryset` rules.
    """
    q = (request.GET.get('q') or '').strip()
    qs = get_scoped_queryset(
        Contact.objects.filter(ACTIVE_ELIGIBLE_ACCOUNT_Q).select_related('area', 'brick'),
        request.user,
        'contact',
    )
    if q:
        from master_data.search_utils import filter_by_arabic_search
        qs = filter_by_arabic_search(
            qs,
            ['name', 'code', 'mobile', 'account_type'],
            q,
            raw_fields=['code', 'mobile'],
            numeric_id_field='serial_num',
        ).distinct()
    results = []
    for c in qs.order_by('name')[:30]:
        loc = c.brick.name if c.brick else (c.area.name if c.area else '')
        results.append({
            'id': c.id,
            'name': c.name,
            'code': c.code or f"#{c.serial_num}",
            'account_type': c.account_type or '',
            'status': c.status,
            'location': loc,
        })
    return JsonResponse({'results': results})


def _paginate_report_sections_for_screen(request, sections, default_per_page=20, max_per_page=100):
    """
    Paginate all `table` and `grouped_table` sections for HTML display without
    mutating summary totals or affecting PDF/Excel full-dataset exports.
    Uses independent per-section page query params (`page_<key>`) so multiple
    tables on the same report paginate cleanly without resetting each other.
    """
    try:
        per_page = int(request.GET.get('per_page') or default_per_page)
    except (TypeError, ValueError):
        per_page = default_per_page
    per_page = max(5, min(per_page, max_per_page))

    for sec in sections:
        kind = sec.get('kind')
        sec_key = sec.get('key') or 'sec'
        if kind == 'table':
            all_rows = list(sec.get('rows') or [])
            sec['total_rows'] = len(all_rows)
            param_name = f"page_{sec_key}"
            paginator = Paginator(all_rows, per_page)
            page_obj = paginator.get_page(request.GET.get(param_name) or 1)
            sec['rows'] = list(page_obj.object_list)
            sec['page_obj'] = page_obj
            sec['page_param'] = param_name
        elif kind == 'grouped_table':
            for grp in (sec.get('groups') or []):
                g_rows = list(grp.get('rows') or [])
                grp['total_rows'] = len(g_rows)
                g_key = str(grp.get('key') or 'g')
                param_name = f"page_{sec_key}_{g_key}"
                paginator = Paginator(g_rows, per_page)
                page_obj = paginator.get_page(request.GET.get(param_name) or 1)
                grp['rows'] = list(page_obj.object_list)
                grp['page_obj'] = page_obj
                grp['page_param'] = param_name
    return per_page


@login_required
@require_permission('reports:hub/view')
def report_detail(request, slug):
    """
    Render a global `ReportDefinition` (built-in or custom) with scoped inputs,
    paginated screen tables, and structured sections. Disabled definitions cannot be executed.
    """
    report_def = get_object_or_404(ReportDefinition, slug=slug, is_active=True)
    if not _report_accessible_to_user(request.user, report_def):
        return render_forbidden_response(
            request,
            "عذراً، لا تملك الصلاحية اللازمة لعرض محتوى هذا التقرير.",
        )
    result = execute_report(request, report_def)
    rf = result['rf']
    sections = result['payload']['sections']
    per_page = _paginate_report_sections_for_screen(request, sections) if result['ready'] else 20

    group_choices = [
        {'key': str(g.id), 'name': g.name}
        for g in (rf.get('active_groups') or [])
    ] + [{'key': UNCLASSIFIED_GROUP_CODE, 'name': 'أنواع أخرى غير مصنفة'}]

    selected_group_keys = result['selected_export_groups']
    if selected_group_keys is None:
        selected_group_keys = list(rf.get('default_group_keys') or [g['key'] for g in group_choices])

    group_options = [{'value': g['key'], 'label': g['name']} for g in group_choices]
    selected_group_items = [o for o in group_options if o['value'] in selected_group_keys]

    # Build clean export querystring (strip stale pagination & export_format keys)
    export_qd = request.GET.copy()
    for k in list(export_qd.keys()):
        if k in ('export_format', 'format', 'per_page') or k.startswith('page'):
            del export_qd[k]
    export_querystring = export_qd.urlencode()

    context = {
        'report_def': report_def,
        'ready': result['ready'],
        'missing_filters': result['missing_filters'],
        'rf': rf,
        'period': rf['period'],
        'period_label': rf['period_label'],
        'start_date': rf['start_date_str'],
        'end_date': rf['end_date_str'],
        'filter_specs': result['filter_specs'],
        'enabled_filter_keys': result['enabled_filter_keys'],
        'coverage_tab': result['coverage_tab'],
        'group_choices': group_choices,
        'group_options': group_options,
        'selected_group_items': selected_group_items,
        'selected_group_keys': selected_group_keys,
        'export_querystring': export_querystring,
        'payload': result['payload'],
        'sections': sections,
        'per_page': per_page,
        'has_coverage_section': 'coverage_list' in (report_def.enabled_sections or []),
        'can_export_reports': has_perm_or_admin(request.user, 'reports:hub/export'),
        'can_manage_reports': has_perm_or_admin(request.user, 'settings:reports/manage'),
    }
    return render(request, 'reports/report_runner.html', context)


@login_required
@require_permission('reports:hub/export')
def report_export(request, slug):
    """
    Unified PDF & Excel export for any active `ReportDefinition`.
    Reuses the exact `execute_report` payload so screen, PDF, and Excel never drift,
    enforces all section permissions & DataScope, checks date span, and writes audit logs.
    """
    report_def = get_object_or_404(ReportDefinition, slug=slug, is_active=True)
    if not _report_accessible_to_user(request.user, report_def):
        return render_forbidden_response(
            request,
            "عذراً، لا تملك الصلاحية اللازمة لتصدير محتوى هذا التقرير.",
        )
    export_format = (request.GET.get('export_format') or request.GET.get('format') or report_def.default_export_format or 'pdf').strip().lower()
    if export_format not in ('pdf', 'excel'):
        export_format = 'pdf'

    result = execute_report(request, report_def)
    rf = result['rf']

    span_days = (rf['end_date'] - rf['start_date']).days + 1
    if span_days > MAX_EXPORT_RANGE_DAYS:
        msg = f"لا يمكن تصدير فترة تزيد عن {MAX_EXPORT_RANGE_DAYS} يوماً في ملف واحد."
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': msg}, status=400)
        messages.error(request, msg)
        return redirect('report_detail', slug=slug)

    if not result['ready']:
        msg = "يرجى استكمال المدخلات المطلوبة قبل التصدير: " + "، ".join(result['missing_filters'])
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': msg}, status=400)
        messages.error(request, msg)
        return redirect('report_detail', slug=slug)

    payload = result['payload']

    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='reports',
        actor=request.user,
        record_id=str(report_def.pk),
        record_name=report_def.name,
        new_values={
            'slug': report_def.slug,
            'format': export_format,
            'start_date': rf['start_date_str'],
            'end_date': rf['end_date_str'],
            'sections_exported': [s.get('key') for s in payload['sections'] if s.get('kind') != 'restricted'],
        },
        description=f"تصدير تقرير «{report_def.name}» ({export_format.upper()})",
        status='SUCCESS',
        request=request,
    )

    if export_format == 'excel':
        return export_structured_report_excel(
            payload, filename=payload['filename_prefix'], user=request.user, include_company_legal_info=False
        )

    pdf_bytes, pdf_name = render_report_payload_to_pdf(
        payload, user=request.user, orientation='auto', include_company_legal_info=False
    )
    return pdf_http_response(request, pdf_bytes, pdf_name)


# ==============================================================================
# 2. GLOBAL REPORTS SETTINGS (/settings/reports/)
# ==============================================================================

ICON_CHOICES = [
    ('summarize', 'تقرير عام'),
    ('person_play', 'أداء مستخدم'),
    ('clinical_notes', 'نشاط ميداني'),
    ('account_balance_wallet', 'تقرير مالي'),
    ('groups_2', 'حالة الحسابات'),
    ('fact_check', 'تغطية وزيارات'),
    ('insights', 'تحليلات'),
    ('monitoring', 'مؤشرات أداء'),
]


def _generate_unique_slug(name, fallback_prefix='custom-report'):
    base = slugify(name or '', allow_unicode=False)
    base = re.sub(r'[^a-z0-9\-]+', '-', base).strip('-')[:60]
    if not base:
        base = f"{fallback_prefix}-{uuid.uuid4().hex[:6]}"
    candidate = base
    idx = 2
    while ReportDefinition.objects.filter(slug=candidate).exists():
        candidate = f"{base[:54]}-{idx}"
        idx += 1
    return candidate


def _parse_report_definition_post(request, instance=None):
    name = (request.POST.get('name') or '').strip()
    description = (request.POST.get('description') or '').strip()
    icon = (request.POST.get('icon') or 'summarize').strip()[:60]
    default_export_format = (request.POST.get('default_export_format') or 'pdf').strip().lower()
    if default_export_format not in ('pdf', 'excel'):
        default_export_format = 'pdf'
    is_active = request.POST.get('is_active') in ('1', 'true', 'on', 'yes')

    try:
        display_order = max(1, int(request.POST.get('display_order') or 10))
    except (TypeError, ValueError):
        display_order = 10

    # Filters: enabled checkboxes + required checkboxes
    enabled_f_keys = request.POST.getlist('enabled_filters')
    required_f_keys = set(request.POST.getlist('required_filters'))
    raw_filters = [
        {'key': fk, 'required': fk in required_f_keys}
        for fk in enabled_f_keys
    ]
    filter_config = normalize_filter_config(raw_filters)

    # Ordered sections: comma-separated `sections_order` OR checkbox list `enabled_sections`
    order_raw = (request.POST.get('sections_order') or '').strip()
    checked_secs = set(request.POST.getlist('enabled_sections'))
    if order_raw:
        ordered_keys = [k.strip() for k in order_raw.split(',') if k.strip() and k.strip() in checked_secs]
        # Append any checked section not in order_raw
        for k in request.POST.getlist('enabled_sections'):
            if k not in ordered_keys:
                ordered_keys.append(k)
    else:
        ordered_keys = list(request.POST.getlist('enabled_sections'))
    enabled_sections = normalize_enabled_sections(ordered_keys)

    # Preserve existing default_filters when fields are omitted from POST; update/clear only when explicitly submitted
    default_filters = dict(instance.default_filters or {}) if instance is not None else {}
    if 'default_period' in request.POST:
        def_period = (request.POST.get('default_period') or '').strip()
        if def_period:
            default_filters['period'] = def_period
        else:
            default_filters.pop('period', None)
    if 'default_account_status' in request.POST:
        def_status = (request.POST.get('default_account_status') or '').strip()
        if def_status in ('all', 'customer', 'lead'):
            default_filters['account_status'] = def_status
        else:
            default_filters.pop('account_status', None)

    if not name:
        raise ValueError("اسم التقرير مطلوب.")
    if not enabled_sections:
        raise ValueError("يجب اختيار قسم واحد على الأقل للتقرير.")

    obj = instance or ReportDefinition(is_builtin=False)
    if not obj.pk:
        raw_slug = (request.POST.get('slug') or '').strip()
        obj.slug = _generate_unique_slug(raw_slug or name)
    obj.name = name
    obj.description = description
    obj.icon = icon
    obj.default_export_format = default_export_format
    obj.is_active = is_active
    obj.display_order = display_order
    obj.filter_config = filter_config
    obj.enabled_sections = enabled_sections
    obj.default_filters = default_filters
    if not obj.pk:
        obj.created_by = request.user
    obj.updated_by = request.user
    obj.full_clean()
    return obj


@login_required
@require_permission('settings:reports/manage')
def reports_settings_list(request):
    """Global Reports Configuration Hub under `/settings/reports/`."""
    definitions = list(ReportDefinition.objects.all().order_by('display_order', 'id'))
    for d in definitions:
        d.section_labels = [SECTION_MAP[k]['label'] for k in (d.enabled_sections or []) if k in SECTION_MAP]
    return render(request, 'settings/reports_settings.html', {
        'definitions': definitions,
        'section_registry': SECTION_REGISTRY,
    })


@login_required
@require_permission('settings:reports/manage')
def reports_settings_create(request):
    """Create a new global custom `ReportDefinition`."""
    if request.method == 'POST':
        try:
            obj = _parse_report_definition_post(request)
            obj.save()
            AuditLogService.log(
                action_type='REPORT_DEF_CREATED',
                module='settings',
                actor=request.user,
                record_id=str(obj.pk),
                record_name=obj.name,
                new_values={'slug': obj.slug, 'sections': obj.enabled_sections, 'filters': obj.filter_config},
                description=f"إنشاء تعريف تقرير جديد: {obj.name}",
                status='SUCCESS',
                request=request,
            )
            messages.success(request, f"تم إنشاء التقرير «{obj.name}» بنجاح.")
            return redirect('reports_settings_list')
        except (ValueError, ValidationError) as exc:
            messages.error(request, str(exc))

    return render(request, 'settings/report_definition_form.html', {
        'is_edit': False,
        'report_def': None,
        'filter_registry': FILTER_REGISTRY,
        'section_registry': SECTION_REGISTRY,
        'icon_choices': ICON_CHOICES,
        'enabled_filter_keys': {'date_range'},
        'required_filter_keys': {'date_range'},
        'selected_sections': ['visit_kpis', 'coverage_list'],
    })


@login_required
@require_permission('settings:reports/manage')
def reports_settings_edit(request, pk):
    """Edit any global `ReportDefinition` (built-in or custom)."""
    report_def = get_object_or_404(ReportDefinition, pk=pk)
    if request.method == 'POST':
        try:
            old_snap = {
                'name': report_def.name,
                'sections': report_def.enabled_sections,
                'filters': report_def.filter_config,
                'is_active': report_def.is_active,
            }
            obj = _parse_report_definition_post(request, instance=report_def)
            obj.save()
            AuditLogService.log(
                action_type='REPORT_DEF_UPDATED',
                module='settings',
                actor=request.user,
                record_id=str(obj.pk),
                record_name=obj.name,
                previous_values=old_snap,
                new_values={
                    'name': obj.name,
                    'sections': obj.enabled_sections,
                    'filters': obj.filter_config,
                    'is_active': obj.is_active,
                },
                description=f"تحديث إعدادات التقرير: {obj.name}",
                status='SUCCESS',
                request=request,
            )
            messages.success(request, f"تم حفظ إعدادات التقرير «{obj.name}» وتطبيقها على مستوى النظام.")
            return redirect('reports_settings_list')
        except (ValueError, ValidationError) as exc:
            messages.error(request, str(exc))

    enabled_f_keys = {f['key'] for f in (report_def.filter_config or []) if isinstance(f, dict)}
    required_f_keys = {f['key'] for f in (report_def.filter_config or []) if isinstance(f, dict) and f.get('required')}
    selected_sections = list(report_def.enabled_sections or [])

    # Order sections so selected appear first in their saved order, followed by unselected
    ordered_registry = [SECTION_MAP[k] for k in selected_sections if k in SECTION_MAP] + [
        s for s in SECTION_REGISTRY if s['key'] not in selected_sections
    ]

    return render(request, 'settings/report_definition_form.html', {
        'is_edit': True,
        'report_def': report_def,
        'filter_registry': FILTER_REGISTRY,
        'section_registry': ordered_registry,
        'icon_choices': ICON_CHOICES,
        'enabled_filter_keys': enabled_f_keys,
        'required_filter_keys': required_f_keys,
        'selected_sections': selected_sections,
    })


@login_required
@require_POST
@require_permission('settings:reports/manage')
def reports_settings_toggle(request, pk):
    """Enable or disable a global `ReportDefinition`."""
    report_def = get_object_or_404(ReportDefinition, pk=pk)
    report_def.is_active = not report_def.is_active
    report_def.updated_by = request.user
    report_def.save(update_fields=['is_active', 'updated_by', 'updated_at'])
    AuditLogService.log(
        action_type='REPORT_DEF_TOGGLED',
        module='settings',
        actor=request.user,
        record_id=str(report_def.pk),
        record_name=report_def.name,
        new_values={'is_active': report_def.is_active},
        description=f"{'تفعيل' if report_def.is_active else 'تعطيل'} التقرير: {report_def.name}",
        status='SUCCESS',
        request=request,
    )
    messages.success(request, f"تم {'تفعيل' if report_def.is_active else 'تعطيل'} التقرير «{report_def.name}».")
    return redirect('reports_settings_list')


@login_required
@require_POST
@require_permission('settings:reports/manage')
def reports_settings_delete(request, pk):
    """Delete a custom `ReportDefinition`. Built-in reports are strictly protected."""
    report_def = get_object_or_404(ReportDefinition, pk=pk)
    if report_def.is_builtin:
        messages.error(request, "لا يمكن حذف التقارير الافتراضية بالنظام بشكل دائم؛ يمكنك تعطيلها بدلاً من ذلك.")
        return redirect('reports_settings_list')
    name = report_def.name
    slug = report_def.slug
    report_def.delete()
    AuditLogService.log(
        action_type='REPORT_DEF_DELETED',
        module='settings',
        actor=request.user,
        record_id=str(pk),
        record_name=name,
        previous_values={'slug': slug, 'name': name},
        description=f"حذف التقرير المخصص: {name}",
        status='SUCCESS',
        request=request,
    )
    messages.success(request, f"تم حذف التقرير المخصص «{name}».")
    return redirect('reports_settings_list')

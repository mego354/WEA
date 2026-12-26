import csv
from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.db import transaction
from django.db.models import Q, ProtectedError
from django.http import JsonResponse, HttpResponse
from django.core.paginator import Paginator
from .models import (
    Contact, ContactAddress, ContactComment, ContactAttachment,
    ContactTodo, ContactActivity, ContactCommunicationMethod
)
from master_data.models import Area, ContactFieldSetting
from accounts.services import AuditLogService
from datetime import datetime, time
from django.utils import timezone
from treasury.models import VendorAccount
from sales.models import CustomerAccount
from accounts.models import User
from .constants import CUSTOMER_CATEGORIES, COUNTRY_CODES
from master_data.services import SettingsService
from master_data.classification_service import validate_account_type, validate_specialty
from accounts.permissions import (
    require_permission, has_perm_or_admin, render_forbidden_response,
    get_scoped_queryset, can_user_access_object
)


_ARABIC_DIGITS_TRANS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹،', '01234567890123456789.')


def _normalize_decimal_str(raw):
    if raw is None:
        return ''
    return str(raw).translate(_ARABIC_DIGITS_TRANS).strip()


def _parse_coord_pair(post_data):
    """Parse and validate latitude/longitude pair from POST, ignoring empty duplicates."""
    lat_candidates = [_normalize_decimal_str(v) for v in post_data.getlist('latitude') if _normalize_decimal_str(v)]
    lng_candidates = [_normalize_decimal_str(v) for v in post_data.getlist('longitude') if _normalize_decimal_str(v)]
    if not lat_candidates or not lng_candidates:
        return None, None
    try:
        lat_val = Decimal(lat_candidates[-1])
        lng_val = Decimal(lng_candidates[-1])
        if Decimal('-90') <= lat_val <= Decimal('90') and Decimal('-180') <= lng_val <= Decimal('180'):
            return lat_val, lng_val
    except Exception:
        pass
    return None, None


CANONICAL_CONTACT_STATUSES = {
    'customer': 'Customer',
    'lead': 'Lead',
    'inactive': 'Inactive',
}


def _parse_single_address_coords(lat_raw, lng_raw):
    """
    Validate a single address's (latitude, longitude) pair.
    Returns (Decimal|None, Decimal|None, error_message|None).
    Enforces: both present or both absent, numeric, lat in [-90, 90], lng in [-180, 180].
    """
    lat_s = _normalize_decimal_str(lat_raw)
    lng_s = _normalize_decimal_str(lng_raw)
    if not lat_s and not lng_s:
        return None, None, None
    if bool(lat_s) != bool(lng_s):
        return None, None, "يجب إدخال خط العرض وخط الطول معاً أو تركهما فارغين."
    try:
        lat_val = Decimal(lat_s).quantize(Decimal('0.0000001'))
        lng_val = Decimal(lng_s).quantize(Decimal('0.0000001'))
    except Exception:
        return None, None, "إحداثيات GPS غير صالحة (يجب أن تكون قيماً رقمية)."
    if not (Decimal('-90') <= lat_val <= Decimal('90')) or not (Decimal('-180') <= lng_val <= Decimal('180')):
        return None, None, "إحداثيات GPS خارج النطاق الجغرافي المسموح (خط العرض -90..90، خط الطول -180..180)."
    if lat_val == Decimal('0') and lng_val == Decimal('0'):
        return None, None, "إحداثيات GPS غير صالحة (0, 0). يرجى التقاط الموقع الفعلي أو تحديده على الخريطة."
    return lat_val, lng_val, None


def _resolve_is_main_flags(post_data, card_count):
    """Resolve positional boolean list ensuring exactly one address card is main."""
    if card_count <= 0:
        return []
    flags_raw = post_data.getlist('address_is_main_flag[]')
    if len(flags_raw) == card_count:
        flags = [str(v).strip().lower() in ('1', 'true', 'on', 'yes') for v in flags_raw]
    else:
        mains = post_data.getlist('address_is_main[]')
        flags = [
            (idx == 0 and not mains) or (idx < len(mains) and str(mains[idx]).strip().lower() in ('on', 'true', '1', 'yes'))
            for idx in range(card_count)
        ]
    # Enforce exactly one main address
    first_true = next((i for i, f in enumerate(flags) if f), 0)
    return [i == first_true for i in range(card_count)]


def _parse_int_list(get_data, *param_names):
    """Parse unique integer IDs from repeated or comma-separated query parameters."""
    ids = []
    seen = set()
    for name in param_names:
        for raw in get_data.getlist(name):
            for part in str(raw).split(','):
                s = part.strip()
                if s.isdigit():
                    val = int(s)
                    if val not in seen:
                        seen.add(val)
                        ids.append(val)
    return ids


def _apply_contacts_list_filters(request, qs, view_mode='table'):
    """
    Shared filter pipeline for contacts_list and contacts_export.
    Enforces outer request.user scope (already applied on `qs`) plus
    validated creator (`created_by`) and responsible-user (`responsible_user`/`user_id`)
    data-scope intersection via ScopeResolutionService.
    """
    from accounts.scope_service import ScopeResolutionService
    from master_data.filter_utils import (
        get_visible_user_filter_data,
        parse_multi_str,
        resolve_scoped_creator_filter,
        resolve_scoped_responsible_filter,
    )

    selected_relations = [r.lower() for r in parse_multi_str(request.GET, 'relation') if r.lower() in ('customer', 'vendor', 'other')]
    relation = selected_relations[0] if len(selected_relations) == 1 else ('all' if not selected_relations else selected_relations[0])
    raw_statuses = [s.lower() for s in parse_multi_str(request.GET, 'status')]
    status_is_legacy_active = (raw_statuses == ['active'])
    selected_statuses = [s for s in raw_statuses if s in CANONICAL_CONTACT_STATUSES]
    has_invalid_status = bool(raw_statuses and not selected_statuses and not status_is_legacy_active)
    if status_is_legacy_active:
        status = 'active'
    else:
        status = selected_statuses[0] if len(selected_statuses) == 1 else ('all' if not selected_statuses else selected_statuses[0])
    search = request.GET.get('search', '').strip() or request.GET.get('q', '').strip()
    sub_area = request.GET.get('sub_area', '').strip()
    contact_type = request.GET.get('contact_type', 'all').strip()
    selected_categories = parse_multi_str(request.GET, 'category')
    category = selected_categories[0] if len(selected_categories) == 1 else ('all' if not selected_categories else selected_categories[0])
    selected_specialties = parse_multi_str(request.GET, 'specialty')
    specialty = selected_specialties[0] if len(selected_specialties) == 1 else ('all' if not selected_specialties else selected_specialties[0])
    account_types_selected = parse_multi_str(request.GET, 'account_type')
    account_type = account_types_selected[0] if account_types_selected else request.GET.get('account_type', 'all').strip()
    show_inactive = request.GET.get('inactive', 'no').strip()

    governorates = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts')
    scoped_bricks = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts')
    auth_gov_ids = set(governorates.values_list('id', flat=True))
    auth_brick_parent_map = dict(scoped_bricks.values_list('id', 'parent_id'))

    raw_area_ids = _parse_int_list(request.GET, 'area_id', 'area_id[]', 'main_area', 'main_area[]')
    raw_brick_ids = _parse_int_list(request.GET, 'brick_id', 'brick_id[]', 'brick', 'brick[]')
    area_ids = [aid for aid in raw_area_ids if aid in auth_gov_ids]
    brick_ids = [
        bid for bid in raw_brick_ids
        if bid in auth_brick_parent_map and (not area_ids or auth_brick_parent_map[bid] in area_ids)
    ]
    area_id = str(area_ids[0]) if len(area_ids) == 1 else ''
    brick_id = str(brick_ids[0]) if len(brick_ids) == 1 else ''

    if view_mode == 'kanban':
        if 'inactive' in request.GET and show_inactive == 'no':
            qs = qs.exclude(status='inactive')
    else:
        if show_inactive == 'no' and 'inactive' not in selected_statuses:
            qs = qs.exclude(status='inactive')

    if selected_relations:
        rel_q = Q()
        if 'vendor' in selected_relations:
            rel_q |= Q(is_supplier=True)
        if 'customer' in selected_relations:
            rel_q |= Q(is_customer=True)
        if 'other' in selected_relations:
            rel_q |= Q(is_other=True)
        qs = qs.filter(rel_q)

    if has_invalid_status:
        qs = qs.none()
    elif status_is_legacy_active:
        qs = qs.exclude(status='inactive')
    elif selected_statuses:
        qs = qs.filter(status__in=selected_statuses)

    if area_ids:
        qs = qs.filter(
            Q(area_id__in=area_ids) |
            Q(brick__parent_id__in=area_ids) |
            Q(addresses__area_id__in=area_ids) |
            Q(addresses__brick__parent_id__in=area_ids)
        ).distinct()

    if brick_ids:
        qs = qs.filter(
            Q(brick_id__in=brick_ids) |
            Q(addresses__brick_id__in=brick_ids)
        ).distinct()

    if sub_area:
        qs = qs.filter(
            Q(brick__name__icontains=sub_area) |
            Q(addresses__sub_area__icontains=sub_area) |
            Q(addresses__brick__name__icontains=sub_area)
        ).distinct()

    if contact_type and contact_type != 'all':
        qs = qs.filter(contact_type=contact_type)

    if selected_categories:
        cat_q = Q()
        for c_val in selected_categories:
            cat_q |= Q(customer_category__iexact=c_val)
        qs = qs.filter(cat_q)

    if selected_specialties:
        qs = qs.filter(specialty__in=selected_specialties)

    visible_users, visible_map, user_options, can_filter_users = get_visible_user_filter_data(
        request.user, 'contacts', include_role_label=True
    )
    from master_data.filter_utils import get_visible_responsible_user_filter_data
    _, resp_visible_map, responsible_options, can_filter_responsible = get_visible_responsible_user_filter_data(
        request.user, 'contacts', include_role_label=True
    )

    qs, selected_creator_ids, selected_creator_items, creator_chips = resolve_scoped_creator_filter(
        request,
        qs,
        'contacts',
        param_names=('created_by',),
        field_name='created_by_id',
        chip_label='المنشئ',
        visible_users_map=visible_map,
        user_options=user_options,
    )

    resp_chip_param = 'responsible_user' if request.GET.getlist('responsible_user') else ('user_id' if request.GET.getlist('user_id') else 'responsible_user')
    qs, _, selected_responsible_ids, selected_responsible_items, responsible_chips = resolve_scoped_responsible_filter(
        request,
        qs,
        'contacts',
        'contact',
        param_names=('responsible_user', 'user_id'),
        chip_label='المسؤول',
        chip_param=resp_chip_param,
        visible_users_map=resp_visible_map,
        user_options=responsible_options,
    )

    if account_types_selected:
        qs = qs.filter(account_type__in=account_types_selected)
    elif account_type and account_type != 'all':
        qs = qs.filter(account_type=account_type)

    is_gold_filter = (request.GET.get('is_gold') or '').strip().lower()
    if is_gold_filter in ('yes', '1', 'true', 'gold'):
        is_gold_filter = 'yes'
        qs = qs.filter(is_gold=True)
    elif is_gold_filter in ('no', '0', 'false', 'non_gold'):
        is_gold_filter = 'no'
        qs = qs.filter(is_gold=False)
    else:
        is_gold_filter = ''

    if search:
        from master_data.search_utils import filter_by_arabic_search
        qs = filter_by_arabic_search(
            qs,
            search,
            ['name', 'contact_person'],
            raw_fields=['serial_num', 'mobile', 'phone', 'tax_card', 'tax_id', 'code'],
        ).distinct()

    active_filters = []
    if search:
        active_filters.append({'label': 'بحث', 'value': search, 'param': 'search'})
    if selected_relations:
        rel_labels = {'vendor': 'مورد', 'customer': 'عميل', 'other': 'أخرى'}
        for rel_v in selected_relations:
            active_filters.append({'label': 'العلاقة', 'value': rel_labels.get(rel_v, rel_v), 'param': 'relation', 'remove_value': rel_v})
    if selected_statuses:
        for st_v in selected_statuses:
            active_filters.append({'label': 'الحالة', 'value': CANONICAL_CONTACT_STATUSES.get(st_v, st_v), 'param': 'status', 'remove_value': st_v})
    if contact_type and contact_type != 'all':
        ct_labels = {'organization': 'مؤسسة', 'person': 'شخص'}
        active_filters.append({'label': 'النوع', 'value': ct_labels.get(contact_type, contact_type), 'param': 'contact_type'})
    if area_ids:
        for area_obj in Area.objects.filter(pk__in=area_ids).order_by('name'):
            active_filters.append({'label': 'المحافظة/المنطقة', 'value': area_obj.name, 'param': 'area_id', 'remove_value': str(area_obj.id)})
    if brick_ids:
        for brick_obj in Area.objects.filter(pk__in=brick_ids).order_by('name'):
            active_filters.append({'label': 'الخط الجغرافي / Brick', 'value': brick_obj.name, 'param': 'brick_id', 'remove_value': str(brick_obj.id)})
    if sub_area:
        active_filters.append({'label': 'المنطقة الفرعية', 'value': sub_area, 'param': 'sub_area'})
    if selected_categories:
        for cat_v in selected_categories:
            active_filters.append({'label': 'تصنيف العميل', 'value': cat_v, 'param': 'category', 'remove_value': cat_v})
    if selected_specialties:
        for sp_v in selected_specialties:
            active_filters.append({'label': 'التخصص', 'value': sp_v, 'param': 'specialty', 'remove_value': sp_v})
    if account_types_selected:
        for at in account_types_selected:
            active_filters.append({'label': 'نوع الحساب', 'value': at, 'param': 'account_type', 'remove_value': at})
    elif account_type and account_type != 'all':
        active_filters.append({'label': 'نوع الحساب', 'value': account_type, 'param': 'account_type'})
    if is_gold_filter == 'yes':
        active_filters.append({'label': 'التصنيف الذهبي', 'value': 'Gold فقط', 'param': 'is_gold'})
    elif is_gold_filter == 'no':
        active_filters.append({'label': 'التصنيف الذهبي', 'value': 'غير Gold', 'param': 'is_gold'})
    active_filters.extend(creator_chips)
    active_filters.extend(responsible_chips)

    return qs, {
        'relation': relation,
        'selected_relations': selected_relations,
        'status': status,
        'selected_statuses': selected_statuses,
        'search': search,
        'sub_area': sub_area,
        'contact_type': contact_type,
        'category': category,
        'selected_categories': selected_categories,
        'specialty': specialty,
        'selected_specialties': selected_specialties,
        'account_types_selected': account_types_selected,
        'account_type': account_type,
        'is_gold': is_gold_filter,
        'show_inactive': show_inactive,
        'governorates': governorates,
        'scoped_bricks': scoped_bricks,
        'area_ids': area_ids,
        'brick_ids': brick_ids,
        'area_id': area_id,
        'brick_id': brick_id,
        'visible_users': visible_users,
        'user_options': user_options,
        'responsible_options': responsible_options,
        'can_filter_users': can_filter_users,
        'can_filter_responsible': can_filter_responsible,
        'selected_creator_ids': selected_creator_ids,
        'selected_creator_items': selected_creator_items,
        'selected_responsible_ids': selected_responsible_ids,
        'selected_responsible_items': selected_responsible_items,
        'active_filters': active_filters,
    }


@require_permission('contacts:contacts/list')
def contacts_list(request):
    view_mode = request.GET.get('view', 'table').strip().lower()
    if view_mode not in ['table', 'cards', 'kanban']:
        view_mode = 'table'

    qs = Contact.objects.select_related('area', 'brick', 'created_by').prefetch_related('addresses__area', 'addresses__brick').all()
    qs = get_scoped_queryset(qs, request.user, 'contact')
    qs, f_state = _apply_contacts_list_filters(request, qs, view_mode=view_mode)

    relation = f_state['relation']
    status = f_state['status']
    search = f_state['search']
    sub_area = f_state['sub_area']
    contact_type = f_state['contact_type']
    category = f_state['category']
    specialty = f_state['specialty']
    account_types_selected = f_state['account_types_selected']
    account_type = f_state['account_type']
    show_inactive = f_state['show_inactive']
    governorates = f_state['governorates']
    scoped_bricks = f_state['scoped_bricks']
    area_ids = f_state['area_ids']
    brick_ids = f_state['brick_ids']
    area_id = f_state['area_id']
    brick_id = f_state['brick_id']
    active_filters = f_state['active_filters']

    from master_data.pagination_utils import paginate_queryset

    # Preserve existing filters across view switching (table / cards / kanban)
    get_params = request.GET.copy()
    if 'view' in get_params:
        del get_params['view']
    if 'page' in get_params:
        del get_params['page']
    filter_querystring = get_params.urlencode()

    # Define standard Kanban pipeline stages (strictly canonical Customer / Lead / Inactive)
    kanban_columns = [
        {
            'id': 'lead',
            'title': 'Lead',
            'subtitle': 'Lead',
            'icon': 'person_search',
            'border_color': 'border-amber-200',
            'badge_bg': 'bg-amber-100 text-amber-800',
            'count_bg': 'bg-amber-500 text-white',
            'col_bg': 'bg-amber-50/40',
        },
        {
            'id': 'customer',
            'title': 'Customer',
            'subtitle': 'Customer',
            'icon': 'verified',
            'border_color': 'border-teal-200',
            'badge_bg': 'bg-brand-100 text-brand-800',
            'count_bg': 'bg-brand-500 text-white',
            'col_bg': 'bg-teal-50/40',
        },
        {
            'id': 'inactive',
            'title': 'Inactive',
            'subtitle': 'Inactive',
            'icon': 'cancel',
            'border_color': 'border-slate-200',
            'badge_bg': 'bg-slate-200 text-slate-700',
            'count_bg': 'bg-slate-500 text-white',
            'col_bg': 'bg-slate-50/60',
        },
    ]

    kanban_data = {col['id']: [] for col in kanban_columns}
    if view_mode == 'kanban':
        kanban_qs = qs.prefetch_related('addresses__area')[:250]
        for c in kanban_qs:
            if c.status == 'inactive':
                stage = 'inactive'
            elif c.status == 'lead':
                stage = 'lead'
            else:
                stage = 'customer'
            kanban_data[stage].append(c)

    kanban_counts = {col_id: len(items) for col_id, items in kanban_data.items()}

    # Pagination: safe server-side pagination (default 25)
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25)

    # Batch O(1) brick-based responsible representative display for current page
    from contacts.responsibility_service import resolve_responsible_map_for_contacts
    page_contacts = list(page_obj.object_list)
    page_responsible_map = resolve_responsible_map_for_contacts(
        page_contacts, viewer=request.user, module='contacts', empty_value='—'
    )
    for c_obj in page_contacts:
        c_obj.responsible_display = page_responsible_map.get(c_obj.id, '—')

    if area_ids:
        available_bricks = scoped_bricks.filter(parent_id__in=area_ids)
    else:
        available_bricks = scoped_bricks

    selected_main_areas_chips = (
        list(Area.objects.filter(id__in=area_ids).values('id', 'name', 'code').order_by('name'))
        if area_ids else []
    )
    selected_bricks_chips = (
        [
            {
                'id': b.id,
                'name': b.name,
                'code': b.code or '',
                'parent_id': b.parent_id,
                'parent_name': b.parent.name if b.parent else '',
            }
            for b in Area.objects.filter(id__in=brick_ids).select_related('parent').order_by('name')
        ]
        if brick_ids else []
    )

    # Dedicated real scoped statistics cards - strictly respecting active filters (Requirement F)
    # Evaluated on full filtered queryset (qs) before pagination slicing
    filtered_contacts_count = qs.count()
    filtered_customers_count = qs.filter(is_customer=True).count()
    filtered_suppliers_count = qs.filter(is_supplier=True).count()
    filtered_leads_count = qs.filter(status='lead').count()
    stats = {
        'total_contacts': filtered_contacts_count,
        'total_customers': filtered_customers_count,
        'total_leads': filtered_leads_count,
        'total_suppliers': filtered_suppliers_count,
        'total': filtered_contacts_count,
        'customers': filtered_customers_count,
        'leads': filtered_leads_count,
        'suppliers': filtered_suppliers_count,
    }
    context = {
        'contacts': page_contacts,
        'page_obj': page_obj,
        'paginator': paginator,
        'total_count': paginator.count,
        'stats': stats,
        'active_filters_count': len(active_filters),
        'active_filters': active_filters,
        'current_relation': relation,
        'selected_relations': f_state['selected_relations'],
        'current_status': status,
        'selected_statuses': f_state['selected_statuses'],
        'search_query': search,
        'current_area_id': area_id,
        'current_sub_area': sub_area,
        'current_brick_id': brick_id,
        'selected_main_areas_chips': selected_main_areas_chips,
        'selected_bricks_chips': selected_bricks_chips,
        'bricks': available_bricks,
        'current_contact_type': contact_type,
        'current_category': category,
        'selected_categories': f_state['selected_categories'],
        'current_specialty': specialty,
        'selected_specialties': f_state['selected_specialties'],
        'status_filter_choices': [('customer', 'Customer'), ('lead', 'Lead'), ('inactive', 'Inactive')],
        'relation_filter_choices': [('customer', 'عميل'), ('vendor', 'مورد'), ('other', 'أخرى')],
        'current_account_type': account_type,
        'selected_account_types': account_types_selected,
        'current_is_gold': f_state['is_gold'],
        'can_manage_gold': has_perm_or_admin(request.user, 'contacts:contacts/manage_gold'),
        'current_show_inactive': show_inactive,
        'view_mode': view_mode,
        'filter_querystring': filter_querystring,
        'kanban_columns': kanban_columns,
        'kanban_data': kanban_data,
        'kanban_counts': kanban_counts,
        'governorates': governorates,
        'customer_categories': CUSTOMER_CATEGORIES,
        'specialties': SettingsService.get_specialty_names(request=request),
        'account_types': SettingsService.get_account_type_names(request=request),
        'users_list': f_state['visible_users'],
        'user_options': f_state['user_options'],
        'responsible_options': f_state['responsible_options'],
        'can_filter_users': f_state['can_filter_users'],
        'can_filter_responsible': f_state['can_filter_responsible'],
        'selected_creator_ids': f_state['selected_creator_ids'],
        'selected_creator_items': f_state['selected_creator_items'],
        'selected_responsible_ids': f_state['selected_responsible_ids'],
        'selected_responsible_items': f_state['selected_responsible_items'],
        'current_user_id': f_state['selected_responsible_ids'][0] if len(f_state['selected_responsible_ids']) == 1 else '',
    }
    return render(request, 'contacts/contacts_list.html', context)


@require_permission('contacts:contacts/view')
def contact_detail(request, pk):
    from django.core.exceptions import ObjectDoesNotExist
    from django.db.models import Prefetch
    from contacts.detail_service import (
        get_active_custom_fields,
        get_contact_agreements_page,
        get_contact_detail_permissions,
        get_contact_kpis,
        get_contact_planned_visits,
        get_contact_purchases_bundle,
        get_contact_sales_bundle,
        get_contact_visits_page,
        get_scoped_branches_and_parent,
    )
    from contacts.timeline_service import build_contact_timeline

    base_qs = (
        Contact.objects.select_related(
            'area', 'brick', 'created_by', 'created_by__role',
            'parent_org', 'customer_account', 'vendor_account',
        )
        .prefetch_related(
            Prefetch(
                'addresses',
                queryset=ContactAddress.objects.select_related(
                    'area', 'area__parent', 'brick', 'brick__parent'
                ).order_by('-is_main', 'id'),
            ),
            Prefetch('assigned_team', queryset=User.objects.select_related('role')),
            'communication_methods',
        )
    )
    scoped_contacts = get_scoped_queryset(base_qs, request.user, 'contact')
    contact = scoped_contacts.filter(pk=pk).first()
    if contact is None:
        if request.user.is_superuser or getattr(request.user, 'is_super_admin', False):
            get_object_or_404(base_qs, pk=pk)
        return render_forbidden_response(
            request,
            message="لا يمكنك عرض جهة الاتصال خارج نطاق منطقتك الجغرافية أو صلاحيتك.",
            perm_codename='contacts:contacts/view',
        )

    perms = get_contact_detail_permissions(request.user, contact)

    ALLOWED_TABS = ['overview', 'visits', 'activities', 'sales', 'purchases', 'attachments', 'todos', 'timeline', 'tasks']
    active_tab = request.GET.get('tab', 'overview').strip().lower()
    if active_tab == 'tasks':
        active_tab = 'todos'
    if active_tab not in ALLOWED_TABS:
        active_tab = 'overview'
    # Enforce tab-level permission gates (fallback to overview if unauthorized)
    if active_tab == 'visits' and not perms['can_see_visits_tab']:
        active_tab = 'overview'
    elif active_tab == 'sales' and not perms['can_see_sales_tab']:
        active_tab = 'overview'
    elif active_tab == 'purchases' and not perms['can_see_purchases_tab']:
        active_tab = 'overview'

    # Reuse prefetched addresses (single pass, single serialization)
    addresses = list(contact.addresses.all())
    addresses_serialized = [
        _serialize_contact_address(a, contact.id, can_delete_address=perms['can_delete_address'])
        for a in addresses
    ]
    communication_methods = list(contact.communication_methods.all())

    # Strictly scoped customer & vendor accounts (zero extra queries via select_related)
    customer_account = None
    vendor_account = None
    try:
        raw_ca = contact.customer_account
    except ObjectDoesNotExist:
        raw_ca = None
    if raw_ca and perms['can_view_customer_accounting'] and can_user_access_object(request.user, raw_ca, 'view'):
        customer_account = raw_ca

    try:
        raw_va = contact.vendor_account
    except ObjectDoesNotExist:
        raw_va = None
    if raw_va and perms['can_view_vendor_accounting'] and can_user_access_object(request.user, raw_va, 'view'):
        vendor_account = raw_va

    # Scoped branches & parent_org check
    branches, can_view_parent_org = get_scoped_branches_and_parent(request.user, contact)

    # Lightweight KPI aggregates (1 indexed query per authorized module)
    open_todos_count = contact.todos.filter(is_completed=False).count()
    kpis = get_contact_kpis(
        request.user,
        contact,
        perms,
        customer_account=customer_account,
        vendor_account=vendor_account,
        open_todos_count=open_todos_count,
    )

    # Tab-aware lazy loading: only load heavy data for the active tab
    comments = []
    attachments = []
    todos = []
    custom_fields = []
    recent_timeline = []
    total_timeline_count = 0
    visits_page = None
    planned_visits = []
    agreements_page = None
    sales_bundle = {'sales_orders_page': None, 'sales_returns_page': None, 'products_purchased': [], 'collections_page': None}
    purchases_bundle = {'purchase_orders_page': None, 'purchase_returns_page': None, 'vendor_payments_page': None}
    timeline_data = None
    governorates = []

    from master_data.filter_utils import parse_multi_str
    v_statuses = parse_multi_str(request.GET, 'v_status')
    v_approvals = parse_multi_str(request.GET, 'v_approval')
    v_outcomes = parse_multi_str(request.GET, 'v_outcome')
    selected_activity_types = [t for t in parse_multi_str(request.GET, 'activity_type') if t != 'all']

    visit_filters = {
        'status': v_statuses[0] if len(v_statuses) == 1 else '',
        'statuses': v_statuses,
        'approval_status': v_approvals[0] if len(v_approvals) == 1 else '',
        'approval_statuses': v_approvals,
        'outcome': v_outcomes[0] if len(v_outcomes) == 1 else '',
        'outcomes': v_outcomes,
        'date_from': request.GET.get('v_date_from', '').strip(),
        'date_to': request.GET.get('v_date_to', '').strip(),
    }

    if active_tab == 'overview':
        comments = list(contact.comments.select_related('author').order_by('-created_at')[:50])
        custom_fields = get_active_custom_fields(contact)
        tl_preview = build_contact_timeline(request.user, contact, page=1, per_page=5)
        recent_timeline = tl_preview['events']
        total_timeline_count = tl_preview['total_count']
        if perms['can_edit_contact']:
            from accounts.scope_service import ScopeResolutionService
            gov_list = list(ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts'))
            gov_by_id = {g.id: g for g in gov_list}
            for a in addresses:
                eff_gov = (a.area.parent if (a.area and a.area.parent_id) else a.area) or (a.brick.parent if (a.brick and a.brick.parent_id) else None)
                if eff_gov and eff_gov.id not in gov_by_id:
                    gov_by_id[eff_gov.id] = eff_gov
            governorates = sorted(gov_by_id.values(), key=lambda g: g.name)
    elif active_tab == 'visits':
        visits_page = get_contact_visits_page(
            request.user,
            contact,
            perms,
            page=request.GET.get('v_page', 1),
            per_page=request.GET.get('v_per_page', 15),
            status=visit_filters['statuses'],
            approval_status=visit_filters['approval_statuses'],
            outcome=visit_filters['outcomes'],
            date_from=visit_filters['date_from'],
            date_to=visit_filters['date_to'],
        )
        planned_visits = get_contact_planned_visits(request.user, contact, perms, limit=10)
    elif active_tab == 'activities':
        agreements_page = get_contact_agreements_page(
            request.user, contact, perms, page=request.GET.get('ag_page', 1), per_page=10
        )
        visits_page = get_contact_visits_page(
            request.user, contact, perms, page=request.GET.get('v_page', 1), per_page=10
        )
    elif active_tab == 'sales':
        sales_bundle = get_contact_sales_bundle(
            request.user,
            contact,
            perms,
            orders_page=request.GET.get('so_page', 1),
            returns_page=request.GET.get('sr_page', 1),
            collections_page=request.GET.get('col_page', 1),
            per_page=10,
        )
    elif active_tab == 'purchases':
        purchases_bundle = get_contact_purchases_bundle(
            request.user,
            contact,
            perms,
            orders_page=request.GET.get('po_page', 1),
            returns_page=request.GET.get('pr_page', 1),
            payments_page=request.GET.get('vp_page', 1),
            per_page=10,
        )
    elif active_tab == 'attachments':
        attachments = list(contact.attachments.select_related('uploaded_by').order_by('-created_at'))
    elif active_tab == 'todos':
        todos = list(contact.todos.select_related('created_by').order_by('is_completed', 'due_date', '-created_at'))
    elif active_tab == 'timeline':
        timeline_data = build_contact_timeline(
            request.user,
            contact,
            q=request.GET.get('q', ''),
            activity_type=selected_activity_types or 'all',
            date_from=request.GET.get('date_from', ''),
            date_to=request.GET.get('date_to', ''),
            page=request.GET.get('page', 1),
            per_page=15,
        )

    context = {
        'contact': contact,
        **perms,
        'active_tab': active_tab,
        'selected_activity_types': selected_activity_types,
        'addresses': addresses,
        'addresses_serialized': addresses_serialized,
        'communication_methods': communication_methods,
        'comments': comments,
        'attachments': attachments,
        'todos': todos,
        'custom_fields': custom_fields,
        'recent_timeline': recent_timeline,
        'total_timeline_count': total_timeline_count,
        'timeline_data': timeline_data,
        'kpis': kpis,
        'visits_page': visits_page,
        'visit_filters': visit_filters,
        'planned_visits': planned_visits,
        'agreements_page': agreements_page,
        'sales_orders_page': sales_bundle['sales_orders_page'],
        'sales_returns_page': sales_bundle['sales_returns_page'],
        'products_purchased': sales_bundle['products_purchased'],
        'collections_page': sales_bundle['collections_page'],
        'sales_orders': sales_bundle['sales_orders_page'].object_list if sales_bundle['sales_orders_page'] else [],
        'collections': sales_bundle['collections_page'].object_list if sales_bundle['collections_page'] else [],
        'purchase_orders_page': purchases_bundle['purchase_orders_page'],
        'purchase_returns_page': purchases_bundle['purchase_returns_page'],
        'vendor_payments_page': purchases_bundle['vendor_payments_page'],
        'purchase_orders': purchases_bundle['purchase_orders_page'].object_list if purchases_bundle['purchase_orders_page'] else [],
        'customer_account': customer_account,
        'vendor_account': vendor_account,
        'assigned_team': list(contact.assigned_team.all()),
        'branches': branches,
        'can_view_parent_org': can_view_parent_org,
        'governorates': governorates,
    }
    return render(request, 'contacts/contact_detail.html', context)


def extract_custom_values_from_post(post_data):
    """Extract custom field values based on active ContactFieldSetting specifications."""
    custom_values = {}
    active_settings = ContactFieldSetting.objects.filter(is_active=True)
    for setting in active_settings:
        key = setting.field_key
        field_type = setting.field_type
        input_key = f"custom_{key}"
        if field_type == 'boolean':
            custom_values[key] = input_key in post_data and post_data.get(input_key) in ['on', 'true', '1', True]
        elif field_type == 'multi_choice':
            values = post_data.getlist(f"{input_key}[]") or post_data.getlist(input_key)
            custom_values[key] = values
        elif field_type == 'number':
            val = post_data.get(input_key, '').strip()
            if val:
                try:
                    custom_values[key] = float(val) if '.' in val else int(val)
                except ValueError:
                    custom_values[key] = val
            else:
                custom_values[key] = None
        else:
            custom_values[key] = post_data.get(input_key, '').strip()
    return custom_values


@require_permission('contacts:contacts/create')
def contact_create(request):
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        contact_type = request.POST.get('contact_type', 'organization')
        
        # Business Relations (multi-select / multiple checkboxes)
        relations = request.POST.getlist('relations')
        is_customer = 'عميل' in relations or request.POST.get('is_customer') == 'on'
        is_supplier = 'مورد' in relations or request.POST.get('is_supplier') == 'on'
        is_other = 'أخرى' in relations or request.POST.get('is_other') == 'on'

        if not name:
            messages.error(request, "اسم جهة الاتصال مطلوب.")
            return render_create_form(request, errors={'name': 'هذا الحقل مطلوب'})

        # Conditional customer fields (strictly validated against central lookup registry)
        customer_category = request.POST.get('customer_category', '').strip().upper() if is_customer else ''
        raw_specialty = request.POST.get('specialty', '').strip() if is_customer else ''
        raw_account_type = request.POST.get('account_type', '').strip() if is_customer else ''

        from django.core.exceptions import ValidationError as DjangoValidationError
        cls_errors = {}
        if customer_category and customer_category not in CUSTOMER_CATEGORIES:
            cls_errors['customer_category'] = f"تصنيف العميل ({customer_category}) غير صالح. القيم المسموحة: {', '.join(CUSTOMER_CATEGORIES)}."
        try:
            specialty = validate_specialty(raw_specialty, allow_blank=True, request=request)
        except DjangoValidationError as ve:
            msg = next(iter(ve.message_dict.values()))[0] if hasattr(ve, 'message_dict') else str(ve)
            cls_errors['specialty'] = msg
            specialty = ''
        try:
            account_type = validate_account_type(raw_account_type, allow_blank=True, request=request)
        except DjangoValidationError as ve:
            msg = next(iter(ve.message_dict.values()))[0] if hasattr(ve, 'message_dict') else str(ve)
            cls_errors['account_type'] = msg
            account_type = ''
        if cls_errors:
            for err_msg in cls_errors.values():
                messages.error(request, err_msg)
            return render_create_form(request, errors=cls_errors)

        # Phone numbers
        mobile_code = request.POST.get('mobile_country_code', '+20').strip()
        mobile_num = request.POST.get('mobile_number', '').strip()
        mobile = f"{mobile_code} {mobile_num}".strip() if mobile_num else ''

        phone_code = request.POST.get('phone_country_code', '+20').strip()
        phone_num = request.POST.get('phone_number', '').strip()
        phone = f"{phone_code} {phone_num}".strip() if phone_num else ''

        # Other Info fields
        email = request.POST.get('email', '').strip()
        website = request.POST.get('website', '').strip()
        tax_id = request.POST.get('tax_id', '').strip()
        code = request.POST.get('code', '').strip()
        notes = request.POST.get('notes', '').strip()
        contact_person = request.POST.get('contact_person', '').strip()
        visit_timing = request.POST.get('visit_timing', '').strip()
        job_title = request.POST.get('job_title', '').strip()
        is_kol = request.POST.get('is_kol') in ['نعم', 'true', 'on']
        can_manage_gold = has_perm_or_admin(request.user, 'contacts:contacts/manage_gold')
        is_gold = (request.POST.get('is_gold') in ['نعم', 'true', 'on', '1']) if can_manage_gold else False

        # Financial Details
        credit_limit_raw = request.POST.get('credit_limit', '0.00')
        try:
            credit_limit = Decimal(str(credit_limit_raw or '0.00'))
            if credit_limit < Decimal('0.00'):
                credit_limit = Decimal('0.00')
        except Exception:
            credit_limit = Decimal('0.00')

        credit_period_days_raw = request.POST.get('credit_period_days', 0)
        try:
            credit_period_days = max(0, int(credit_period_days_raw or 0))
        except Exception:
            credit_period_days = 0

        # Coordinates (normalized & validated, ignoring empty clones)
        lat_val, lng_val = _parse_coord_pair(request.POST)

        # Status: Only canonical Customer / Lead / Inactive accepted (defaults to customer when omitted)
        raw_status = (request.POST.get('status') or '').strip()
        status_input = raw_status.lower()
        if raw_status:
            if status_input in CANONICAL_CONTACT_STATUSES:
                status_val = status_input
            else:
                messages.error(request, "حالة جهة الاتصال غير صالحة. الحالات المعتمدة هي: Customer, Lead, Inactive فقط.")
                return render_create_form(request, errors={'status': 'حالة جهة الاتصال غير صالحة'})
        else:
            status_val = 'customer'

        # Area & Brick resolution + strict manage-scope validation (atomic before Contact.objects.create)
        from accounts.scope_service import ScopeResolutionService
        area_id = request.POST.get('area_id') or request.POST.get('area') or ''
        brick_id = request.POST.get('brick_id') or request.POST.get('brick') or ''

        area, brick, _top_sub_name, top_loc_err, _ = _resolve_and_validate_address_location(
            request.user,
            raw_area_id=area_id,
            raw_brick_id=brick_id,
            scope_type='manage',
        )
        if top_loc_err:
            messages.error(request, top_loc_err)
            return render_create_form(request, errors={'area': top_loc_err, 'brick': top_loc_err})

        # Pre-validate all address cards BEFORE creating Contact (atomic, fail-closed, preserves form data)
        address_titles = request.POST.getlist('address_title[]')
        address_areas = request.POST.getlist('address_area[]')
        address_bricks = request.POST.getlist('address_brick[]')
        address_sub_areas = request.POST.getlist('address_sub_area[]')
        address_streets = request.POST.getlist('address_street[]')
        address_lats = request.POST.getlist('address_lat[]')
        address_lngs = request.POST.getlist('address_lng[]')
        is_main_flags = _resolve_is_main_flags(request.POST, len(address_areas))

        parsed_cards = []
        if address_areas:
            for idx, a_id in enumerate(address_areas):
                b_id = address_bricks[idx] if idx < len(address_bricks) else ''
                sub_raw = address_sub_areas[idx] if idx < len(address_sub_areas) else ''
                # Fallback to top-level area/brick ONLY when card itself submitted neither
                eff_area_raw = a_id if (a_id and str(a_id).strip()) else (str(area.id) if area and not b_id and not sub_raw else '')
                eff_brick_raw = b_id if (b_id and str(b_id).strip()) else (str(brick.id) if brick and not a_id and not sub_raw else '')

                card_area, card_brick, sub_name, card_loc_err, _ = _resolve_and_validate_address_location(
                    request.user,
                    raw_area_id=eff_area_raw,
                    raw_brick_id=eff_brick_raw,
                    raw_sub_area=sub_raw,
                    scope_type='manage',
                )
                if card_loc_err:
                    messages.error(request, f"خطأ في موقع العنوان #{idx + 1}: {card_loc_err}")
                    return render_create_form(request, errors={'brick': card_loc_err})

                street = address_streets[idx] if idx < len(address_streets) else ''
                title = address_titles[idx] if idx < len(address_titles) else ''
                is_main = is_main_flags[idx] if idx < len(is_main_flags) else (idx == 0)

                raw_lat = address_lats[idx] if idx < len(address_lats) else ''
                raw_lng = address_lngs[idx] if idx < len(address_lngs) else ''
                addr_lat, addr_lng, coord_err = _parse_single_address_coords(raw_lat, raw_lng)
                if coord_err:
                    messages.error(request, f"خطأ في إحداثيات العنوان #{idx + 1}: {coord_err}")
                    return render_create_form(request, errors={'addresses': coord_err})
                # Legacy fallback ONLY for the main address when per-card coords were not submitted
                if is_main and addr_lat is None and addr_lng is None and lat_val is not None and lng_val is not None:
                    addr_lat, addr_lng = lat_val, lng_val

                if card_area or card_brick or street or title or addr_lat is not None:
                    parsed_cards.append({
                        'title': title or ("العنوان الرئيسي" if is_main else ""),
                        'area': card_area,
                        'brick': card_brick,
                        'sub_area': sub_name,
                        'street_address': street,
                        'latitude': addr_lat,
                        'longitude': addr_lng,
                        'is_main': is_main,
                    })

        custom_values = extract_custom_values_from_post(request.POST)

        with transaction.atomic():
            contact = Contact.objects.create(
                name=name,
                contact_type=contact_type,
                is_customer=is_customer,
                is_supplier=is_supplier,
                is_other=is_other,
                customer_category=customer_category,
                specialty=specialty,
                account_type=account_type,
                mobile=mobile,
                phone=phone,
                email=email,
                website=website,
                area=area,
                brick=brick,
                tax_id=tax_id,
                code=code,
                contact_person=contact_person,
                visit_timing=visit_timing,
                job_title=job_title,
                is_kol=is_kol,
                is_gold=is_gold,
                credit_limit=credit_limit,
                credit_period_days=credit_period_days,
                status=status_val,
                notes=notes,
                custom_values=custom_values,
                created_by=request.user
            )

            main_addr_created = False
            if parsed_cards:
                for card in parsed_cards:
                    ContactAddress.objects.create(
                        contact=contact,
                        title=card['title'],
                        area=card['area'],
                        brick=card['brick'],
                        sub_area=card['sub_area'],
                        street_address=card['street_address'],
                        latitude=card['latitude'],
                        longitude=card['longitude'],
                        is_main=card['is_main'],
                    )
                    if card['is_main']:
                        main_addr_created = True
                        update_fields = []
                        if not contact.brick and card['brick']:
                            contact.brick = card['brick']
                            update_fields.append('brick')
                        if not contact.area and card['area']:
                            contact.area = card['area']
                            update_fields.append('area')
                        if update_fields:
                            contact.save(update_fields=update_fields)
            else:
                street_top = request.POST.get('street_address', '').strip()
                if area or brick or street_top or lat_val is not None:
                    sub_name = request.POST.get('sub_area', '')
                    ContactAddress.objects.create(
                        contact=contact,
                        title=request.POST.get('address_title', 'العنوان الرئيسي'),
                        area=area,
                        brick=brick,
                        sub_area=sub_name or (brick.name if brick else ''),
                        street_address=street_top,
                        latitude=lat_val,
                        longitude=lng_val,
                        is_main=True
                    )
                    main_addr_created = True

        if not main_addr_created and (lat_val is not None or lng_val is not None):
            contact.set_location(lat_val, lng_val)

        if is_supplier:
            VendorAccount.get_or_create_for_supplier(contact)

        # Centralized Audit Log & Activity Creation
        AuditLogService.log(
            action='create',
            module='contacts',
            user=request.user,
            record_id=contact.id,
            record_name=f"{contact.name} (#{contact.serial_num})",
            new_values={
                'name': contact.name,
                'contact_type': contact.contact_type,
                'is_customer': contact.is_customer,
                'is_supplier': contact.is_supplier,
                'is_gold': contact.is_gold,
                'specialty': contact.specialty,
                'account_type': contact.account_type,
                'mobile': contact.mobile,
                'custom_values': custom_values,
            },
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        ContactActivity.objects.create(
            contact=contact,
            activity_type='update',
            title='إنشاء جهة اتصال جديدة',
            notes=f"تم إنشاء جهة الاتصال {contact.name} بنجاح",
            performed_by=request.user
        )

        messages.success(request, f"تم إنشاء جهة الاتصال '{contact.name}' بنجاح (#{contact.serial_num}).")
        return redirect('contact_detail', pk=contact.id)

    return render_create_form(request)


def _build_udf_fields_context(existing_values=None):
    vals = existing_values if isinstance(existing_values, dict) else {}
    fields = []
    for cfg in ContactFieldSetting.objects.filter(is_active=True).order_by('order', 'id'):
        cur = vals.get(cfg.field_key, '' if cfg.field_type != 'multi_choice' else [])
        fields.append({
            'key': cfg.field_key,
            'label': cfg.display_name,
            'field_type': cfg.field_type,
            'is_required': cfg.is_required,
            'choices': list(cfg.choices or []),
            'value': cur,
            'selected_list': list(cur) if isinstance(cur, (list, tuple)) else ([cur] if cur else []),
        })
    return fields


def render_create_form(request, errors=None):
    from accounts.scope_service import ScopeResolutionService
    governorates = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts')
    bricks = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts')

    context = {
        'governorates': governorates,
        'bricks': bricks,
        'customer_categories': CUSTOMER_CATEGORIES,
        'specialties': SettingsService.get_specialty_names(request=request),
        'account_types': SettingsService.get_account_type_names(request=request),
        'country_codes': COUNTRY_CODES,
        'can_manage_gold': has_perm_or_admin(request.user, 'contacts:contacts/manage_gold'),
        'udf_fields': _build_udf_fields_context(),
        'errors': errors or {}
    }
    return render(request, 'contacts/contact_create.html', context)


@require_permission('contacts:contacts/edit')
def contact_edit(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        return render_forbidden_response(request, "لا يمكنك تعديل جهة الاتصال خارج نطاق منطقتك الجغرافية أو اختصاصك.")
    
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        contact_type = request.POST.get('contact_type', 'organization')
        
        relations = request.POST.getlist('relations')
        is_customer = 'عميل' in relations or request.POST.get('is_customer') == 'on'
        is_supplier = 'مورد' in relations or request.POST.get('is_supplier') == 'on'
        is_other = 'أخرى' in relations or request.POST.get('is_other') == 'on'

        if not name:
            messages.error(request, "اسم جهة الاتصال مطلوب.")
            return render_edit_form(request, contact, errors={'name': 'هذا الحقل مطلوب'})

        prev_values = {
            'name': contact.name,
            'contact_type': contact.contact_type,
            'is_customer': contact.is_customer,
            'is_supplier': contact.is_supplier,
            'specialty': contact.specialty,
            'account_type': contact.account_type,
            'mobile': contact.mobile,
            'phone': contact.phone,
            'email': contact.email,
            'is_gold': contact.is_gold,
            'custom_values': dict(contact.custom_values or {}),
        }

        raw_specialty = request.POST.get('specialty', '').strip() if is_customer else ''
        raw_account_type = request.POST.get('account_type', '').strip() if is_customer else ''

        from django.core.exceptions import ValidationError as DjangoValidationError
        cls_errors = {}
        try:
            validated_specialty = validate_specialty(
                raw_specialty,
                allow_blank=True,
                current_value=contact.specialty,
                request=request,
            )
        except DjangoValidationError as ve:
            msg = next(iter(ve.message_dict.values()))[0] if hasattr(ve, 'message_dict') else str(ve)
            cls_errors['specialty'] = msg
            validated_specialty = contact.specialty
        try:
            validated_account_type = validate_account_type(
                raw_account_type,
                allow_blank=True,
                current_value=contact.account_type,
                request=request,
            )
        except DjangoValidationError as ve:
            msg = next(iter(ve.message_dict.values()))[0] if hasattr(ve, 'message_dict') else str(ve)
            cls_errors['account_type'] = msg
            validated_account_type = contact.account_type
        raw_customer_category = request.POST.get('customer_category', '').strip().upper() if is_customer else ''
        if raw_customer_category and raw_customer_category not in CUSTOMER_CATEGORIES:
            cls_errors['customer_category'] = f"تصنيف العميل ({raw_customer_category}) غير صالح. القيم المسموحة: {', '.join(CUSTOMER_CATEGORIES)}."
        if cls_errors:
            for err_msg in cls_errors.values():
                messages.error(request, err_msg)
            return render_edit_form(request, contact, errors=cls_errors)

        contact.name = name
        contact.contact_type = contact_type
        contact.is_customer = is_customer
        contact.is_supplier = is_supplier
        contact.is_other = is_other

        contact.customer_category = raw_customer_category
        contact.specialty = validated_specialty
        contact.account_type = validated_account_type

        mobile_code = request.POST.get('mobile_country_code', '+20').strip()
        mobile_num = request.POST.get('mobile_number', '').strip()
        if mobile_num:
            contact.mobile = f"{mobile_code} {mobile_num}".strip()
        elif 'mobile_number' in request.POST:
            contact.mobile = ''

        phone_code = request.POST.get('phone_country_code', '+20').strip()
        phone_num = request.POST.get('phone_number', '').strip()
        if phone_num:
            contact.phone = f"{phone_code} {phone_num}".strip()
        elif 'phone_number' in request.POST:
            contact.phone = ''

        contact.email = request.POST.get('email', '').strip()
        contact.website = request.POST.get('website', '').strip()
        contact.tax_id = request.POST.get('tax_id', '').strip()
        contact.code = request.POST.get('code', '').strip()
        contact.notes = request.POST.get('notes', '').strip()
        contact.contact_person = request.POST.get('contact_person', '').strip()
        contact.visit_timing = request.POST.get('visit_timing', '').strip()
        contact.job_title = request.POST.get('job_title', '').strip()
        contact.is_kol = request.POST.get('is_kol') in ['نعم', 'true', 'on']
        can_manage_gold = has_perm_or_admin(request.user, 'contacts:contacts/manage_gold')
        prev_is_gold = contact.is_gold
        if can_manage_gold and ('is_gold' in request.POST or 'is_gold_present' in request.POST):
            contact.is_gold = request.POST.get('is_gold') in ['نعم', 'true', 'on', '1']

        # Preserve existing location if not modified or keep valid new coordinates
        old_lat = contact.latitude
        old_lng = contact.longitude
        parsed_lat, parsed_lng = _parse_coord_pair(request.POST)
        if parsed_lat is not None and parsed_lng is not None:
            lat_val, lng_val = parsed_lat, parsed_lng
        else:
            lat_val, lng_val = old_lat, old_lng

        credit_limit = request.POST.get('credit_limit')
        if credit_limit is not None and credit_limit != '':
            try:
                cl = Decimal(str(credit_limit))
                if cl >= Decimal('0.00'):
                    contact.credit_limit = cl
            except Exception:
                pass

        credit_period_days = request.POST.get('credit_period_days')
        if credit_period_days is not None and credit_period_days != '':
            try:
                cp = int(credit_period_days)
                if cp >= 0:
                    contact.credit_period_days = cp
            except Exception:
                pass

        raw_status = (request.POST.get('status') or '').strip()
        status_input = raw_status.lower()
        if raw_status:
            if status_input in CANONICAL_CONTACT_STATUSES:
                contact.status = status_input
            else:
                messages.error(request, "حالة جهة الاتصال غير صالحة. الحالات المعتمدة هي: Customer, Lead, Inactive فقط.")
                return render_edit_form(request, contact, errors={'status': 'حالة جهة الاتصال غير صالحة'})

        if 'parent_org' in request.POST:
            parent_org_id = (request.POST.get('parent_org') or '').strip()
            if parent_org_id.isdigit() and int(parent_org_id) != contact.pk:
                scoped_orgs = get_scoped_queryset(Contact.objects.filter(id=int(parent_org_id)), request.user, 'contact')
                contact.parent_org = scoped_orgs.first() or contact.parent_org
            elif parent_org_id == '':
                contact.parent_org = None

        explicit_area_id = request.POST.get('area_id') or request.POST.get('area')
        explicit_brick_id = request.POST.get('brick_id') or request.POST.get('brick') or request.POST.get('sub_area')
        from accounts.scope_service import ScopeResolutionService
        if explicit_area_id and str(explicit_area_id).isdigit():
            cand_area = Area.objects.filter(id=int(explicit_area_id)).first()
            scoped_gov_ids = set(ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', scope_type='manage').values_list('id', flat=True))
            if cand_area and (cand_area.id in scoped_gov_ids or (contact.area_id and cand_area.id == contact.area_id)):
                contact.area = cand_area
        if explicit_brick_id and str(explicit_brick_id).isdigit():
            cand_brick = Area.objects.filter(id=int(explicit_brick_id)).first()
            scoped_brick_ids = set(ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts', scope_type='manage').values_list('id', flat=True))
            if cand_brick and (cand_brick.id in scoped_brick_ids or (contact.brick_id and cand_brick.id == contact.brick_id)):
                contact.brick = cand_brick
            elif cand_brick:
                messages.error(request, "المنطقة الفرعية المحددة تقع خارج نطاق منطقتك الجغرافية المصرح بها.")
                return render_edit_form(request, contact, errors={'brick': 'منطقة فرعية خارج النطاق الجغرافي'})

        if contact.brick and not contact.area and contact.brick.parent:
            contact.area = contact.brick.parent
        elif contact.area and contact.area.parent:
            if not contact.brick:
                contact.brick = contact.area
            contact.area = contact.area.parent

        # Pre-validate all submitted address cards BEFORE persisting Contact changes
        address_ids = request.POST.getlist('address_id[]')
        address_titles = request.POST.getlist('address_title[]')
        address_areas = request.POST.getlist('address_area[]')
        address_bricks = request.POST.getlist('address_brick[]')
        address_sub_areas = request.POST.getlist('address_sub_area[]')
        address_streets = request.POST.getlist('address_street[]')
        address_lats = request.POST.getlist('address_lat[]')
        address_lngs = request.POST.getlist('address_lng[]')
        is_main_flags = _resolve_is_main_flags(request.POST, len(address_areas))

        existing_addrs_by_id = {a.id: a for a in contact.addresses.all()}
        validated_cards = []
        if address_areas:
            for idx, a_id in enumerate(address_areas):
                raw_addr_id = address_ids[idx].strip() if idx < len(address_ids) else ''
                existing_addr = None
                if raw_addr_id:
                    if not raw_addr_id.isdigit() or int(raw_addr_id) not in existing_addrs_by_id:
                        messages.error(request, "معرف العنوان المحدد غير صالح أو لا ينتمي لجهة الاتصال هذه.")
                        return render_edit_form(request, contact, errors={'addresses': 'معرف عنوان غير صالح'})
                    existing_addr = existing_addrs_by_id[int(raw_addr_id)]

                card_area, card_brick, sub_name, loc_err, _ = _resolve_and_validate_address_location(
                    request.user,
                    raw_area_id=a_id,
                    raw_brick_id=address_bricks[idx] if idx < len(address_bricks) else '',
                    raw_sub_area=address_sub_areas[idx] if idx < len(address_sub_areas) else '',
                    existing_addr=existing_addr,
                    contact=contact,
                    allow_fallback_to_contact=True,
                    scope_type='manage',
                )
                if loc_err:
                    messages.error(request, loc_err)
                    return render_edit_form(request, contact, errors={'brick': loc_err})

                street = address_streets[idx] if idx < len(address_streets) else ''
                title = address_titles[idx] if idx < len(address_titles) else ''
                is_main = is_main_flags[idx] if idx < len(is_main_flags) else (idx == 0)

                has_per_card_gps_fields = idx < len(address_lats) or idx < len(address_lngs)
                if has_per_card_gps_fields:
                    raw_lat = address_lats[idx] if idx < len(address_lats) else ''
                    raw_lng = address_lngs[idx] if idx < len(address_lngs) else ''
                    addr_lat, addr_lng, coord_err = _parse_single_address_coords(raw_lat, raw_lng)
                    if coord_err:
                        messages.error(request, f"خطأ في إحداثيات العنوان #{idx + 1}: {coord_err}")
                        return render_edit_form(request, contact, errors={'addresses': coord_err})
                else:
                    if is_main:
                        addr_lat, addr_lng = lat_val, lng_val
                    elif existing_addr:
                        addr_lat, addr_lng = existing_addr.latitude, existing_addr.longitude
                    else:
                        addr_lat, addr_lng = None, None

                if is_main and addr_lat is None and addr_lng is None and parsed_lat is not None and parsed_lng is not None and not has_per_card_gps_fields:
                    addr_lat, addr_lng = parsed_lat, parsed_lng

                if card_area or card_brick or street or title or addr_lat is not None:
                    validated_cards.append({
                        'existing_addr': existing_addr,
                        'title': title or ("العنوان الرئيسي" if is_main else ""),
                        'area': card_area,
                        'brick': card_brick,
                        'sub_area': sub_name,
                        'street_address': street,
                        'latitude': addr_lat,
                        'longitude': addr_lng,
                        'is_main': is_main,
                    })

        can_delete_address = _can_user_delete_contact_address(request.user, contact)
        omitted_saved_without_perm = False
        omitted_main_protected = False
        main_addr_created = False

        with transaction.atomic():
            if ContactFieldSetting.objects.filter(is_active=True).exists():
                merged_custom = dict(contact.custom_values or {})
                merged_custom.update(extract_custom_values_from_post(request.POST))
                contact.custom_values = merged_custom
            contact.save()

            # Update communication methods only when submitted or when container array exists cleanly
            comm_types = request.POST.getlist('comm_method_type[]')
            comm_values = request.POST.getlist('comm_value[]')
            comm_labels = request.POST.getlist('comm_label[]')
            comm_primaries = request.POST.getlist('comm_is_primary[]')

            if comm_values:
                contact.communication_methods.all().delete()
                for idx, c_val in enumerate(comm_values):
                    c_val = str(c_val).strip()
                    if not c_val:
                        continue
                    c_type = comm_types[idx].strip().lower() if idx < len(comm_types) else 'mobile'
                    c_label = comm_labels[idx].strip() if idx < len(comm_labels) else ''
                    c_prim = (str(idx) in comm_primaries) or ('1' in comm_primaries and idx == 0)
                    ContactCommunicationMethod.objects.create(
                        contact=contact,
                        method_type=c_type,
                        value=c_val,
                        label=c_label,
                        is_primary=bool(c_prim)
                    )

            if address_areas:
                # 2. Apply diff: update kept addresses in place, create new ones,
                #    and enforce delete permission + main-address protection on removed ones.
                kept_ids = set()
                addr_changes_summary = []

                submitted_existing_ids = {
                    card['existing_addr'].id
                    for card in validated_cards
                    if card['existing_addr'] is not None
                }
                removed_ids = [aid for aid in existing_addrs_by_id if aid not in submitted_existing_ids]
                removed_main_ids = [aid for aid in removed_ids if existing_addrs_by_id[aid].is_main]
                removed_non_main_ids = [aid for aid in removed_ids if not existing_addrs_by_id[aid].is_main]

                # Main address can NEVER be deleted through edit omission.
                if removed_main_ids:
                    omitted_main_protected = True
                    main_addr_created = True
                    for card in validated_cards:
                        card['is_main'] = False

                for card in validated_cards:
                    existing_addr = card['existing_addr']
                    if existing_addr:
                        existing_addr.title = card['title']
                        existing_addr.area = card['area']
                        existing_addr.brick = card['brick']
                        existing_addr.sub_area = card['sub_area']
                        existing_addr.street_address = card['street_address']
                        existing_addr.latitude = card['latitude']
                        existing_addr.longitude = card['longitude']
                        existing_addr.is_main = card['is_main']
                        existing_addr.save()
                        kept_ids.add(existing_addr.id)
                        addr_changes_summary.append({
                            'action': 'updated', 'id': existing_addr.id,
                            'lat': str(card['latitude']) if card['latitude'] is not None else None,
                            'lng': str(card['longitude']) if card['longitude'] is not None else None,
                        })
                    else:
                        new_addr = ContactAddress.objects.create(
                            contact=contact,
                            title=card['title'],
                            area=card['area'],
                            brick=card['brick'],
                            sub_area=card['sub_area'],
                            street_address=card['street_address'],
                            latitude=card['latitude'],
                            longitude=card['longitude'],
                            is_main=card['is_main'],
                        )
                        kept_ids.add(new_addr.id)
                        addr_changes_summary.append({
                            'action': 'created', 'id': new_addr.id,
                            'lat': str(card['latitude']) if card['latitude'] is not None else None,
                            'lng': str(card['longitude']) if card['longitude'] is not None else None,
                        })

                    if card['is_main']:
                        main_addr_created = True
                        update_fields = []
                        if not explicit_area_id and card['area'] and contact.area_id != card['area'].id:
                            contact.area = card['area']
                            update_fields.append('area')
                        if not explicit_brick_id:
                            if card['brick'] and contact.brick_id != card['brick'].id:
                                contact.brick = card['brick']
                                update_fields.append('brick')
                            elif card['brick'] is None and card['area'] and contact.area_id == card['area'].id and card['sub_area'] == 'المركز الرئيسي':
                                contact.brick = None
                                update_fields.append('brick')
                        if update_fields:
                            contact.save(update_fields=update_fields)

                if removed_non_main_ids:
                    if can_delete_address:
                        deleted_addrs = [existing_addrs_by_id[aid] for aid in removed_non_main_ids]
                        ContactAddress.objects.filter(contact=contact, id__in=removed_non_main_ids).delete()
                        addr_changes_summary.append({'action': 'deleted', 'ids': removed_non_main_ids})
                        for del_addr in deleted_addrs:
                            AuditLogService.log(
                                action='delete',
                                action_type='CONTACT_ADDRESS_DELETED',
                                module='contacts',
                                user=request.user,
                                record_id=del_addr.id,
                                record_name=f"عنوان: {del_addr.title}",
                                previous_values={
                                    'contact_id': contact.id,
                                    'title': del_addr.title,
                                    'was_main': False,
                                    'source': 'contact_edit',
                                },
                                ip_address=AuditLogService.get_client_ip(request),
                                user_agent=request.META.get('HTTP_USER_AGENT', ''),
                            )
                            ContactActivity.objects.create(
                                contact=contact,
                                activity_type='update',
                                title=f"حذف عنوان: {del_addr.title}",
                                notes="تم حذف العنوان من نموذج تعديل جهة الاتصال",
                                performed_by=request.user,
                            )
                    else:
                        omitted_saved_without_perm = True

                if addr_changes_summary:
                    AuditLogService.log(
                        action='update',
                        action_type='CONTACT_ADDRESSES_UPDATED',
                        module='contacts',
                        user=request.user,
                        record_id=contact.id,
                        record_name=contact.name,
                        new_values={'addresses': addr_changes_summary},
                        ip_address=AuditLogService.get_client_ip(request),
                        user_agent=request.META.get('HTTP_USER_AGENT', ''),
                    )
            elif request.POST.get('street_address') or contact.area or contact.brick or lat_val is not None:
                sub_name = request.POST.get('sub_area', '')
                street = request.POST.get('street_address', '')
                existing_main = contact.addresses.filter(is_main=True).first() or contact.addresses.first()
                if existing_main:
                    existing_main.title = request.POST.get('address_title', existing_main.title or 'العنوان الرئيسي')
                    existing_main.area = contact.area
                    existing_main.brick = contact.brick
                    existing_main.sub_area = sub_name or (contact.brick.name if contact.brick else existing_main.sub_area)
                    if street:
                        existing_main.street_address = street
                    existing_main.latitude = lat_val
                    existing_main.longitude = lng_val
                    existing_main.is_main = True
                    existing_main.save()
                else:
                    ContactAddress.objects.create(
                        contact=contact,
                        title=request.POST.get('address_title', 'العنوان الرئيسي'),
                        area=contact.area,
                        brick=contact.brick,
                        sub_area=sub_name or (contact.brick.name if contact.brick else ''),
                        street_address=street,
                        latitude=lat_val,
                        longitude=lng_val,
                        is_main=True
                    )
                main_addr_created = True

        if omitted_main_protected:
            messages.error(request, "لا يمكن حذف العنوان الرئيسي لجهة الاتصال؛ تم الاحتفاظ به دون حذف.")
        if omitted_saved_without_perm:
            messages.warning(request, "لا تملك صلاحية حذف عناوين جهات الاتصال؛ تم الاحتفاظ بالعناوين المحفوظة دون حذف وحفظ باقي التعديلات.")

        if not main_addr_created and (lat_val is not None or lng_val is not None):
            contact.set_location(lat_val, lng_val)

        if is_supplier:
            VendorAccount.get_or_create_for_supplier(contact)

        new_values = {
            'name': contact.name,
            'contact_type': contact.contact_type,
            'is_customer': contact.is_customer,
            'is_supplier': contact.is_supplier,
            'specialty': contact.specialty,
            'account_type': contact.account_type,
            'mobile': contact.mobile,
            'phone': contact.phone,
            'email': contact.email,
            'is_gold': contact.is_gold,
            'custom_values': dict(contact.custom_values or {}),
        }
        AuditLogService.log(
            action='update',
            module='contacts',
            user=request.user,
            record_id=contact.id,
            record_name=f"{contact.name} (#{contact.serial_num})",
            previous_values=prev_values,
            new_values=new_values,
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        ContactActivity.objects.create(
            contact=contact,
            activity_type='update',
            title='تحديث بيانات جهة الاتصال',
            notes='تم حفظ التعديلات والبيانات المخصصة بنجاح',
            performed_by=request.user
        )
        if prev_is_gold != contact.is_gold:
            gold_label = 'تعيين كعميل ذهبي (Gold)' if contact.is_gold else 'إلغاء تصنيف العميل الذهبي (Gold)'
            AuditLogService.log(
                action='update',
                action_type='CONTACT_GOLD_UPDATED',
                module='contacts',
                user=request.user,
                record_id=contact.id,
                record_name=f"{contact.name} (#{contact.serial_num})",
                description=f"{gold_label}: {contact.name} (#{contact.serial_num})",
                previous_values={'is_gold': prev_is_gold},
                new_values={'is_gold': contact.is_gold},
                request=request,
            )
            ContactActivity.objects.create(
                contact=contact,
                activity_type='update',
                title=gold_label,
                notes=f"تم تغيير تصنيف Gold من {'نعم' if prev_is_gold else 'لا'} إلى {'نعم' if contact.is_gold else 'لا'}",
                performed_by=request.user,
            )

        messages.success(request, f"تم تحديث بيانات جهة الاتصال '{contact.name}' بنجاح.")
        return redirect('contact_detail', pk=contact.id)

    return render_edit_form(request, contact)


def render_edit_form(request, contact, errors=None):
    from accounts.scope_service import ScopeResolutionService
    governorates = list(ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts'))
    bricks = list(ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts'))

    addresses_qs = list(contact.addresses.select_related('area', 'brick', 'brick__parent').all())

    # Guarantee every saved root governorate and brick on the contact/addresses is present in choices
    gov_by_id = {g.id: g for g in governorates}
    brick_by_id = {b.id: b for b in bricks}

    def _ensure_area_and_brick(area_obj, brick_obj):
        if brick_obj:
            if brick_obj.id not in brick_by_id:
                brick_by_id[brick_obj.id] = brick_obj
            if brick_obj.parent and brick_obj.parent_id not in gov_by_id:
                gov_by_id[brick_obj.parent_id] = brick_obj.parent
        if area_obj:
            root_area = area_obj.parent if area_obj.parent else area_obj
            if root_area.id not in gov_by_id:
                gov_by_id[root_area.id] = root_area
            if area_obj.parent and area_obj.id not in brick_by_id:
                brick_by_id[area_obj.id] = area_obj

    _ensure_area_and_brick(contact.area, contact.brick)
    for addr in addresses_qs:
        _ensure_area_and_brick(addr.area, addr.brick)

    governorates = sorted(gov_by_id.values(), key=lambda a: a.name)
    bricks = sorted(brick_by_id.values(), key=lambda a: a.name)

    contact_eff_area_id = (
        contact.area.parent_id if (contact.area and contact.area.parent_id) else
        (contact.area_id or (contact.brick.parent_id if contact.brick else None))
    )
    contact_eff_brick_id = contact.brick_id or (
        contact.area_id if (contact.area and contact.area.parent_id) else None
    )

    address_entries = []
    for addr in addresses_qs:
        eff_area_id = None
        eff_brick_id = None
        if addr.area:
            if addr.area.parent_id:
                eff_area_id = addr.area.parent_id
                eff_brick_id = addr.brick_id or addr.area_id
            else:
                eff_area_id = addr.area_id
        if addr.brick_id:
            eff_brick_id = addr.brick_id
            if not eff_area_id and addr.brick and addr.brick.parent_id:
                eff_area_id = addr.brick.parent_id
        if not eff_area_id and (addr.is_main or contact_eff_area_id):
            eff_area_id = contact_eff_area_id
        if not eff_brick_id and addr.sub_area and eff_area_id:
            matched_brick = next(
                (b for b in bricks if b.parent_id == eff_area_id and b.name.strip().lower() == addr.sub_area.strip().lower()),
                None
            )
            if matched_brick:
                eff_brick_id = matched_brick.id
        if not eff_brick_id and (addr.is_main or not addr.area_id) and contact_eff_brick_id:
            if not eff_area_id or (contact_eff_area_id == eff_area_id):
                eff_brick_id = contact_eff_brick_id

        available_bricks = [b for b in bricks if b.parent_id == eff_area_id] if eff_area_id else []
        address_entries.append({
            'id': addr.id,
            'title': addr.title,
            'street_address': addr.street_address,
            'sub_area': addr.sub_area,
            'is_main': addr.is_main,
            'latitude': addr.latitude,
            'longitude': addr.longitude,
            'has_location': bool(addr.latitude is not None and addr.longitude is not None),
            'effective_area_id': eff_area_id,
            'effective_brick_id': eff_brick_id,
            'available_bricks': available_bricks,
        })

    if not address_entries and (contact_eff_area_id or contact_eff_brick_id or contact.has_saved_location):
        available_bricks = [b for b in bricks if b.parent_id == contact_eff_area_id] if contact_eff_area_id else []
        address_entries.append({
            'id': '',
            'title': 'العنوان الرئيسي',
            'street_address': '',
            'sub_area': contact.brick.name if contact.brick else '',
            'is_main': True,
            'latitude': contact.latitude,
            'longitude': contact.longitude,
            'has_location': contact.has_saved_location,
            'effective_area_id': contact_eff_area_id,
            'effective_brick_id': contact_eff_brick_id,
            'available_bricks': available_bricks,
        })

    # Split mobile & phone into country code & number cleanly
    mobile_parts = contact.mobile.split(' ', 1) if contact.mobile else ['', '']
    mobile_code = mobile_parts[0] if len(mobile_parts) > 1 and mobile_parts[0].startswith('+') else '+20'
    mobile_num = mobile_parts[1] if len(mobile_parts) > 1 and mobile_parts[0].startswith('+') else (contact.mobile or '')

    phone_parts = contact.phone.split(' ', 1) if contact.phone else ['', '']
    phone_code = phone_parts[0] if len(phone_parts) > 1 and phone_parts[0].startswith('+') else '+20'
    phone_num = phone_parts[1] if len(phone_parts) > 1 and phone_parts[0].startswith('+') else (contact.phone or '')

    known_country_codes = {c['code'] for c in COUNTRY_CODES}
    organizations_qs = get_scoped_queryset(
        Contact.objects.filter(contact_type='organization').exclude(pk=contact.pk).order_by('name'),
        request.user,
        'contact'
    )
    organizations = list(organizations_qs[:200])
    if contact.parent_org and all(o.id != contact.parent_org_id for o in organizations):
        organizations.insert(0, contact.parent_org)

    context = {
        'contact': contact,
        'addresses': addresses_qs,
        'address_entries': address_entries,
        'governorates': governorates,
        'bricks': bricks,
        'communication_methods': contact.communication_methods.all(),
        'statuses': Contact.STATUS_CHOICES,
        'organizations': organizations,
        'customer_categories': CUSTOMER_CATEGORIES,
        'specialties': SettingsService.get_specialty_names(request=request),
        'account_types': SettingsService.get_account_type_names(request=request),
        'country_codes': COUNTRY_CODES,
        'mobile_code': mobile_code,
        'mobile_num': mobile_num,
        'mobile_code_known': mobile_code in known_country_codes,
        'phone_code': phone_code,
        'phone_num': phone_num,
        'phone_code_known': phone_code in known_country_codes,
        'can_manage_gold': has_perm_or_admin(request.user, 'contacts:contacts/manage_gold'),
        'can_delete_address': _can_user_delete_contact_address(request.user, contact),
        'udf_fields': _build_udf_fields_context(contact.custom_values),
        'errors': errors or {}
    }
    return render(request, 'contacts/contact_edit.html', context)


@require_permission('contacts:contacts/delete')
def contact_delete(request, pk):
    from django.core.exceptions import ValidationError as DjangoValidationError
    from contacts.services import delete_contact_safely
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'delete'):
        return render_forbidden_response(request, "لا يمكنك حذف جهة الاتصال خارج نطاق منطقتك الجغرافية أو اختصاصك.")

    if request.method == 'POST':
        try:
            deleted = delete_contact_safely(contact, user=request.user, request=request)
        except (ProtectedError, DjangoValidationError) as exc:
            err_msg = ' '.join(exc.messages) if hasattr(exc, 'messages') else f"لا يمكن حذف جهة الاتصال '{contact.name}' (#{contact.serial_num}) لوجود حركات مالية أو زيارات أو طلبات مرتبطة بها."
            messages.error(request, err_msg)
            return redirect('contact_detail', pk=pk)

        messages.success(request, f"تم مسح جهة الاتصال '{deleted['name']}' (#{deleted['serial_num']}) بنجاح.")
        return redirect('contacts_list')
    return redirect('contact_detail', pk=pk)


@require_permission('contacts:contacts/edit')
def contact_update_status(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    is_ajax = (
        request.headers.get('x-requested-with') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('accept', '')
    )
    if not can_user_access_object(request.user, contact, 'edit'):
        if is_ajax:
            return JsonResponse({'status': 'error', 'message': 'لا تملك صلاحية تعديل حالة جهة الاتصال هذه ضمن نطاقك الجغرافي.'}, status=403)
        return render_forbidden_response(request, "لا يمكنك تعديل حالة جهة الاتصال.")

    if request.method == 'POST':
        old_status = contact.status
        new_status = (request.POST.get('status') or '').strip().lower()
        if new_status in CANONICAL_CONTACT_STATUSES:
            contact.status = new_status
            if new_status in ['lead', 'customer'] and not contact.is_customer and not contact.is_supplier:
                contact.is_customer = True
            contact.save()

            old_label = CANONICAL_CONTACT_STATUSES.get(old_status, old_status)
            new_label = CANONICAL_CONTACT_STATUSES.get(contact.status, contact.status_label)

            AuditLogService.log(
                action='update',
                module='contacts',
                user=request.user,
                record_id=contact.id,
                record_name=f"{contact.name} (#{contact.serial_num})",
                previous_values={'status': old_status},
                new_values={'status': contact.status},
                ip_address=AuditLogService.get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', ''),
            )
            ContactActivity.objects.create(
                contact=contact,
                activity_type='update',
                title=f"تغيير الحالة إلى {new_label}",
                notes=f"تم تعديل حالة جهة الاتصال من {old_label} إلى {new_label}",
                performed_by=request.user
            )

            messages.success(request, f"تم تغيير حالة جهة الاتصال إلى {new_label}.")
            if is_ajax:
                return JsonResponse({
                    'status': 'ok',
                    'new_status': contact.status_label,
                    'new_status_ar': new_label,
                    'stage': contact.status,
                    'status_label': contact.status_label,
                    'contact_id': contact.id,
                })
        else:
            if is_ajax:
                return JsonResponse({'status': 'error', 'message': 'حالة جهة الاتصال المطلوبة غير صالحة.'}, status=400)
            messages.error(request, "تعذر تغيير الحالة: القيمة المرسلة غير صالحة.")
    return redirect('contact_detail', pk=pk)


@require_permission('contacts:contacts/manage_gold')
def contact_toggle_gold(request, pk):
    """
    Toggle or explicitly set `Contact.is_gold` classification.
    POST-only, gated by `contacts:contacts/manage_gold` + contact manage DataScope.
    """
    is_ajax = (
        request.headers.get('x-requested-with') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('accept', '')
    )
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'MethodNotAllowed', 'message': 'يجب استخدام طلب POST.'}, status=405)

    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        if is_ajax:
            return JsonResponse({'success': False, 'message': 'غير مصرح لك بتعديل تصنيف Gold لجهة اتصال خارج نطاقك.'}, status=403)
        return render_forbidden_response(request, "غير مصرح لك بتعديل تصنيف Gold لجهة اتصال خارج نطاقك.")

    prev_is_gold = bool(contact.is_gold)
    raw_val = request.POST.get('is_gold')
    if raw_val is not None and str(raw_val).strip() != '':
        new_is_gold = str(raw_val).strip().lower() in ('1', 'true', 'yes', 'on', 'نعم')
    else:
        new_is_gold = not prev_is_gold

    if new_is_gold != prev_is_gold:
        contact.is_gold = new_is_gold
        contact.save(update_fields=['is_gold', 'updated_at'])

        gold_label = 'تعيين كحساب ذهبي (Gold)' if new_is_gold else 'إلغاء تصنيف الحساب الذهبي (Gold)'
        AuditLogService.log(
            action='update',
            action_type='CONTACT_GOLD_UPDATED',
            module='contacts',
            user=request.user,
            record_id=contact.id,
            record_name=f"{contact.name} (#{contact.serial_num})",
            description=f"{gold_label}: {contact.name} (#{contact.serial_num})",
            previous_values={'is_gold': prev_is_gold},
            new_values={'is_gold': new_is_gold},
            request=request,
        )
        ContactActivity.objects.create(
            contact=contact,
            activity_type='update',
            title=gold_label,
            notes=f"تم تغيير تصنيف Gold من {'نعم' if prev_is_gold else 'لا'} إلى {'نعم' if new_is_gold else 'لا'}",
            performed_by=request.user,
        )

    msg = f"تم تعيين '{contact.name}' كحساب ذهبي (Gold) بنجاح." if contact.is_gold else f"تم إلغاء تصنيف Gold عن '{contact.name}'."
    if is_ajax:
        return JsonResponse({
            'success': True,
            'contact_id': contact.id,
            'is_gold': bool(contact.is_gold),
            'message': msg,
        })
    messages.success(request, msg)
    from master_data.url_utils import safe_redirect_url
    next_url = (request.POST.get('next') or request.META.get('HTTP_REFERER') or '').strip()
    return redirect(safe_redirect_url(request, next_url, 'contact_detail', {'pk': contact.pk}))


@require_permission('contacts:contacts/edit')
def contact_add_comment(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        return render_forbidden_response(request, "لا يمكنك إضافة تعليق لهذه الجهة.")

    if request.method == 'POST':
        text = request.POST.get('comment', '').strip()
        if text:
            comment = ContactComment.objects.create(
                contact=contact,
                author=request.user,
                text=text
            )
            AuditLogService.log(
                action='create',
                module='contacts',
                user=request.user,
                record_id=comment.id,
                record_name=f"تعليق على {contact.name}",
                new_values={'contact_id': contact.id, 'text': text},
                ip_address=AuditLogService.get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', ''),
            )
            ContactActivity.objects.create(
                contact=contact,
                activity_type='call',
                title="إضافة تعليق جديد",
                notes=text[:200],
                performed_by=request.user
            )
            messages.success(request, "تمت إضافة التعليق بنجاح.")
        else:
            messages.warning(request, "لا يمكن إضافة تعليق فارغ.")
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")


@require_permission('contacts:contacts/edit')
def contact_create_todo(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        return render_forbidden_response(request, "لا يمكنك إضافة مهمة لهذه الجهة.")

    if request.method == 'POST':
        title = request.POST.get('title', '').strip()
        raw_due_date = request.POST.get('due_date', '').strip()
        due_date_val = None
        if raw_due_date:
            try:
                due_date_val = datetime.strptime(raw_due_date, '%Y-%m-%d').date()
            except ValueError:
                due_date_val = None
        if title:
            todo = ContactTodo.objects.create(
                contact=contact,
                title=title,
                due_date=due_date_val,
                created_by=request.user
            )
            AuditLogService.log(
                action='create',
                module='contacts',
                user=request.user,
                record_id=todo.id,
                record_name=f"مهمة: {title}",
                new_values={
                    'contact_id': contact.id,
                    'title': title,
                    'due_date': str(due_date_val) if due_date_val else None,
                    'is_completed': False,
                },
                ip_address=AuditLogService.get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', ''),
            )
            ContactActivity.objects.create(
                contact=contact,
                activity_type='todo',
                title=f"إضافة مهمة: {title}",
                notes="تمت إضافة مهمة جديدة لجهة الاتصال",
                performed_by=request.user
            )
            messages.success(request, "تمت إضافة المهمة بنجاح.")
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('accept', ''):
                return JsonResponse({
                    'status': 'ok',
                    'todo': {
                        'id': todo.id,
                        'title': todo.title,
                        'is_completed': todo.is_completed,
                        'due_date': todo.due_date.strftime('%d/%m/%Y') if todo.due_date else '',
                        'created_by': request.user.name if request.user else '',
                        'created_at': todo.created_at.strftime('%d/%m/%Y'),
                    }
                })
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=todos")


@require_POST
@require_permission('contacts:contacts/edit')
def contact_toggle_todo(request, pk, todo_id):
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        return render_forbidden_response(request, "لا يمكنك تعديل مهام هذه الجهة.")

    todo = get_object_or_404(ContactTodo, pk=todo_id, contact=contact)
    old_status = todo.is_completed
    todo.is_completed = not todo.is_completed
    todo.save()

    AuditLogService.log(
        action='update',
        module='contacts',
        user=request.user,
        record_id=todo.id,
        record_name=f"مهمة: {todo.title}",
        previous_values={'is_completed': old_status},
        new_values={'is_completed': todo.is_completed},
        ip_address=AuditLogService.get_client_ip(request),
        user_agent=request.META.get('HTTP_USER_AGENT', ''),
    )
    ContactActivity.objects.create(
        contact=contact,
        activity_type='todo',
        title=f"{'إكمال' if todo.is_completed else 'إعادة فتح'} مهمة: {todo.title}",
        notes="تم تحديث حالة إنجاز المهمة",
        performed_by=request.user
    )

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('accept', ''):
        return JsonResponse({'status': 'ok', 'is_completed': todo.is_completed, 'todo_id': todo.id})
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=todos")


@require_permission('contacts:contacts/edit')
def contact_delete_todo(request, pk, todo_id):
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        return render_forbidden_response(request, "لا يمكنك حذف مهام هذه الجهة.")

    todo = get_object_or_404(ContactTodo, pk=todo_id, contact=contact)
    if request.method == 'POST':
        title = todo.title
        todo_id_val = todo.id
        todo.delete()

        AuditLogService.log(
            action='delete',
            module='contacts',
            user=request.user,
            record_id=todo_id_val,
            record_name=f"مهمة: {title}",
            previous_values={'contact_id': contact.id, 'title': title},
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        ContactActivity.objects.create(
            contact=contact,
            activity_type='todo',
            title=f"حذف مهمة: {title}",
            notes="تم حذف المهمة نهائياً",
            performed_by=request.user
        )
        messages.success(request, "تم حذف المهمة بنجاح.")
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('accept', ''):
            return JsonResponse({'status': 'ok', 'todo_id': todo_id_val})

    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=todos")


@require_permission('contacts:contacts/view')
def contact_timeline_events(request, pk):
    from contacts.timeline_service import build_contact_timeline

    scoped_contacts = get_scoped_queryset(Contact.objects.all(), request.user, 'contact')
    contact = scoped_contacts.filter(pk=pk).first()
    if contact is None or not can_user_access_object(request.user, contact, 'view'):
        return JsonResponse({'error': 'Unauthorized'}, status=403)

    from master_data.filter_utils import parse_multi_str
    act_types = [t for t in parse_multi_str(request.GET, 'activity_type') if t != 'all']
    payload = build_contact_timeline(
        request.user,
        contact,
        q=request.GET.get('q', ''),
        activity_type=act_types or 'all',
        actor=request.GET.get('actor', ''),
        date_from=request.GET.get('date_from', ''),
        date_to=request.GET.get('date_to', ''),
        page=request.GET.get('page', 1),
        per_page=request.GET.get('per_page', 10),
    )
    return JsonResponse(payload)


@require_permission('contacts:contacts/view')
def contact_visits_api(request, pk):
    """AJAX paginated Visits endpoint for Contact Detail (strictly permission & DataScope gated)."""
    from contacts.detail_service import get_contact_detail_permissions, get_contact_visits_page

    scoped_contacts = get_scoped_queryset(Contact.objects.all(), request.user, 'contact')
    contact = scoped_contacts.filter(pk=pk).first()
    if contact is None or not can_user_access_object(request.user, contact, 'view'):
        return JsonResponse({'error': 'Unauthorized'}, status=403)

    perms = get_contact_detail_permissions(request.user, contact)
    if not perms['can_view_visits_list']:
        return JsonResponse({'error': 'Forbidden'}, status=403)

    from master_data.filter_utils import parse_multi_str
    page_obj = get_contact_visits_page(
        request.user,
        contact,
        perms,
        page=request.GET.get('page', 1),
        per_page=request.GET.get('per_page', 15),
        status=parse_multi_str(request.GET, 'status', 'v_status'),
        approval_status=parse_multi_str(request.GET, 'approval_status', 'v_approval'),
        outcome=parse_multi_str(request.GET, 'outcome', 'v_outcome'),
        date_from=request.GET.get('date_from', '').strip(),
        date_to=request.GET.get('date_to', '').strip(),
    )

    rows = []
    for v in page_obj.object_list:
        rows.append({
            'id': v.pk,
            'serial_num': v.serial_num,
            'date': v.date.strftime('%Y-%m-%d') if v.date else '',
            'date_display': v.date.strftime('%d/%m/%Y') if v.date else '—',
            'time': v.display_time,
            'duration': v.duration_formatted or '',
            'notes': v.display_notes,
            'qa_list': getattr(v, 'qa_display_list', []),
            'outcome': v.display_outcome,
            'outcome_eligibility': v.outcome_eligibility,
            'status': v.status,
            'status_label': v.status_display_ar,
            'approval_status': v.approval_status,
            'approval_label': v.approval_display_ar,
            'owner': v.owner.name if v.owner else '—',
            'template': v.template.display_name_ar if v.template else 'زيارة',
            'is_planned': bool(v.is_planned),
            'detail_url': v.detail_url,
        })

    return JsonResponse({
        'visits': rows,
        'page': page_obj.number,
        'total_pages': page_obj.paginator.num_pages,
        'total_count': page_obj.paginator.count,
        'has_next': page_obj.has_next(),
        'has_previous': page_obj.has_previous(),
    })


@require_permission('contacts:contacts/edit')
def contact_upload_attachment(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        return render_forbidden_response(request, "لا يمكنك رفع ملفات لهذه الجهة.")

    if request.method == 'POST' and request.FILES.get('file'):
        from django.core.exceptions import ValidationError
        from master_data.media_service import prepare_validated_content_file, record_r2_operation
        from master_data.storage import R2StorageError

        uploaded_file = request.FILES['file']
        try:
            content_file, safe_name, _mime, byte_size = prepare_validated_content_file(uploaded_file)
            attachment = ContactAttachment.objects.create(
                contact=contact,
                file=content_file,
                filename=safe_name,
                uploaded_by=request.user,
            )
            record_r2_operation(bytes_delta=byte_size, objects_delta=1, class_a_ops=1)
        except ValidationError as e:
            msg = e.messages[0] if getattr(e, 'messages', None) else str(e)
            messages.error(request, msg)
            return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=attachments")
        except R2StorageError:
            messages.error(request, "خدمة التخزين السحابي (Cloudflare R2) غير متاحة مؤقتاً. لم يتم حفظ الملف؛ يرجى إعادة المحاولة.")
            return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=attachments")
        AuditLogService.log(
            action='create',
            module='contacts',
            user=request.user,
            record_id=attachment.id,
            record_name=f"مرفق: {attachment.filename}",
            new_values={'contact_id': contact.id, 'filename': attachment.filename},
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        ContactActivity.objects.create(
            contact=contact,
            activity_type='update',
            title=f"رفع مرفق: {attachment.filename}",
            notes="تم إرفاق ملف جديد بجهة الاتصال",
            performed_by=request.user
        )
        messages.success(request, f"تم رفع الملف '{uploaded_file.name}' بنجاح.")
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=attachments")


def _serve_contact_attachment(request, attachment_id, *, as_download=False):
    from urllib.parse import quote
    from django.conf import settings as django_settings
    from django.core.files.storage import default_storage
    from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect
    from master_data.media_service import record_r2_operation
    from master_data.storage import R2StorageError

    att = get_object_or_404(ContactAttachment.objects.select_related('contact'), pk=attachment_id)
    if not has_perm_or_admin(request.user, ['contacts:contacts/view', 'contacts:contacts/list']):
        return render_forbidden_response(request, "ليس لديك صلاحية عرض مرفقات جهات الاتصال.", perm_codename='contacts:contacts/view')
    if not can_user_access_object(request.user, att.contact, 'view'):
        return render_forbidden_response(request, "لا يمكنك الوصول إلى مرفقات هذه الجهة خارج نطاق صلاحياتك.")

    key = att.file.name if att.file else ''
    try:
        if not key or not default_storage.exists(key):
            raise Http404("الملف غير موجود في التخزين.")
    except R2StorageError:
        return HttpResponse("خدمة التخزين السحابي غير متاحة مؤقتاً، يرجى المحاولة لاحقاً.", status=503, content_type='text/plain; charset=utf-8')

    record_r2_operation(class_b_ops=1)
    if getattr(django_settings, 'R2_ENABLED', False):
        try:
            signed_url = default_storage.url(
                key,
                force_presigned=True,
                download_filename=att.filename if as_download else None,
            )
            return HttpResponseRedirect(signed_url)
        except R2StorageError:
            return HttpResponse("تعذر توليد رابط التحميل المؤقت حالياً.", status=503, content_type='text/plain; charset=utf-8')

    f = default_storage.open(key, 'rb')
    resp = FileResponse(f)
    disp = 'attachment' if as_download else 'inline'
    safe_name = (att.filename or 'attachment').replace('"', '').replace('\r', '').replace('\n', '')
    resp['Content-Disposition'] = f'{disp}; filename="{safe_name}"; filename*=UTF-8\'\'{quote(safe_name)}'
    resp['X-Content-Type-Options'] = 'nosniff'
    return resp


@login_required
def contact_attachment_view(request, attachment_id):
    return _serve_contact_attachment(request, attachment_id, as_download=False)


@login_required
def contact_attachment_download(request, attachment_id):
    return _serve_contact_attachment(request, attachment_id, as_download=True)


def _resolve_and_validate_address_location(
    user,
    raw_area_id='',
    raw_brick_id='',
    raw_sub_area='',
    *,
    existing_addr=None,
    contact=None,
    allow_fallback_to_contact=False,
    scope_type='manage',
):
    """
    Canonical server-side Area / Brick validator shared by Contact Create, Contact Edit,
    Contact Detail Add Address, and Contact Detail Edit Address.

    Enforces:
    - Scoped Governorate & Brick choices (`ScopeResolutionService` with `scope_type`).
    - Uniform validation errors that NEVER disclose whether an out-of-scope or
      non-existent Area/Brick ID exists.
    - Strict parent-child consistency (`brick.parent_id == area.id`).
    - Preserves already-saved Area/Brick on an existing address when edited by an
      authorized user keeping the existing assignment.

    Returns `(area, brick, sub_area_text, error_message, http_status)`.
    """
    from accounts.scope_service import ScopeResolutionService

    area_str = str(raw_area_id or '').strip()
    brick_str = str(raw_brick_id or '').strip()
    sub_str = str(raw_sub_area or '').strip()

    # In contact_create / contact_edit, `<select name="address_sub_area[]">` submits brick IDs when bricks exist
    if not brick_str and sub_str.isdigit():
        brick_str = sub_str
        sub_str = ''

    allowed_govs_qs = ScopeResolutionService.get_scoped_choices(user, 'governorates', 'contacts', scope_type=scope_type)
    allowed_bricks_qs = ScopeResolutionService.get_scoped_choices(user, 'bricks', 'contacts', scope_type=scope_type)

    existing_area_ids = set()
    existing_brick_ids = set()
    if existing_addr is not None:
        if existing_addr.area_id:
            existing_area_ids.add(existing_addr.area_id)
        if existing_addr.brick_id:
            existing_brick_ids.add(existing_addr.brick_id)
            if existing_addr.brick and existing_addr.brick.parent_id:
                existing_area_ids.add(existing_addr.brick.parent_id)
    if contact is not None:
        if contact.area_id:
            existing_area_ids.add(contact.area_id)
        if contact.brick_id:
            existing_brick_ids.add(contact.brick_id)
            if contact.brick and contact.brick.parent_id:
                existing_area_ids.add(contact.brick.parent_id)

    area = None
    brick = None

    if area_str:
        if not area_str.isdigit():
            return None, None, '', "المحافظة المختارة غير صالحة أو خارج نطاق صلاحياتك.", 400
        aid = int(area_str)
        area = allowed_govs_qs.filter(id=aid).first()
        if not area and aid in existing_area_ids:
            area = Area.objects.filter(id=aid, parent__isnull=True).first()
        if not area:
            # Allow a scoped brick passed in area field only if brick_str was not separately provided
            direct_brick = allowed_bricks_qs.filter(id=aid).select_related('parent').first()
            if direct_brick and direct_brick.parent_id and not brick_str:
                brick = direct_brick
                area = direct_brick.parent
                sub_str = direct_brick.name
            else:
                return None, None, '', "المحافظة المختارة غير صالحة أو خارج نطاق صلاحياتك.", 400

    if brick_str:
        if not brick_str.isdigit():
            return None, None, '', "المنطقة الفرعية المحددة غير صالحة أو خارج نطاق صلاحياتك.", 400
        bid = int(brick_str)
        brick = allowed_bricks_qs.filter(id=bid).select_related('parent').first()
        if not brick and bid in existing_brick_ids:
            brick = Area.objects.filter(id=bid, parent__isnull=False).select_related('parent').first()
        if not brick:
            return None, None, '', "المنطقة الفرعية المحددة غير صالحة أو خارج نطاق صلاحياتك.", 400
        if area and brick.parent_id != area.id:
            return None, None, '', "المنطقة الفرعية المحددة لا تنتمي إلى المحافظة المختارة.", 400
        if not area and brick.parent_id:
            area = brick.parent
        sub_str = brick.name
    elif sub_str and (area or (contact and contact.area)):
        parent_for_lookup = area or contact.area
        matched = allowed_bricks_qs.filter(parent=parent_for_lookup, name__iexact=sub_str).select_related('parent').first()
        if matched:
            brick = matched
            if not area and matched.parent_id:
                area = matched.parent
            sub_str = matched.name

    if allow_fallback_to_contact and not area and not brick and contact is not None:
        area = contact.area
        brick = contact.brick

    if brick and not area and brick.parent:
        area = brick.parent
    elif area and area.parent:
        if not brick:
            brick = area
        area = area.parent

    if brick:
        sub_str = brick.name

    return area, brick, sub_str, None, 200


def _can_user_delete_contact_address(user, contact):
    """Canonical permission + object-level DataScope check for deleting a ContactAddress."""
    return (
        has_perm_or_admin(user, 'contacts:contacts/delete_address')
        and can_user_access_object(user, contact, 'delete')
    )


def _serialize_contact_address(addr, contact_id, can_delete_address=False):
    """Consistent JSON representation of a ContactAddress for detail-page rendering & APIs."""
    from django.urls import reverse

    area_obj = addr.area
    brick_obj = addr.brick
    if area_obj and area_obj.parent_id:
        if not brick_obj:
            brick_obj = area_obj
        area_obj = area_obj.parent
    elif not area_obj and brick_obj and brick_obj.parent_id:
        area_obj = brick_obj.parent

    area_name = area_obj.name if area_obj else ''
    brick_name = brick_obj.name if brick_obj else ''
    sub_display = brick_name or (addr.sub_area or '').strip()
    loc_parts = [p for p in (area_name, sub_display) if p]

    has_loc = addr.latitude is not None and addr.longitude is not None
    allow_delete = bool(can_delete_address and not addr.is_main)
    full_text_parts = [p for p in (area_name, sub_display, (addr.street_address or '').strip()) if p]
    return {
        'id': addr.id,
        'title': addr.title or 'العنوان',
        'raw_title': addr.title or '',
        'area_id': area_obj.id if area_obj else None,
        'area_name': area_name,
        'brick_id': brick_obj.id if brick_obj else None,
        'brick_name': brick_name,
        'sub_area': addr.sub_area or '',
        'location_display': ' | '.join(loc_parts),
        'full_text': ' - '.join(full_text_parts),
        'street_address': addr.street_address or '',
        'is_main': bool(addr.is_main),
        'can_delete': allow_delete,
        'latitude': float(addr.latitude) if has_loc else None,
        'longitude': float(addr.longitude) if has_loc else None,
        'latitude_raw': str(addr.latitude) if has_loc else '',
        'longitude_raw': str(addr.longitude) if has_loc else '',
        'latitude_str': f"{addr.latitude:.5f}" if has_loc else '',
        'longitude_str': f"{addr.longitude:.5f}" if has_loc else '',
        'has_location': has_loc,
        'edit_url': reverse('contact_edit_address', args=[contact_id, addr.id]),
        'delete_url': reverse('contact_delete_address', args=[contact_id, addr.id]) if allow_delete else '',
    }


def _sync_contact_location_from_main_address(contact, addr):
    """Sync Contact.area / Contact.brick when a main address supplies them and contact is missing them."""
    if not addr.is_main:
        return
    update_fields = []
    if addr.area_id and not contact.area_id:
        contact.area_id = addr.area_id
        update_fields.append('area')
    if addr.brick_id and not contact.brick_id:
        contact.brick_id = addr.brick_id
        update_fields.append('brick')
    if update_fields:
        contact.save(update_fields=update_fields)


@require_POST
@require_permission(['contacts:contacts/add_address', 'contacts:contacts/edit'])
def contact_add_address(request, pk):
    scoped_contacts = get_scoped_queryset(Contact.objects.all(), request.user, 'contact')
    contact = get_object_or_404(scoped_contacts, pk=pk)
    is_ajax = (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('Accept', '')
    )
    if not can_user_access_object(request.user, contact, 'edit'):
        if is_ajax:
            return JsonResponse({'success': False, 'message': 'لا يمكنك إضافة عنوان لهذه الجهة.', 'error': 'لا يمكنك إضافة عنوان لهذه الجهة.'}, status=403)
        return render_forbidden_response(request, "لا يمكنك إضافة عنوان لهذه الجهة.", perm_codename='contacts:contacts/add_address')

    title = request.POST.get('title', '').strip()
    raw_area_id = request.POST.get('area_id') or request.POST.get('area') or request.POST.get('address_area') or ''
    raw_brick_id = request.POST.get('brick_id') or request.POST.get('brick') or ''
    raw_sub_area = request.POST.get('sub_area') or request.POST.get('address_sub_area') or ''
    street = request.POST.get('street_address', '').strip()
    is_main_raw = str(request.POST.get('is_main', '')).strip().lower()
    is_main = is_main_raw in ('on', '1', 'true', 'yes')

    addr_lat, addr_lng, coord_err = _parse_single_address_coords(
        request.POST.get('latitude', ''),
        request.POST.get('longitude', ''),
    )
    if coord_err:
        if is_ajax:
            return JsonResponse({'success': False, 'message': coord_err, 'error': coord_err}, status=400)
        messages.error(request, coord_err)
        return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

    area, brick, sub_area, loc_err, loc_status = _resolve_and_validate_address_location(
        request.user,
        raw_area_id=raw_area_id,
        raw_brick_id=raw_brick_id,
        raw_sub_area=raw_sub_area,
        contact=contact,
    )
    if loc_err:
        if is_ajax:
            return JsonResponse({'success': False, 'message': loc_err, 'error': loc_err}, status=loc_status)
        messages.error(request, loc_err)
        return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

    if not (area or brick or street or title or addr_lat is not None):
        err = "يرجى إدخال بيانات العنوان (العنوان التفصيلي أو المحافظة أو الموقع الجغرافي) على الأقل."
        if is_ajax:
            return JsonResponse({'success': False, 'message': err, 'error': err}, status=400)
        messages.error(request, err)
        return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

    with transaction.atomic():
        contact = Contact.objects.select_for_update().get(pk=contact.pk)
        if not contact.addresses.exists():
            is_main = True
        elif is_main:
            contact.addresses.update(is_main=False)
        addr = ContactAddress.objects.create(
            contact=contact,
            title=title or ("العنوان الرئيسي" if is_main else ""),
            area=area,
            brick=brick,
            sub_area=sub_area,
            street_address=street,
            latitude=addr_lat,
            longitude=addr_lng,
            is_main=is_main,
        )
        _sync_contact_location_from_main_address(contact, addr)
        AuditLogService.log(
            action='create',
            module='contacts',
            user=request.user,
            record_id=addr.id,
            record_name=f"عنوان: {addr.title or 'عنوان جديد'}",
            new_values={
                'contact_id': contact.id, 'title': addr.title,
                'area_id': area.id if area else None,
                'brick_id': brick.id if brick else None,
                'sub_area': sub_area,
                'is_main': is_main,
                'latitude': str(addr_lat) if addr_lat is not None else None,
                'longitude': str(addr_lng) if addr_lng is not None else None,
            },
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        ContactActivity.objects.create(
            contact=contact,
            activity_type='update',
            title=f"إضافة عنوان: {addr.title or 'عنوان جديد'}",
            notes=f"{area.name if area else ''} - {sub_area} - {street}",
            performed_by=request.user,
        )

    if is_ajax:
        can_del_addr = _can_user_delete_contact_address(request.user, contact)
        all_addrs = [
            _serialize_contact_address(a, contact.id, can_delete_address=can_del_addr)
            for a in contact.addresses.select_related('area', 'area__parent', 'brick', 'brick__parent').order_by('-is_main', 'id')
        ]
        return JsonResponse({
            'success': True,
            'message': 'تمت إضافة العنوان بنجاح.',
            'address_id': addr.id,
            'address': _serialize_contact_address(addr, contact.id, can_delete_address=can_del_addr),
            'addresses': all_addrs,
            'addresses_count': len(all_addrs),
            'can_delete_address': can_del_addr,
        })
    messages.success(request, "تمت إضافة العنوان بنجاح.")
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")


@require_POST
@require_permission('contacts:contacts/edit')
def contact_edit_address(request, pk, address_id):
    scoped_contacts = get_scoped_queryset(Contact.objects.all(), request.user, 'contact')
    contact = get_object_or_404(scoped_contacts, pk=pk)
    is_ajax = (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('Accept', '')
    )
    if not can_user_access_object(request.user, contact, 'edit'):
        if is_ajax:
            return JsonResponse({'success': False, 'message': 'لا يمكنك تعديل عنوان لهذه الجهة.', 'error': 'لا يمكنك تعديل عنوان لهذه الجهة.'}, status=403)
        return render_forbidden_response(request, "لا يمكنك تعديل عنوان لهذه الجهة.", perm_codename='contacts:contacts/edit')

    addr = get_object_or_404(
        ContactAddress.objects.select_related('area', 'area__parent', 'brick', 'brick__parent'),
        pk=address_id,
        contact=contact,
    )

    title = request.POST.get('title', '').strip()
    raw_area_id = request.POST.get('area_id') or request.POST.get('area') or request.POST.get('address_area') or ''
    raw_brick_id = request.POST.get('brick_id') or request.POST.get('brick') or ''
    raw_sub_area = request.POST.get('sub_area') or request.POST.get('address_sub_area') or ''
    street = request.POST.get('street_address', '').strip()
    is_main_raw = str(request.POST.get('is_main', '')).strip().lower()
    is_main = is_main_raw in ('on', '1', 'true', 'yes')

    addr_lat, addr_lng, coord_err = _parse_single_address_coords(
        request.POST.get('latitude', ''),
        request.POST.get('longitude', ''),
    )
    if coord_err:
        if is_ajax:
            return JsonResponse({'success': False, 'message': coord_err, 'error': coord_err}, status=400)
        messages.error(request, coord_err)
        return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

    area, brick, sub_area, loc_err, loc_status = _resolve_and_validate_address_location(
        request.user,
        raw_area_id=raw_area_id,
        raw_brick_id=raw_brick_id,
        raw_sub_area=raw_sub_area,
        existing_addr=addr,
        contact=contact,
    )
    if loc_err:
        if is_ajax:
            return JsonResponse({'success': False, 'message': loc_err, 'error': loc_err}, status=loc_status)
        messages.error(request, loc_err)
        return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

    if not (area or brick or street or title or addr_lat is not None):
        err = "يرجى إدخال بيانات العنوان (العنوان التفصيلي أو المحافظة أو الموقع الجغرافي) على الأقل."
        if is_ajax:
            return JsonResponse({'success': False, 'message': err, 'error': err}, status=400)
        messages.error(request, err)
        return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

    prev_vals = {
        'title': addr.title,
        'area_id': addr.area_id,
        'brick_id': addr.brick_id,
        'sub_area': addr.sub_area,
        'street_address': addr.street_address,
        'is_main': addr.is_main,
    }

    with transaction.atomic():
        if is_main:
            contact.addresses.exclude(pk=addr.pk).update(is_main=False)
        elif addr.is_main and not contact.addresses.exclude(pk=addr.pk).filter(is_main=True).exists():
            # Keep at least one main address if this is the only address
            if not contact.addresses.exclude(pk=addr.pk).exists():
                is_main = True

        addr.title = title or ("العنوان الرئيسي" if is_main else "")
        addr.area = area
        addr.brick = brick
        addr.sub_area = sub_area
        addr.street_address = street
        addr.latitude = addr_lat
        addr.longitude = addr_lng
        addr.is_main = is_main
        addr.save()
        _sync_contact_location_from_main_address(contact, addr)

        AuditLogService.log(
            action='update',
            module='contacts',
            user=request.user,
            record_id=addr.id,
            record_name=f"تعديل عنوان: {addr.title or 'عنوان'}",
            previous_values=prev_vals,
            new_values={
                'contact_id': contact.id, 'title': addr.title,
                'area_id': area.id if area else None,
                'brick_id': brick.id if brick else None,
                'sub_area': sub_area,
                'is_main': is_main,
                'latitude': str(addr_lat) if addr_lat is not None else None,
                'longitude': str(addr_lng) if addr_lng is not None else None,
            },
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        ContactActivity.objects.create(
            contact=contact,
            activity_type='update',
            title=f"تعديل عنوان: {addr.title or 'عنوان'}",
            notes=f"{area.name if area else ''} - {sub_area} - {street}",
            performed_by=request.user,
        )

    if is_ajax:
        can_del_addr = _can_user_delete_contact_address(request.user, contact)
        all_addrs = [
            _serialize_contact_address(a, contact.id, can_delete_address=can_del_addr)
            for a in contact.addresses.select_related('area', 'area__parent', 'brick', 'brick__parent').order_by('-is_main', 'id')
        ]
        return JsonResponse({
            'success': True,
            'message': 'تم تحديث العنوان بنجاح.',
            'address_id': addr.id,
            'address': _serialize_contact_address(addr, contact.id, can_delete_address=can_del_addr),
            'addresses': all_addrs,
            'addresses_count': len(all_addrs),
            'can_delete_address': can_del_addr,
        })
    messages.success(request, "تم تحديث العنوان بنجاح.")
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")


@require_POST
@require_permission('contacts:contacts/delete_address')
def contact_delete_address(request, pk, address_id):
    scoped_contacts = get_scoped_queryset(Contact.objects.all(), request.user, 'contact')
    contact = get_object_or_404(scoped_contacts, pk=pk)
    if not can_user_access_object(request.user, contact, 'delete'):
        return render_forbidden_response(
            request,
            "لا يمكنك حذف عنوان لهذه الجهة.",
            perm_codename='contacts:contacts/delete_address',
        )

    address = get_object_or_404(ContactAddress, pk=address_id, contact=contact)
    if address.is_main:
        messages.error(
            request,
            "لا يمكن حذف العنوان الرئيسي لجهة الاتصال. يرجى تعيين عنوان آخر كعنوان رئيسي أولاً.",
        )
        return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

    title = address.title
    addr_id = address.id
    with transaction.atomic():
        address.delete()
        AuditLogService.log(
            action='delete',
            action_type='CONTACT_ADDRESS_DELETED',
            module='contacts',
            user=request.user,
            record_id=addr_id,
            record_name=f"عنوان: {title}",
            previous_values={'contact_id': contact.id, 'title': title, 'was_main': False},
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        ContactActivity.objects.create(
            contact=contact,
            activity_type='update',
            title=f"حذف عنوان: {title}",
            notes="تم حذف العنوان من جهة الاتصال",
            performed_by=request.user
        )
    messages.success(request, "تم حذف العنوان بنجاح.")
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")


@require_permission('contacts:contacts/edit')
def contact_add_communication_method(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        return render_forbidden_response(request, "لا يمكنك إضافة وسيلة اتصال لهذه الجهة.")

    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('accept', '')

    if request.method == 'POST':
        method_type = request.POST.get('method_type', 'mobile').strip().lower()
        value = request.POST.get('value', '').strip()
        label = request.POST.get('label', '').strip()
        is_primary = request.POST.get('is_primary') in ['on', '1', 'true', True]

        if not value:
            msg = "قيمة وسيلة الاتصال مطلوبة (الرقم أو البريد أو الرابط)."
            if is_ajax:
                return JsonResponse({'success': False, 'message': msg}, status=400)
            messages.error(request, msg)
            return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

        # Duplicate check
        if ContactCommunicationMethod.objects.filter(contact=contact, method_type=method_type, value=value).exists():
            msg = "وسيلة الاتصال هذه مسجلة بالفعل لجهة الاتصال هذه."
            if is_ajax:
                return JsonResponse({'success': False, 'message': msg}, status=400)
            messages.warning(request, msg)
            return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

        method = ContactCommunicationMethod.objects.create(
            contact=contact,
            method_type=method_type,
            value=value,
            label=label,
            is_primary=is_primary
        )

        AuditLogService.log(
            action='create',
            module='contacts',
            user=request.user,
            record_id=method.id,
            record_name=f"وسيلة اتصال: {method.get_method_type_display()} - {value}",
            new_values={'contact_id': contact.id, 'method_type': method_type, 'value': value, 'is_primary': is_primary},
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        ContactActivity.objects.create(
            contact=contact,
            activity_type='update',
            title=f"إضافة وسيلة اتصال: {method.get_method_type_display()}",
            notes=f"{value} ({label or 'بدون مسمى'})",
            performed_by=request.user
        )
        msg = "تمت إضافة وسيلة الاتصال بنجاح."
        if is_ajax:
            return JsonResponse({
                'success': True,
                'message': msg,
                'method': {
                    'id': method.id,
                    'method_type': method.method_type,
                    'type_display': method.get_method_type_display(),
                    'value': method.value,
                    'label': method.label,
                    'is_primary': method.is_primary,
                }
            })
        messages.success(request, msg)
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")


@require_permission('contacts:contacts/edit')
def contact_edit_communication_method(request, pk, method_id):
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        return render_forbidden_response(request, "لا يمكنك تعديل وسيلة اتصال لهذه الجهة.")

    method = get_object_or_404(ContactCommunicationMethod, pk=method_id, contact=contact)
    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('accept', '')

    if request.method == 'POST':
        method_type = request.POST.get('method_type', method.method_type).strip().lower()
        value = request.POST.get('value', '').strip()
        label = request.POST.get('label', '').strip()
        is_primary = request.POST.get('is_primary') in ['on', '1', 'true', True]

        if not value:
            msg = "قيمة وسيلة الاتصال مطلوبة."
            if is_ajax:
                return JsonResponse({'success': False, 'message': msg}, status=400)
            messages.error(request, msg)
            return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

        # Duplicate check excluding self
        if ContactCommunicationMethod.objects.filter(contact=contact, method_type=method_type, value=value).exclude(pk=method.pk).exists():
            msg = "وسيلة اتصال أخرى مسجلة بنفس القيمة والنوع."
            if is_ajax:
                return JsonResponse({'success': False, 'message': msg}, status=400)
            messages.warning(request, msg)
            return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")

        prev_val = {'method_type': method.method_type, 'value': method.value, 'label': method.label, 'is_primary': method.is_primary}

        method.method_type = method_type
        method.value = value
        method.label = label
        method.is_primary = is_primary
        method.save()

        AuditLogService.log(
            action='update',
            module='contacts',
            user=request.user,
            record_id=method.id,
            record_name=f"تعديل وسيلة اتصال: {method.get_method_type_display()} - {value}",
            previous_values=prev_val,
            new_values={'method_type': method_type, 'value': value, 'label': label, 'is_primary': is_primary},
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        msg = "تم تعديل وسيلة الاتصال بنجاح."
        if is_ajax:
            return JsonResponse({
                'success': True,
                'message': msg,
                'method': {
                    'id': method.id,
                    'method_type': method.method_type,
                    'type_display': method.get_method_type_display(),
                    'value': method.value,
                    'label': method.label,
                    'is_primary': method.is_primary,
                }
            })
        messages.success(request, msg)
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")


@require_permission('contacts:contacts/edit')
def contact_delete_communication_method(request, pk, method_id):
    contact = get_object_or_404(Contact, pk=pk)
    if not can_user_access_object(request.user, contact, 'edit'):
        return render_forbidden_response(request, "لا يمكنك حذف وسيلة اتصال لهذه الجهة.")

    method = get_object_or_404(ContactCommunicationMethod, pk=method_id, contact=contact)
    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('accept', '')

    if request.method == 'POST':
        m_id = method.id
        m_display = str(method)
        method.delete()

        AuditLogService.log(
            action='delete',
            module='contacts',
            user=request.user,
            record_id=m_id,
            record_name=f"حذف وسيلة اتصال: {m_display}",
            previous_values={'contact_id': contact.id, 'display': m_display},
            ip_address=AuditLogService.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        msg = "تم حذف وسيلة الاتصال بنجاح."
        if is_ajax:
            return JsonResponse({'success': True, 'message': msg})
        messages.success(request, msg)
    return redirect(f"{redirect('contact_detail', pk=pk).url}?tab=overview")


from master_data.excel_utils import (
    export_to_excel_response,
    generate_excel_template_response,
    ExcelImportParser,
    parse_decimal_safe,
    parse_boolean_safe,
)
from sales.models import CustomerAccount
from django.db import transaction


@require_permission('contacts:contacts/export')
def contacts_export(request):
    from contacts.responsibility_service import resolve_responsible_map_for_contacts

    qs = Contact.objects.select_related('area', 'brick', 'created_by').prefetch_related('addresses__area', 'addresses__brick').all()
    qs = get_scoped_queryset(qs, request.user, 'contact')
    qs, _ = _apply_contacts_list_filters(request, qs, view_mode='table')

    contacts_rows = list(qs)
    responsible_map = resolve_responsible_map_for_contacts(
        contacts_rows, viewer=request.user, module='contacts', empty_value=''
    )

    columns = [
        {'header': 'رقم المسلسل', 'key': lambda c: f"#{c.serial_num}", 'width': 14, 'align': 'center'},
        {'header': 'الاسم', 'key': 'name', 'width': 35, 'align': 'right'},
        {'header': 'نوع الحساب', 'key': lambda c: c.get_contact_type_display(), 'width': 16, 'align': 'center'},
        {'header': 'علاقة العمل', 'key': lambda c: c.relation_display, 'width': 16, 'align': 'center'},
        {'header': 'حالة العميل', 'key': lambda c: c.status_label, 'width': 14, 'align': 'center'},
        {'header': 'المنطقة', 'key': lambda c: c.area.name if c.area else '', 'width': 22, 'align': 'right'},
        {'header': 'مسؤول', 'key': lambda c: responsible_map.get(c.id, ''), 'width': 24, 'align': 'right'},
        {'header': 'العنوان الرئيسي', 'key': lambda c: c.main_address.street_address if c.main_address else '', 'width': 35, 'align': 'right'},
        {'header': 'الموبايل', 'key': lambda c: c.mobile or '', 'width': 18, 'align': 'center'},
        {'header': 'الهاتف', 'key': lambda c: c.phone or '', 'width': 18, 'align': 'center'},
        {'header': 'تصنيف العميل', 'key': lambda c: c.customer_category or '', 'width': 18, 'align': 'center'},
        {'header': 'ذهبي (Gold)', 'key': lambda c: 'نعم' if c.is_gold else 'لا', 'width': 14, 'align': 'center'},
        {'header': 'التخصص', 'key': lambda c: c.specialty or '', 'width': 18, 'align': 'center'},
        {'header': 'نوع الاكونت', 'key': lambda c: c.account_type or '', 'width': 18, 'align': 'center'},
        {'header': 'الكود', 'key': lambda c: c.code or '', 'width': 16, 'align': 'center'},
        {'header': 'حد الائتمان', 'key': lambda c: float(c.credit_limit) if c.credit_limit is not None else 0.0, 'format': '#,##0.00', 'width': 18, 'align': 'right'},
    ]

    return export_to_excel_response(
        contacts_rows, columns, filename="contacts_export", sheet_title="جهات الاتصال", user=request.user
    )


@require_permission('contacts:contacts/import')
def contacts_import_template(request):
    from master_data.excel_views import excel_import_template_view
    return excel_import_template_view(request, entity='contacts')


@require_permission('contacts:contacts/import')
def contacts_import(request):
    from master_data.excel_views import excel_import_view
    return excel_import_view(request, entity='contacts')


@require_permission([
    'contacts:contacts/list',
    'contacts:contacts/create',
    'contacts:contacts/edit',
    'contacts:contacts/add_address',
    'contacts:contacts/view',
    'activities:visits/create',
])
def get_subareas(request):
    area_id = (request.GET.get('area_id') or request.GET.get('parent_id') or '').strip()
    if not area_id or not area_id.isdigit():
        return JsonResponse({'subareas': []})
    from accounts.scope_service import ScopeResolutionService
    aid = int(area_id)
    mode = (request.GET.get('mode') or '').strip().lower()
    scope_type = 'manage' if mode == 'manage' else 'view'

    allowed_gov_ids = set(
        ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', scope_type=scope_type).values_list('id', flat=True)
    )
    scoped_bricks = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts', scope_type=scope_type)

    # Optionally include ONLY the already-persisted brick on an authorized existing contact/address
    # so editing an existing address keeps its saved brick selectable without exposing arbitrary bricks.
    preserved_brick = None
    preserved_gov_allowed = False
    raw_contact_id = (request.GET.get('contact_id') or '').strip()
    raw_address_id = (request.GET.get('address_id') or '').strip()
    if raw_contact_id.isdigit():
        c_obj = Contact.objects.filter(pk=int(raw_contact_id)).select_related('area', 'brick').first()
        if c_obj and can_user_access_object(request.user, c_obj, 'edit'):
            addr_obj = None
            if raw_address_id.isdigit():
                addr_obj = c_obj.addresses.filter(pk=int(raw_address_id)).select_related('area', 'brick').first()
            target_brick = (addr_obj.brick if addr_obj and addr_obj.brick_id else None) or (c_obj.brick if not addr_obj and c_obj.brick_id else None)
            if target_brick and target_brick.parent_id == aid:
                preserved_brick = target_brick
                preserved_gov_allowed = True
            elif (addr_obj and addr_obj.area_id == aid) or (not addr_obj and c_obj.area_id == aid):
                preserved_gov_allowed = True

    if aid not in allowed_gov_ids and not preserved_gov_allowed:
        return JsonResponse({'subareas': []})

    subareas = list(scoped_bricks.filter(parent_id=aid).order_by('name').values('id', 'name'))
    if preserved_brick and not any(s['id'] == preserved_brick.id for s in subareas):
        subareas.append({'id': preserved_brick.id, 'name': preserved_brick.name})
        subareas.sort(key=lambda s: s['name'])
    return JsonResponse({'subareas': subareas})


@require_permission([
    'contacts:contacts/list',
    'contacts:contacts/view',
    'activities:visits/create',
    'activities:visits/list',
    'activities:planned/list',
    'activities:planned/manage',
    'sales:orders/create',
    'sales:orders/list',
    'activities:agreements/create',
    'activities:agreements/list',
])
def customers_search_api(request):
    """
    Search and list authorized customers for Visit Registration and selectors.
    Matches https://weapharma.bricks-rep.com/api/v1/visits/contacts/list
    Enforces role-based customer scoping (Reps see assigned/created; Managers see all).
    """
    import json
    q = ''
    limit = 100

    if request.method == 'POST':
        if request.content_type == 'application/json' and request.body:
            try:
                body = json.loads(request.body.decode('utf-8'))
                q = str(body.get('q', '')).strip()
                raw_limit = body.get('limit', 100)
            except Exception:
                raw_limit = 100
        else:
            q = request.POST.get('q', '').strip()
            raw_limit = request.POST.get('limit', 100)
    else:
        q = request.GET.get('q', '').strip()
        raw_limit = request.GET.get('limit', 100)

    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        limit = 100
    limit = max(1, min(limit, 200))

    # Base queryset: active contacts matching contacts list scope
    customers_only_raw = (
        request.GET.get('customers_only')
        or request.POST.get('customers_only')
        or ''
    ).strip().lower()
    status_param = (request.GET.get('status') or request.POST.get('status') or '').strip().lower()
    customers_only = customers_only_raw in ('1', 'true', 'yes', 'on') or status_param == 'customer'

    if customers_only:
        qs = Contact.objects.filter(status='customer')
    else:
        qs = Contact.objects.exclude(status='inactive')
    qs = qs.select_related('area', 'brick', 'area__parent', 'created_by')\
        .prefetch_related('addresses__area', 'addresses__brick')

    # Authorization Scoping (Superadmin: all, Manager: Main Area, Representative: Brick)
    from accounts.permissions import get_visit_eligible_contacts_queryset
    qs = get_visit_eligible_contacts_queryset(qs, request.user)

    contact_id = request.GET.get('id') or request.POST.get('id')
    if contact_id and str(contact_id).isdigit():
        qs = qs.filter(id=int(contact_id))
    elif q:
        from master_data.search_utils import filter_by_arabic_search
        qs = filter_by_arabic_search(
            qs,
            ['name', 'code', 'mobile', 'specialty'],
            q,
            raw_fields=['code', 'mobile'],
            numeric_id_field='serial_num'
        ).distinct()

    qs = qs.order_by('name')
    total_count = qs.count()
    from activities.services import serialize_contact_addresses
    results = []
    for c in qs[:limit]:
        main_addr = c.main_address
        lat = c.latitude
        lng = c.longitude
        area_part = c.brick.name if c.brick else (c.area.name if c.area else '')
        sub_items = [f"#{c.serial_num}", area_part, c.account_type or c.customer_category or 'عميل']
        addresses_list = serialize_contact_addresses(c)
        results.append({
            'id': c.id,
            'text': f"{c.name}{f' • {c.code}' if c.code else ''}",
            'subtext': " | ".join(p for p in sub_items if p),
            'serial_num': c.serial_num,
            'name': c.name,
            'code': c.code or f"#{c.serial_num}",
            'display_tag': c.name,
            'initials': c.initials,
            'contact_type': c.contact_type,
            'contact_type_display': 'شخص' if c.contact_type == 'person' else 'منظمة',
            'category': c.customer_category or '',
            'is_gold': bool(c.is_gold),
            'specialty': c.specialty or '',
            'account_type': c.account_type or '',
            'area_name': c.area.name if c.area else (main_addr.area.name if main_addr and main_addr.area else ''),
            'brick_id': c.brick_id or (main_addr.brick_id if main_addr else None),
            'brick_name': c.brick.name if c.brick else (main_addr.brick.name if main_addr and main_addr.brick else ''),
            'street_address': main_addr.street_address if main_addr else '',
            'has_location': c.has_saved_location,
            'has_saved_location': c.has_saved_location,
            'latitude': float(lat) if lat is not None else None,
            'longitude': float(lng) if lng is not None else None,
            'addresses': addresses_list,
            'default_address_id': addresses_list[0]['id'] if addresses_list else None,
        })

    return JsonResponse({
        'results': results,
        'count': len(results),
        'total': total_count,
        'total_count': total_count,
    })


@require_permission(['contacts:contacts/list', 'contacts:contacts/view', 'contacts:contacts/create', 'contacts:contacts/edit', 'contacts:contacts/add_address', 'activities:visits/create'])
def contacts_search_areas_api(request):
    """
    Searchable autocomplete endpoint for Main Areas (Governorates) in Contacts List & Address forms.
    Immediately displays authorized options on open (even when q is empty) and uses Arabic-normalized search.
    """
    from accounts.scope_service import ScopeResolutionService
    from master_data.search_utils import filter_by_arabic_search
    q = (request.GET.get('q') or '').strip()
    mode = (request.GET.get('mode') or '').strip().lower()
    scope_type = 'manage' if mode == 'manage' else 'view'
    qs = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', scope_type=scope_type)
    if q:
        qs = filter_by_arabic_search(qs, q, ['name', 'code'])
    matches = qs.order_by('name')[:100]
    results = [{'id': a.id, 'name': a.name, 'code': a.code or ''} for a in matches]
    return JsonResponse({'results': results})


@require_permission(['contacts:contacts/list', 'contacts:contacts/view', 'contacts:contacts/create', 'contacts:contacts/edit', 'contacts:contacts/add_address', 'activities:visits/create'])
def contacts_search_bricks_api(request):
    """
    Searchable autocomplete endpoint for Bricks in Contacts List & Address forms.
    Returns authorized bricks immediately on open; restricts to children of selected
    Main Areas if specified, otherwise returns all bricks in user's authorized contacts scope.
    Uses Arabic-normalized search.
    """
    from accounts.scope_service import ScopeResolutionService
    from master_data.search_utils import filter_by_arabic_search
    q = (request.GET.get('q') or '').strip()
    mode = (request.GET.get('mode') or '').strip().lower()
    scope_type = 'manage' if mode == 'manage' else 'view'
    main_area_ids = _parse_int_list(request.GET, 'main_area', 'main_area[]', 'area_id', 'area_id[]')

    qs = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'contacts', scope_type=scope_type)
    auth_main_areas = set(
        ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'contacts', scope_type=scope_type).values_list('id', flat=True)
    )
    if main_area_ids:
        valid_main_ids = [aid for aid in main_area_ids if aid in auth_main_areas]
        if valid_main_ids:
            qs = qs.filter(parent_id__in=valid_main_ids)
        else:
            return JsonResponse({'results': []})

    if q:
        qs = filter_by_arabic_search(qs, q, ['name', 'code'])

    matches = qs.order_by('name')[:150]
    results = [{
        'id': b.id,
        'name': b.name,
        'code': b.code or '',
        'parent_id': b.parent_id,
        'parent_name': b.parent.name if b.parent else ''
    } for b in matches]
    return JsonResponse({'results': results})



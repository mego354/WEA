"""
Shared filtering, multi-value parameter parsing, and scoped Area/Brick resolution utilities.
"""

from typing import List, Optional, Tuple
from django.db.models import Q


def parse_multi_str(query_dict, *param_names: str, exclude_values: Tuple[str, ...] = ('all', '')) -> List[str]:
    """
    Parse one or more GET parameter names supporting repeated params (?x=a&x=b),
    bracketed params (?x[]=a), and comma-separated values (?x=a,b).
    Preserves order and deduplicates.
    """
    seen = set()
    result: List[str] = []
    for name in param_names:
        if not name:
            continue
        raw_vals = query_dict.getlist(name) or query_dict.getlist(f"{name}[]")
        for raw in raw_vals:
            for part in str(raw).split(','):
                val = part.strip()
                if val and val not in exclude_values and val not in seen:
                    seen.add(val)
                    result.append(val)
    return result


def parse_multi_int(query_dict, *param_names: str) -> List[int]:
    """
    Parse one or more GET parameter names into a deduplicated list of integers.
    Non-numeric tokens are safely ignored (never raises ValueError).
    """
    seen = set()
    result: List[int] = []
    for raw in parse_multi_str(query_dict, *param_names):
        if raw.isdigit():
            val = int(raw)
            if val not in seen:
                seen.add(val)
                result.append(val)
    return result


def parse_single_int(query_dict, *param_names: str) -> Optional[int]:
    """
    Safely parse a single integer GET parameter; returns None if missing or non-numeric.
    """
    for name in param_names:
        if not name:
            continue
        raw = (query_dict.get(name) or '').strip()
        if raw and raw.isdigit():
            return int(raw)
    return None


def apply_account_type_filter(
    request,
    qs,
    field_path: str = 'account_type',
    active_filters=None,
    param_names: Tuple[str, ...] = ('account_type',),
    chip_label: str = 'نوع الاكونت',
):
    """
    Reusable multi-select Account Type filter helper for list & export views.
    Must be called AFTER outer DataScope (`get_scoped_queryset`) has been applied.

    Supports repeated (?account_type=A&account_type=B), bracketed (?account_type[]=A),
    and comma-separated (?account_type=A,B) query params.
    """
    selected_account_types = parse_multi_str(request.GET, *param_names)
    if selected_account_types:
        qs = qs.filter(**{f'{field_path}__in': selected_account_types})
        if active_filters is not None:
            for at in selected_account_types:
                active_filters.append({
                    'label': chip_label,
                    'value': at,
                    'param': param_names[0],
                    'remove_value': at,
                })
    return qs, selected_account_types


def resolve_scoped_area_brick_filters(
    request,
    module: str,
    area_params: Tuple[str, ...] = ('main_area', 'area_id', 'governorate'),
    brick_params: Tuple[str, ...] = ('brick', 'brick_id', 'area'),
):
    """
    Resolve and validate multi-select Main Area (Governorate) and Brick (Subarea)
    filter IDs strictly against the user's authorized scope via ScopeResolutionService.

    Returns:
        (area_ids, brick_ids, selected_areas_chips, selected_bricks_chips)
    """
    from accounts.scope_service import ScopeResolutionService
    from master_data.models import Area

    raw_area_ids = parse_multi_int(request.GET, *area_params)
    raw_brick_ids = parse_multi_int(request.GET, *brick_params)
    if not raw_area_ids and not raw_brick_ids:
        return [], [], [], []

    is_super = bool(request.user.is_superuser or getattr(request.user, 'is_super_admin', False))
    if is_super:
        auth_areas_qs = Area.objects.filter(parent__isnull=True, is_company_area=False)
        auth_bricks_qs = Area.objects.filter(parent__isnull=False, is_company_area=False).select_related('parent')
    else:
        auth_areas_qs = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', module)
        auth_bricks_qs = ScopeResolutionService.get_scoped_choices(request.user, 'bricks', module)

    auth_area_ids = set(auth_areas_qs.values_list('id', flat=True))
    auth_brick_parent_map = dict(auth_bricks_qs.values_list('id', 'parent_id'))

    area_ids = [aid for aid in raw_area_ids if aid in auth_area_ids]
    brick_ids = [
        bid for bid in raw_brick_ids
        if bid in auth_brick_parent_map and (not area_ids or auth_brick_parent_map[bid] in area_ids)
    ]

    selected_areas_chips = []
    if area_ids:
        selected_areas_chips = list(Area.objects.filter(id__in=area_ids).values('id', 'name', 'code'))

    selected_bricks_chips = []
    if brick_ids:
        selected_bricks_chips = [
            {
                'id': b.id,
                'name': b.name,
                'code': b.code or '',
                'parent_id': b.parent_id,
                'parent_name': b.parent.name if b.parent else '',
            }
            for b in Area.objects.filter(id__in=brick_ids).select_related('parent')
        ]

    return area_ids, brick_ids, selected_areas_chips, selected_bricks_chips


def build_contact_area_q(area_ids: List[int], prefix: str = '', include_addresses: bool = False) -> Q:
    """
    Build a Q filter matching contacts in any of the given Main Area (Governorate) IDs.
    """
    p = f"{prefix}__" if prefix else ""
    q = (
        Q(**{f"{p}area_id__in": area_ids}) |
        Q(**{f"{p}area__parent_id__in": area_ids}) |
        Q(**{f"{p}brick_id__in": area_ids}) |
        Q(**{f"{p}brick__parent_id__in": area_ids})
    )
    if include_addresses:
        q |= (
            Q(**{f"{p}addresses__area_id__in": area_ids}) |
            Q(**{f"{p}addresses__brick__parent_id__in": area_ids})
        )
    return q


def build_contact_brick_q(brick_ids: List[int], prefix: str = '', include_addresses: bool = False) -> Q:
    """
    Build a Q filter matching contacts in any of the given Brick (Subarea) IDs.
    """
    p = f"{prefix}__" if prefix else ""
    q = Q(**{f"{p}brick_id__in": brick_ids})
    if include_addresses:
        q |= Q(**{f"{p}addresses__brick_id__in": brick_ids})
    return q


def get_visible_user_filter_data(user, module: str, include_role_label: bool = False):
    """
    Evaluate visible selectable users once per request (with select_related('role'))
    for creator/responsible-user filters.

    Returns:
        (visible_users_list, visible_users_map, user_options, can_filter_users)
    """
    from accounts.permissions import get_visible_assignees_queryset

    visible_users = list(get_visible_assignees_queryset(user, module))
    visible_map = {u.id: u for u in visible_users}
    options = []
    for u in visible_users:
        base_label = u.name or u.username
        label = f"{base_label} ({u.role_name})" if include_role_label else base_label
        options.append({'value': str(u.id), 'label': label})
    can_filter = len(visible_users) > 1 or bool(
        getattr(user, 'is_super_admin', False) or getattr(user, 'is_superuser', False)
    )
    return visible_users, visible_map, options, can_filter


def get_visible_responsible_user_filter_data(user, module: str, include_role_label: bool = False):
    """
    Evaluate visible selectable responsible users (`User.is_active=True`,
    `Role.is_active=True`, `Role.is_rep=True`) strictly bounded by the current
    user's DataScope (`contacts.responsibility_service.get_eligible_responsible_users_queryset`).

    Decoupled intentionally from `get_visible_user_filter_data` so creator (`المنشئ`),
    owner, assignee, custodian, HR employee, and audit-actor selectors remain unrestricted
    by representative eligibility.

    Returns:
        (visible_resp_users, visible_resp_map, responsible_options, can_filter_responsible)
    """
    from contacts.responsibility_service import get_eligible_responsible_users_queryset

    visible_users = list(get_eligible_responsible_users_queryset(viewer=user, module=module))
    visible_map = {u.id: u for u in visible_users}
    options = []
    for u in visible_users:
        base_label = u.name or u.username
        label = f"{base_label} ({u.role_name})" if include_role_label else base_label
        options.append({'value': str(u.id), 'label': label})
    is_super = bool(getattr(user, 'is_super_admin', False) or getattr(user, 'is_superuser', False))
    user_id = getattr(user, 'id', None)
    can_filter = len(visible_users) > 1 or (
        len(visible_users) == 1 and (is_super or visible_users[0].id != user_id)
    )
    return visible_users, visible_map, options, can_filter


def resolve_scoped_creator_filter(
    request,
    qs,
    module: str,
    *,
    param_names: Tuple[str, ...] = ('created_by',),
    field_name: str = 'created_by_id',
    chip_label: str = 'المنشئ',
    chip_param: Optional[str] = None,
    visible_users_map: Optional[dict] = None,
    user_options: Optional[list] = None,
):
    """
    Multi-select creator filter validated against the current user's visible assignees.
    Fails closed (qs.none()) when any non-empty param contains no authorized user IDs.

    Returns:
        (filtered_qs, selected_ids_str, selected_items, chips)
    """
    if visible_users_map is None:
        _, visible_users_map, user_options, _ = get_visible_user_filter_data(request.user, module)
    elif user_options is None:
        user_options = [{'value': str(u.id), 'label': u.name or u.username} for u in visible_users_map.values()]

    raw_tokens = parse_multi_str(request.GET, *param_names)
    raw_ids = parse_multi_int(request.GET, *param_names)
    effective_param = chip_param or param_names[0]

    chips = []
    selected_ids_str: List[str] = []
    if raw_tokens:
        auth_users = [visible_users_map[uid] for uid in raw_ids if uid in visible_users_map]
        if auth_users:
            auth_ids = [u.id for u in auth_users]
            selected_ids_str = [str(uid) for uid in auth_ids]
            qs = qs.filter(**{f"{field_name}__in": auth_ids})
            for u_obj in auth_users:
                chips.append({
                    'label': chip_label,
                    'value': u_obj.name or u_obj.username,
                    'param': effective_param,
                    'remove_value': str(u_obj.id),
                })
        else:
            qs = qs.none()

    selected_set = set(selected_ids_str)
    selected_items = [o for o in user_options if o['value'] in selected_set]
    return qs, selected_ids_str, selected_items, chips


def resolve_scoped_responsible_filter(
    request,
    qs,
    module: str,
    model_name: str,
    *,
    param_names: Tuple[str, ...] = ('responsible_user',),
    chip_label: str = 'المسؤول',
    chip_param: Optional[str] = None,
    visible_users_map: Optional[dict] = None,
    user_options: Optional[list] = None,
):
    """
    Multi-select responsible-user filter enforcing:
        Current User Authorized Records ∩ Union(Selected Users' Scopes)

    Delegates exclusively to ScopeResolutionService.get_scoped_queryset so
    RoleModuleScope (OWN/BRICK/AREA/ALL) and territorial hierarchies are honored
    with zero duplicated scope logic. Fails closed on unauthorized/invalid IDs.

    Returns:
        (filtered_qs, auth_users, selected_ids_str, selected_items, chips)
    """
    from accounts.scope_service import ScopeResolutionService

    if visible_users_map is None:
        _, visible_users_map, user_options, _ = get_visible_responsible_user_filter_data(request.user, module)
    elif user_options is None:
        user_options = [{'value': str(u.id), 'label': u.name or u.username} for u in visible_users_map.values()]

    raw_tokens = parse_multi_str(request.GET, *param_names)
    raw_ids = parse_multi_int(request.GET, *param_names)
    effective_param = chip_param or param_names[0]

    chips = []
    auth_users = []
    selected_ids_str: List[str] = []

    if raw_tokens:
        auth_users = [visible_users_map[uid] for uid in raw_ids if uid in visible_users_map]
        if not auth_users:
            qs = qs.none()
        else:
            selected_ids_str = [str(u.id) for u in auth_users]
            for u_obj in auth_users:
                chips.append({
                    'label': chip_label,
                    'value': u_obj.name or u_obj.username,
                    'param': effective_param,
                    'remove_value': str(u_obj.id),
                })

            m_key = (model_name or qs.model.__name__).lower()
            scope_module = ScopeResolutionService.MODEL_MODULE_MAP.get(m_key, module)

            # Short-circuit: if any selected user has ALL scope, Union(...) == ALL,
            # so CurrentUserScope ∩ ALL == CurrentUserScope (qs unchanged).
            has_all_scope = any(
                getattr(u, 'is_superuser', False)
                or getattr(u, 'is_super_admin', False)
                or ScopeResolutionService.get_user_scope(u, scope_module, 'view') == 'all'
                for u in auth_users
            )
            if not has_all_scope:
                if len(auth_users) == 1:
                    qs = ScopeResolutionService.get_scoped_queryset(qs, auth_users[0], m_key, 'view')
                else:
                    union_q = Q()
                    base_model_qs = qs.model.objects.all()
                    for u_obj in auth_users:
                        u_scoped = ScopeResolutionService.get_scoped_queryset(base_model_qs, u_obj, m_key, 'view')
                        union_q |= Q(pk__in=u_scoped.values('pk'))
                    qs = qs.filter(union_q).distinct()

    selected_set = set(selected_ids_str)
    selected_items = [o for o in user_options if o['value'] in selected_set]
    return qs, auth_users, selected_ids_str, selected_items, chips


def scope_customers_for_responsible_users(customers_qs, auth_responsible_users, context_module: str = 'sales'):
    """
    Narrow a request.user-scoped customer QuerySet to the union of customers
    accessible to `auth_responsible_users` in `context_module`:
        Customers(request.user) ∩ Union(Customers(u) for u in auth_responsible_users)
    """
    if not auth_responsible_users:
        return customers_qs

    from accounts.scope_service import ScopeResolutionService

    has_all = any(
        getattr(u, 'is_superuser', False)
        or getattr(u, 'is_super_admin', False)
        or ScopeResolutionService.get_user_scope(u, 'contacts', 'view') == 'all'
        for u in auth_responsible_users
    )
    if has_all:
        return customers_qs

    union_q = Q()
    for u_obj in auth_responsible_users:
        u_custs = ScopeResolutionService.get_scoped_choices(u_obj, 'customers', context_module)
        union_q |= Q(pk__in=u_custs.values('pk'))
    return customers_qs.filter(union_q).distinct()


def build_active_filters(
    *,
    search: str = '',
    search_param: str = 'search',
    date_preset: str = '',
    default_date_preset: str = '',
    start_str: str = '',
    end_str: str = '',
    date_preset_param: str = 'preset',
    start_param: str = 'start_date',
    end_param: str = 'end_date',
    selected_areas_chips=None,
    area_param: str = 'main_area',
    selected_bricks_chips=None,
    brick_param: str = 'brick',
    extra_chips=None,
) -> List[dict]:
    """
    Shared helper to construct canonical chip dictionaries for `templates/components/active_filters.html`.
    Each chip dict has keys: `label`, `value`, `param`, and optional `remove_value`.
    """
    PRESET_LABELS = {
        'today': 'اليوم',
        'yesterday': 'أمس',
        'this_week': 'هذا الأسبوع',
        'week': 'هذا الأسبوع',
        'last_7_days': 'آخر 7 أيام',
        'last_30_days': 'آخر 30 يوم',
        'this_month': 'الشهر الحالي',
        'last_month': 'الشهر الماضي',
        'quarter': 'هذا الربع',
        'this_year': 'هذه السنة',
        'year': 'هذه السنة',
        'last_year': 'السنة الماضية',
    }
    chips: List[dict] = []

    if search:
        chips.append({
            'label': 'بحث',
            'value': search,
            'param': search_param,
            'remove_value': '',
        })

    if date_preset and date_preset != default_date_preset and date_preset != 'all_time':
        if date_preset == 'custom':
            if start_str:
                chips.append({'label': 'من تاريخ', 'value': start_str, 'param': start_param, 'remove_value': ''})
            if end_str:
                chips.append({'label': 'إلى تاريخ', 'value': end_str, 'param': end_param, 'remove_value': ''})
        else:
            chips.append({
                'label': 'الفترة',
                'value': PRESET_LABELS.get(date_preset, date_preset),
                'param': date_preset_param,
                'remove_value': '',
            })
    elif not date_preset:
        if start_str:
            chips.append({'label': 'من تاريخ', 'value': start_str, 'param': start_param, 'remove_value': ''})
        if end_str:
            chips.append({'label': 'إلى تاريخ', 'value': end_str, 'param': end_param, 'remove_value': ''})

    for ma in (selected_areas_chips or []):
        chips.append({
            'label': 'المحافظة',
            'value': ma.get('name', ''),
            'param': area_param,
            'remove_value': str(ma.get('id', '')),
        })

    for br in (selected_bricks_chips or []):
        chips.append({
            'label': 'الخط',
            'value': br.get('name', ''),
            'param': brick_param,
            'remove_value': str(br.get('id', '')),
        })

    for item in (extra_chips or []):
        if item and item.get('label'):
            chips.append({
                'label': item['label'],
                'value': item.get('value', ''),
                'param': item.get('param', ''),
                'remove_value': item.get('remove_value', ''),
            })

    return chips

"""
Authoritative service layer for Planned Visits:
- Shared drawer customer filtering (create / edit / copy modes)
- Controlled Plan Editing workflow (Direct Approver Edit vs Non-Approver Request -> Approve -> Edit -> Finish -> Re-Approve)
- Plan Copy workflow (`activities:planned/copy`) with strict dual-scope intersection
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, Max, OuterRef, Q
from django.urls import reverse
from django.utils import timezone

from accounts.permissions import (
    can_user_access_contact_for_visit,
    can_user_access_object,
    get_scoped_queryset,
    get_visit_eligible_contacts_queryset,
    has_perm_or_admin,
)
from accounts.scope_service import ScopeResolutionService
from accounts.services import AuditLogService
from contacts.models import Contact
from master_data.models import Area, LocationSettings

from .models import (
    ApprovalAuditLog,
    PlannedVisitDay,
    PlannedVisitItem,
    Visit,
    VisitPlan,
    VisitPlanEditRequest,
    VisitTemplate,
)


def _parse_int_list(raw_values) -> List[int]:
    out: List[int] = []
    if not raw_values:
        return out
    if isinstance(raw_values, (str, int)):
        raw_values = [raw_values]
    for item in raw_values:
        for part in str(item).split(','):
            s = part.strip()
            if s.isdigit():
                val = int(s)
                if val not in out:
                    out.append(val)
    return out


def _parse_str_list(raw_values, exclude=('all', '')) -> List[str]:
    out: List[str] = []
    if not raw_values:
        return out
    if isinstance(raw_values, str):
        raw_values = [raw_values]
    for item in raw_values:
        for part in str(item).split(','):
            s = part.strip()
            if s and s not in exclude and s not in out:
                out.append(s)
    return out


def normalize_drawer_filter_params(params, user) -> Dict[str, Any]:
    """
    Parses and validates drawer filter parameters against the user's authorized
    geographical scope (rejecting forged/unauthorized area & brick IDs).
    Accepts either a Django QueryDict or a plain dict (e.g. saved filter_snapshot).
    """
    is_super = bool(user.is_superuser or getattr(user, 'is_super_admin', False))

    def _getlist(*names):
        if hasattr(params, 'getlist'):
            for n in names:
                vals = params.getlist(n)
                if vals:
                    return vals
            return []
        for n in names:
            v = params.get(n)
            if v not in (None, '', []):
                return v if isinstance(v, list) else [v]
        return []

    def _get(name, default=''):
        val = params.get(name, default) if hasattr(params, 'get') else default
        return (str(val) if val is not None else default).strip()

    submitted_main_area_ids = _parse_int_list(_getlist('main_area', 'main_area[]'))
    submitted_brick_ids = _parse_int_list(_getlist('brick', 'brick[]', 'area', 'area[]'))

    if is_super:
        auth_main_areas_qs = Area.objects.filter(parent__isnull=True)
        auth_bricks_qs = Area.objects.filter(parent__isnull=False).select_related('parent')
    else:
        auth_main_areas_qs = ScopeResolutionService.get_scoped_choices(user, 'governorates', 'activities')
        auth_bricks_qs = ScopeResolutionService.get_scoped_choices(user, 'bricks', 'activities')

    auth_main_area_ids = set(auth_main_areas_qs.values_list('id', flat=True))
    auth_brick_map = dict(auth_bricks_qs.values_list('id', 'parent_id'))

    main_area_ids = [aid for aid in submitted_main_area_ids if aid in auth_main_area_ids]
    brick_ids = []
    for bid in submitted_brick_ids:
        if bid in auth_brick_map:
            p_id = auth_brick_map[bid]
            if not main_area_ids or p_id in main_area_ids:
                brick_ids.append(bid)

    selected_account_types = _parse_str_list(_getlist('account_type', 'account_type[]'))
    selected_categories = _parse_str_list(_getlist('customer_category', 'customer_category[]'))
    category_filter = selected_categories[0] if len(selected_categories) == 1 else ''
    specialty_filter = _get('specialty')
    contact_status_filter = _get('contact_status').lower()
    if contact_status_filter not in ('customer', 'lead'):
        contact_status_filter = ''
    is_gold_filter = _get('is_gold').lower()
    if is_gold_filter in ('yes', '1', 'true', 'gold'):
        is_gold_filter = 'yes'
    elif is_gold_filter in ('no', '0', 'false', 'non_gold'):
        is_gold_filter = 'no'
    else:
        is_gold_filter = ''
    search_contact = _get('contact_search')

    from master_data.date_filter_utils import resolve_unvisited_period_bounds
    unvisited_start, unvisited_end, unvisited_period, unvisited_from_str, unvisited_to_str = resolve_unvisited_period_bounds(
        _get('unvisited_period'),
        _get('unvisited_from'),
        _get('unvisited_to'),
    )

    return {
        'main_area_ids': main_area_ids,
        'brick_ids': brick_ids,
        'account_types': selected_account_types,
        'customer_categories': selected_categories,
        'customer_category': category_filter,
        'specialty': specialty_filter,
        'contact_status': contact_status_filter,
        'is_gold': is_gold_filter,
        'contact_search': search_contact,
        'unvisited_period': unvisited_period,
        'unvisited_start': unvisited_start,
        'unvisited_end': unvisited_end,
        'unvisited_from': unvisited_from_str,
        'unvisited_to': unvisited_to_str,
    }


def serialize_filter_snapshot(filter_state: Dict[str, Any]) -> Dict[str, Any]:
    """Build a clean JSON-serializable snapshot of creation/edit drawer filters."""
    cats = list(filter_state.get('customer_categories') or [])
    if not cats and filter_state.get('customer_category'):
        cats = [filter_state['customer_category']]
    return {
        'main_area': [int(x) for x in filter_state.get('main_area_ids', [])],
        'brick': [int(x) for x in filter_state.get('brick_ids', [])],
        'account_type': list(filter_state.get('account_types', [])),
        'customer_category': cats,
        'specialty': filter_state.get('specialty', ''),
        'contact_status': filter_state.get('contact_status', ''),
        'is_gold': filter_state.get('is_gold', ''),
        'contact_search': filter_state.get('contact_search', ''),
        'unvisited_period': filter_state.get('unvisited_period', ''),
        'unvisited_from': filter_state.get('unvisited_from', ''),
        'unvisited_to': filter_state.get('unvisited_to', ''),
    }


def resolve_planned_drawer_contacts_queryset(
    user,
    params,
    *,
    mode: str = 'create',
    edit_plan: Optional[VisitPlan] = None,
    source_plan: Optional[VisitPlan] = None,
) -> Tuple[Any, Dict[str, Any]]:
    """
    Single authoritative contact-filtering pipeline shared across:
    - mode='create': Bulk plan creation drawer
    - mode='edit': Plan editing drawer (excludes contacts already in edit_plan / same-day visits)
    - mode='copy': Copy-plan drawer (strictly intersects source_plan contacts with copier's eligible contacts)
    """
    base_qs = get_visit_eligible_contacts_queryset(
        Contact.objects.select_related('area', 'brick', 'area__parent', 'brick__parent')
        .prefetch_related('addresses__area', 'addresses__brick')
        .exclude(status='inactive'),
        user,
    )

    if mode == 'edit' and edit_plan is not None:
        # Intersect with assignee's visit-eligible contacts if manager edits subordinate's plan
        if edit_plan.assignee_id and edit_plan.assignee_id != user.id:
            assignee_eligible = get_visit_eligible_contacts_queryset(
                Contact.objects.exclude(status='inactive'),
                edit_plan.assignee,
            )
            base_qs = base_qs.filter(pk__in=assignee_eligible.values('pk'))

        # Exclude contacts already in this plan or already scheduled for assignee on plan.date
        plan_contact_ids = set(
            PlannedVisitItem.objects.filter(plan=edit_plan).values_list('contact_id', flat=True)
        )
        same_day_item_ids = set(
            PlannedVisitItem.objects.filter(
                plan_day__assignee_id=edit_plan.assignee_id,
                plan_day__date=edit_plan.date,
            ).values_list('contact_id', flat=True)
        )
        same_day_visit_ids = set(
            Visit.objects.filter(
                owner_id=edit_plan.assignee_id,
                date=edit_plan.date,
            ).exclude(status='cancelled').values_list('contact_id', flat=True)
        )
        excluded_ids = plan_contact_ids | same_day_item_ids | same_day_visit_ids
        if excluded_ids:
            base_qs = base_qs.exclude(pk__in=excluded_ids)

    elif mode == 'copy' and source_plan is not None:
        # Strict intersection: ONLY contacts present in source_plan AND eligible for copier
        source_contact_ids = list(
            PlannedVisitItem.objects.filter(plan=source_plan)
            .order_by('order', 'id')
            .values_list('contact_id', flat=True)
        )
        base_qs = base_qs.filter(pk__in=source_contact_ids)

    f_state = normalize_drawer_filter_params(params, user)
    contacts_qs = base_qs

    if f_state['main_area_ids']:
        contacts_qs = contacts_qs.filter(
            Q(area_id__in=f_state['main_area_ids']) |
            Q(area__parent_id__in=f_state['main_area_ids']) |
            Q(brick_id__in=f_state['main_area_ids']) |
            Q(brick__parent_id__in=f_state['main_area_ids']) |
            Q(addresses__area_id__in=f_state['main_area_ids']) |
            Q(addresses__brick__parent_id__in=f_state['main_area_ids'])
        ).distinct()

    if f_state['brick_ids']:
        contacts_qs = contacts_qs.filter(
            Q(brick_id__in=f_state['brick_ids']) |
            Q(addresses__brick_id__in=f_state['brick_ids'])
        ).distinct()

    if f_state['account_types']:
        contacts_qs = contacts_qs.filter(account_type__in=f_state['account_types'])
    if f_state['contact_status']:
        contacts_qs = contacts_qs.filter(status=f_state['contact_status'])
    if f_state.get('customer_categories'):
        cat_q = Q()
        for c_val in f_state['customer_categories']:
            cat_q |= Q(customer_category__iexact=c_val)
        contacts_qs = contacts_qs.filter(cat_q)
    if f_state['specialty']:
        contacts_qs = contacts_qs.filter(specialty__icontains=f_state['specialty'])
    if f_state['is_gold'] == 'yes':
        contacts_qs = contacts_qs.filter(is_gold=True)
    elif f_state['is_gold'] == 'no':
        contacts_qs = contacts_qs.filter(is_gold=False)
    if f_state['contact_search']:
        s = f_state['contact_search']
        contacts_qs = contacts_qs.filter(
            Q(name__icontains=s) |
            Q(code__icontains=s) |
            Q(phone__icontains=s) |
            Q(mobile__icontains=s)
        ).distinct()

    if f_state.get('unvisited_start') and f_state.get('unvisited_end'):
        from reports.visit_analytics import COMPLETED_VISIT_Q
        scoped_qualifying_visits = get_scoped_queryset(Visit.objects.all(), user, 'visit').filter(
            COMPLETED_VISIT_Q,
            contact_id=OuterRef('pk'),
            date__gte=f_state['unvisited_start'],
            date__lte=f_state['unvisited_end'],
        )
        contacts_qs = contacts_qs.filter(~Exists(scoped_qualifying_visits))

    return contacts_qs, f_state


def filter_plan_items_queryset(
    plan: VisitPlan,
    user,
    params,
    *,
    intersect_user_scope: bool = False,
) -> Tuple[Any, Any, Dict[str, Any], Dict[str, Any]]:
    """
    Authoritative DB-level plan-scoped customer filtering for BOTH dedicated pages:
    - Edit Plan page (`intersect_user_scope=False`): operates EXCLUSIVELY on customers
      already belonging to `plan` (`plan_customers ∩ applied_filters`).
    - Copy Plan page (`intersect_user_scope=True`): operates EXCLUSIVELY on customers
      belonging to `source_plan` intersected with `get_visit_eligible_contacts_queryset(user)`
      (`source_plan_customers ∩ user_eligible_contacts ∩ applied_filters`), ensuring
      inaccessible contacts are NEVER fetched, filtered, or leaked in HTML/JSON/options.

    Returns:
      (filtered_items_qs, all_scoped_items_qs, filter_state, available_options)
    """
    base_items = (
        PlannedVisitItem.objects.filter(plan=plan)
        .select_related(
            'contact',
            'contact__area',
            'contact__brick',
            'contact__area__parent',
            'contact__brick__parent',
            'template',
            'visit',
        )
        .order_by('order', 'id')
    )

    if intersect_user_scope:
        eligible_contacts = get_visit_eligible_contacts_queryset(
            Contact.objects.exclude(status='inactive'),
            user,
        )
        base_items = base_items.filter(contact_id__in=eligible_contacts.values('pk'))

    # Derive available filter dropdown options strictly from this plan's (scoped) items
    all_items_list = list(base_items)
    area_map = {}
    brick_map = {}
    account_types_set = set()
    categories_set = set()
    for it in all_items_list:
        c = it.contact
        if not c:
            continue
        if c.account_type:
            account_types_set.add(c.account_type)
        if c.customer_category:
            categories_set.add(c.customer_category)
        # Main area (governorate)
        main_a = None
        if c.area:
            main_a = c.area.parent if c.area.parent else c.area
        elif c.brick and c.brick.parent:
            main_a = c.brick.parent
        if main_a:
            area_map[main_a.id] = {'id': main_a.id, 'name': main_a.name, 'code': main_a.code or ''}
        if c.brick:
            brick_map[c.brick.id] = {
                'id': c.brick.id,
                'name': c.brick.name,
                'code': c.brick.code or '',
                'parent_id': c.brick.parent_id,
                'parent_name': c.brick.parent.name if c.brick.parent else '',
            }

    from contacts.constants import CUSTOMER_CATEGORIES as _CANON_CATS
    ordered_cats = [c for c in _CANON_CATS if c in categories_set] + sorted(categories_set - set(_CANON_CATS))
    available_options = {
        'areas': sorted(area_map.values(), key=lambda x: x['name']),
        'bricks': sorted(brick_map.values(), key=lambda x: x['name']),
        'account_types': sorted(account_types_set),
        'customer_categories': ordered_cats,
    }

    # Parse filter params (restricted strictly to valid IDs present in this plan)
    raw_main_areas = _parse_int_list(params.getlist('main_area') if hasattr(params, 'getlist') else params.get('main_area', []))
    raw_bricks = _parse_int_list(params.getlist('brick') if hasattr(params, 'getlist') else params.get('brick', []))
    if not raw_bricks:
        raw_bricks = _parse_int_list(params.getlist('area') if hasattr(params, 'getlist') else params.get('area', []))
    main_area_ids = [aid for aid in raw_main_areas if aid in area_map]
    brick_ids = [bid for bid in raw_bricks if bid in brick_map]

    available_options['selected_main_areas_chips'] = [area_map[aid] for aid in main_area_ids]
    available_options['selected_bricks_chips'] = [brick_map[bid] for bid in brick_ids]

    raw_acc_types = _parse_str_list(params.getlist('account_type') if hasattr(params, 'getlist') else params.get('account_type', []))
    account_types = [at for at in raw_acc_types if at in account_types_set]

    contact_status = (params.get('contact_status') or '').strip().lower()
    if contact_status not in ('customer', 'lead'):
        contact_status = ''
    raw_cats = _parse_str_list(
        (params.getlist('customer_category') or params.getlist('customer_category[]'))
        if hasattr(params, 'getlist')
        else params.get('customer_category', [])
    )
    categories_lower = {c.lower(): c for c in categories_set}
    customer_categories = [categories_lower[c.lower()] for c in raw_cats if c.lower() in categories_lower]
    customer_category = customer_categories[0] if len(customer_categories) == 1 else ''
    is_gold = (params.get('is_gold') or '').strip().lower()
    if is_gold not in ('yes', 'no'):
        is_gold = ''
    contact_search = (params.get('contact_search') or params.get('q') or '').strip()

    filtered_qs = base_items
    if main_area_ids:
        filtered_qs = filtered_qs.filter(
            Q(contact__area_id__in=main_area_ids)
            | Q(contact__area__parent_id__in=main_area_ids)
            | Q(contact__brick__parent_id__in=main_area_ids)
        )
    if brick_ids:
        filtered_qs = filtered_qs.filter(contact__brick_id__in=brick_ids)
    if account_types:
        filtered_qs = filtered_qs.filter(contact__account_type__in=account_types)
    if contact_status:
        filtered_qs = filtered_qs.filter(contact__status=contact_status)
    if customer_categories:
        cat_q = Q()
        for c_val in customer_categories:
            cat_q |= Q(contact__customer_category__iexact=c_val)
        filtered_qs = filtered_qs.filter(cat_q)
    if is_gold == 'yes':
        filtered_qs = filtered_qs.filter(contact__is_gold=True)
    elif is_gold == 'no':
        filtered_qs = filtered_qs.filter(contact__is_gold=False)
    if contact_search:
        filtered_qs = filtered_qs.filter(
            Q(contact__name__icontains=contact_search)
            | Q(contact__code__icontains=contact_search)
            | Q(contact__phone__icontains=contact_search)
            | Q(contact__mobile__icontains=contact_search)
        )

    filter_state = {
        'main_area_ids': main_area_ids,
        'brick_ids': brick_ids,
        'account_types': account_types,
        'contact_status': contact_status,
        'customer_categories': customer_categories,
        'customer_category': customer_category,
        'is_gold': is_gold,
        'contact_search': contact_search,
        'has_active_filters': bool(
            main_area_ids or brick_ids or account_types or contact_status or customer_categories or is_gold or contact_search
        ),
    }

    return filtered_qs, all_items_list, filter_state, available_options


def search_plan_scoped_areas(
    plan: VisitPlan,
    user,
    query: str = '',
    *,
    intersect_user_scope: bool = False,
) -> List[Dict[str, Any]]:
    """
    Smart-search autocomplete for Main Areas (Governorates) belonging EXCLUSIVELY
    to customers in `plan` (and for Copy, intersected with `user`'s eligible contacts).
    """
    _, _, _, available_options = filter_plan_items_queryset(
        plan, user, {}, intersect_user_scope=intersect_user_scope
    )
    q = (query or '').strip().lower()
    areas = available_options['areas']
    if q:
        areas = [
            a for a in areas
            if q in (a['name'] or '').lower() or q in (a['code'] or '').lower()
        ]
    return areas[:150]


def search_plan_scoped_bricks(
    plan: VisitPlan,
    user,
    query: str = '',
    main_area_ids: Optional[List[int]] = None,
    *,
    intersect_user_scope: bool = False,
) -> List[Dict[str, Any]]:
    """
    Smart-search autocomplete for Bricks (Subareas) belonging EXCLUSIVELY
    to customers in `plan` (and for Copy, intersected with `user`'s eligible contacts),
    optionally narrowed by selected `main_area_ids`.
    """
    _, _, _, available_options = filter_plan_items_queryset(
        plan, user, {}, intersect_user_scope=intersect_user_scope
    )
    q = (query or '').strip().lower()
    bricks = available_options['bricks']
    if main_area_ids:
        allowed_parents = set(main_area_ids)
        bricks = [b for b in bricks if b.get('parent_id') in allowed_parents]
    if q:
        bricks = [
            b for b in bricks
            if q in (b['name'] or '').lower()
            or q in (b['code'] or '').lower()
            or q in (b['parent_name'] or '').lower()
        ]
    return bricks[:150]


# =====================================================================
# PLAN EDITING AUTHORIZATION HELPERS
# =====================================================================

def _is_plan_date_editable(plan: VisitPlan) -> bool:
    return plan.date >= timezone.localdate()


def can_user_direct_edit_plan(user, plan: VisitPlan) -> bool:
    """
    Users WITH `activities:visits/approve` within plan approve/manage scope
    can edit eligible plans (date >= today) directly, unless another user
    currently holds an active controlled editing session on the plan.
    """
    if not user or not user.is_authenticated or not _is_plan_date_editable(plan):
        return False
    if not has_perm_or_admin(user, 'activities:visits/approve'):
        return False
    if not can_user_access_object(user, plan, 'approve'):
        return False
    if plan.edit_status == 'editing' and plan.editing_by_id not in (None, user.id):
        return False
    return True


def can_user_request_plan_edit(user, plan: VisitPlan) -> bool:
    """
    Confirmed Decision 2:
    Users WITHOUT `activities:visits/approve` cannot directly edit ANY existing plan
    (approved, pending, or disapproved) — they must request edit approval first.
    """
    if not user or not user.is_authenticated or not _is_plan_date_editable(plan):
        return False
    if has_perm_or_admin(user, 'activities:visits/approve'):
        return False
    if plan.edit_status != 'none':
        return False
    if not has_perm_or_admin(user, ['activities:planned/list', 'activities:planned/manage', 'activities:visits/create']):
        return False
    # Owner or authorized manage-scope user
    return bool(plan.assignee_id == user.id or can_user_access_object(user, plan, 'manage'))


def can_user_edit_active_session(user, plan: VisitPlan) -> bool:
    """True if `user` owns the currently approved controlled editing session on an eligible plan."""
    if not user or not user.is_authenticated or not _is_plan_date_editable(plan):
        return False
    return bool(plan.edit_status == 'editing' and plan.editing_by_id == user.id)


def can_user_review_plan_edit_request(user, plan: VisitPlan) -> bool:
    if not user or not user.is_authenticated or not _is_plan_date_editable(plan):
        return False
    if plan.edit_status != 'edit_requested':
        return False
    return bool(
        has_perm_or_admin(user, 'activities:visits/approve')
        and can_user_access_object(user, plan, 'approve')
    )


def _emit_plan_notification(event_code: str, plan: VisitPlan, actor, title: str = '', body: str = '', dedupe_key: str = '', extra_owner_ids=None):
    try:
        from notifications.services import NotificationService
        NotificationService.emit(
            event_code=event_code,
            target_obj=plan,
            actor=actor,
            title=title,
            body=body,
            route_key='activities.planned_visits',
            action_url=f"{reverse('planned_visits_list')}?date_from={plan.date.strftime('%Y-%m-%d')}&date_to={plan.date.strftime('%Y-%m-%d')}#day-{plan.date.strftime('%Y-%m-%d')}",
            dedupe_key=dedupe_key,
            extra_owner_ids=extra_owner_ids,
        )
    except Exception:
        pass


# =====================================================================
# PLAN EDITING STATE-MACHINE OPERATIONS (ATOMIC + LOCKED)
# =====================================================================

@transaction.atomic
def request_plan_edit(plan_pk: int, user, reason: str = '', request=None) -> VisitPlanEditRequest:
    plan = VisitPlan.objects.select_for_update().select_related('assignee').get(pk=plan_pk)

    if not _is_plan_date_editable(plan):
        raise ValidationError("لا يمكن طلب تعديل خطة زيارات لتاريخ سابق.")

    if has_perm_or_admin(user, 'activities:visits/approve') and can_user_access_object(user, plan, 'approve'):
        raise ValidationError("لديك صلاحية تعديل الخطة مباشرة دون الحاجة لتقديم طلب تعديل.")

    if not has_perm_or_admin(user, ['activities:planned/list', 'activities:planned/manage', 'activities:visits/create']):
        raise PermissionDenied("عذراً، لا تملك صلاحية تعديل خطط الزيارات.")

    if not (plan.assignee_id == user.id or can_user_access_object(user, plan, 'manage')):
        raise PermissionDenied("غير مصرح لك بطلب تعديل خطة خارج نطاق اختصاصك.")

    if plan.edit_status == 'editing':
        raise ValidationError("الخطة قيد التعديل حالياً بالفعل.")

    if plan.edit_status == 'edit_requested' or VisitPlanEditRequest.objects.filter(plan=plan, status='pending').exists():
        raise ValidationError("يوجد بالفعل طلب تعديل قيد المراجعة لهذه الخطة.")

    clean_reason = (reason or '').strip()
    try:
        edit_req = VisitPlanEditRequest.objects.create(
            plan=plan,
            requested_by=user,
            status='pending',
            request_reason=clean_reason,
        )
    except IntegrityError:
        raise ValidationError("يوجد بالفعل طلب تعديل قيد المراجعة لهذه الخطة.")

    # Preserve plan.approval_status unchanged while edit request awaits manager review!
    plan.edit_status = 'edit_requested'
    plan.save(update_fields=['edit_status', 'updated_at'])

    AuditLogService.log(
        action='create',
        action_type='VISIT_PLAN_EDIT_REQUESTED',
        module='activities',
        actor=user,
        request=request,
        record_id=plan.pk,
        record_name=f"VisitPlan #{plan.plan_id}",
        description=f"طلب تعديل خطة الزيارات #{plan.plan_id}" + (f" - السبب: {clean_reason}" if clean_reason else ""),
        previous_values={'edit_status': 'none', 'approval_status': plan.approval_status},
        new_values={'edit_status': 'edit_requested', 'edit_request_id': edit_req.pk, 'reason': clean_reason},
        reason=clean_reason,
    )

    actor_name = (getattr(user, 'name', '') or user.username).strip()
    _emit_plan_notification(
        event_code='activities.plan_edit_requested',
        plan=plan,
        actor=user,
        title=f"طلب تعديل خطة الزيارات #{plan.plan_id}",
        body=(
            f"طلب {actor_name} الموافقة على تعديل خطة الزيارات #{plan.plan_id} بتاريخ {plan.date.strftime('%Y-%m-%d')}"
            + (f" — السبب: {clean_reason}" if clean_reason else "")
        ),
        dedupe_key=f"plan_edit_req:{edit_req.pk}",
    )
    return edit_req


@transaction.atomic
def review_plan_edit_request(plan_pk: int, decision: str, user, notes: str = '', request=None) -> VisitPlanEditRequest:
    if decision not in ('approve', 'reject'):
        raise ValidationError("قرار المراجعة غير صالح.")

    plan = VisitPlan.objects.select_for_update().select_related('assignee').get(pk=plan_pk)

    if not has_perm_or_admin(user, 'activities:visits/approve') or not can_user_access_object(user, plan, 'approve'):
        raise PermissionDenied("عذراً، لا تملك صلاحية مراجعة طلبات تعديل هذه الخطة.")

    if not _is_plan_date_editable(plan):
        raise ValidationError("لا يمكن الموافقة على تعديل خطة لتاريخ سابق.")

    edit_req = VisitPlanEditRequest.objects.select_for_update().filter(plan=plan, status='pending').first()
    if not edit_req:
        raise ValidationError("لا يوجد طلب تعديل معلق لهذه الخطة.")

    clean_notes = (notes or '').strip()
    now = timezone.now()
    prev_approval = plan.approval_status

    edit_req.reviewed_by = user
    edit_req.reviewed_at = now
    edit_req.decision_notes = clean_notes

    if decision == 'approve':
        edit_req.status = 'approved'
        edit_req.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'decision_notes'])

        # Disable plan immediately and lock unstarted visits until Finish Editing + Re-Approval!
        plan.edit_status = 'editing'
        plan.editing_by = edit_req.requested_by
        plan.editing_started_at = now
        plan.approval_status = 'pending'
        plan.approved_by = None
        plan.approved_at = None
        plan.save(update_fields=[
            'edit_status', 'editing_by', 'editing_started_at',
            'approval_status', 'approved_by', 'approved_at', 'updated_at',
        ])

        # Only unstarted planned visits become pending; started/finished visits stay intact!
        plan.visits.filter(status='planned').update(
            approval_status='pending',
            approved_by=None,
            approved_at=None,
        )

        AuditLogService.log(
            action='approve',
            action_type='VISIT_PLAN_EDIT_APPROVED',
            module='activities',
            actor=user,
            request=request,
            record_id=plan.pk,
            record_name=f"VisitPlan #{plan.plan_id}",
            description=f"الموافقة على طلب تعديل الخطة #{plan.plan_id} وتعطيلها مؤقتاً لحين إنهاء التعديل وإعادة الاعتماد.",
            previous_values={'edit_status': 'edit_requested', 'approval_status': prev_approval},
            new_values={
                'edit_status': 'editing',
                'approval_status': 'pending',
                'editing_by_id': edit_req.requested_by_id,
                'edit_request_id': edit_req.pk,
                'notes': clean_notes,
            },
            reason=clean_notes,
        )

        actor_name = (getattr(user, 'name', '') or user.username).strip()
        _emit_plan_notification(
            event_code='activities.plan_edit_approved',
            plan=plan,
            actor=user,
            title=f"تمت الموافقة على تعديل الخطة #{plan.plan_id}",
            body=(
                f"وافق {actor_name} على طلب تعديل خطة الزيارات #{plan.plan_id}. "
                f"الخطة الآن في وضع التعديل (غير نشطة) حتى تضغط «إنهاء التعديل وإرسال للاعتماد»."
            ),
            dedupe_key=f"plan_edit_apr:{edit_req.pk}",
            extra_owner_ids=[edit_req.requested_by_id],
        )
    else:
        edit_req.status = 'rejected'
        edit_req.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'decision_notes'])

        # Restore plan.edit_status to 'none' while preserving original approval_status & visits
        plan.edit_status = 'none'
        plan.save(update_fields=['edit_status', 'updated_at'])

        AuditLogService.log(
            action='reject',
            action_type='VISIT_PLAN_EDIT_REJECTED',
            module='activities',
            actor=user,
            request=request,
            record_id=plan.pk,
            record_name=f"VisitPlan #{plan.plan_id}",
            description=f"رفض طلب تعديل الخطة #{plan.plan_id}" + (f" - السبب: {clean_notes}" if clean_notes else ""),
            previous_values={'edit_status': 'edit_requested', 'approval_status': prev_approval},
            new_values={'edit_status': 'none', 'approval_status': prev_approval, 'edit_request_id': edit_req.pk, 'notes': clean_notes},
            reason=clean_notes,
        )

        actor_name = (getattr(user, 'name', '') or user.username).strip()
        _emit_plan_notification(
            event_code='activities.plan_edit_rejected',
            plan=plan,
            actor=user,
            title=f"تم رفض طلب تعديل الخطة #{plan.plan_id}",
            body=(
                f"رفض {actor_name} طلب تعديل خطة الزيارات #{plan.plan_id}."
                + (f" السبب: {clean_notes}" if clean_notes else "")
            ),
            dedupe_key=f"plan_edit_rej:{edit_req.pk}",
            extra_owner_ids=[edit_req.requested_by_id],
        )

    return edit_req


@transaction.atomic
def apply_plan_edits(
    plan_pk: int,
    user,
    *,
    comment: Optional[str] = None,
    add_contact_ids: Optional[List[int]] = None,
    templates_by_type: Optional[Dict[str, str]] = None,
    fallback_template_id: str = '',
    remove_item_ids: Optional[List[int]] = None,
    ordered_item_ids: Optional[List[int]] = None,
    filter_snapshot: Optional[Dict[str, Any]] = None,
    expected_revision: Optional[int] = None,
    request=None,
) -> Dict[str, Any]:
    """
    Atomically applies edits to a VisitPlan:
    - Direct Approver (`activities:visits/approve` within scope): saves & auto-approves immediately.
    - Non-Approver: strictly requires an active approved editing session (`edit_status == 'editing'` & `editing_by == user`).
    - Narrow Permission Exception (Requirement C6): removing an unstarted (`status == 'planned'`) visit from
      the plan being edited does NOT require `activities:visits/delete`, while started/finished visits remain strictly protected.
    """
    plan = VisitPlan.objects.select_for_update().select_related('assignee').get(pk=plan_pk)

    if not _is_plan_date_editable(plan):
        raise ValidationError("لا يمكن تعديل خطة زيارات لتاريخ سابق.")

    is_direct_approver = can_user_direct_edit_plan(user, plan)
    is_session_editor = can_user_edit_active_session(user, plan)

    if not (is_direct_approver or is_session_editor):
        raise PermissionDenied("غير مصرح لك بتعديل هذه الخطة حالياً. يلزم وجود موافقة على طلب التعديل أو صلاحية الاعتماد.")

    if expected_revision is not None and int(expected_revision) != int(plan.revision or 1):
        raise ValidationError("تم تحديث هذه الخطة من جلسة أخرى. يرجى إعادة تحميل الصفحة ومراجعة التعديلات قبل الحفظ.")

    is_controlled_session = (plan.edit_status == 'editing')
    prev_comment = plan.comment
    added_contacts: List[str] = []
    removed_contacts: List[str] = []
    skipped_duplicates: List[str] = []

    # 1. Remove items strictly belonging to this plan (atomic, no silent skips on tampered/protected IDs)
    if remove_item_ids:
        clean_remove_ids = _parse_int_list(remove_item_ids)
        if len(clean_remove_ids) > 200:
            raise ValidationError("لا يمكن حذف أكثر من 200 زيارة في عملية واحدة.")
        if not clean_remove_ids:
            raise ValidationError("يرجى تحديد زيارة واحدة على الأقل للحذف.")

        items_to_remove = list(
            PlannedVisitItem.objects.select_for_update()
            .filter(plan=plan, pk__in=clean_remove_ids)
            .select_related('contact', 'visit')
        )
        found_ids = {it.pk for it in items_to_remove}
        missing_or_foreign = [rid for rid in clean_remove_ids if rid not in found_ids]
        if missing_or_foreign:
            raise PermissionDenied(
                f"تم إرسال معرفات زيارات لا تنتمي لهذه الخطة أو غير موجودة ({len(missing_or_foreign)} عنصر)."
            )

        # Validate ALL items BEFORE deleting any (strict atomic all-or-nothing)
        blocked_names = []
        for item in items_to_remove:
            linked_visit = item.visit
            if linked_visit is not None and (linked_visit.status != 'planned' or linked_visit.ended_at is not None):
                if not (has_perm_or_admin(user, 'activities:visits/delete') and can_user_access_object(user, linked_visit, 'delete')):
                    blocked_names.append(item.contact.name)
        if blocked_names:
            sample = '، '.join(blocked_names[:5])
            extra = f" و({len(blocked_names) - 5}) أخرى" if len(blocked_names) > 5 else ''
            raise PermissionDenied(
                f"لا يمكن حذف الزيارات التالية لأنها بدأت أو اكتملت بالفعل بدون صلاحية حذف الزيارات: {sample}{extra}."
            )

        for item in items_to_remove:
            linked_visit = item.visit
            removed_contacts.append(item.contact.name)
            item.delete()
            if linked_visit is not None:
                # Delete linked visit cleanly WITHOUT deleting parent VisitPlan!
                linked_visit.delete()

    # 2. Add new contacts (server-side scope, active status, template & duplicate validation)
    if add_contact_ids:
        clean_add_ids = _parse_int_list(add_contact_ids)
        contacts = list(Contact.objects.filter(id__in=clean_add_ids).select_related('area', 'brick', 'area__parent'))
        if len(contacts) != len(clean_add_ids):
            raise ValidationError("بعض العملاء المحددين غير موجودين.")

        contacts_by_id = {c.id: c for c in contacts}
        for c in contacts:
            if c.status == 'inactive':
                raise ValidationError(f"لا يمكن جدولة زيارة للعميل '{c.name}' لأن حالته Inactive.")
            if not can_user_access_contact_for_visit(user, c):
                raise PermissionDenied(f"غير مصرح لك بجدولة زيارة للعميل '{c.name}' خارج نطاقك الجغرافي.")
            if plan.assignee_id != user.id and not can_user_access_contact_for_visit(plan.assignee, c):
                raise ValidationError(f"العميل '{c.name}' يقع خارج النطاق الجغرافي للمسؤول عن الخطة.")

        t_map = dict(templates_by_type or {})
        needed_template_ids = set()
        client_template_map = {}
        for c in contacts:
            c_type = (c.account_type or '').strip()
            t_id = (
                t_map.get(c_type)
                or t_map.get(c_type.lower())
                or t_map.get('__default__')
                or (plan.templates_snapshot or {}).get(c_type)
                or fallback_template_id
            )
            if not t_id or not str(t_id).isdigit():
                raise ValidationError(f"اختيار قالب الزيارة إلزامي للعميل '{c.name}' ({c_type or 'عام'}).")
            needed_template_ids.add(int(t_id))
            client_template_map[c.id] = int(t_id)

        templates_cache = {
            t.id: t for t in VisitTemplate.objects.filter(id__in=needed_template_ids, active=True).prefetch_related('restricted_roles')
        }
        for c in contacts:
            tmpl = templates_cache.get(client_template_map.get(c.id))
            if not tmpl:
                raise ValidationError(f"قالب الزيارة المحدد للعميل '{c.name}' غير موجود أو غير نشط.")
            if not tmpl.is_user_eligible(user):
                raise PermissionDenied(f"قالب الزيارة '{tmpl.display_name_ar}' غير مصرح لدورك الوظيفي باستخدامه.")
            if not tmpl.is_contact_eligible(c, user=user):
                raise ValidationError(f"العميل '{c.name}' غير متوافق مع قالب الزيارة '{tmpl.display_name_ar}'.")

        plan_day, _ = PlannedVisitDay.objects.get_or_create(
            assignee=plan.assignee,
            date=plan.date,
            defaults={'created_by': user},
        )
        existing_contact_ids = set(
            PlannedVisitItem.objects.filter(plan_day=plan_day).values_list('contact_id', flat=True)
        )
        existing_visit_ids = set(
            Visit.objects.filter(owner=plan.assignee, date=plan.date, contact_id__in=clean_add_ids)
            .exclude(status='cancelled')
            .values_list('contact_id', flat=True)
        )
        blocked_ids = existing_contact_ids | existing_visit_ids

        location_settings = LocationSettings.get_settings()
        current_order = (PlannedVisitItem.objects.filter(plan=plan).aggregate(m=Max('order'))['m'] or 0)
        next_serial = (Visit.objects.aggregate(m=Max('serial_num'))['m'] or 1000)

        new_visit_approval = 'pending' if is_controlled_session else 'approved'
        new_approved_by = None if is_controlled_session else user
        new_approved_at = None if is_controlled_session else timezone.now()

        for cid in clean_add_ids:
            c = contacts_by_id.get(cid)
            if not c:
                continue
            if cid in blocked_ids:
                skipped_duplicates.append(c.name)
                continue
            tmpl = templates_cache[client_template_map[cid]]
            current_order += 1
            next_serial += 1

            visit = Visit(
                serial_num=next_serial,
                contact=c,
                template=tmpl,
                date=plan.date,
                status='planned',
                is_planned=True,
                approval_status=new_visit_approval,
                approved_by=new_approved_by,
                approved_at=new_approved_at,
                allowed_distance=location_settings.get_effective_tolerance(tmpl),
                owner=plan.assignee,
                created_by=user,
                plan=plan,
                location_verified=False,
                verification_status='unverified',
                location_status='زيارة مخططة (بانتظار بدء التنفيذ والتحقق من الموقع)',
            )
            visit._suppress_creation_notification = True
            visit.save()

            PlannedVisitItem.objects.create(
                plan_day=plan_day,
                order=current_order,
                contact=c,
                template=tmpl,
                plan=plan,
                notes='',
                visit=visit,
                is_executed=False,
            )
            ApprovalAuditLog.objects.create(
                record_type='visit',
                visit=visit,
                action='created',
                actor=user,
                status_before='',
                status_after=new_visit_approval,
                reason=f"إضافة زيارة ضمن تعديل الخطة {plan.plan_id} للعميل {c.name}",
                ip_address=request.META.get('REMOTE_ADDR') if request else None,
            )
            added_contacts.append(c.name)
            blocked_ids.add(cid)

    # 3. Reorder remaining items cleanly
    remaining_items = list(PlannedVisitItem.objects.filter(plan=plan).order_by('order', 'id'))
    if not remaining_items and not is_controlled_session:
        raise ValidationError("يجب أن تحتوي الخطة على زيارة واحدة على الأقل.")

    reordered = False
    if ordered_item_ids:
        order_ids = _parse_int_list(ordered_item_ids)
        by_id = {it.id: it for it in remaining_items}
        ordered_objs = [by_id[iid] for iid in order_ids if iid in by_id]
        seen_ids = {it.id for it in ordered_objs}
        for it in remaining_items:
            if it.id not in seen_ids:
                ordered_objs.append(it)
        for idx, it in enumerate(ordered_objs, start=1):
            if it.order != idx:
                it.order = idx
                it.save(update_fields=['order'])
                reordered = True
    else:
        for idx, it in enumerate(remaining_items, start=1):
            if it.order != idx:
                it.order = idx
                it.save(update_fields=['order'])

    # 4. Update comment, filter snapshot & approval state (for direct approver)
    update_fields = ['updated_at']
    if comment is not None:
        clean_comment = comment.strip()
        if not clean_comment:
            raise ValidationError("ملاحظات الخطة (Start) حقل إلزامي ولا يمكن تركها فارغة.")
        plan.comment = clean_comment
        update_fields.append('comment')

    if filter_snapshot is not None:
        plan.filter_snapshot = filter_snapshot
        update_fields.append('filter_snapshot')

    if not is_controlled_session and is_direct_approver:
        now = timezone.now()
        plan.approval_status = 'approved'
        plan.approved_by = user
        plan.approved_at = now
        plan.revision = (plan.revision or 1) + 1
        update_fields.extend(['approval_status', 'approved_by', 'approved_at', 'revision'])
        # Ensure all unstarted visits in the plan are approved without touching started/finished ones
        plan.visits.filter(status='planned').update(
            approval_status='approved',
            approved_by=user,
            approved_at=now,
        )

    plan.save(update_fields=list(dict.fromkeys(update_fields)))

    AuditLogService.log(
        action='update',
        action_type='VISIT_PLAN_UPDATED',
        module='activities',
        actor=user,
        request=request,
        record_id=plan.pk,
        record_name=f"VisitPlan #{plan.plan_id}",
        description=(
            f"تعديل خطة الزيارات #{plan.plan_id} "
            f"(إضافة: {len(added_contacts)}، حذف: {len(removed_contacts)}، إعادة ترتيب: {'نعم' if reordered else 'لا'})"
        ),
        previous_values={'comment': prev_comment},
        new_values={
            'comment': plan.comment,
            'added_contacts': added_contacts,
            'removed_contacts': removed_contacts,
            'reordered': reordered,
            'remaining_count': len(remaining_items),
            'edit_status': plan.edit_status,
            'approval_status': plan.approval_status,
            'revision': plan.revision,
        },
    )

    return {
        'plan': plan,
        'added_count': len(added_contacts),
        'removed_count': len(removed_contacts),
        'skipped_duplicates_count': len(skipped_duplicates),
        'reordered': reordered,
        'remaining_count': len(remaining_items),
    }


@transaction.atomic
def finish_plan_editing(plan_pk: int, user, request=None) -> VisitPlan:
    """
    Closes the controlled editing session and returns the plan to `pending` approval.
    Increments `plan.revision`, completes the `VisitPlanEditRequest`, and sends ONE
    plan-level notification to authorized approvers.
    """
    plan = VisitPlan.objects.select_for_update().select_related('assignee').get(pk=plan_pk)

    if not _is_plan_date_editable(plan):
        raise ValidationError("انتهى تاريخ هذه الخطة ولا يمكن إنهاء تعديلها أو إعادة إرسالها للاعتماد.")

    if plan.edit_status != 'editing':
        raise ValidationError("هذه الخطة ليست في وضع التعديل حالياً.")

    is_owner_editor = (plan.editing_by_id == user.id)
    is_approver_override = (
        has_perm_or_admin(user, 'activities:visits/approve')
        and can_user_access_object(user, plan, 'approve')
    )
    if not (is_owner_editor or is_approver_override):
        raise PermissionDenied("غير مصرح لك بإنهاء جلسة التعديل لهذه الخطة.")

    if not plan.planned_items.exists():
        raise ValidationError("لا يمكن إنهاء التعديل وخطة الزيارات فارغة. يرجى إضافة عميل واحد على الأقل.")

    now = timezone.now()
    plan.edit_status = 'none'
    plan.editing_by = None
    plan.editing_started_at = None
    plan.approval_status = 'pending'
    plan.approved_by = None
    plan.approved_at = None
    plan.revision = (plan.revision or 1) + 1
    plan.save(update_fields=[
        'edit_status', 'editing_by', 'editing_started_at',
        'approval_status', 'approved_by', 'approved_at', 'revision', 'updated_at',
    ])

    plan.visits.filter(status='planned').update(
        approval_status='pending',
        approved_by=None,
        approved_at=None,
    )

    VisitPlanEditRequest.objects.filter(plan=plan, status='approved').update(
        status='completed',
        completed_at=now,
        pending_plan_id=None,
    )

    AuditLogService.log(
        action='update',
        action_type='VISIT_PLAN_EDIT_FINISHED',
        module='activities',
        actor=user,
        request=request,
        record_id=plan.pk,
        record_name=f"VisitPlan #{plan.plan_id}",
        description=f"إنهاء تعديل خطة الزيارات #{plan.plan_id} (الإصدار #{plan.revision}) وإرسالها للاعتماد.",
        previous_values={'edit_status': 'editing'},
        new_values={'edit_status': 'none', 'approval_status': 'pending', 'revision': plan.revision},
    )

    actor_name = (getattr(user, 'name', '') or user.username).strip()
    _emit_plan_notification(
        event_code='activities.plan_submitted',
        plan=plan,
        actor=user,
        title=f"خطة زيارات معدلة #{plan.plan_id} بانتظار الاعتماد",
        body=f"أنهى {actor_name} تعديل خطة الزيارات #{plan.plan_id} بتاريخ {plan.date.strftime('%Y-%m-%d')} وأرسلها للاعتماد.",
        dedupe_key=f"plan_edit_finished:{plan.pk}:r{plan.revision}",
    )
    return plan


@transaction.atomic
def cancel_plan_editing(plan_pk: int, user, reason: str = '', request=None) -> VisitPlan:
    """
    Allows an authorized approver to safely resolve an abandoned/stuck editing session.
    The plan returns to `pending` approval (never silently activates!).
    """
    plan = VisitPlan.objects.select_for_update().select_related('assignee').get(pk=plan_pk)
    if not has_perm_or_admin(user, 'activities:visits/approve') or not can_user_access_object(user, plan, 'approve'):
        raise PermissionDenied("عذراً، لا تملك صلاحية إنهاء أو إلغاء جلسة التعديل.")
    if plan.edit_status != 'editing':
        raise ValidationError("هذه الخطة ليست في وضع التعديل حالياً.")

    prev_editor_id = plan.editing_by_id
    clean_reason = (reason or '').strip() or 'إغلاق جلسة تعديل معلقة بواسطة المشرف'
    plan.edit_status = 'none'
    plan.editing_by = None
    plan.editing_started_at = None
    plan.approval_status = 'pending'
    plan.approved_by = None
    plan.approved_at = None
    plan.save(update_fields=[
        'edit_status', 'editing_by', 'editing_started_at',
        'approval_status', 'approved_by', 'approved_at', 'updated_at',
    ])

    VisitPlanEditRequest.objects.filter(plan=plan, status='approved').update(
        status='cancelled',
        decision_notes=clean_reason,
        pending_plan_id=None,
    )

    AuditLogService.log(
        action='update',
        action_type='VISIT_PLAN_EDIT_CANCELLED',
        module='activities',
        actor=user,
        request=request,
        record_id=plan.pk,
        record_name=f"VisitPlan #{plan.plan_id}",
        description=f"إغلاق جلسة تعديل معلقة للخطة #{plan.plan_id}: {clean_reason}",
        previous_values={'edit_status': 'editing', 'editing_by_id': prev_editor_id},
        new_values={'edit_status': 'none', 'approval_status': 'pending', 'reason': clean_reason},
        reason=clean_reason,
    )
    return plan


# =====================================================================
# PLAN COPY WORKFLOW (`activities:planned/copy`)
# =====================================================================

def get_copyable_source_plans(user, assignee_id=None, date_from=None, date_to=None):
    """
    Returns VisitPlans eligible to be copied by `user`:
    1. User holds `activities:planned/copy`
    2. Plan is within `user`'s `activities` VIEW scope (`get_scoped_queryset(..., 'visitplan', 'view')`)
    3. Plan is not currently disabled in `editing` mode
    4. Plan contains at least ONE contact eligible for `user` (`get_visit_eligible_contacts_queryset`)
    """
    if not has_perm_or_admin(user, 'activities:planned/copy'):
        return VisitPlan.objects.none()

    eligible_contacts = get_visit_eligible_contacts_queryset(
        Contact.objects.exclude(status='inactive'),
        user,
    )
    qs = (
        get_scoped_queryset(VisitPlan.objects.all(), user, 'visitplan', 'view')
        .exclude(edit_status='editing')
        .filter(planned_items__contact__in=eligible_contacts)
        .select_related('assignee')
        .prefetch_related('planned_items__contact', 'planned_items__template')
        .distinct()
        .order_by('-date', '-id')
    )
    if assignee_id and str(assignee_id).isdigit():
        qs = qs.filter(assignee_id=int(assignee_id))
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)
    return qs


def can_user_copy_plan(user, plan: VisitPlan, eligible_contact_ids=None) -> bool:
    """Fast per-plan authorization check for rendering the Copy icon button without N+1 queries."""
    if not user or not user.is_authenticated or not plan:
        return False
    if not has_perm_or_admin(user, 'activities:planned/copy'):
        return False
    if plan.edit_status == 'editing':
        return False
    if not can_user_access_object(user, plan, 'view'):
        return False
    if eligible_contact_ids is not None:
        return any(it.contact_id in eligible_contact_ids for it in plan.planned_items.all())
    return get_copyable_source_plans(user).filter(pk=plan.pk).exists()


@transaction.atomic
def copy_visit_plan(
    *,
    source_plan_pk: int,
    target_date,
    contact_ids: List[int],
    notes: str,
    templates_by_type: Optional[Dict[str, str]],
    fallback_template_id: str,
    user,
    filter_snapshot: Optional[Dict[str, Any]] = None,
    request=None,
) -> Dict[str, Any]:
    """
    Creates a brand-new VisitPlan for `user` by copying selected eligible customers
    from `source_plan`. Strictly enforces:
    - `activities:planned/copy` permission
    - `source_plan` in `user`'s copyable scope
    - Every submitted `contact_id` is in BOTH `source_plan.planned_items` AND `get_visit_eligible_contacts_queryset(user)`
    - `target_date >= today`
    - Template eligibility for `user` & contact
    - Duplicate prevention for `(user, target_date)`
    - Standard creation approval rules (`activities:visits/approve` -> approved, else pending)
    """
    if not has_perm_or_admin(user, 'activities:planned/copy'):
        raise PermissionDenied("عذراً، لا تملك صلاحية نسخ خطط الزيارات.")

    if target_date < timezone.localdate():
        raise ValidationError("لا يمكن نسخ خطة زيارات إلى تاريخ سابق.")

    clean_notes = (notes or '').strip()
    if not clean_notes:
        raise ValidationError("يرجى إدخال ملاحظات عامة لخطة هذا اليوم (حقل إلزامي).")

    source_plan = get_copyable_source_plans(user).filter(pk=source_plan_pk).first()
    if not source_plan:
        raise PermissionDenied("الخطة المصدر غير موجودة أو تقع خارج نطاق صلاحياتك الجغرافية.")

    clean_contact_ids = _parse_int_list(contact_ids)
    if not clean_contact_ids:
        raise ValidationError("يرجى اختيار عميل واحد على الأقل لنسخه إلى خطتك الجديدة.")

    # Source plan items ordered by source plan's relative order
    source_items = list(
        PlannedVisitItem.objects.filter(plan=source_plan)
        .select_related('contact', 'template')
        .order_by('order', 'id')
    )
    source_contact_ids_ordered = [it.contact_id for it in source_items]
    source_contact_id_set = set(source_contact_ids_ordered)
    source_template_by_contact = {it.contact_id: it.template for it in source_items}

    # Verify every submitted contact belongs to source_plan
    for cid in clean_contact_ids:
        if cid not in source_contact_id_set:
            raise PermissionDenied("تم إرسال عميل غير موجود ضمن الخطة المصدر.")

    # Verify every submitted contact is eligible for `user`
    eligible_qs = get_visit_eligible_contacts_queryset(
        Contact.objects.filter(pk__in=clean_contact_ids).exclude(status='inactive').select_related('area', 'brick'),
        user,
    )
    eligible_contacts = {c.id: c for c in eligible_qs}
    if len(eligible_contacts) != len(clean_contact_ids):
        raise PermissionDenied("أحد العملاء المحددين غير نشط أو يقع خارج نطاقك الجغرافي المصرح به.")

    # Preserve source plan's relative ordering for the selected contacts
    selected_set = set(clean_contact_ids)
    ordered_selected_ids = [cid for cid in source_contact_ids_ordered if cid in selected_set]

    # Resolve & validate templates (explicit selection -> fallback to source item template if user-eligible)
    t_map = dict(templates_by_type or {})
    needed_template_ids = set()
    client_template_map = {}
    for cid in ordered_selected_ids:
        c = eligible_contacts[cid]
        c_type = (c.account_type or '').strip()
        t_id = (
            t_map.get(c_type)
            or t_map.get(c_type.lower())
            or t_map.get('__default__')
            or fallback_template_id
        )
        if not t_id:
            src_tmpl = source_template_by_contact.get(cid)
            if src_tmpl and src_tmpl.active and src_tmpl.is_user_eligible(user) and src_tmpl.is_contact_eligible(c, user=user):
                t_id = str(src_tmpl.id)
        if not t_id or not str(t_id).isdigit():
            raise ValidationError(f"اختيار قالب الزيارة إلزامي لمجموعة العملاء من نوع '{c_type or 'عام'}' ({c.name}).")
        needed_template_ids.add(int(t_id))
        client_template_map[cid] = int(t_id)

    templates_cache = {
        t.id: t for t in VisitTemplate.objects.filter(id__in=needed_template_ids, active=True).prefetch_related('restricted_roles')
    }
    for cid in ordered_selected_ids:
        c = eligible_contacts[cid]
        tmpl = templates_cache.get(client_template_map[cid])
        if not tmpl:
            raise ValidationError(f"قالب الزيارة المحدد للعميل '{c.name}' غير موجود أو غير نشط.")
        if not tmpl.is_user_eligible(user):
            raise PermissionDenied(f"قالب الزيارة '{tmpl.display_name_ar}' غير مصرح لدورك الوظيفي باستخدامه.")
        if not tmpl.is_contact_eligible(c, user=user):
            raise ValidationError(f"العميل '{c.name}' غير متوافق مع قالب الزيارة '{tmpl.display_name_ar}'.")

    plan_day, _ = PlannedVisitDay.objects.get_or_create(
        assignee=user,
        date=target_date,
        defaults={'created_by': user},
    )

    has_approval_perm = has_perm_or_admin(user, 'activities:visits/approve')
    plan_approval_status = 'approved' if has_approval_perm else 'pending'
    plan_approved_by = user if has_approval_perm else None
    plan_approved_at = timezone.now() if has_approval_perm else None

    new_plan = VisitPlan.objects.create(
        assignee=user,
        date=target_date,
        comment=clean_notes,
        approval_status=plan_approval_status,
        approved_by=plan_approved_by,
        approved_at=plan_approved_at,
        copied_from=source_plan,
        filter_snapshot=filter_snapshot or {},
        templates_snapshot=t_map,
        created_by=user,
    )

    existing_contact_ids = set(
        PlannedVisitItem.objects.filter(plan_day=plan_day).values_list('contact_id', flat=True)
    )
    existing_visit_ids = set(
        Visit.objects.filter(owner=user, date=target_date, contact_id__in=ordered_selected_ids)
        .exclude(status='cancelled')
        .values_list('contact_id', flat=True)
    )
    blocked_ids = existing_contact_ids | existing_visit_ids

    location_settings = LocationSettings.get_settings()
    current_order = plan_day.items.count()
    next_serial = (Visit.objects.aggregate(m=Max('serial_num'))['m'] or 1000)

    created_items = []
    skipped_duplicates = []
    for cid in ordered_selected_ids:
        c = eligible_contacts[cid]
        if cid in blocked_ids:
            skipped_duplicates.append(c.name)
            continue
        tmpl = templates_cache[client_template_map[cid]]
        current_order += 1
        next_serial += 1

        visit = Visit(
            serial_num=next_serial,
            contact=c,
            template=tmpl,
            date=target_date,
            status='planned',
            is_planned=True,
            approval_status=plan_approval_status,
            approved_by=plan_approved_by,
            approved_at=plan_approved_at,
            allowed_distance=location_settings.get_effective_tolerance(tmpl),
            owner=user,
            created_by=user,
            plan=new_plan,
            location_verified=False,
            verification_status='unverified',
            location_status='زيارة مخططة (بانتظار بدء التنفيذ والتحقق من الموقع)',
        )
        visit._suppress_creation_notification = True
        visit.save()

        item = PlannedVisitItem.objects.create(
            plan_day=plan_day,
            order=current_order,
            contact=c,
            template=tmpl,
            plan=new_plan,
            notes='',
            visit=visit,
            is_executed=False,
        )
        ApprovalAuditLog.objects.create(
            record_type='visit',
            visit=visit,
            action='created',
            actor=user,
            status_before='',
            status_after=plan_approval_status,
            reason=f"نسخ زيارة مخططة من الخطة {source_plan.plan_id} إلى الخطة الجديدة {new_plan.plan_id}",
            ip_address=request.META.get('REMOTE_ADDR') if request else None,
        )
        created_items.append(item)
        blocked_ids.add(cid)

    if not created_items:
        new_plan.delete()
        raise ValidationError(
            f"جميع العملاء المحددين ({len(skipped_duplicates)}) لديهم زيارات مضافة بالفعل في يوم {target_date.strftime('%Y-%m-%d')}."
        )

    AuditLogService.log(
        action='create',
        action_type='VISIT_PLAN_COPIED',
        module='activities',
        actor=user,
        request=request,
        record_id=new_plan.pk,
        record_name=f"VisitPlan #{new_plan.plan_id}",
        description=(
            f"نسخ خطة زيارات من #{source_plan.plan_id} ({source_plan.assignee.username}) "
            f"إلى خطة جديدة #{new_plan.plan_id} ({len(created_items)} زيارة ليوم {target_date.strftime('%Y-%m-%d')})"
        ),
        new_values={
            'new_plan_id': new_plan.plan_id,
            'source_plan_pk': source_plan.pk,
            'source_plan_id': source_plan.plan_id,
            'source_assignee_id': source_plan.assignee_id,
            'date': target_date.strftime('%Y-%m-%d'),
            'copied_count': len(created_items),
            'skipped_duplicates_count': len(skipped_duplicates),
            'approval_status': plan_approval_status,
        },
    )

    # Notify approvers when the copied plan requires approval (or inform on creation)
    actor_name = (getattr(user, 'name', '') or user.username).strip()
    _emit_plan_notification(
        event_code='activities.plan_submitted',
        plan=new_plan,
        actor=user,
        title=(
            f"خطة زيارات منسوخة #{new_plan.plan_id} بانتظار الاعتماد"
            if plan_approval_status == 'pending'
            else f"تم إنشاء خطة زيارات منسوخة #{new_plan.plan_id}"
        ),
        body=(
            f"نسخ {actor_name} خطة زيارات جديدة #{new_plan.plan_id} ({len(created_items)} زيارة) ليوم {target_date.strftime('%Y-%m-%d')}."
        ),
        dedupe_key=f"plan_copied:{new_plan.pk}",
    )

    return {
        'plan': new_plan,
        'created_count': len(created_items),
        'skipped_duplicates_count': len(skipped_duplicates),
    }


# =====================================================================
# ENTIRE PLAN DELETION (`activities:visits/delete`, ATOMIC)
# =====================================================================

def can_user_delete_plan(user, plan: VisitPlan) -> bool:
    """
    Returns True if `user` holds `activities:visits/delete` AND has delete DataScope
    on `plan`. Used for UI visibility only; backend always re-validates atomically.
    """
    if not user or not user.is_authenticated or not plan:
        return False
    if not has_perm_or_admin(user, 'activities:visits/delete'):
        return False
    return bool(can_user_access_object(user, plan, 'delete'))


@transaction.atomic
def delete_visit_plan(plan_pk: int, user, reason: str = '', request=None) -> Dict[str, Any]:
    """
    Atomically deletes a VisitPlan and all its associated unexecuted planned visits.
    Rules:
    - Enforces `activities:visits/delete` + object-level `delete` DataScope on `plan`.
    - Locks the plan, its `PlannedVisitItem`s, and linked `Visit`s (`select_for_update()`).
    - Preserves executed/started visits: if ANY associated visit has started or finished
      (`status != 'planned'` or `ended_at is not None`), rejects the entire operation
      atomically with `ValidationError` so no historical execution data is lost.
    - Records comprehensive `VISIT_PLAN_DELETED` `SecurityAuditLog` with full snapshot.
    """
    if not has_perm_or_admin(user, 'activities:visits/delete'):
        raise PermissionDenied("عذراً، لا تملك صلاحية حذف خطط الزيارات (يتطلب صلاحية حذف الزيارات).")

    plan = VisitPlan.objects.select_for_update().select_related('assignee', 'created_by').get(pk=plan_pk)

    if not can_user_access_object(user, plan, 'delete'):
        raise PermissionDenied("غير مصرح لك بحذف خطة زيارات خارج نطاق صلاحياتك أو منطقتك الجغرافية.")

    items = list(
        PlannedVisitItem.objects.select_for_update()
        .filter(plan=plan)
        .select_related('contact', 'visit')
    )
    visit_ids_from_items = {it.visit_id for it in items if it.visit_id}
    linked_visits = list(
        Visit.objects.select_for_update()
        .filter(Q(plan=plan) | Q(pk__in=visit_ids_from_items))
        .select_related('contact', 'owner')
    )

    # Protect executed/started visits atomically (all-or-nothing)
    executed_visits = [
        v for v in linked_visits
        if v.status != 'planned' or v.ended_at is not None
    ]
    if executed_visits:
        sample = '، '.join(
            f"#{v.serial_num} ({v.contact.name})" for v in executed_visits[:5]
        )
        extra = f" و({len(executed_visits) - 5}) أخرى" if len(executed_visits) > 5 else ''
        raise ValidationError(
            f"لا يمكن حذف الخطة #{plan.plan_id} لأنها تحتوي على {len(executed_visits)} زيارة بدأ تنفيذها أو اكتملت "
            f"ويجب الحفاظ على سجلها التاريخي: {sample}{extra}."
        )

    # Defense-in-depth: verify user has delete scope on every associated visit
    for v in linked_visits:
        if not can_user_access_object(user, v, 'delete'):
            raise PermissionDenied(
                f"غير مصرح لك بحذف الزيارة #{v.serial_num} المرتبطة بالخطة خارج نطاقك الجغرافي."
            )

    clean_reason = (reason or '').strip()
    snapshot = {
        'plan_pk': plan.pk,
        'plan_id': plan.plan_id,
        'assignee_id': plan.assignee_id,
        'assignee_username': plan.assignee.username if plan.assignee else '',
        'date': plan.date.strftime('%Y-%m-%d'),
        'approval_status': plan.approval_status,
        'edit_status': plan.edit_status,
        'comment': plan.comment or '',
        'revision': plan.revision,
        'deleted_items_count': len(items),
        'deleted_visits_count': len(linked_visits),
        'deleted_visit_ids': [v.pk for v in linked_visits],
        'deleted_visit_serials': [v.serial_num for v in linked_visits],
        'reason': clean_reason,
    }

    # Delete planned items and linked unstarted visits, then delete the plan itself
    for it in items:
        it.delete()
    for v in linked_visits:
        v.delete()
    plan.delete()

    AuditLogService.log(
        action='delete',
        action_type='VISIT_PLAN_DELETED',
        module='activities',
        actor=user,
        request=request,
        record_id=snapshot['plan_pk'],
        record_name=f"VisitPlan #{snapshot['plan_id']}",
        description=(
            f"حذف خطة الزيارات #{snapshot['plan_id']} ليوم {snapshot['date']} "
            f"مع {snapshot['deleted_visits_count']} زيارة مخططة مرتبطة"
            + (f" — السبب: {clean_reason}" if clean_reason else '')
        ),
        previous_values=snapshot,
        reason=clean_reason,
    )

    return snapshot

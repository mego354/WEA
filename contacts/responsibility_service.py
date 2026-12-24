"""
Centralized Brick-Based Contact Responsibility & Representative Eligibility Service.

Single source of truth for:
- Determining which users qualify as eligible responsible representatives:
    active User (`is_active=True`) + active Role (`role__is_active=True`) + `role__is_rep=True`
  (zero hardcoded role names; respects Role Settings and Django Admin changes immediately).
- Resolving contact -> authoritative brick (`Contact.brick`, falling back ONLY to
  `ContactAddress(is_main=True).brick` when `Contact.brick` is empty).
- Batch O(1) mapping of contacts to their responsible representative display names
  within the requesting viewer's DataScope (zero N+1 queries, zero peer-rep leakage),
  with optional per-responsible qualifying visit counts for visit/coverage reports.
"""

from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from django.db.models import QuerySet

from accounts.models import Role, User
from accounts.permissions import get_visible_assignees_queryset
from accounts.scope_service import ScopeResolutionService
from contacts.models import ContactAddress
from master_data.models import Area


_SQLITE_SAFE_CHUNK_SIZE = 450


def _chunks(items: Sequence, size: int = _SQLITE_SAFE_CHUNK_SIZE):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def get_eligible_responsible_roles_queryset() -> QuerySet:
    """Return active roles marked as representative (`is_rep=True`)."""
    return Role.objects.filter(is_active=True, is_rep=True).order_by('id')


def get_eligible_responsible_users_queryset(
    viewer=None,
    module: str = 'contacts',
) -> QuerySet:
    """
    Return active Users holding an active Role with `is_rep=True`, strictly
    bounded by `viewer`'s authorized DataScope when `viewer` is supplied.
    """
    base_qs = (
        User.objects.filter(
            is_active=True,
            role__isnull=False,
            role__is_active=True,
            role__is_rep=True,
        )
        .select_related('role')
        .order_by('name', 'username', 'id')
    )
    if viewer is None:
        return base_qs
    if not getattr(viewer, 'is_authenticated', False) or not getattr(viewer, 'is_active', False):
        return User.objects.none()

    visible_qs = get_visible_assignees_queryset(viewer, module=module)
    return (
        visible_qs.filter(
            is_active=True,
            role__isnull=False,
            role__is_active=True,
            role__is_rep=True,
        )
        .select_related('role')
        .order_by('name', 'username', 'id')
    )


def _extract_contact_info(item) -> Tuple[Optional[int], Optional[int], Optional[int], bool]:
    """
    Extract `(contact_id, direct_brick_id, prefetched_main_addr_brick_id, has_prefetched_addresses)`
    from either a `Contact` model instance or a dict-like row.
    """
    if isinstance(item, dict):
        cid = item.get('contact_id') if item.get('contact_id') is not None else item.get('id')
        brick_id = item.get('brick_id')
        return (int(cid) if cid is not None else None), (int(brick_id) if brick_id is not None else None), None, False

    cid = getattr(item, 'pk', None) or getattr(item, 'id', None)
    brick_id = getattr(item, 'brick_id', None)
    prefetched_cache = getattr(item, '_prefetched_objects_cache', None) or {}
    if 'addresses' in prefetched_cache:
        main_brick_id = None
        for addr in prefetched_cache['addresses']:
            if getattr(addr, 'is_main', False) and getattr(addr, 'brick_id', None):
                main_brick_id = addr.brick_id
                break
        return cid, brick_id, main_brick_id, True

    return cid, brick_id, None, False


def resolve_responsible_users_map_for_contacts(
    contacts: Iterable,
    *,
    viewer=None,
    module: str = 'contacts',
) -> Dict[int, List[Tuple[int, str]]]:
    """
    Resolve `{contact_id: [(user_id, display_name), ...]}` in constant O(1) queries
    with respect to contact count (chunked for SQLite parameter limits).

    Rules:
    1. Authoritative brick is `Contact.brick_id`.
    2. If `Contact.brick_id` is None, fall back ONLY to `ContactAddress(is_main=True).brick_id`.
       Secondary addresses are never unioned.
    3. Match active users with active `Role.is_rep=True` assigned to that brick via
       `User.assigned_areas`. Governorate-only assigned users (users with parent governorate
       in `assigned_areas` and ZERO specific subareas assigned) cover all child bricks,
       mirroring `ScopeResolutionService.get_user_brick_ids()`.
    4. When `viewer` is provided, restrict candidate users to `viewer`'s authorized DataScope
       so OWN/BRICK-scoped representatives never see peer representatives.
    5. Deduplicate users and sort deterministically by display name then user ID.
    """
    contact_list = list(contacts or [])
    if not contact_list:
        return {}

    contact_brick_map: Dict[int, Optional[int]] = {}
    need_main_addr_ids: List[int] = []

    for item in contact_list:
        cid, direct_brick_id, prefetched_main_brick_id, has_prefetched = _extract_contact_info(item)
        if cid is None:
            continue
        if direct_brick_id is not None:
            contact_brick_map[cid] = direct_brick_id
        elif has_prefetched:
            contact_brick_map[cid] = prefetched_main_brick_id
        else:
            contact_brick_map[cid] = None
            need_main_addr_ids.append(cid)

    if not contact_brick_map:
        return {}

    # 1. Batch-fetch main-address brick fallback ONLY for contacts missing Contact.brick_id
    if need_main_addr_ids:
        unique_missing = list(dict.fromkeys(need_main_addr_ids))
        for chunk in _chunks(unique_missing):
            for cid, addr_brick_id in (
                ContactAddress.objects.filter(
                    contact_id__in=chunk,
                    is_main=True,
                    brick_id__isnull=False,
                )
                .order_by('id')
                .values_list('contact_id', 'brick_id')
            ):
                if contact_brick_map.get(cid) is None:
                    contact_brick_map[cid] = addr_brick_id

    resolved_brick_ids: Set[int] = {bid for bid in contact_brick_map.values() if bid is not None}
    if not resolved_brick_ids:
        return {cid: [] for cid in contact_brick_map}

    # 2. Fetch parent governorate IDs for resolved bricks (1 query)
    brick_parent_map: Dict[int, Optional[int]] = {}
    brick_id_list = sorted(resolved_brick_ids)
    for chunk in _chunks(brick_id_list):
        for bid, parent_id in Area.objects.filter(id__in=chunk).values_list('id', 'parent_id'):
            brick_parent_map[bid] = parent_id

    parent_gov_ids: Set[int] = {pid for pid in brick_parent_map.values() if pid is not None}
    target_area_ids: List[int] = sorted(resolved_brick_ids | parent_gov_ids)

    # 3. Determine viewer-allowed user IDs (DataScope guard)
    viewer_allowed_user_ids: Optional[Set[int]] = None
    if viewer is not None:
        if not getattr(viewer, 'is_authenticated', False) or not getattr(viewer, 'is_active', False):
            return {cid: [] for cid in contact_brick_map}
        is_super = bool(getattr(viewer, 'is_superuser', False) or getattr(viewer, 'is_super_admin', False))
        if not is_super:
            view_scope = ScopeResolutionService.get_user_scope(viewer, module, 'view')
            if view_scope != 'all':
                viewer_allowed_user_ids = set(
                    get_visible_assignees_queryset(viewer, module=module).values_list('id', flat=True)
                )
                if not viewer_allowed_user_ids:
                    return {cid: [] for cid in contact_brick_map}

    # 4. Single batch M2M query for eligible active reps assigned to target bricks / parent govs
    through_model = User.assigned_areas.through
    direct_brick_users: Dict[int, List[Tuple[int, str]]] = defaultdict(list)
    gov_users_candidates: Dict[int, List[Tuple[int, str]]] = defaultdict(list)
    gov_candidate_user_ids: Set[int] = set()

    for chunk in _chunks(target_area_ids):
        qs = through_model.objects.filter(
            area_id__in=chunk,
            user__is_active=True,
            user__role__isnull=False,
            user__role__is_active=True,
            user__role__is_rep=True,
        )
        if viewer_allowed_user_ids is not None:
            qs = qs.filter(user_id__in=viewer_allowed_user_ids)

        for area_id, area_parent_id, uid, u_name, u_username in qs.values_list(
            'area_id', 'area__parent_id', 'user_id', 'user__name', 'user__username'
        ):
            display = (u_name or '').strip() or (u_username or '').strip()
            if not display:
                continue
            if area_parent_id is not None:
                direct_brick_users[area_id].append((uid, display))
            else:
                gov_users_candidates[area_id].append((uid, display))
                gov_candidate_user_ids.add(uid)

    # 5. Mirror ScopeResolutionService.get_user_brick_ids():
    # A user assigned to a governorate ONLY covers all child bricks if they have ZERO specific subareas assigned.
    users_with_specific_bricks: Set[int] = set()
    if gov_candidate_user_ids:
        for chunk in _chunks(sorted(gov_candidate_user_ids)):
            users_with_specific_bricks.update(
                through_model.objects.filter(
                    user_id__in=chunk,
                    area__parent_id__isnull=False,
                ).values_list('user_id', flat=True)
            )

    # 6. Build deterministic sorted [(uid, display_name), ...] per brick_id
    brick_users_cache: Dict[int, List[Tuple[int, str]]] = {}
    for bid in resolved_brick_ids:
        matched: Dict[int, str] = {}
        for uid, display in direct_brick_users.get(bid, ()):
            matched[uid] = display
        parent_id = brick_parent_map.get(bid)
        if parent_id is not None:
            for uid, display in gov_users_candidates.get(parent_id, ()):
                if uid not in users_with_specific_bricks:
                    matched[uid] = display
        if matched:
            brick_users_cache[bid] = sorted(
                matched.items(),
                key=lambda kv: (kv[1].casefold(), kv[1], kv[0]),
            )
        else:
            brick_users_cache[bid] = []

    return {
        cid: (brick_users_cache.get(bid, []) if bid is not None else [])
        for cid, bid in contact_brick_map.items()
    }


def resolve_responsible_map_for_contacts(
    contacts: Iterable,
    *,
    viewer=None,
    module: str = 'contacts',
    empty_value: str = '',
    separator: str = '، ',
) -> Dict[int, str]:
    """
    Resolve `{contact_id: "اسم المندوب 1، اسم المندوب 2"}` in constant O(1) queries.
    """
    users_map = resolve_responsible_users_map_for_contacts(
        contacts, viewer=viewer, module=module
    )
    return {
        cid: (separator.join(name for _, name in users) if users else empty_value)
        for cid, users in users_map.items()
    }


def format_responsible_with_visit_counts(
    responsible_users_map: Dict[int, List[Tuple[int, str]]],
    visit_counts_by_contact_user: Dict[Tuple[int, int], int],
    *,
    empty_value: str = '—',
    separator: str = '، ',
) -> Dict[int, str]:
    """
    Format each contact's eligible responsible users with their qualifying completed
    visit counts for that contact in the active report period:
        e.g. "أحمد علي (3)، سارة محمد (1)" or "أحمد علي (0)"
    """
    out: Dict[int, str] = {}
    for cid, users in responsible_users_map.items():
        if not users:
            out[cid] = empty_value
        else:
            out[cid] = separator.join(
                f"{name} ({int(visit_counts_by_contact_user.get((cid, uid), 0))})"
                for uid, name in users
            )
    return out

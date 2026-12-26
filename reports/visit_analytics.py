"""
Centralized Visit & Field Performance Analytics Engine for Commercial ERP/CRM.

Single source of truth for:
- Confirmed business rules (qualifying completed visits, planned/unplanned splits,
  working days, average visits/day, eligible/visited/unvisited accounts, dynamic
  configurable AccountTypeReportGroup rollups, continuous daily activity series).
- Strict RBAC/ABAC DataScope enforcement via `ScopeResolutionService` and
  `get_scoped_queryset` (zero unscoped queries, zero cross-area leaks, zero IDOR).
- Set-based SQL aggregations eliminating per-representative N+1 query loops.
"""

import calendar
import datetime
from collections import defaultdict
from decimal import Decimal

from django.db.models import (
    Count,
    Exists,
    IntegerField,
    Max,
    Min,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User
from accounts.permissions import (
    get_scoped_queryset,
    get_visible_assignees_queryset,
)
from accounts.scope_service import ScopeResolutionService
from activities.models import PlannedVisitItem, Visit
from contacts.models import Contact
from master_data.date_filter_utils import (
    PRESET_LABELS_AR,
    resolve_date_range,
)
from master_data.filter_utils import (
    parse_multi_int,
    parse_multi_str,
    parse_single_int,
)
from master_data.models import AccountTypeReportGroup, Area
from master_data.services import SettingsService


# ==============================================================================
# CANONICAL CONFIRMED BUSINESS-RULE PREDICATES
# ==============================================================================

# 2.1 Qualifying Completed (Counted) Visit:
#     status='finished', approval_status != 'disapproved', and NOT explicitly unsuccessful
#     (explicit successful answers, missing/invalid answers, and historical is_successful=True remain counted;
#      explicit unsuccessful answers and historical is_successful=False are excluded).
COMPLETED_VISIT_Q = (
    Q(status='finished')
    & ~Q(approval_status='disapproved')
    & ~Q(outcome_eligibility='unsuccessful')
)

# Separate statistic: Unsuccessful Finished Visits (non-disapproved finished visits excluded from counted totals)
UNSUCCESSFUL_FINISHED_VISIT_Q = (
    Q(status='finished', outcome_eligibility='unsuccessful')
    & ~Q(approval_status='disapproved')
)

# 2.2 Planned Visits (excludes unstarted visits belonging to disabled editing plans)
PLANNED_COMPLETED_Q = (
    Q(is_planned=True, status='finished')
    & ~Q(approval_status='disapproved')
    & ~Q(outcome_eligibility='unsuccessful')
)
PLANNED_INCOMPLETE_Q = (
    Q(is_planned=True, status__in=['planned', 'started'])
    & ~Q(approval_status='disapproved')
    & ~(Q(status='planned') & Q(plan__edit_status='editing'))
)

# 2.3 Unplanned Visits
UNPLANNED_COMPLETED_Q = (
    Q(is_planned=False, status='finished')
    & ~Q(approval_status='disapproved')
    & ~Q(outcome_eligibility='unsuccessful')
)
UNPLANNED_IN_PROGRESS_Q = Q(is_planned=False, status='started') & ~Q(approval_status='disapproved')

# Legacy unlinked PlannedVisitItem (prevents double-counting items already linked to a Visit)
UNLINKED_PLANNED_ITEM_Q = (
    Q(visit__isnull=True, is_executed=False)
    & (Q(plan__isnull=True) | (~Q(plan__approval_status='disapproved') & ~Q(plan__edit_status='editing')))
)

# 2.8 Eligible Accounts: active customers & leads (excluding inactive)
ACTIVE_ELIGIBLE_ACCOUNT_Q = Q(is_customer=True) & ~Q(status='inactive')

ARABIC_WEEKDAYS = ['الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد']
UNCLASSIFIED_GROUP_CODE = 'unclassified'
UNCLASSIFIED_GROUP_NAME = 'أنواع أخرى غير مصنفة'


def safe_div(numerator, denominator, precision=2, default=0.0):
    num = float(numerator or 0)
    den = float(denominator or 0)
    if den == 0:
        return default
    return round(num / den, precision)


def compute_prior_period(start_date, end_date, preset):
    """Compute a deterministic prior comparison window matching the selected period."""
    if not start_date or not end_date:
        return start_date, end_date
    if preset in ('this_month', 'last_month'):
        prev_end = start_date - datetime.timedelta(days=1)
        prev_start = prev_end.replace(day=1)
        return prev_start, prev_end
    if preset in ('year', 'this_year'):
        try:
            return start_date.replace(year=start_date.year - 1), end_date.replace(year=end_date.year - 1)
        except ValueError:
            return start_date.replace(year=start_date.year - 1), end_date.replace(year=end_date.year - 1, day=28)
    span_days = max(0, (end_date - start_date).days)
    prev_end = start_date - datetime.timedelta(days=1)
    prev_start = prev_end - datetime.timedelta(days=span_days)
    return prev_start, prev_end


def _authorized_geo_sets(user):
    """Return authorized governorate IDs and brick ID->parent_id map across activities & contacts."""
    gov_act = ScopeResolutionService.get_scoped_choices(user, 'governorates', 'activities')
    gov_con = ScopeResolutionService.get_scoped_choices(user, 'governorates', 'contacts')
    auth_gov_ids = set(gov_act.values_list('id', flat=True)) | set(gov_con.values_list('id', flat=True))

    brick_act = ScopeResolutionService.get_scoped_choices(user, 'bricks', 'activities')
    brick_con = ScopeResolutionService.get_scoped_choices(user, 'bricks', 'contacts')
    auth_bricks = dict(brick_act.values_list('id', 'parent_id'))
    auth_bricks.update(dict(brick_con.values_list('id', 'parent_id')))
    return auth_gov_ids, auth_bricks


def _build_reps_contacts_q(rep_users):
    """Build union Q across one or more selected representatives' portfolios."""
    combined = Q()
    for rep_user in (rep_users or []):
        if rep_user is not None:
            combined |= _build_rep_contacts_q(rep_user)
    return combined


def _build_rep_contacts_q(rep_user):
    """
    Build the Q filter identifying active accounts belonging to `rep_user`'s portfolio:
    direct assignment (`assigned_team`), creator (`created_by`), or assigned territory
    (assigned bricks / assigned governorates).
    """
    q = Q(assigned_team__id=rep_user.id) | Q(created_by_id=rep_user.id)
    area_rows = list(rep_user.assigned_areas.values_list('id', 'parent_id'))
    brick_ids = [aid for aid, pid in area_rows if pid is not None]
    gov_ids = [aid for aid, pid in area_rows if pid is None]
    if brick_ids:
        q |= Q(brick_id__in=brick_ids) | Q(addresses__brick_id__in=brick_ids)
    if gov_ids:
        q |= (
            Q(area_id__in=gov_ids)
            | Q(brick__parent_id__in=gov_ids)
            | Q(addresses__area_id__in=gov_ids)
            | Q(addresses__brick__parent_id__in=gov_ids)
        )
    return q


def resolve_performance_filters(request, default_preset='this_month', include_ui_options=True):
    """
    Unified, strictly server-validated filter resolver for performance & visit reports.
    Safely parses all query parameters, enforces DataScope boundaries, never raises HTTP 500
    on malformed inputs, and returns structured resolved filters + UI choices + chips.
    """
    user = request.user
    params = request.GET

    start_date, end_date, active_preset, start_str, end_str = resolve_date_range(
        request, default_preset=default_preset
    )
    if not start_date or not end_date:
        today = timezone.localdate()
        last_day = calendar.monthrange(today.year, today.month)[1]
        start_date = today.replace(day=1)
        end_date = today.replace(day=last_day)
        active_preset = 'this_month'
        start_str = start_date.isoformat()
        end_str = end_date.isoformat()

    prior_start, prior_end = compute_prior_period(start_date, end_date, active_preset)
    period_label = PRESET_LABELS_AR.get(active_preset, f"من {start_str} إلى {end_str}")
    if active_preset == 'custom':
        period_label = f"من {start_str} إلى {end_str}"

    unauthorized_filter = False

    # 1. Scoped Representatives / Users
    is_super = bool(user.is_superuser or getattr(user, 'is_super_admin', False))
    act_view_scope = 'all' if is_super else ScopeResolutionService.get_user_scope(user, 'activities', 'view')
    sales_view_scope = 'all' if is_super else ScopeResolutionService.get_user_scope(user, 'sales', 'view')
    can_select_rep = is_super or act_view_scope in ('area', 'all') or sales_view_scope in ('area', 'all')

    allowed_reps_qs = get_visible_assignees_queryset(user, module='activities')
    if not allowed_reps_qs.filter(pk=user.pk).exists() and user.is_active:
        allowed_reps_qs = User.objects.filter(
            Q(pk__in=allowed_reps_qs.values_list('pk', flat=True)) | Q(pk=user.pk)
        ).select_related('role').order_by('name')
    allowed_rep_list = list(allowed_reps_qs)
    allowed_rep_map = {u.id: u for u in allowed_rep_list}
    allowed_rep_ids = set(allowed_rep_map.keys())
    rep_options = [
        {
            'value': str(u.id),
            'label': f"{u.name or u.username} ({u.role.display_name})" if getattr(u, 'role', None) else (u.name or u.username),
        }
        for u in allowed_rep_list
    ]

    raw_rep_tokens = [
        t for t in parse_multi_str(params, 'rep', 'rep_id', 'user_id')
        if t.lower() not in ('all', '')
    ]
    parsed_rep_ids = parse_multi_int(params, 'rep', 'rep_id', 'user_id')
    selected_reps = []
    rep_ids = []
    if raw_rep_tokens:
        if not parsed_rep_ids:
            # Malformed non-numeric rep tokens only -> safely ignore
            pass
        elif not can_select_rep:
            if all(pid == user.pk for pid in parsed_rep_ids):
                rep_ids = [user.pk]
                selected_reps = [user]
            else:
                unauthorized_filter = True
        else:
            valid_ids = [pid for pid in parsed_rep_ids if pid in allowed_rep_ids]
            if len(valid_ids) != len(parsed_rep_ids):
                unauthorized_filter = True
            if valid_ids:
                rep_ids = valid_ids
                fetched = {
                    u.id: u
                    for u in User.objects.prefetch_related('assigned_areas').filter(pk__in=rep_ids)
                }
                selected_reps = [fetched[pid] for pid in rep_ids if pid in fetched]
            elif parsed_rep_ids:
                unauthorized_filter = True

    rep_id = rep_ids[0] if len(rep_ids) == 1 else None
    selected_rep = selected_reps[0] if len(selected_reps) == 1 else None
    selected_rep_id_strs = [str(pid) for pid in rep_ids]
    selected_rep_items = [o for o in rep_options if o['value'] in selected_rep_id_strs]

    # 2. Scoped Governorates (Main Areas) & Bricks
    auth_gov_ids, auth_brick_parent_map = _authorized_geo_sets(user)
    raw_area_ids = parse_multi_int(params, 'main_area', 'area', 'area_id')
    raw_brick_ids = parse_multi_int(params, 'brick', 'brick_id')

    area_ids = [aid for aid in raw_area_ids if aid in auth_gov_ids]
    if raw_area_ids and len(set(area_ids)) != len(set(raw_area_ids)):
        unauthorized_filter = True

    brick_ids = [
        bid for bid in raw_brick_ids
        if bid in auth_brick_parent_map and (not area_ids or auth_brick_parent_map[bid] in area_ids)
    ]
    if raw_brick_ids and len(set(brick_ids)) != len(set(raw_brick_ids)):
        unauthorized_filter = True

    # 3. Account-Type Groups (multi `group` / `report_group` + `export_groups` / `account_groups`) & Individual Account Types
    active_groups = SettingsService.get_account_type_report_groups(active_only=True, request=request)
    valid_by_id = {str(g.id): str(g.id) for g in active_groups}
    valid_by_code = {g.code: str(g.id) for g in active_groups}
    raw_groups_list = [
        t for t in parse_multi_str(params, 'group', 'report_group')
        if t.lower() not in ('all', '')
    ]
    selected_group = None
    selected_group_code = ''
    selected_group_codes = []
    for tok in raw_groups_list:
        if tok == UNCLASSIFIED_GROUP_CODE:
            if UNCLASSIFIED_GROUP_CODE not in selected_group_codes:
                selected_group_codes.append(UNCLASSIFIED_GROUP_CODE)
        elif tok in valid_by_id:
            norm_k = valid_by_id[tok]
            if norm_k not in selected_group_codes:
                selected_group_codes.append(norm_k)
        elif tok in valid_by_code:
            norm_k = valid_by_code[tok]
            if norm_k not in selected_group_codes:
                selected_group_codes.append(norm_k)
        else:
            unauthorized_filter = True

    if len(selected_group_codes) == 1:
        selected_group_code = selected_group_codes[0]
        if selected_group_code != UNCLASSIFIED_GROUP_CODE:
            selected_group = next((g for g in active_groups if str(g.id) == selected_group_code), None)

    raw_export_groups = [
        t for t in parse_multi_str(params, 'export_groups', 'account_groups')
        if t.lower() not in ('all', '')
    ]
    export_groups_selective = (params.get('groups_selective') or '').strip().lower() in ('1', 'true', 'yes')
    export_group_keys = []
    if raw_export_groups:
        for tok in raw_export_groups:
            if tok == UNCLASSIFIED_GROUP_CODE:
                if UNCLASSIFIED_GROUP_CODE not in export_group_keys:
                    export_group_keys.append(UNCLASSIFIED_GROUP_CODE)
            elif tok in valid_by_id:
                norm_k = valid_by_id[tok]
                if norm_k not in export_group_keys:
                    export_group_keys.append(norm_k)
            elif tok in valid_by_code:
                norm_k = valid_by_code[tok]
                if norm_k not in export_group_keys:
                    export_group_keys.append(norm_k)
            else:
                unauthorized_filter = True
    elif len(selected_group_codes) > 1:
        export_group_keys = list(selected_group_codes)
    export_groups_empty = bool(export_groups_selective and not export_group_keys)

    company_profile = SettingsService.get_company_profile(request=request)
    unclassified_default_selected = bool(getattr(company_profile, 'unclassified_report_group_default_selected', True))
    default_group_keys = [str(g.id) for g in active_groups if getattr(g, 'default_selected', True)]
    if unclassified_default_selected:
        default_group_keys.append(UNCLASSIFIED_GROUP_CODE)

    account_types = parse_multi_str(params, 'account_type', 'account_types')
    account_types = [t for t in account_types if t.lower() not in ('all', 'nan', 'none')]

    # 4. Account Status (default: 'customer' = active customers only; 'all' & 'lead' remain selectable)
    explicit_status_param = (params.get('account_status') or params.get('contact_status') or '').strip().lower()
    raw_status = explicit_status_param or 'customer'
    if raw_status in ('all', 'customer', 'lead'):
        account_status = raw_status
    else:
        account_status = 'customer'

    # 5. Specific Account (Contact ID — strictly scoped)
    raw_contact_token = (params.get('contact_id') or params.get('account_id') or '').strip()
    parsed_contact_id = parse_single_int(params, 'contact_id', 'account_id')
    selected_contact = None
    contact_id = None
    if raw_contact_token:
        if parsed_contact_id is not None:
            scoped_c = get_scoped_queryset(
                Contact.objects.filter(ACTIVE_ELIGIBLE_ACCOUNT_Q, pk=parsed_contact_id),
                user,
                'contact',
            ).first()
            if scoped_c:
                contact_id = scoped_c.pk
                selected_contact = scoped_c
                # If an explicit Lead contact is chosen and user didn't explicitly lock account_status=customer,
                # automatically expand status to 'all' so the selected Lead & its visits are never hidden.
                if scoped_c.status == 'lead' and not explicit_status_param and account_status == 'customer':
                    account_status = 'all'
            else:
                unauthorized_filter = True

    # Build UI dropdown options (strictly scoped; skipped on AJAX/export calls that don't render dropdowns)
    if include_ui_options:
        areas_qs = Area.objects.filter(id__in=auth_gov_ids, parent__isnull=True).order_by('name')
        bricks_qs = Area.objects.filter(id__in=auth_brick_parent_map.keys(), parent__isnull=False)
        if area_ids:
            bricks_qs = bricks_qs.filter(parent_id__in=area_ids)
        bricks_qs = bricks_qs.select_related('parent').order_by('name')
        available_account_types = AccountTypeReportGroup.get_available_account_types()
        area_list = list(areas_qs)
        brick_list = list(bricks_qs)
        area_options = [{'value': str(a.id), 'label': a.name} for a in area_list]
        brick_options = [
            {
                'value': str(b.id),
                'label': f"{b.name} ({b.parent.name})" if b.parent else b.name,
            }
            for b in brick_list
        ]
    else:
        areas_qs = Area.objects.none()
        bricks_qs = Area.objects.none()
        available_account_types = []
        area_options = []
        brick_options = []

    selected_area_id_strs = [str(aid) for aid in area_ids]
    selected_brick_id_strs = [str(bid) for bid in brick_ids]
    selected_area_items = [o for o in area_options if o['value'] in selected_area_id_strs]
    selected_brick_items = [o for o in brick_options if o['value'] in selected_brick_id_strs]

    # Build active filter chips & export filter summary
    active_filters = []
    filter_summary = [f"الفترة: {period_label} ({start_str} إلى {end_str})"]

    if selected_reps:
        rep_names = []
        for rep_u in selected_reps:
            r_name = rep_u.name or rep_u.username
            rep_names.append(r_name)
            active_filters.append({'label': 'المندوب', 'value': r_name, 'param': 'rep', 'remove_value': str(rep_u.id)})
        filter_summary.append("المندوب: " + "، ".join(rep_names))

    if area_ids:
        for a_obj in Area.objects.filter(id__in=area_ids).order_by('name'):
            active_filters.append({'label': 'المحافظة', 'value': a_obj.name, 'param': 'area', 'remove_value': str(a_obj.id)})
            filter_summary.append(f"المحافظة: {a_obj.name}")

    if brick_ids:
        for b_obj in Area.objects.filter(id__in=brick_ids).order_by('name'):
            active_filters.append({'label': 'الخط الجغرافي', 'value': b_obj.name, 'param': 'brick', 'remove_value': str(b_obj.id)})
            filter_summary.append(f"الخط: {b_obj.name}")

    if selected_group:
        active_filters.append({'label': 'المجموعة', 'value': selected_group.name, 'param': 'group'})
        filter_summary.append(f"المجموعة: {selected_group.name}")
    elif selected_group_code == UNCLASSIFIED_GROUP_CODE:
        active_filters.append({'label': 'المجموعة', 'value': UNCLASSIFIED_GROUP_NAME, 'param': 'group'})
        filter_summary.append(f"المجموعة: {UNCLASSIFIED_GROUP_NAME}")

    if export_groups_empty:
        active_filters.append({'label': 'مجموعات الحسابات', 'value': 'لا يوجد (0 محددة)', 'param': 'groups_selective'})
        filter_summary.append("مجموعات الحسابات: لا يوجد (0 محددة)")
    elif export_group_keys:
        grp_name_map = {str(g.id): g.name for g in active_groups}
        grp_name_map[UNCLASSIFIED_GROUP_CODE] = UNCLASSIFIED_GROUP_NAME
        selected_grp_names = []
        for gk in export_group_keys:
            g_lbl = grp_name_map.get(gk, gk)
            selected_grp_names.append(g_lbl)
            active_filters.append({'label': 'المجموعة', 'value': g_lbl, 'param': 'export_groups', 'remove_value': gk})
        if selected_grp_names:
            filter_summary.append("مجموعات الحسابات: " + "، ".join(selected_grp_names))

    for at in account_types:
        active_filters.append({'label': 'نوع الحساب', 'value': at, 'param': 'account_type', 'remove_value': at})
    if account_types:
        filter_summary.append("نوع الحساب: " + "، ".join(account_types))

    if account_status != 'customer':
        st_lbl = 'الكل (عملاء + محتملون)' if account_status == 'all' else 'عميل محتمل (Lead)'
        active_filters.append({'label': 'حالة الحساب', 'value': st_lbl, 'param': 'account_status'})
        filter_summary.append(f"حالة الحساب: {st_lbl}")

    if selected_contact:
        active_filters.append({'label': 'الحساب', 'value': selected_contact.name, 'param': 'contact_id'})
        filter_summary.append(f"الحساب: {selected_contact.name}")

    return {
        'start_date': start_date,
        'end_date': end_date,
        'start_date_str': start_str,
        'end_date_str': end_str,
        'prior_start': prior_start,
        'prior_end': prior_end,
        'period': active_preset,
        'period_label': period_label,
        'rep_id': rep_id,
        'rep_ids': rep_ids,
        'selected_rep': selected_rep,
        'selected_reps': selected_reps,
        'selected_rep_ids': selected_rep_id_strs,
        'selected_rep_items': selected_rep_items,
        'rep_options': rep_options,
        'can_select_rep': can_select_rep,
        'area_ids': area_ids,
        'selected_area_ids': selected_area_id_strs,
        'selected_area_items': selected_area_items,
        'area_options': area_options,
        'brick_ids': brick_ids,
        'selected_brick_ids': selected_brick_id_strs,
        'selected_brick_items': selected_brick_items,
        'brick_options': brick_options,
        'group_id': selected_group.id if selected_group else None,
        'selected_group': selected_group,
        'selected_group_code': selected_group_code,
        'selected_group_codes': selected_group_codes,
        'export_group_keys': export_group_keys,
        'export_groups_selective': export_groups_selective,
        'export_groups_empty': export_groups_empty,
        'default_group_keys': default_group_keys,
        'unclassified_default_selected': unclassified_default_selected,
        'account_types': account_types,
        'account_status': account_status,
        'contact_id': contact_id,
        'selected_contact': selected_contact,
        'unauthorized_filter': unauthorized_filter,
        'active_groups': active_groups,
        'reps_qs': allowed_reps_qs if can_select_rep else User.objects.filter(pk=user.pk),
        'areas_qs': areas_qs,
        'bricks_qs': bricks_qs,
        'available_account_types': available_account_types,
        'active_filters': active_filters,
        'filter_summary': " | ".join(filter_summary),
    }


def _apply_contact_filters(qs, rf, prefix='', active_groups=None):
    """
    Apply shared contact-level filters (status, area, brick, group, account_types, contact_id)
    to either Contact queryset (`prefix=''`) or Visit/PlannedVisitItem queryset (`prefix='contact__'`).
    """
    p = prefix

    # Account status (inactive is always excluded from eligible contacts)
    status = rf.get('account_status', 'customer')
    if status in ('customer', 'lead'):
        qs = qs.filter(**{f'{p}status': status})
    elif not p:
        qs = qs.exclude(status='inactive')

    area_ids = rf.get('area_ids') or []
    if area_ids:
        qs = qs.filter(
            Q(**{f'{p}area_id__in': area_ids})
            | Q(**{f'{p}brick__parent_id__in': area_ids})
            | Q(**{f'{p}addresses__area_id__in': area_ids})
            | Q(**{f'{p}addresses__brick__parent_id__in': area_ids})
        )

    brick_ids = rf.get('brick_ids') or []
    if brick_ids:
        qs = qs.filter(
            Q(**{f'{p}brick_id__in': brick_ids})
            | Q(**{f'{p}addresses__brick_id__in': brick_ids})
        )

    # Configurable Account-Type Group filter
    selected_group = rf.get('selected_group')
    selected_group_code = rf.get('selected_group_code')
    if selected_group:
        grp_q = Q()
        for t in (selected_group.account_types or []):
            grp_q |= Q(**{f'{p}account_type__iexact': t})
        if grp_q:
            qs = qs.filter(grp_q)
        else:
            qs = qs.none()
    elif selected_group_code == UNCLASSIFIED_GROUP_CODE:
        groups_list = active_groups if active_groups is not None else SettingsService.get_account_type_report_groups(active_only=True)
        assigned_q = Q()
        for g in groups_list:
            for t in (g.account_types or []):
                assigned_q |= Q(**{f'{p}account_type__iexact': t})
        if assigned_q:
            qs = qs.exclude(assigned_q)

    # Multi-group filter (`export_groups` / `account_groups`) — applied universally across all KPIs, tables & exports
    if rf.get('export_groups_empty'):
        return qs.none()

    export_group_keys = rf.get('export_group_keys') or []
    if export_group_keys:
        groups_list = active_groups if active_groups is not None else SettingsService.get_account_type_report_groups(active_only=True)
        groups_by_id = {str(g.id): g for g in groups_list}
        multi_q = Q()
        include_unclassified = UNCLASSIFIED_GROUP_CODE in export_group_keys
        for gk in export_group_keys:
            if gk == UNCLASSIFIED_GROUP_CODE:
                continue
            grp = groups_by_id.get(str(gk))
            if grp:
                for t in (grp.account_types or []):
                    multi_q |= Q(**{f'{p}account_type__iexact': t})
        if include_unclassified:
            assigned_all_q = Q()
            for g in groups_list:
                for t in (g.account_types or []):
                    assigned_all_q |= Q(**{f'{p}account_type__iexact': t})
            if assigned_all_q:
                unclassified_q = ~assigned_all_q
            else:
                unclassified_q = Q()
            multi_q = (multi_q | unclassified_q) if multi_q else unclassified_q
        if multi_q:
            qs = qs.filter(multi_q)
        else:
            qs = qs.none()

    # Individual account_types filter
    account_types = rf.get('account_types') or []
    if account_types:
        at_q = Q()
        for t in account_types:
            at_q |= Q(**{f'{p}account_type__iexact': t})
        qs = qs.filter(at_q)

    contact_id = rf.get('contact_id')
    if contact_id:
        id_field = f'{p}id' if p else 'id'
        qs = qs.filter(**{id_field: contact_id})

    return qs


class VisitAnalyticsService:
    """
    Centralized set-based Visit & Account Analytics Service.
    """

    @classmethod
    def build_scoped_querysets(cls, user, rf):
        """
        Return strictly scoped & filtered querysets:
        - `eligible_accounts_qs`: active customer/lead Contact queryset
        - `period_visits_qs`: scoped Visit queryset within [start_date, end_date]
        - `period_unlinked_planned_qs`: scoped unlinked PlannedVisitItem queryset within [start_date, end_date]
        - `all_completed_visits_qs`: scoped qualifying completed Visits (all time, for last visit date)
        """
        if rf.get('unauthorized_filter'):
            return (
                Contact.objects.none(),
                Visit.objects.none(),
                PlannedVisitItem.objects.none(),
                Visit.objects.none(),
            )

        start_date = rf['start_date']
        end_date = rf['end_date']
        active_groups = rf.get('active_groups')
        if active_groups is None:
            active_groups = SettingsService.get_account_type_report_groups(active_only=True)

        # 1. Eligible Accounts (active customer + lead, excluding inactive)
        eligible_qs = get_scoped_queryset(
            Contact.objects.filter(ACTIVE_ELIGIBLE_ACCOUNT_Q),
            user,
            'contact',
        )
        eligible_qs = _apply_contact_filters(eligible_qs, rf, prefix='', active_groups=active_groups)

        effective_rep_ids = list(rf.get('rep_ids') or [])
        if not effective_rep_ids and rf.get('rep_id'):
            effective_rep_ids = [rf['rep_id']]
        selected_reps_list = list(rf.get('selected_reps') or [])
        if not selected_reps_list and rf.get('selected_rep') is not None:
            selected_reps_list = [rf['selected_rep']]

        if selected_reps_list:
            eligible_qs = eligible_qs.filter(_build_reps_contacts_q(selected_reps_list))
        elif effective_rep_ids:
            rep_objs = list(User.objects.prefetch_related('assigned_areas').filter(pk__in=effective_rep_ids))
            if rep_objs:
                eligible_qs = eligible_qs.filter(_build_reps_contacts_q(rep_objs))
            else:
                eligible_qs = Contact.objects.none()

        eligible_qs = eligible_qs.distinct()

        # 2. Visits in Period (strictly scoped via activities module + contact filters)
        base_visits = get_scoped_queryset(Visit.objects.all(), user, 'visit')
        if effective_rep_ids:
            base_visits = base_visits.filter(owner_id__in=effective_rep_ids)
        base_visits = _apply_contact_filters(base_visits, rf, prefix='contact__', active_groups=active_groups)
        base_visits = base_visits.filter(contact__is_customer=True).exclude(contact__status='inactive')

        period_visits_qs = base_visits.filter(date__gte=start_date, date__lte=end_date).distinct()
        all_completed_visits_qs = base_visits.filter(COMPLETED_VISIT_Q)

        # 3. Legacy unlinked PlannedVisitItems in Period (zero double-counting with Visit)
        unlinked_planned_qs = get_scoped_queryset(
            PlannedVisitItem.objects.filter(UNLINKED_PLANNED_ITEM_Q),
            user,
            'plannedvisititem',
        )
        if effective_rep_ids:
            unlinked_planned_qs = unlinked_planned_qs.filter(plan_day__assignee_id__in=effective_rep_ids)
        unlinked_planned_qs = _apply_contact_filters(
            unlinked_planned_qs, rf, prefix='contact__', active_groups=active_groups
        )
        unlinked_planned_qs = unlinked_planned_qs.filter(
            contact__is_customer=True,
            plan_day__date__gte=start_date,
            plan_day__date__lte=end_date,
        ).exclude(contact__status='inactive').distinct()

        return eligible_qs, period_visits_qs, unlinked_planned_qs, all_completed_visits_qs

    @classmethod
    def get_analytics_bundle(cls, user, rf, include_daily_series=True, include_groups=True, precomputed_scoped=None):
        """
        Compute the complete visit & account analytics bundle in constant SQL queries:
        - Summary & Planned/Unplanned KPIs + Unsuccessful Finished Visits
        - Working Days & Average Visits per Working/Calendar Day
        - Eligible / Visited / Unvisited Account reconciliation
        - Configurable Account-Type Group breakdown + Unclassified reconciliation (when include_groups=True)
        - Continuous daily activity series (every calendar day in [start_date, end_date])
        """
        start_date = rf['start_date']
        end_date = rf['end_date']
        active_groups = rf.get('active_groups')
        if active_groups is None:
            active_groups = SettingsService.get_account_type_report_groups(active_only=True)

        if precomputed_scoped is not None:
            eligible_qs, period_visits_qs, unlinked_planned_qs, _ = precomputed_scoped
        else:
            eligible_qs, period_visits_qs, unlinked_planned_qs, _ = cls.build_scoped_querysets(user, rf)

        # Normalize to flat ID-deduplicated querysets when area/brick M2M joins were added
        has_geo_join = bool(rf.get('area_ids') or rf.get('brick_ids') or rf.get('rep_ids') or rf.get('rep_id'))
        if has_geo_join:
            visit_ids_subq = period_visits_qs.values('id')
            visits_clean_qs = Visit.objects.filter(id__in=visit_ids_subq)
            eligible_ids_subq = eligible_qs.values('id')
            eligible_clean_qs = Contact.objects.filter(id__in=eligible_ids_subq)
            unlinked_ids_subq = unlinked_planned_qs.values('id')
            unlinked_clean_qs = PlannedVisitItem.objects.filter(id__in=unlinked_ids_subq)
        else:
            visits_clean_qs = period_visits_qs
            eligible_clean_qs = eligible_qs
            unlinked_clean_qs = unlinked_planned_qs

        # 1. Core Visit Summary (1 SQL query + 1 unlinked count query)
        v_agg = visits_clean_qs.aggregate(
            planned_completed=Count('id', filter=PLANNED_COMPLETED_Q),
            planned_incomplete_visits=Count('id', filter=PLANNED_INCOMPLETE_Q),
            unplanned_completed=Count('id', filter=UNPLANNED_COMPLETED_Q),
            unplanned_in_progress=Count('id', filter=UNPLANNED_IN_PROGRESS_Q),
            unsuccessful_finished_visits=Count('id', filter=UNSUCCESSFUL_FINISHED_VISIT_Q),
            working_days=Count('date', filter=COMPLETED_VISIT_Q, distinct=True),
            total_duration_sec=Sum('duration', filter=COMPLETED_VISIT_Q),
            double_visits=Count('id', filter=COMPLETED_VISIT_Q & Q(doubled=True)),
            in_range_visits=Count(
                'id',
                filter=COMPLETED_VISIT_Q & Q(requires_approval_due_to_distance=False, location_verified=True),
            ),
            bypassed_visits=Count('id', filter=COMPLETED_VISIT_Q & Q(bypassed_by__isnull=False)),
        )
        unlinked_incomplete = unlinked_clean_qs.count()

        planned_completed = v_agg['planned_completed'] or 0
        planned_incomplete = (v_agg['planned_incomplete_visits'] or 0) + unlinked_incomplete
        planned_total = planned_completed + planned_incomplete
        plan_completion_pct = safe_div(planned_completed * 100, planned_total, 1)

        unplanned_completed = v_agg['unplanned_completed'] or 0
        unplanned_in_progress = v_agg['unplanned_in_progress'] or 0
        total_completed_visits = planned_completed + unplanned_completed

        working_days = v_agg['working_days'] or 0
        calendar_days = max(1, (end_date - start_date).days + 1)

        avg_visits_per_working_day = safe_div(total_completed_visits, working_days, 1)
        avg_visits_per_calendar_day = safe_div(total_completed_visits, calendar_days, 1)

        total_duration_sec = v_agg['total_duration_sec'] or 0
        avg_visit_duration_mins = safe_div(total_duration_sec / 60.0, total_completed_visits, 1)
        avg_working_hours = safe_div(total_duration_sec / 3600.0, working_days, 1)

        # 2 & 3. Eligible / Visited / Unvisited Accounts + Configurable Account-Type Groups
        #        When include_groups=True, compute eligible/visited totals directly from the single
        #        account_type-grouped Exists query (eliminating a duplicate full-table Exists scan!).
        completed_for_contact_sq = visits_clean_qs.filter(COMPLETED_VISIT_Q, contact_id=OuterRef('pk'))

        account_type_groups = []
        unclassified_bucket = None
        has_unclassified = False
        include_unclassified_bucket = False

        if include_groups and not rf.get('export_groups_empty'):
            type_to_group_key = {}
            group_buckets = {}
            ordered_group_keys = []

            selected_multi_keys = set(rf.get('export_group_keys') or [])
            selected_single_group = rf.get('selected_group')
            selected_single_code = rf.get('selected_group_code') or ''

            def _is_group_included(g_key_str):
                if selected_single_group and str(selected_single_group.id) != g_key_str:
                    return False
                if selected_single_code == UNCLASSIFIED_GROUP_CODE and g_key_str != UNCLASSIFIED_GROUP_CODE:
                    return False
                if selected_multi_keys and g_key_str not in selected_multi_keys:
                    return False
                return True

            for grp in active_groups:
                g_key = str(grp.id)
                for t in (grp.account_types or []):
                    t_low = str(t).strip().lower()
                    if t_low and t_low not in type_to_group_key:
                        type_to_group_key[t_low] = g_key
                if not _is_group_included(g_key):
                    continue
                ordered_group_keys.append(g_key)
                group_buckets[g_key] = {
                    'id': grp.id,
                    'code': grp.code,
                    'name': grp.name,
                    'icon': grp.icon or 'category',
                    'display_order': grp.display_order,
                    'account_types': list(grp.account_types or []),
                    'is_unclassified': False,
                    'planned_completed': 0,
                    'planned_incomplete': 0,
                    'planned_total': 0,
                    'plan_completion_pct': 0.0,
                    'unplanned_completed': 0,
                    'unplanned_in_progress': 0,
                    'total_completed': 0,
                    'eligible_accounts': 0,
                    'visited_accounts': 0,
                    'unvisited_accounts': 0,
                    'coverage_pct': 0.0,
                }

            include_unclassified_bucket = _is_group_included(UNCLASSIFIED_GROUP_CODE)

            unclassified_bucket = {
                'id': None,
                'code': UNCLASSIFIED_GROUP_CODE,
                'name': UNCLASSIFIED_GROUP_NAME,
                'icon': 'more_horiz',
                'display_order': 9999,
                'account_types': [],
                'is_unclassified': True,
                'planned_completed': 0,
                'planned_incomplete': 0,
                'planned_total': 0,
                'plan_completion_pct': 0.0,
                'unplanned_completed': 0,
                'unplanned_in_progress': 0,
                'total_completed': 0,
                'eligible_accounts': 0,
                'visited_accounts': 0,
                'unvisited_accounts': 0,
                'coverage_pct': 0.0,
            }
            unclassified_seen_types = set()

            def _get_bucket(raw_type):
                val = (raw_type or '').strip()
                low = val.lower()
                g_key = type_to_group_key.get(low)
                if g_key is not None:
                    return group_buckets.get(g_key)
                if not include_unclassified_bucket:
                    return None
                if val and low not in unclassified_seen_types:
                    unclassified_seen_types.add(low)
                    unclassified_bucket['account_types'].append(val)
                return unclassified_bucket

            # 3a. Visits grouped by contact__account_type
            for row in visits_clean_qs.order_by().values('contact__account_type').annotate(
                p_comp=Count('id', filter=PLANNED_COMPLETED_Q),
                p_inc=Count('id', filter=PLANNED_INCOMPLETE_Q),
                u_comp=Count('id', filter=UNPLANNED_COMPLETED_Q),
                u_prog=Count('id', filter=UNPLANNED_INPROGRESS_Q if False else UNPLANNED_IN_PROGRESS_Q),
            ):
                b = _get_bucket(row['contact__account_type'])
                if b is None:
                    continue
                b['planned_completed'] += row['p_comp'] or 0
                b['planned_incomplete'] += row['p_inc'] or 0
                b['unplanned_completed'] += row['u_comp'] or 0
                b['unplanned_in_progress'] += row['u_prog'] or 0

            # 3b. Unlinked planned items grouped by contact__account_type
            if unlinked_incomplete:
                for row in unlinked_clean_qs.order_by().values('contact__account_type').annotate(cnt=Count('id')):
                    b = _get_bucket(row['contact__account_type'])
                    if b is None:
                        continue
                    b['planned_incomplete'] += row['cnt'] or 0

            # 3c. Single Exists scan: eligible & visited accounts grouped by account_type (also yields grand totals!)
            eligible_accounts = 0
            visited_accounts = 0
            for row in eligible_clean_qs.annotate(
                is_visited=Exists(completed_for_contact_sq)
            ).order_by().values('account_type').annotate(
                elig=Count('id'),
                vis=Count('id', filter=Q(is_visited=True)),
            ):
                elig_n = row['elig'] or 0
                vis_n = row['vis'] or 0
                eligible_accounts += elig_n
                visited_accounts += vis_n
                b = _get_bucket(row['account_type'])
                if b is None:
                    continue
                b['eligible_accounts'] += elig_n
                b['visited_accounts'] += vis_n

            def _finalize_bucket(b):
                b['planned_total'] = b['planned_completed'] + b['planned_incomplete']
                b['plan_completion_pct'] = safe_div(b['planned_completed'] * 100, b['planned_total'], 1)
                b['total_completed'] = b['planned_completed'] + b['unplanned_completed']
                b['unvisited_accounts'] = max(0, b['eligible_accounts'] - b['visited_accounts'])
                b['coverage_pct'] = min(100.0, safe_div(b['visited_accounts'] * 100, b['eligible_accounts'], 1))
                return b

            account_type_groups = [_finalize_bucket(group_buckets[k]) for k in ordered_group_keys]
            _finalize_bucket(unclassified_bucket)
            has_unclassified = bool(
                unclassified_bucket['eligible_accounts'] > 0
                or unclassified_bucket['total_completed'] > 0
                or unclassified_bucket['planned_total'] > 0
            )
        else:
            acc_agg = eligible_clean_qs.annotate(
                is_visited=Exists(completed_for_contact_sq)
            ).aggregate(
                eligible_accounts=Count('id'),
                visited_accounts=Count('id', filter=Q(is_visited=True)),
            )
            eligible_accounts = acc_agg['eligible_accounts'] or 0
            visited_accounts = acc_agg['visited_accounts'] or 0

        unvisited_accounts = max(0, eligible_accounts - visited_accounts)
        coverage_pct = min(100.0, safe_div(visited_accounts * 100, eligible_accounts, 1))

        # Completed visits strictly against eligible accounts for visit frequency
        if visited_accounts > 0:
            completed_on_eligible = visits_clean_qs.filter(
                COMPLETED_VISIT_Q, contact_id__in=eligible_clean_qs.values('id')
            ).count()
            visit_frequency = safe_div(completed_on_eligible, visited_accounts, 2)
        else:
            visit_frequency = 0.0

        # 4. Continuous Daily Activity Series (every calendar day in [start_date, end_date])
        daily_series = []
        if include_daily_series:
            daily_map = defaultdict(lambda: {
                'planned_completed': 0,
                'unplanned_completed': 0,
                'planned_incomplete': 0,
            })
            for row in visits_clean_qs.order_by().values('date').annotate(
                p_comp=Count('id', filter=PLANNED_COMPLETED_Q),
                u_comp=Count('id', filter=UNPLANNED_COMPLETED_Q),
                p_inc=Count('id', filter=PLANNED_INCOMPLETE_Q),
            ):
                d = row['date']
                if d:
                    daily_map[d]['planned_completed'] += row['p_comp'] or 0
                    daily_map[d]['unplanned_completed'] += row['u_comp'] or 0
                    daily_map[d]['planned_incomplete'] += row['p_inc'] or 0

            if unlinked_incomplete:
                for row in unlinked_clean_qs.order_by().values('plan_day__date').annotate(cnt=Count('id')):
                    d = row['plan_day__date']
                    if d:
                        daily_map[d]['planned_incomplete'] += row['cnt'] or 0

            cur = start_date
            while cur <= end_date:
                dm = daily_map[cur]
                p_c = dm['planned_completed']
                u_c = dm['unplanned_completed']
                p_i = dm['planned_incomplete']
                tot_c = p_c + u_c
                daily_series.append({
                    'date': cur.isoformat(),
                    'label': cur.strftime('%m-%d'),
                    'weekday_ar': ARABIC_WEEKDAYS[cur.weekday()],
                    'planned_completed': p_c,
                    'unplanned_completed': u_c,
                    'planned_incomplete': p_i,
                    'total_completed': tot_c,
                    'total_planned': p_c + p_i,
                })
                cur += datetime.timedelta(days=1)

        return {
            'start_date': start_date,
            'end_date': end_date,
            'start_date_str': start_date.isoformat(),
            'end_date_str': end_date.isoformat(),
            'working_days': working_days,
            'calendar_days': calendar_days,
            'planned_completed': planned_completed,
            'planned_incomplete': planned_incomplete,
            'planned_total': planned_total,
            'plan_completion_pct': plan_completion_pct,
            'unplanned_completed': unplanned_completed,
            'unplanned_in_progress': unplanned_in_progress,
            'total_completed_visits': total_completed_visits,
            'unsuccessful_finished_visits': v_agg['unsuccessful_finished_visits'] or 0,
            'planned_share_pct': safe_div(planned_completed * 100, total_completed_visits, 1),
            'unplanned_share_pct': safe_div(unplanned_completed * 100, total_completed_visits, 1),
            'avg_visits_per_working_day': avg_visits_per_working_day,
            'avg_visits_per_calendar_day': avg_visits_per_calendar_day,
            'total_duration_sec': total_duration_sec,
            'avg_visit_duration_mins': avg_visit_duration_mins,
            'avg_working_hours': avg_working_hours,
            'double_visits': v_agg['double_visits'] or 0,
            'double_visits_pct': safe_div((v_agg['double_visits'] or 0) * 100, total_completed_visits, 1),
            'in_range_visits': v_agg['in_range_visits'] or 0,
            'bypassed_visits': v_agg['bypassed_visits'] or 0,
            'accounts_summary': {
                'eligible_accounts': eligible_accounts,
                'visited_accounts': visited_accounts,
                'unvisited_accounts': unvisited_accounts,
                'coverage_pct': coverage_pct,
                'visit_frequency': visit_frequency,
            },
            'account_type_groups': account_type_groups,
            'unclassified_group': unclassified_bucket if (has_unclassified and include_unclassified_bucket) else None,
            'all_group_rows': account_type_groups + ([unclassified_bucket] if (has_unclassified and include_unclassified_bucket) else []),
            'daily_series': daily_series,
        }

    @classmethod
    def get_accounts_drilldown_queryset(cls, user, rf, tab='visited', search_q='', sort_by='', precomputed_scoped=None):
        """
        Return annotated Contact queryset for Visited / Unvisited / All Eligible accounts drill-down.
        Uses correlated Subqueries (zero Cartesian row multiplication) and exact scope parity.
        """
        if precomputed_scoped is not None:
            eligible_qs, period_visits_qs, _, all_completed_visits_qs = precomputed_scoped
        else:
            eligible_qs, period_visits_qs, _, all_completed_visits_qs = cls.build_scoped_querysets(user, rf)

        has_m2m_geo = bool(rf.get('area_ids') or rf.get('brick_ids') or rf.get('rep_ids') or rf.get('rep_id'))
        if has_m2m_geo:
            visits_clean_qs = Visit.objects.filter(id__in=period_visits_qs.values('id'))
            base_contacts_qs = Contact.objects.filter(id__in=eligible_qs.values('id'))
        else:
            visits_clean_qs = period_visits_qs
            base_contacts_qs = eligible_qs

        completed_subq = visits_clean_qs.filter(COMPLETED_VISIT_Q, contact_id=OuterRef('pk'))
        completed_count_sq = (
            visits_clean_qs.filter(COMPLETED_VISIT_Q, contact_id=OuterRef('pk'))
            .order_by()
            .values('contact_id')
            .annotate(cnt=Count('id'))
            .values('cnt')[:1]
        )
        incomplete_count_sq = (
            visits_clean_qs.filter(PLANNED_INCOMPLETE_Q, contact_id=OuterRef('pk'))
            .order_by()
            .values('contact_id')
            .annotate(cnt=Count('id'))
            .values('cnt')[:1]
        )
        last_visit_sq = (
            all_completed_visits_qs.filter(contact_id=OuterRef('pk'))
            .order_by('-date', '-id')
            .values('date')[:1]
        )

        qs = (
            base_contacts_qs
            .select_related('area', 'brick', 'brick__parent', 'created_by')
            .prefetch_related('assigned_team')
            .annotate(
                is_visited_in_period=Exists(completed_subq),
                period_completed_visits=Coalesce(
                    Subquery(completed_count_sq, output_field=IntegerField()), Value(0)
                ),
                period_incomplete_planned=Coalesce(
                    Subquery(incomplete_count_sq, output_field=IntegerField()), Value(0)
                ),
                last_qualifying_visit_date=Subquery(last_visit_sq),
            )
        )

        if tab == 'visited':
            qs = qs.filter(is_visited_in_period=True)
        elif tab == 'unvisited':
            qs = qs.filter(is_visited_in_period=False)

        if search_q:
            from master_data.search_utils import filter_by_arabic_search
            qs = filter_by_arabic_search(
                qs,
                ['name', 'code', 'mobile', 'account_type', 'specialty'],
                search_q,
                raw_fields=['code', 'mobile'],
                numeric_id_field='serial_num',
            )

        sort_map = {
            'name': 'name',
            '-name': '-name',
            'visits': 'period_completed_visits',
            '-visits': '-period_completed_visits',
            'last_visit': 'last_qualifying_visit_date',
            '-last_visit': '-last_qualifying_visit_date',
            'type': 'account_type',
            '-type': '-account_type',
        }
        from django.db.models import F as _F
        order_field = sort_map.get(sort_by)
        if order_field:
            if order_field == '-period_completed_visits':
                qs = qs.order_by('-period_completed_visits', _F('last_qualifying_visit_date').desc(nulls_last=True), 'name', 'id')
            elif order_field == '-last_qualifying_visit_date':
                qs = qs.order_by(_F('last_qualifying_visit_date').desc(nulls_last=True), '-period_completed_visits', 'name', 'id')
            else:
                qs = qs.order_by(order_field, 'name', 'id')
        elif tab in ('visited', 'all'):
            qs = qs.order_by(
                '-period_completed_visits',
                _F('last_qualifying_visit_date').desc(nulls_last=True),
                '-period_incomplete_planned',
                'name',
                'id',
            )
        else:
            qs = qs.order_by('-period_completed_visits', '-period_incomplete_planned', 'name', 'id')

        return qs

    @classmethod
    def get_unsuccessful_visits_queryset(cls, user, rf, search_q=''):
        """
        Return scoped completed unsuccessful visits (`UNSUCCESSFUL_FINISHED_VISIT_Q`) within the
        selected period and filters. Strictly mutually exclusive from `COMPLETED_VISIT_Q`.
        """
        _, period_visits_qs, _, _ = cls.build_scoped_querysets(user, rf)
        qs = (
            Visit.objects.filter(id__in=period_visits_qs.values('id'))
            .filter(UNSUCCESSFUL_FINISHED_VISIT_Q)
            .select_related('contact', 'contact__area', 'contact__brick', 'contact__brick__parent', 'owner', 'template')
            .order_by('-date', '-id')
        )
        if search_q:
            from master_data.search_utils import filter_by_arabic_search
            qs = filter_by_arabic_search(
                qs,
                ['contact__name', 'contact__code', 'owner__name', 'owner__username', 'template__name'],
                search_q,
                raw_fields=['contact__code'],
                numeric_id_field='serial_num',
            )
        return qs

    @classmethod
    def get_account_visit_details_queryset(cls, user, rf):
        """Return scoped period visits (excluding cancelled/disapproved) for detailed export."""
        _, period_visits_qs, _, _ = cls.build_scoped_querysets(user, rf)
        return (
            Visit.objects.filter(id__in=period_visits_qs.values('id'))
            .exclude(status='cancelled')
            .exclude(approval_status='disapproved')
            .select_related('contact', 'contact__area', 'contact__brick', 'contact__brick__parent', 'owner', 'template')
            .order_by('-date', '-id')
        )


    @classmethod
    def get_grouped_coverage_accounts(cls, user, rf, tab='all', selected_group_keys=None):
        """
        Return scoped coverage-list accounts grouped by active `AccountTypeReportGroup`
        (+ trailing `أنواع أخرى غير مصنفة`), validating `selected_group_keys` strictly
        on the server against the active groups available to the user.

        Reused identically by `performance_overview_export` and the new Reports Engine.
        """
        from django.urls import reverse

        active_groups = rf.get('active_groups')
        if active_groups is None:
            active_groups = SettingsService.get_account_type_report_groups(active_only=True)

        valid_keys = [str(g.id) for g in active_groups] + [UNCLASSIFIED_GROUP_CODE]
        valid_key_set = set(valid_keys)

        if selected_group_keys is not None:
            cleaned = []
            for k in selected_group_keys:
                ks = str(k).strip()
                if ks in valid_key_set and ks not in cleaned:
                    cleaned.append(ks)
            allowed_keys = set(cleaned)
        else:
            allowed_keys = set(valid_keys)

        if not allowed_keys:
            return {'groups': [], 'summary_rows': [], 'total_accounts': 0, 'selected_group_keys': []}

        # Map lowercase account_type -> (group_key, group_name)
        type_to_key = {}
        key_to_name = {}
        for g in active_groups:
            gk = str(g.id)
            key_to_name[gk] = g.name
            for t in (g.account_types or []):
                tl = (t or '').strip().lower()
                if tl and tl not in type_to_key:
                    type_to_key[tl] = gk
        key_to_name[UNCLASSIFIED_GROUP_CODE] = UNCLASSIFIED_GROUP_NAME

        # Optimize: Replace 4 correlated subqueries per Contact with 2 flat SQL GROUP BY queries
        # + lightweight .values() + SQL group filtering before evaluation!
        eligible_qs, period_visits_qs, _, all_completed_visits_qs = cls.build_scoped_querysets(user, rf)
        has_m2m_geo = bool(rf.get('area_ids') or rf.get('brick_ids') or rf.get('rep_ids') or rf.get('rep_id'))
        visits_clean_qs = Visit.objects.filter(id__in=period_visits_qs.values('id')) if has_m2m_geo else period_visits_qs
        base_contacts_qs = Contact.objects.filter(id__in=eligible_qs.values('id')) if has_m2m_geo else eligible_qs

        # SQL-level filtering when only a subset of groups is selected
        if allowed_keys != set(valid_keys):
            all_configured_types = []
            selected_configured_types = []
            for g in active_groups:
                g_types = [str(t).strip() for t in (g.account_types or []) if str(t).strip()]
                all_configured_types.extend(g_types)
                if str(g.id) in allowed_keys:
                    selected_configured_types.extend(g_types)
            include_unclassified = UNCLASSIFIED_GROUP_CODE in allowed_keys
            group_q = Q()
            if selected_configured_types:
                for t in selected_configured_types:
                    group_q |= Q(account_type__iexact=t)
            if include_unclassified:
                excl_q = Q()
                for t in all_configured_types:
                    excl_q |= Q(account_type__iexact=t)
                group_q |= (~excl_q) if all_configured_types else Q()
            if group_q:
                base_contacts_qs = base_contacts_qs.filter(group_q)

        # Flat GROUP BY 1: period completed & incomplete counts per contact_id
        period_stats = {}
        for row in visits_clean_qs.order_by().values('contact_id').annotate(
            comp=Count('id', filter=COMPLETED_VISIT_Q),
            inc=Count('id', filter=PLANNED_INCOMPLETE_Q),
        ):
            cid = row['contact_id']
            if cid is not None:
                period_stats[cid] = (int(row['comp'] or 0), int(row['inc'] or 0))

        # Apply visited/unvisited tab filter in SQL where possible
        visited_contact_ids = {cid for cid, (comp, _) in period_stats.items() if comp > 0}
        if tab == 'visited':
            if not visited_contact_ids:
                return {'groups': [], 'summary_rows': [], 'total_accounts': 0, 'selected_group_keys': sorted(allowed_keys)}
            base_contacts_qs = base_contacts_qs.filter(id__in=visited_contact_ids)
        elif tab == 'unvisited' and visited_contact_ids:
            base_contacts_qs = base_contacts_qs.exclude(id__in=visited_contact_ids)

        # Lightweight .values() load of contacts (no full ORM hydration)
        contact_rows = list(
            base_contacts_qs.values(
                'id', 'code', 'serial_num', 'name', 'account_type', 'status',
                'brick_id', 'area__name', 'brick__name', 'brick__parent__name',
            ).order_by('name')
        )
        if not contact_rows:
            return {'groups': [], 'summary_rows': [], 'total_accounts': 0, 'selected_group_keys': sorted(allowed_keys)}

        contact_ids = [r['id'] for r in contact_rows]

        # Flat GROUP BY 2: last qualifying visit date per contact_id (single query, uses visit_contact_last_qual_idx)
        from django.db.models import Max
        last_visit_map = {}
        # Chunked IN query to stay well under SQLite's parameter limit
        chunk_sz = 900
        for i in range(0, len(contact_ids), chunk_sz):
            cid_chunk = contact_ids[i:i + chunk_sz]
            for row in (
                all_completed_visits_qs.filter(contact_id__in=cid_chunk)
                .order_by()
                .values('contact_id')
                .annotate(last_d=Max('date'))
            ):
                last_visit_map[row['contact_id']] = row['last_d']

        # Batch O(1) brick-based responsible representative resolution with per-responsible visit counts
        from contacts.responsibility_service import (
            format_responsible_with_visit_counts,
            resolve_responsible_users_map_for_contacts,
        )
        responsible_users_map = resolve_responsible_users_map_for_contacts(
            contact_rows,
            viewer=user,
            module='contacts',
        )
        # Single flat GROUP BY: qualifying completed visits per (contact_id, owner_id) in active period
        resp_visit_counts = {}
        for row in (
            visits_clean_qs.filter(COMPLETED_VISIT_Q, owner_id__isnull=False)
            .order_by()
            .values('contact_id', 'owner_id')
            .annotate(cnt=Count('id'))
        ):
            if row['contact_id'] is not None and row['owner_id'] is not None:
                resp_visit_counts[(row['contact_id'], row['owner_id'])] = int(row['cnt'] or 0)
        responsible_map = format_responsible_with_visit_counts(
            responsible_users_map,
            resp_visit_counts,
            empty_value='—',
        )

        # Sort identically to get_accounts_drilldown_queryset:
        # Always prioritize successful visit count descending (with deterministic tie-breakers).
        contact_rows.sort(
            key=lambda r: (
                -(period_stats.get(r['id'], (0, 0))[0]),
                -(last_visit_map.get(r['id']).toordinal() if last_visit_map.get(r['id']) else 0),
                -(period_stats.get(r['id'], (0, 0))[1]),
                (r['name'] or '').lower(),
                r['id'],
            )
        )

        buckets = {k: [] for k in valid_keys if k in allowed_keys}
        for c in contact_rows:
            at_norm = (c['account_type'] or '').strip().lower()
            gk = type_to_key.get(at_norm, UNCLASSIFIED_GROUP_CODE)
            if gk not in buckets:
                continue
            cid = c['id']
            responsible_name = responsible_map.get(cid, '—')
            area_name = c['area__name'] or c['brick__parent__name'] or '–'
            brick_name = c['brick__name'] or '–'
            last_d = last_visit_map.get(cid)
            st = c['status']
            status_ar = 'عميل فعلي' if st == 'customer' else ('عميل محتمل' if st == 'lead' else str(st or ''))
            completed_v, incomplete_v = period_stats.get(cid, (0, 0))
            buckets[gk].append({
                'id': cid,
                'code': c['code'] or f"#{c['serial_num']}",
                'name': c['name'],
                'detail_url': f"/contacts/{cid}/",
                'group_name': key_to_name[gk],
                'account_type': c['account_type'] or 'غير مصنف',
                'status': st,
                'status_ar': status_ar,
                'area_name': area_name,
                'brick_name': brick_name,
                'responsible_name': responsible_name,
                'rep_name': responsible_name,
                'completed_visits': completed_v,
                'incomplete_planned': incomplete_v,
                'last_visit_date': last_d.isoformat() if last_d else '—',
                'visit_status_ar': 'مزار' if completed_v > 0 else 'غير مزار',
            })

        groups_out = []
        summary_rows = []
        total_accounts = 0
        total_visited = 0
        total_unvisited = 0
        total_completed_visits = 0
        for gk in valid_keys:
            if gk not in buckets:
                continue
            rows = buckets[gk]
            if not rows:
                continue
            v_cnt = sum(1 for r in rows if r['completed_visits'] > 0)
            uv_cnt = len(rows) - v_cnt
            visits_sum = sum(int(r['completed_visits'] or 0) for r in rows)
            cov_pct = safe_div(v_cnt * 100, len(rows), 1)
            total_accounts += len(rows)
            total_visited += v_cnt
            total_unvisited += uv_cnt
            total_completed_visits += visits_sum
            groups_out.append({
                'key': gk,
                'name': key_to_name[gk],
                'subtitle': f"{len(rows)} حساب ({v_cnt} مزار | {uv_cnt} غير مزار | تغطية {cov_pct}%)",
                'rows': rows,
                'visited_count': v_cnt,
                'unvisited_count': uv_cnt,
                'coverage_pct': cov_pct,
                'completed_visits_sum': visits_sum,
                'summary_row': {
                    'group_name': f"إجمالي {key_to_name[gk]}",
                    'code': 'الإجمالي',
                    'name': f"{len(rows)} حساب ({v_cnt} مزار / {uv_cnt} غير مزار)",
                    'visit_status_ar': f"{cov_pct}%",
                    'completed_visits': visits_sum,
                },
            })
            summary_rows.append({
                'group_name': key_to_name[gk],
                'accounts_count': len(rows),
                'visited_count': v_cnt,
                'unvisited_count': uv_cnt,
                'coverage_pct': cov_pct,
                'completed_visits_sum': visits_sum,
            })

        grand_cov_pct = safe_div(total_visited * 100, total_accounts, 1)
        return {
            'groups': groups_out,
            'summary_rows': summary_rows,
            'total_accounts': total_accounts,
            'grand_totals': {
                'total_accounts': total_accounts,
                'visited_count': total_visited,
                'unvisited_count': total_unvisited,
                'coverage_pct': grand_cov_pct,
                'completed_visits_sum': total_completed_visits,
            },
            'selected_group_keys': [k for k in valid_keys if k in allowed_keys],
        }

    @classmethod
    def get_per_rep_statistics(cls, user, rf, precomputed_scoped=None, overall_kpis=None):
        """
        O(1)-query set-based per-representative visit & coverage statistics breakdown.
        Shared identically by `/performance/overview/` and `/reports/<slug>/` across HTML, PDF, and Excel.

        Population rule (Decision 1):
        - If explicit representative filter (`rf['rep_ids']`) is active: include ALL selected
          representatives (including zero-activity ones).
        - If no explicit representative filter is active: include ONLY representatives with
          activity in the filtered dataset.
        - Returns `None` when fewer than 2 representatives qualify (single-rep reports show
          only the overall KPIs without redundant duplication).
        """
        if rf.get('unauthorized_filter'):
            return None

        if precomputed_scoped is not None:
            eligible_contacts_qs, period_visits_qs, period_unlinked_planned_qs, _ = precomputed_scoped
        else:
            eligible_contacts_qs, period_visits_qs, period_unlinked_planned_qs, _ = cls.build_scoped_querysets(user, rf)

        flat_visits = Visit.objects.filter(id__in=period_visits_qs.values('id'))
        flat_unlinked = PlannedVisitItem.objects.filter(id__in=period_unlinked_planned_qs.values('id'))

        # 1. Single bulk aggregation by owner_id (exact parity with get_analytics_bundle)
        agg_rows = list(
            flat_visits.order_by()
            .values('owner_id')
            .annotate(
                completed_visits=Count('id', filter=COMPLETED_VISIT_Q),
                planned_completed=Count('id', filter=PLANNED_COMPLETED_Q),
                planned_incomplete=Count('id', filter=PLANNED_INCOMPLETE_Q),
                unplanned_completed=Count('id', filter=UNPLANNED_COMPLETED_Q),
                unsuccessful_visits=Count('id', filter=UNSUCCESSFUL_FINISHED_VISIT_Q),
                working_days=Count('date', filter=COMPLETED_VISIT_Q, distinct=True),
                visited_accounts=Count('contact_id', filter=COMPLETED_VISIT_Q, distinct=True),
            )
        )
        agg_by_owner = {r['owner_id']: r for r in agg_rows if r['owner_id']}

        unlinked_rows = list(
            flat_unlinked.order_by()
            .values('plan_day__assignee_id')
            .annotate(cnt=Count('id'))
        )
        unlinked_by_owner = {r['plan_day__assignee_id']: int(r['cnt'] or 0) for r in unlinked_rows if r['plan_day__assignee_id']}

        explicit_rep_ids = list(rf.get('rep_ids') or [])
        if explicit_rep_ids:
            # Decision 1: explicit rep filter -> include ALL selected reps (including zero-activity)
            target_rep_ids = explicit_rep_ids
        else:
            # Decision 1: no explicit rep filter -> only reps with activity in filtered dataset
            active_owner_ids = set()
            for oid, r in agg_by_owner.items():
                if (
                    (r['completed_visits'] or 0) > 0
                    or (r['planned_completed'] or 0) > 0
                    or (r['planned_incomplete'] or 0) > 0
                    or (r['unsuccessful_visits'] or 0) > 0
                ):
                    active_owner_ids.add(oid)
            for oid, cnt in unlinked_by_owner.items():
                if cnt > 0:
                    active_owner_ids.add(oid)
            target_rep_ids = list(active_owner_ids)

        if len(target_rep_ids) <= 1:
            return None

        # 2. Fetch rep objects + assigned areas in 1 query
        reps_list = list(
            User.objects.filter(pk__in=target_rep_ids)
            .select_related('role')
            .prefetch_related('assigned_areas')
            .order_by('name', 'username')
        )
        if len(reps_list) <= 1:
            return None

        # 3. Bulk eligible contacts (including addresses & assigned_team — 100% parity with _build_rep_contacts_q)
        from contacts.models import ContactAddress

        eligible_contacts_rows = list(
            eligible_contacts_qs.values_list('id', 'area_id', 'brick_id', 'brick__parent_id', 'created_by_id').distinct()
        )
        all_eligible_ids = {r[0] for r in eligible_contacts_rows}

        addr_areas_by_cid = {}
        addr_bricks_by_cid = {}
        addr_brick_parents_by_cid = {}
        team_cids_by_uid = {}
        if all_eligible_ids:
            for cid, a_aid, a_bid, a_bpid in ContactAddress.objects.filter(
                contact_id__in=all_eligible_ids
            ).values_list('contact_id', 'area_id', 'brick_id', 'brick__parent_id'):
                if a_aid:
                    addr_areas_by_cid.setdefault(cid, set()).add(a_aid)
                if a_bid:
                    addr_bricks_by_cid.setdefault(cid, set()).add(a_bid)
                if a_bpid:
                    addr_brick_parents_by_cid.setdefault(cid, set()).add(a_bpid)

            for cid, uid in Contact.assigned_team.through.objects.filter(
                contact_id__in=all_eligible_ids,
                user_id__in=[u.id for u in reps_list],
            ).values_list('contact_id', 'user_id'):
                team_cids_by_uid.setdefault(uid, set()).add(cid)

        visited_pairs = list(
            flat_visits.filter(COMPLETED_VISIT_Q, owner_id__in=[u.id for u in reps_list])
            .values_list('owner_id', 'contact_id')
            .distinct()
        )
        visited_by_rep = {}
        for oid, cid in visited_pairs:
            if cid:
                visited_by_rep.setdefault(oid, set()).add(cid)

        # Resolve each rep's exact eligible account count matching _build_rep_contacts_q(rep)
        calendar_days = max(1, (rf['end_date'] - rf['start_date']).days + 1)
        rows = []
        for rep in reps_list:
            m = agg_by_owner.get(rep.id, {})
            planned_comp = int(m.get('planned_completed') or 0)
            planned_incomp = int(m.get('planned_incomplete') or 0) + unlinked_by_owner.get(rep.id, 0)
            planned = planned_comp + planned_incomp
            unplanned = int(m.get('unplanned_completed') or 0)
            comp = int(m.get('completed_visits') or 0)
            unsucc = int(m.get('unsuccessful_visits') or 0)
            wdays = int(m.get('working_days') or 0)

            rep_visited_ids = visited_by_rep.get(rep.id, set())

            assigned = list(rep.assigned_areas.all())
            rep_brick_ids = {a.id for a in assigned if a.parent_id is not None}
            rep_gov_ids = {a.id for a in assigned if a.parent_id is None}
            rep_team_cids = team_cids_by_uid.get(rep.id, set())

            rep_is_super = bool(rep.is_superuser or getattr(rep, 'is_super_admin', False))
            if rep_is_super and not rep_brick_ids and not rep_gov_ids and not rep_team_cids:
                rep_eligible_ids = all_eligible_ids
            else:
                rep_eligible_ids = set()
                for cid, aid, bid, b_parent_id, creator_id in eligible_contacts_rows:
                    if cid in rep_team_cids or creator_id == rep.id:
                        rep_eligible_ids.add(cid)
                        continue
                    if rep_brick_ids and (
                        bid in rep_brick_ids
                        or bool(addr_bricks_by_cid.get(cid, set()) & rep_brick_ids)
                    ):
                        rep_eligible_ids.add(cid)
                        continue
                    if rep_gov_ids and (
                        aid in rep_gov_ids
                        or b_parent_id in rep_gov_ids
                        or bool(addr_areas_by_cid.get(cid, set()) & rep_gov_ids)
                        or bool(addr_brick_parents_by_cid.get(cid, set()) & rep_gov_ids)
                    ):
                        rep_eligible_ids.add(cid)

            visited_elig = len(rep_visited_ids & rep_eligible_ids)
            elig_count = len(rep_eligible_ids)
            unvisited_count = max(0, elig_count - visited_elig)
            cov_pct = safe_div(visited_elig * 100, elig_count, 1)
            plan_adh = safe_div(planned_comp * 100, planned, 1)
            avg_per_wday = safe_div(comp, wdays, 1)
            avg_per_cday = safe_div(comp, calendar_days, 1)

            rows.append({
                'rep_id': rep.id,
                'rep_name': rep.name or rep.username,
                'role_name': rep.role.display_name if getattr(rep, 'role', None) else '—',
                'completed_visits': comp,
                'planned_visits': planned,
                'unplanned_visits': unplanned,
                'unsuccessful_visits': unsucc,
                'working_days': wdays,
                'avg_per_working_day': avg_per_wday,
                'avg_per_calendar_day': avg_per_cday,
                'eligible_accounts': elig_count,
                'visited_accounts': visited_elig,
                'unvisited_accounts': unvisited_count,
                'coverage_pct': cov_pct,
                'plan_adherence_pct': plan_adh,
            })

        # Sort by completed_visits desc, then name asc
        rows.sort(key=lambda r: (-r['completed_visits'], r['rep_name']))

        # True deduplicated overall totals (never naively summing non-additive metrics)
        if overall_kpis is None:
            tot_planned_comp = int(flat_visits.filter(PLANNED_COMPLETED_Q).count())
            tot_planned_incomp = int(flat_visits.filter(PLANNED_INCOMPLETE_Q).count()) + int(flat_unlinked.count())
            tot_planned = tot_planned_comp + tot_planned_incomp
            tot_unplanned = int(flat_visits.filter(UNPLANNED_COMPLETED_Q).count())
            tot_comp = tot_planned_comp + tot_unplanned
            tot_unsucc = int(flat_visits.filter(UNSUCCESSFUL_FINISHED_VISIT_Q).count())
            tot_wdays = int(flat_visits.filter(COMPLETED_VISIT_Q).values('date').distinct().count())
            tot_elig = len(all_eligible_ids)
            all_visited = set().union(*visited_by_rep.values()) if visited_by_rep else set()
            tot_visited = len(all_visited & all_eligible_ids)
            tot_unvisited = max(0, tot_elig - tot_visited)
            tot_cov = safe_div(tot_visited * 100, tot_elig, 1)
            tot_adh = safe_div(tot_planned_comp * 100, tot_planned, 1)
            tot_avg_wday = safe_div(tot_comp, tot_wdays, 1)
        else:
            tot_comp = int(overall_kpis.get('completed_visits') or 0)
            tot_planned = int(overall_kpis.get('planned_visits') or 0)
            tot_unplanned = int(overall_kpis.get('unplanned_visits') or 0)
            tot_unsucc = int(overall_kpis.get('unsuccessful_visits') or 0)
            tot_wdays = int(overall_kpis.get('working_days') or 0)
            tot_elig = int(overall_kpis.get('eligible_accounts') or 0)
            tot_visited = int(overall_kpis.get('visited_accounts') or 0)
            tot_unvisited = int(overall_kpis.get('unvisited_accounts') or 0)
            tot_cov = float(overall_kpis.get('coverage_pct') or 0.0)
            tot_adh = float(overall_kpis.get('plan_adherence_pct') or 0.0)
            tot_avg_wday = float(overall_kpis.get('avg_visits_per_working_day') or 0.0)

        summary_row = {
            'rep_name': f"الإجمالي العام (بدون تكرار — {len(rows)} مندوب)",
            'role_name': '—',
            'completed_visits': tot_comp,
            'planned_visits': tot_planned,
            'unplanned_visits': tot_unplanned,
            'unsuccessful_visits': tot_unsucc,
            'working_days': tot_wdays,
            'avg_per_working_day': tot_avg_wday,
            'eligible_accounts': tot_elig,
            'visited_accounts': tot_visited,
            'unvisited_accounts': tot_unvisited,
            'coverage_pct': tot_cov,
            'plan_adherence_pct': tot_adh,
        }

        columns = [
            {'header': 'المندوب', 'key': 'rep_name', 'width': 22, 'align': 'right'},
            {'header': 'الدور', 'key': 'role_name', 'width': 15, 'align': 'right'},
            {'header': 'الزيارات المحتسبة', 'key': 'completed_visits', 'width': 14, 'align': 'center', 'format': '#,##0'},
            {'header': 'المخططة', 'key': 'planned_visits', 'width': 11, 'align': 'center', 'format': '#,##0'},
            {'header': 'الحرة', 'key': 'unplanned_visits', 'width': 10, 'align': 'center', 'format': '#,##0'},
            {'header': 'غير ناجحة', 'key': 'unsuccessful_visits', 'width': 11, 'align': 'center', 'format': '#,##0'},
            {'header': 'أيام العمل', 'key': 'working_days', 'width': 11, 'align': 'center', 'format': '#,##0'},
            {'header': 'المتوسط/يوم', 'key': 'avg_per_working_day', 'width': 12, 'align': 'center', 'format': '0.0'},
            {'header': 'الحسابات المؤهلة', 'key': 'eligible_accounts', 'width': 14, 'align': 'center', 'format': '#,##0'},
            {'header': 'المزارة', 'key': 'visited_accounts', 'width': 11, 'align': 'center', 'format': '#,##0'},
            {'header': 'غير المزارة', 'key': 'unvisited_accounts', 'width': 12, 'align': 'center', 'format': '#,##0'},
            {'header': 'التغطية %', 'key': 'coverage_pct', 'width': 12, 'align': 'center', 'format': '0.0"%"'},
            {'header': 'الالتزام بالخطة %', 'key': 'plan_adherence_pct', 'width': 14, 'align': 'center', 'format': '0.0"%"'},
        ]

        return {
            'columns': columns,
            'rows': rows,
            'summary_row': summary_row,
            'rep_count': len(rows),
            'footnote': (
                "ملاحظة: يمثل صف الإجمالي العام الأرقام الفعلية بدون تكرار على مستوى التقرير بالكامل؛ "
                "قد يختلف مجموع أيام العمل أو الحسابات المؤهلة/المزارة لكل مندوب عن الإجمالي العام عند اشتراك أكثر من مندوب في نفس المنطقة أو العميل."
            ),
        }

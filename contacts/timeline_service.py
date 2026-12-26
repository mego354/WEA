"""
Unified, on-demand Contact Timeline service.

Combines authoritative records from permitted, DataScope-filtered ERP modules
using a bounded top-K merge without requiring a denormalized timeline table or migrations.
"""

from datetime import datetime, time
from master_data.formatting import get_currency_symbol as _curr
from urllib.parse import urlencode

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.permissions import get_scoped_queryset, has_perm_or_admin
from activities.models import Agreement, ApprovalAuditLog, Visit
from purchases.models import PurchaseOrder, PurchaseReturnOrder
from reports.section_registry import _visit_outcome_label, extract_visit_notes
from sales.models import Collection, SalesOrder, SalesReturnOrder
from treasury.models import VendorPayment


def _to_aware_dt(dt_or_date):
    if dt_or_date is None:
        return timezone.now()
    if isinstance(dt_or_date, datetime):
        return timezone.make_aware(dt_or_date) if timezone.is_naive(dt_or_date) else dt_or_date
    return timezone.make_aware(datetime.combine(dt_or_date, time.min))


def _parse_date_bounds(date_from='', date_to=''):
    dt_from = None
    dt_to = None
    if date_from:
        try:
            d = datetime.strptime(date_from.strip(), '%Y-%m-%d').date()
            dt_from = timezone.make_aware(datetime.combine(d, time.min))
        except ValueError:
            pass
    if date_to:
        try:
            d = datetime.strptime(date_to.strip(), '%Y-%m-%d').date()
            dt_to = timezone.make_aware(datetime.combine(d, time.max))
        except ValueError:
            pass
    return dt_from, dt_to


def _actor_name(user_obj):
    if not user_obj:
        return 'النظام'
    return getattr(user_obj, 'name', '') or getattr(user_obj, 'username', '') or 'النظام'


def _format_event(
    *,
    event_key,
    record_id,
    activity_type,
    type_label,
    source_module,
    title,
    notes,
    performed_by,
    timestamp,
    status='',
    status_label='',
    amount=None,
    url='',
    icon='history',
    color='slate',
):
    local_ts = timezone.localtime(_to_aware_dt(timestamp))
    return {
        'id': record_id,
        'event_key': event_key,
        'activity_type': activity_type,
        'type_label': type_label,
        'source_module': source_module,
        'title': title,
        'notes': notes or '',
        'performed_by': performed_by,
        'status': status,
        'status_label': status_label,
        'amount': str(amount) if amount is not None else None,
        'url': url or '',
        'icon': icon,
        'color': color,
        'timestamp': local_ts,
        'created_at': local_ts.strftime('%d/%m/%Y %I:%M %p'),
        'date_formatted': local_ts.strftime('%d/%m/%Y'),
    }


def _match_text_and_actor(ev, q_lower, actor_lower):
    if q_lower:
        hay = f"{ev['title']} {ev['notes']} {ev['type_label']} {ev['status_label']}".lower()
        if q_lower not in hay:
            return False
    if actor_lower:
        if actor_lower not in (ev['performed_by'] or '').lower():
            return False
    return True


def build_contact_timeline(
    user,
    contact,
    *,
    q='',
    activity_type='all',
    actor='',
    date_from='',
    date_to='',
    page=1,
    per_page=10,
):
    """
    Assemble a unified, chronologically sorted, paginated Contact Timeline.
    Every module source is independently gated by its Role Settings permission and DataScope.
    """
    try:
        page_num = max(1, int(page))
    except (TypeError, ValueError):
        page_num = 1
    try:
        per_page_num = max(1, min(50, int(per_page)))
    except (TypeError, ValueError):
        per_page_num = 10

    dt_from, dt_to = _parse_date_bounds(date_from, date_to)
    q_clean = (q or '').strip()
    q_lower = q_clean.lower()
    actor_clean = (actor or '').strip()
    actor_lower = actor_clean.lower()

    raw_types = [activity_type] if isinstance(activity_type, str) else list(activity_type or [])
    selected_types = []
    for rt in raw_types:
        for part in str(rt or '').split(','):
            p = part.strip()
            if p and p != 'all' and p not in selected_types:
                selected_types.append(p)
    selected_types_set = set(selected_types)

    # Bounded fetch limit per source for top-K merge
    fetch_limit = page_num * per_page_num + 10
    events = []
    seen_keys = set()
    total_count = 0

    def _want(source_types):
        return (not selected_types_set) or bool(selected_types_set & set(source_types))

    # 1. ContactActivity (always permitted for users with contacts:contacts/view)
    contact_act_types = {'update', 'todo', 'call', 'visit', 'agreement', 'order', 'collection'}
    if _want(contact_act_types):
        ca_qs = contact.activities.select_related('performed_by').order_by('-created_at')
        if selected_types_set:
            ca_qs = ca_qs.filter(activity_type__in=selected_types_set)
        if q_clean:
            ca_qs = ca_qs.filter(Q(title__icontains=q_clean) | Q(notes__icontains=q_clean))
        if actor_clean:
            ca_qs = ca_qs.filter(performed_by__name__icontains=actor_clean)
        if dt_from:
            ca_qs = ca_qs.filter(created_at__gte=dt_from)
        if dt_to:
            ca_qs = ca_qs.filter(created_at__lte=dt_to)

        total_count += ca_qs.count()
        detail_base = reverse('contact_detail', args=[contact.pk])
        for act in ca_qs[:fetch_limit]:
            key = f"contact_activity:{act.pk}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            tab_anchor = '#sec-addresses'
            if act.activity_type == 'todo':
                tab_anchor = '?tab=todos'
            elif 'مرفق' in (act.title or ''):
                tab_anchor = '?tab=attachments'
            elif act.activity_type == 'call':
                tab_anchor = '?tab=overview'
            else:
                tab_anchor = '?tab=overview'
            events.append(_format_event(
                event_key=key,
                record_id=act.pk,
                activity_type=act.activity_type,
                type_label=act.get_activity_type_display(),
                source_module='contacts',
                title=act.title,
                notes=act.notes,
                performed_by=_actor_name(act.performed_by),
                timestamp=act.created_at,
                url=f"{detail_base}{tab_anchor}",
                icon='history',
                color='slate',
            ))

    # 2. Visits & Visit Approvals (activities:visits/list; link requires activities:visits/view)
    if _want({'visit'}) and has_perm_or_admin(user, 'activities:visits/list'):
        v_qs = get_scoped_queryset(
            Visit.objects.filter(contact=contact).select_related('owner', 'template', 'planned_source_item'),
            user,
            'visit',
        ).order_by('-date', '-created_at')
        if dt_from:
            v_qs = v_qs.filter(date__gte=dt_from.date())
        if dt_to:
            v_qs = v_qs.filter(date__lte=dt_to.date())
        if actor_clean:
            v_qs = v_qs.filter(owner__name__icontains=actor_clean)

        can_view_v = has_perm_or_admin(user, 'activities:visits/view')
        v_list = list(v_qs[:fetch_limit])
        matched_v = 0
        v_ids = []
        for v in v_list:
            ts = v.ended_at or v.started_at or v.created_at
            outcome_lbl = _visit_outcome_label(v) if v.status == 'finished' else ''
            notes_txt = extract_visit_notes(v)
            if notes_txt == '—':
                notes_txt = ''
            tpl_name = v.template.display_name_ar if v.template else 'زيارة ميدانية'
            ev = _format_event(
                event_key=f"visit:{v.pk}",
                record_id=v.pk,
                activity_type='visit',
                type_label='زيارة ميدانية',
                source_module='activities',
                title=f"زيارة #{v.serial_num} — {tpl_name}",
                notes=notes_txt,
                performed_by=_actor_name(v.owner),
                timestamp=ts,
                status=v.status,
                status_label=f"{v.status_display_ar}" + (f" • {outcome_lbl}" if outcome_lbl and outcome_lbl != '—' else ''),
                url=reverse('visit_detail', args=[v.pk]) if can_view_v else '',
                icon='pin_drop',
                color='teal',
            )
            if _match_text_and_actor(ev, q_lower, actor_lower):
                if ev['event_key'] not in seen_keys:
                    seen_keys.add(ev['event_key'])
                    events.append(ev)
                    matched_v += 1
                    v_ids.append(v.pk)

        if not q_clean:
            total_count += v_qs.count()
        else:
            total_count += matched_v

        # Visit approval/rejection history (skip 'created' to avoid duplicate creation events)
        if v_ids:
            app_qs = ApprovalAuditLog.objects.filter(
                visit_id__in=v_ids,
                action__in=['approved', 'rejected', 'disapproved', 'edited_reapproval_required', 'reapproval_required'],
            ).select_related('actor', 'visit').order_by('-created_at')
            if dt_from:
                app_qs = app_qs.filter(created_at__gte=dt_from)
            if dt_to:
                app_qs = app_qs.filter(created_at__lte=dt_to)
            app_count = 0
            for log in app_qs[:fetch_limit]:
                ev = _format_event(
                    event_key=f"visit_approval:{log.pk}",
                    record_id=log.pk,
                    activity_type='visit',
                    type_label='اعتماد زيارة',
                    source_module='activities',
                    title=f"{log.get_action_display()} — زيارة #{log.visit.serial_num}",
                    notes=log.reason or '',
                    performed_by=_actor_name(log.actor),
                    timestamp=log.created_at,
                    status=log.action,
                    status_label=log.get_action_display(),
                    url=reverse('visit_detail', args=[log.visit_id]) if can_view_v else '',
                    icon='verified' if log.action == 'approved' else 'cancel',
                    color='emerald' if log.action == 'approved' else 'rose',
                )
                if _match_text_and_actor(ev, q_lower, actor_lower) and ev['event_key'] not in seen_keys:
                    seen_keys.add(ev['event_key'])
                    events.append(ev)
                    app_count += 1
            total_count += app_count

    # 3. Agreements (activities:agreements/list; link requires activities:agreements/view)
    if _want({'agreement'}) and has_perm_or_admin(user, 'activities:agreements/list'):
        ag_qs = get_scoped_queryset(
            Agreement.objects.filter(customer=contact).select_related('type', 'created_by'),
            user,
            'agreement',
        ).order_by('-date', '-created_at')
        if dt_from:
            ag_qs = ag_qs.filter(date__gte=dt_from.date())
        if dt_to:
            ag_qs = ag_qs.filter(date__lte=dt_to.date())
        can_view_ag = has_perm_or_admin(user, 'activities:agreements/view')
        matched_ag = 0
        for ag in ag_qs[:fetch_limit]:
            ev = _format_event(
                event_key=f"agreement:{ag.pk}",
                record_id=ag.pk,
                activity_type='agreement',
                type_label='اتفاقية',
                source_module='activities',
                title=f"اتفاقية #{ag.serial_num} — {ag.title}",
                notes=ag.type.display_name_ar if ag.type else '',
                performed_by=_actor_name(ag.created_by),
                timestamp=ag.created_at,
                status=ag.status,
                status_label=ag.get_status_display(),
                amount=ag.amount,
                url=reverse('agreement_detail', args=[ag.pk]) if can_view_ag else '',
                icon='handshake',
                color='indigo',
            )
            if _match_text_and_actor(ev, q_lower, actor_lower) and ev['event_key'] not in seen_keys:
                seen_keys.add(ev['event_key'])
                events.append(ev)
                matched_ag += 1
        total_count += ag_qs.count() if not (q_clean or actor_clean) else matched_ag

    # 4. Sales Orders (sales:orders/list; link requires sales:orders/view)
    if contact.is_customer and _want({'order', 'sales_order'}) and has_perm_or_admin(user, 'sales:orders/list'):
        so_qs = get_scoped_queryset(
            SalesOrder.objects.filter(customer=contact).select_related('created_by'),
            user,
            'salesorder',
        ).order_by('-created_at')
        if dt_from:
            so_qs = so_qs.filter(created_at__gte=dt_from)
        if dt_to:
            so_qs = so_qs.filter(created_at__lte=dt_to)
        can_view_so = has_perm_or_admin(user, 'sales:orders/view')
        matched_so = 0
        for so in so_qs[:fetch_limit]:
            ev = _format_event(
                event_key=f"sales_order:{so.pk}",
                record_id=so.pk,
                activity_type='order',
                type_label='أمر بيع',
                source_module='sales',
                title=f"أمر بيع #{so.order_number}",
                notes=f"الإجمالي: {so.grand_total:.2f} {_curr()}",
                performed_by=_actor_name(so.created_by),
                timestamp=so.created_at,
                status=so.status,
                status_label=so.get_status_display(),
                amount=so.grand_total,
                url=reverse('sales_order_detail', args=[so.pk]) if can_view_so else '',
                icon='shopping_cart',
                color='emerald' if so.status != 'cancelled' else 'rose',
            )
            if _match_text_and_actor(ev, q_lower, actor_lower) and ev['event_key'] not in seen_keys:
                seen_keys.add(ev['event_key'])
                events.append(ev)
                matched_so += 1
        total_count += so_qs.count() if not (q_clean or actor_clean) else matched_so

    # 5. Sales Returns (sales:returns/list; link requires sales:returns/view)
    if contact.is_customer and _want({'sales_return', 'order'}) and has_perm_or_admin(user, 'sales:returns/list'):
        sr_qs = get_scoped_queryset(
            SalesReturnOrder.objects.filter(customer=contact).select_related('created_by'),
            user,
            'salesreturnorder',
        ).order_by('-created_at')
        if dt_from:
            sr_qs = sr_qs.filter(created_at__gte=dt_from)
        if dt_to:
            sr_qs = sr_qs.filter(created_at__lte=dt_to)
        can_view_sr = has_perm_or_admin(user, 'sales:returns/view')
        matched_sr = 0
        for sr in sr_qs[:fetch_limit]:
            ev = _format_event(
                event_key=f"sales_return:{sr.pk}",
                record_id=sr.pk,
                activity_type='sales_return',
                type_label='مرتجع بيع',
                source_module='sales',
                title=f"مرتجع بيع #{sr.order_number}",
                notes=f"الإجمالي: {sr.grand_total:.2f} {_curr()}",
                performed_by=_actor_name(sr.created_by),
                timestamp=sr.created_at,
                status=sr.status,
                status_label=sr.get_status_display(),
                amount=sr.grand_total,
                url=reverse('sales_return_order_detail', args=[sr.pk]) if can_view_sr else '',
                icon='assignment_return',
                color='amber',
            )
            if _match_text_and_actor(ev, q_lower, actor_lower) and ev['event_key'] not in seen_keys:
                seen_keys.add(ev['event_key'])
                events.append(ev)
                matched_sr += 1
        total_count += sr_qs.count() if not (q_clean or actor_clean) else matched_sr

    # 6. Collections (sales:collections/list; Decision 2 links)
    if contact.is_customer and _want({'collection'}) and has_perm_or_admin(user, 'sales:collections/list'):
        col_qs = get_scoped_queryset(
            Collection.objects.filter(customer=contact).select_related('created_by', 'sales_order'),
            user,
            'collection',
        ).order_by('-created_at')
        if dt_from:
            col_qs = col_qs.filter(created_at__gte=dt_from)
        if dt_to:
            col_qs = col_qs.filter(created_at__lte=dt_to)
        can_view_so = has_perm_or_admin(user, 'sales:orders/view')
        col_list_base = reverse('collections_list')
        matched_col = 0
        for col in col_qs[:fetch_limit]:
            if col.sales_order_id and can_view_so:
                col_url = reverse('sales_order_detail', args=[col.sales_order_id])
            else:
                col_url = f"{col_list_base}?{urlencode({'search': str(col.serial_num)})}"
            rev_note = ' (معكوس)' if col.is_reversed else ''
            ev = _format_event(
                event_key=f"collection:{col.pk}",
                record_id=col.pk,
                activity_type='collection',
                type_label='سند تحصيل',
                source_module='sales',
                title=f"تحصيل #{col.serial_num}{rev_note}",
                notes=f"{col.amount:.2f} {_curr()} • {col.get_payment_method_display()}",
                performed_by=_actor_name(col.created_by),
                timestamp=col.created_at,
                status='reversed' if col.is_reversed else 'active',
                status_label='معكوس' if col.is_reversed else 'ساري',
                amount=col.amount,
                url=col_url,
                icon='payments',
                color='rose' if col.is_reversed else 'blue',
            )
            if _match_text_and_actor(ev, q_lower, actor_lower) and ev['event_key'] not in seen_keys:
                seen_keys.add(ev['event_key'])
                events.append(ev)
                matched_col += 1
        total_count += col_qs.count() if not (q_clean or actor_clean) else matched_col

    # 7. Purchase Orders (purchases:orders/list; link requires purchases:orders/view)
    if contact.is_supplier and _want({'order', 'purchase_order'}) and has_perm_or_admin(user, 'purchases:orders/list'):
        po_qs = get_scoped_queryset(
            PurchaseOrder.objects.filter(supplier=contact).select_related('created_by'),
            user,
            'purchaseorder',
        ).order_by('-created_at')
        if dt_from:
            po_qs = po_qs.filter(created_at__gte=dt_from)
        if dt_to:
            po_qs = po_qs.filter(created_at__lte=dt_to)
        can_view_po = has_perm_or_admin(user, 'purchases:orders/view')
        matched_po = 0
        for po in po_qs[:fetch_limit]:
            ev = _format_event(
                event_key=f"purchase_order:{po.pk}",
                record_id=po.pk,
                activity_type='order',
                type_label='أمر شراء',
                source_module='purchases',
                title=f"أمر شراء #{po.order_number}",
                notes=f"الإجمالي: {po.grand_total:.2f} {_curr()}",
                performed_by=_actor_name(po.created_by),
                timestamp=po.created_at,
                status=po.status,
                status_label=po.get_status_display(),
                amount=po.grand_total,
                url=reverse('purchase_order_detail', args=[po.pk]) if can_view_po else '',
                icon='local_shipping',
                color='purple' if po.status != 'cancelled' else 'rose',
            )
            if _match_text_and_actor(ev, q_lower, actor_lower) and ev['event_key'] not in seen_keys:
                seen_keys.add(ev['event_key'])
                events.append(ev)
                matched_po += 1
        total_count += po_qs.count() if not (q_clean or actor_clean) else matched_po

    # 8. Purchase Returns (purchases:returns/list; link requires purchases:returns/view)
    if contact.is_supplier and _want({'purchase_return', 'order'}) and has_perm_or_admin(user, 'purchases:returns/list'):
        pr_qs = get_scoped_queryset(
            PurchaseReturnOrder.objects.filter(supplier=contact).select_related('created_by'),
            user,
            'purchasereturnorder',
        ).order_by('-created_at')
        if dt_from:
            pr_qs = pr_qs.filter(created_at__gte=dt_from)
        if dt_to:
            pr_qs = pr_qs.filter(created_at__lte=dt_to)
        can_view_pr = has_perm_or_admin(user, 'purchases:returns/view')
        matched_pr = 0
        for pr in pr_qs[:fetch_limit]:
            ev = _format_event(
                event_key=f"purchase_return:{pr.pk}",
                record_id=pr.pk,
                activity_type='purchase_return',
                type_label='مرتجع شراء',
                source_module='purchases',
                title=f"مرتجع شراء #{pr.order_number}",
                notes=f"الإجمالي: {pr.grand_total:.2f} {_curr()}",
                performed_by=_actor_name(pr.created_by),
                timestamp=pr.created_at,
                status=pr.status,
                status_label=pr.get_status_display(),
                amount=pr.grand_total,
                url=reverse('purchase_return_order_detail', args=[pr.pk]) if can_view_pr else '',
                icon='assignment_return',
                color='amber',
            )
            if _match_text_and_actor(ev, q_lower, actor_lower) and ev['event_key'] not in seen_keys:
                seen_keys.add(ev['event_key'])
                events.append(ev)
                matched_pr += 1
        total_count += pr_qs.count() if not (q_clean or actor_clean) else matched_pr

    # 9. Vendor Payments (treasury:payments/list; Decision 2 links)
    if contact.is_supplier and _want({'vendor_payment', 'collection'}) and has_perm_or_admin(user, 'treasury:payments/list'):
        vp_qs = get_scoped_queryset(
            VendorPayment.objects.filter(supplier=contact).select_related('created_by', 'purchase_order'),
            user,
            'vendorpayment',
        ).order_by('-created_at')
        if dt_from:
            vp_qs = vp_qs.filter(created_at__gte=dt_from)
        if dt_to:
            vp_qs = vp_qs.filter(created_at__lte=dt_to)
        can_view_po = has_perm_or_admin(user, 'purchases:orders/view')
        vp_list_base = reverse('vendor_payments_list')
        matched_vp = 0
        for vp in vp_qs[:fetch_limit]:
            if vp.purchase_order_id and can_view_po:
                vp_url = reverse('purchase_order_detail', args=[vp.purchase_order_id])
            else:
                vp_url = f"{vp_list_base}?{urlencode({'search': str(vp.serial_num)})}"
            rev_note = ' (معكوسة)' if vp.is_reversed else ''
            ev = _format_event(
                event_key=f"vendor_payment:{vp.pk}",
                record_id=vp.pk,
                activity_type='vendor_payment',
                type_label='دفعة مورد',
                source_module='treasury',
                title=f"دفعة مورد #{vp.serial_num}{rev_note}",
                notes=f"{vp.amount:.2f} {_curr()}",
                performed_by=_actor_name(vp.created_by),
                timestamp=vp.created_at,
                status='reversed' if vp.is_reversed else 'active',
                status_label='معكوسة' if vp.is_reversed else 'سارية',
                amount=vp.amount,
                url=vp_url,
                icon='account_balance_wallet',
                color='rose' if vp.is_reversed else 'cyan',
            )
            if _match_text_and_actor(ev, q_lower, actor_lower) and ev['event_key'] not in seen_keys:
                seen_keys.add(ev['event_key'])
                events.append(ev)
                matched_vp += 1
        total_count += vp_qs.count() if not (q_clean or actor_clean) else matched_vp

    # Sort all merged events chronologically descending
    events.sort(key=lambda e: e['timestamp'], reverse=True)

    # Ensure total_count is at least len(events)
    if total_count < len(events):
        total_count = len(events)

    total_pages = max(1, (total_count + per_page_num - 1) // per_page_num)
    if page_num > total_pages:
        page_num = total_pages
    start_idx = (page_num - 1) * per_page_num
    page_slice = events[start_idx : start_idx + per_page_num]

    # Strip non-JSON-serializable datetime object from returned dicts
    serialized = []
    for ev in page_slice:
        item = dict(ev)
        item.pop('timestamp', None)
        serialized.append(item)

    return {
        'events': serialized,
        'page': page_num,
        'total_pages': total_pages,
        'total_count': total_count,
        'has_next': page_num < total_pages,
        'has_previous': page_num > 1,
    }

"""
Domain services for the contacts app.
"""
import csv
import logging
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Optional

from django.conf import settings
from django.db import transaction

from master_data.search_utils import normalize_arabic_text

logger = logging.getLogger(__name__)

_GENERIC_ADDRESS_TITLES = frozenset({'العنوان الرئيسي', 'عنوان رئيسي', 'main address', 'main'})
_GPS_MATCH_EPSILON = Decimal('0.0001')


def _resolve_supplier_source_files(source_path: str) -> list[Path]:
    """
    Resolve a supplier source directory or file path into concrete readable file paths.
    Supports directories containing .xlsx/.xls/.csv/.txt or direct files, including
    falling back to `<source_path>.xlsx` when `<source_path>` is referenced as a folder name.
    """
    raw = Path(source_path)
    if not raw.is_absolute():
        base_dir = Path(getattr(settings, 'BASE_DIR', '.'))
        candidate = base_dir / raw
    else:
        candidate = raw

    if candidate.is_dir():
        supported_exts = {'.xlsx', '.xls', '.csv', '.txt'}
        return sorted(
            p for p in candidate.iterdir()
            if p.is_file() and p.suffix.lower() in supported_exts and not p.name.startswith('~$')
        )

    if candidate.is_file():
        return [candidate]

    # Check common file extension siblings (e.g. data_folder/suppliers -> data_folder/suppliers.xlsx)
    for ext in ('.xlsx', '.xls', '.csv', '.txt'):
        alt = candidate.with_suffix(ext)
        if alt.is_file():
            return [alt]

    raise FileNotFoundError(f"Supplier source path not found: {source_path}")


def _read_supplier_entries_from_file(file_path: Path) -> list[dict]:
    """
    Read supplier entries from an Excel, CSV, or plain text file.
    Returns list of dicts with keys: 'name', 'serial_num' (optional), 'source_uuid' (optional), 'source'.
    """
    suffix = file_path.suffix.lower()
    entries = []

    if suffix in ('.xlsx', '.xls'):
        import openpyxl
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        try:
            ws = wb.active
            rows_iter = ws.iter_rows(values_only=True)
            header_row = next(rows_iter, None)
            if not header_row:
                return entries
            cols = [str(c).strip() if c is not None else '' for c in header_row]
            name_idx = next(
                (i for i, c in enumerate(cols) if c in ('الاسم', 'اسم المورد', 'المورد', 'name', 'supplier_name', 'Name')),
                0 if cols and cols[0] else None,
            )
            serial_idx = next((i for i, c in enumerate(cols) if c in ('مسلسل', 'serial', 'serial_num')), None)
            uuid_idx = next((i for i, c in enumerate(cols) if c in ('المعرف', 'uuid', 'source_uuid')), None)

            if name_idx is None:
                return entries

            for row in rows_iter:
                raw_name = row[name_idx] if name_idx < len(row) else None
                if raw_name is None:
                    continue
                name_str = str(raw_name).strip()
                if not name_str:
                    continue

                serial_val = None
                if serial_idx is not None and serial_idx < len(row) and row[serial_idx] is not None:
                    try:
                        serial_val = int(row[serial_idx])
                    except (TypeError, ValueError):
                        serial_val = None

                uuid_val = None
                if uuid_idx is not None and uuid_idx < len(row) and row[uuid_idx] is not None:
                    uuid_val = str(row[uuid_idx]).strip() or None

                entries.append({
                    'name': name_str,
                    'serial_num': serial_val,
                    'source_uuid': uuid_val,
                    'source': file_path.name,
                })
        finally:
            wb.close()

    elif suffix == '.csv':
        with file_path.open('r', encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            if reader.fieldnames:
                name_col = next(
                    (c for c in reader.fieldnames if c.strip() in ('الاسم', 'اسم المورد', 'المورد', 'name', 'supplier_name')),
                    reader.fieldnames[0],
                )
                for row in reader:
                    val = (row.get(name_col) or '').strip()
                    if val:
                        entries.append({'name': val, 'serial_num': None, 'source_uuid': None, 'source': file_path.name})

    elif suffix == '.txt':
        with file_path.open('r', encoding='utf-8-sig') as f:
            for line in f:
                val = line.strip()
                if val:
                    entries.append({'name': val, 'serial_num': None, 'source_uuid': None, 'source': file_path.name})

    return entries


def extract_supplier_names_from_source(source_path: str = 'data_folder/suppliers') -> list[dict]:
    """
    Load supplier records from `source_path` without modifying the database.
    """
    files = _resolve_supplier_source_files(source_path)
    entries = []
    for file_path in files:
        entries.extend(_read_supplier_entries_from_file(file_path))
    return entries


@transaction.atomic
def activate_suppliers_from_source(
    source_path: Optional[str] = 'data_folder/suppliers',
    supplier_names: Optional[Iterable[str]] = None,
) -> dict:
    """
    Safely match existing Contact records against supplier names (from `supplier_names` or
    `source_path`) using Arabic text normalization, and set `is_supplier=True` without
    creating new contacts, creating duplicates, or modifying unrelated records.

    Returns a detailed summary dict:
        {
            'total_input': int,
            'matched': [...],
            'activated': [...],
            'already_active': [...],
            'unmatched': [...],
            'ambiguous': [...],
        }
    """
    from contacts.models import Contact
    from treasury.models import VendorAccount

    if supplier_names is not None:
        entries = [
            {'name': str(n).strip(), 'serial_num': None, 'source_uuid': None, 'source': 'direct_list'}
            for n in supplier_names
            if str(n).strip()
        ]
    else:
        entries = extract_supplier_names_from_source(source_path or 'data_folder/suppliers')

    # Build normalized name index over existing contacts without duplicating or creating contacts
    all_contacts = list(
        Contact.objects.all().only(
            'id', 'serial_num', 'name', 'is_supplier',
            'credit_limit', 'credit_period_days', 'custom_values',
        )
    )
    normalized_index = {}
    for contact in all_contacts:
        norm = normalize_arabic_text(contact.name)
        if not norm:
            continue
        normalized_index.setdefault(norm, []).append(contact)

    matched = []
    activated = []
    already_active = []
    unmatched = []
    ambiguous = []

    for entry in entries:
        raw_name = entry['name']
        norm_query = normalize_arabic_text(raw_name)
        if not norm_query:
            unmatched.append({'input_name': raw_name, 'reason': 'empty_after_normalization'})
            continue

        candidates = normalized_index.get(norm_query, [])

        if not candidates:
            unmatched.append({
                'input_name': raw_name,
                'normalized_name': norm_query,
                'serial_num': entry.get('serial_num'),
                'reason': 'no_matching_contact',
            })
            continue

        chosen = None
        if len(candidates) == 1:
            chosen = candidates[0]
            # If external source carries serial_num or source_uuid, verify no mismatch
            expected_serial = entry.get('serial_num')
            expected_uuid = entry.get('source_uuid')
            actual_uuid = (chosen.custom_values or {}).get('source_uuid')
            if expected_serial is not None and chosen.serial_num != expected_serial:
                unmatched.append({
                    'input_name': raw_name,
                    'reason': f'serial_mismatch (expected {expected_serial}, found {chosen.serial_num})',
                })
                continue
            if expected_uuid and actual_uuid and actual_uuid != expected_uuid:
                unmatched.append({
                    'input_name': raw_name,
                    'reason': 'source_uuid_mismatch',
                })
                continue
        else:
            # Disambiguate ONLY if exact serial_num + source_uuid narrow down to 1 candidate
            expected_serial = entry.get('serial_num')
            expected_uuid = entry.get('source_uuid')
            narrowed = candidates
            if expected_serial is not None:
                narrowed = [c for c in narrowed if c.serial_num == expected_serial]
            if expected_uuid and len(narrowed) > 1:
                narrowed = [c for c in narrowed if (c.custom_values or {}).get('source_uuid') == expected_uuid]

            if len(narrowed) == 1 and (expected_serial is not None or expected_uuid):
                chosen = narrowed[0]
            else:
                ambiguous.append({
                    'input_name': raw_name,
                    'normalized_name': norm_query,
                    'candidate_ids': [c.id for c in candidates],
                    'candidate_names': [c.name for c in candidates],
                })
                continue

        was_supplier = bool(chosen.is_supplier)
        if not chosen.is_supplier:
            chosen.is_supplier = True
            chosen.save(update_fields=['is_supplier'])
            activated.append(chosen.id)
        else:
            already_active.append(chosen.id)

        _, account_created = VendorAccount.objects.get_or_create(
            supplier=chosen,
            defaults={
                'credit_limit': chosen.credit_limit,
                'credit_period_days': chosen.credit_period_days,
            },
        )

        matched.append({
            'input_name': raw_name,
            'contact_id': chosen.id,
            'serial_num': chosen.serial_num,
            'contact_name': chosen.name,
            'was_already_supplier': was_supplier,
            'vendor_account_created': account_created,
            'source': entry.get('source'),
        })

    return {
        'total_input': len(entries),
        'matched': matched,
        'activated': activated,
        'already_active': already_active,
        'unmatched': unmatched,
        'ambiguous': ambiguous,
    }


def _validate_gps_pair(lat, lng):
    """Return quantized (Decimal(lat), Decimal(lng)) if both are valid coordinates, else (None, None)."""
    if lat is None or lng is None or str(lat).strip() == '' or str(lng).strip() == '':
        return None, None
    try:
        q_lat = Decimal(str(lat).strip()).quantize(Decimal('0.0000001'))
        q_lng = Decimal(str(lng).strip()).quantize(Decimal('0.0000001'))
    except (InvalidOperation, ValueError):
        return None, None
    if not (Decimal('-90') <= q_lat <= Decimal('90')) or not (Decimal('-180') <= q_lng <= Decimal('180')):
        return None, None
    return q_lat, q_lng


def _extract_address_parts(spec) -> dict:
    """Normalize either a ContactAddress instance or a dict into comparable fields."""
    if hasattr(spec, '_meta'):
        area_obj = spec.area
        brick_obj = spec.brick
        area_id = spec.area_id
        brick_id = spec.brick_id
        title = spec.title or ''
        street = spec.street_address or ''
        sub_area = spec.sub_area or ''
        lat, lng = _validate_gps_pair(spec.latitude, spec.longitude)
        is_main = bool(spec.is_main)
    else:
        area_obj = spec.get('area')
        brick_obj = spec.get('brick')
        area_id = spec.get('area_id') or (area_obj.id if area_obj else None)
        brick_id = spec.get('brick_id') or (brick_obj.id if brick_obj else None)
        title = spec.get('title') or ''
        street = spec.get('street_address') or ''
        sub_area = spec.get('sub_area') or (brick_obj.name if brick_obj else '')
        lat, lng = _validate_gps_pair(spec.get('latitude'), spec.get('longitude'))
        is_main = bool(spec.get('is_main', False))

    norm_title = normalize_arabic_text(title)
    if norm_title in _GENERIC_ADDRESS_TITLES:
        norm_title = ''
    norm_street = normalize_arabic_text(street)
    norm_sub = normalize_arabic_text(sub_area)

    return {
        'area_obj': area_obj,
        'brick_obj': brick_obj,
        'area_id': area_id,
        'brick_id': brick_id,
        'title': str(title).strip()[:150],
        'street_address': str(street).strip(),
        'sub_area': str(sub_area).strip()[:150],
        'norm_title': norm_title,
        'norm_street': norm_street,
        'norm_sub': norm_sub,
        'latitude': lat,
        'longitude': lng,
        'is_main': is_main,
    }


def _addresses_match(existing_parts: dict, incoming_parts: dict) -> bool:
    """
    Determine whether an incoming address represents the same physical location as an existing one.

    Rules:
    - Geographic scope (`area_id`, and `brick_id` or `norm_sub`) must not conflict.
    - Distinct non-generic titles (e.g. 'Branch 1' vs 'Warehouse') prevent false merges on the same street.
    - When `norm_street` is non-empty, match on normalized street + area/brick.
    - When `norm_street` is empty, match on normalized non-generic title + area/brick,
      or GPS proximity (<= ~11m) + area/brick, or identical `(area_id, brick_id, norm_sub)`.
    """
    if existing_parts['area_id'] != incoming_parts['area_id']:
        return False
    if existing_parts['brick_id'] != incoming_parts['brick_id']:
        return False
    if (
        existing_parts['brick_id'] is None
        and existing_parts['norm_sub']
        and incoming_parts['norm_sub']
        and existing_parts['norm_sub'] != incoming_parts['norm_sub']
    ):
        return False

    # Distinct explicit branch titles on the same street are separate addresses
    if (
        existing_parts['norm_title']
        and incoming_parts['norm_title']
        and existing_parts['norm_title'] != incoming_parts['norm_title']
    ):
        return False

    if existing_parts['norm_street'] and incoming_parts['norm_street']:
        return existing_parts['norm_street'] == incoming_parts['norm_street']

    if existing_parts['norm_street'] != incoming_parts['norm_street']:
        # One has a street address and the other does not
        return False

    # Both have empty street_address
    if existing_parts['norm_title'] or incoming_parts['norm_title']:
        return existing_parts['norm_title'] == incoming_parts['norm_title']

    e_lat, e_lng = existing_parts['latitude'], existing_parts['longitude']
    i_lat, i_lng = incoming_parts['latitude'], incoming_parts['longitude']
    if e_lat is not None and e_lng is not None and i_lat is not None and i_lng is not None:
        return (
            abs(e_lat - i_lat) <= _GPS_MATCH_EPSILON
            and abs(e_lng - i_lng) <= _GPS_MATCH_EPSILON
        )

    return bool(existing_parts['area_id'] or existing_parts['brick_id'] or existing_parts['norm_sub'])


def merge_missing_addresses(
    contact,
    incoming_addresses: Iterable[dict],
    *,
    enrich_missing_gps: bool = True,
    actor=None,
    write_audit: bool = True,
) -> dict:
    """
    Compare `incoming_addresses` against `contact`'s existing `ContactAddress` records:
    - Adds only genuinely missing addresses (preserving existing PKs and main address).
    - Enriches existing addresses with missing GPS in place without overwriting valid GPS.
    - Idempotent across repeated calls/imports; writes `SecurityAuditLog` only on actual changes.
    """
    from accounts.services import AuditLogService
    from contacts.models import ContactAddress

    incoming_list = list(incoming_addresses or [])

    if not incoming_list:
        return {
            'contact_id': contact.pk,
            'protected_skipped': False,
            'existing_count': contact.addresses.count() if contact.pk else 0,
            'added_ids': [],
            'enriched_ids': [],
            'skipped_count': 0,
        }

    with transaction.atomic():
        existing_addrs = list(contact.addresses.select_for_update().order_by('id'))
        existing_pairs = [(addr, _extract_address_parts(addr)) for addr in existing_addrs]
        has_any_address = len(existing_addrs) > 0
        has_main = any(a.is_main for a in existing_addrs)

        added_ids = []
        enriched_ids = []
        skipped_count = 0

        for raw_spec in incoming_list:
            inc = _extract_address_parts(raw_spec)
            if not (inc['title'] or inc['street_address'] or inc['area_id'] or inc['brick_id'] or inc['latitude'] is not None):
                skipped_count += 1
                continue

            matched_addr = None
            for ex_addr, ex_parts in existing_pairs:
                if _addresses_match(ex_parts, inc):
                    matched_addr = ex_addr
                    break

            if matched_addr is not None:
                skipped_count += 1
                if (
                    enrich_missing_gps
                    and (matched_addr.latitude is None or matched_addr.longitude is None)
                    and inc['latitude'] is not None
                    and inc['longitude'] is not None
                ):
                    matched_addr.latitude = inc['latitude']
                    matched_addr.longitude = inc['longitude']
                    matched_addr.save(update_fields=['latitude', 'longitude'])
                    enriched_ids.append(matched_addr.id)
                    # Refresh cached parts so subsequent duplicates in same batch see the GPS
                    for idx, (ex_a, _) in enumerate(existing_pairs):
                        if ex_a.id == matched_addr.id:
                            existing_pairs[idx] = (matched_addr, _extract_address_parts(matched_addr))
                            break
                continue

            # Genuinely missing address -> create without disturbing existing PKs or main address
            new_is_main = (not has_any_address and not has_main)
            new_addr = ContactAddress.objects.create(
                contact=contact,
                title=inc['title'] or ('العنوان الرئيسي' if new_is_main else ''),
                is_main=new_is_main,
                street_address=inc['street_address'],
                area_id=inc['area_id'],
                brick_id=inc['brick_id'],
                sub_area=inc['sub_area'],
                latitude=inc['latitude'],
                longitude=inc['longitude'],
            )
            has_any_address = True
            if new_is_main:
                has_main = True
            added_ids.append(new_addr.id)
            existing_pairs.append((new_addr, _extract_address_parts(new_addr)))

        if write_audit and (added_ids or enriched_ids):
            AuditLogService.log(
                action='update',
                action_type='CONTACT_ADDRESSES_MERGED',
                module='contacts',
                actor=actor,
                record_id=contact.id,
                record_name=f"{contact.name} (#{contact.serial_num})",
                description=(
                    f"دمج عناوين جهة الاتصال #{contact.serial_num}: "
                    f"إضافة {len(added_ids)}، إثراء GPS لـ {len(enriched_ids)}."
                ),
                new_values={
                    'contact_id': contact.id,
                    'existing_inspected': len(existing_addrs),
                    'added_address_ids': added_ids,
                    'enriched_gps_address_ids': enriched_ids,
                    'duplicates_skipped': skipped_count,
                },
            )

    return {
        'contact_id': contact.pk,
        'protected_skipped': False,
        'existing_count': len(existing_addrs),
        'added_ids': added_ids,
        'enriched_ids': enriched_ids,
        'skipped_count': skipped_count,
    }


def delete_contact_safely(contact, *, user=None, request=None) -> dict:
    """
    Safely deletes a Contact ONLY when it has zero operational, CRM-activity, or
    financial history across all ERP modules.

    - Blocks deletion (raising ValidationError with Arabic guidance to deactivate
      via status='inactive') if any Visits, Agreements, PlannedVisitItems,
      SalesOrders, SalesReturnOrders, Collections, PurchaseOrders,
      PurchaseReturnOrders, VendorPayments, ExpenseVouchers, VendorBills, or
      non-empty CustomerAccount/VendorAccount ledgers exist.
    - Safely removes empty zero-balance auto-created CustomerAccount/VendorAccount
      shells (0 transactions and 0.00 balance) inside the same atomic transaction
      so unused newly created contacts can still be deleted cleanly.
    """
    from decimal import Decimal
    from django.core.exceptions import ValidationError
    from django.db.models import Q
    from django.db.models.deletion import ProtectedError
    from accounts.services import AuditLogService
    from contacts.models import Contact
    from activities.models import Agreement, PlannedVisitItem, Visit
    from sales.models import Collection, CustomerAccount, SalesOrder, SalesReturnOrder
    from purchases.models import PurchaseOrder, PurchaseReturnOrder
    from treasury.models import VendorAccount, VendorPayment
    from accounting.models import ExpenseVoucher, JournalEntryLine, VendorBill

    with transaction.atomic():
        locked = Contact.objects.select_for_update().get(pk=contact.pk)
        name = locked.name
        serial = locked.serial_num
        record_id = locked.pk
        status_val = locked.status

        blocking_labels = []
        if Visit.objects.filter(contact=locked).exists():
            blocking_labels.append('زيارات ميدانية')
        if PlannedVisitItem.objects.filter(contact=locked).exists():
            blocking_labels.append('زيارات مخططة')
        if Agreement.objects.filter(customer=locked).exists():
            blocking_labels.append('اتفاقيات')
        if SalesOrder.objects.filter(customer=locked).exists() or SalesReturnOrder.objects.filter(customer=locked).exists():
            blocking_labels.append('أوامر/مرتجعات مبيعات')
        if Collection.objects.filter(customer=locked).exists():
            blocking_labels.append('تحصيلات مالية')
        if PurchaseOrder.objects.filter(supplier=locked).exists() or PurchaseReturnOrder.objects.filter(supplier=locked).exists():
            blocking_labels.append('أوامر/مرتجعات مشتريات')
        if VendorPayment.objects.filter(supplier=locked).exists():
            blocking_labels.append('مدفوعات موردين')
        if ExpenseVoucher.objects.filter(Q(supplier=locked) | Q(customer=locked)).exists() or VendorBill.objects.filter(supplier=locked).exists():
            blocking_labels.append('سندات مصروفات/فواتير موردين')
        if JournalEntryLine.objects.filter(contact=locked).exists():
            blocking_labels.append('قيود يومية محاسبية')

        cust_acc = CustomerAccount.objects.select_for_update().filter(customer=locked).first()
        if cust_acc is not None:
            has_cust_history = (
                cust_acc.transactions.exists()
                or (cust_acc.current_balance or Decimal('0.00')) != Decimal('0.00')
                or (cust_acc.overdue_balance or Decimal('0.00')) != Decimal('0.00')
            )
            if has_cust_history:
                blocking_labels.append('حساب/حركات عميل مالية')

        vend_acc = VendorAccount.objects.select_for_update().filter(supplier=locked).first()
        if vend_acc is not None:
            has_vend_history = (
                vend_acc.transactions.exists()
                or (vend_acc.current_balance or Decimal('0.00')) != Decimal('0.00')
                or (vend_acc.overdue_balance or Decimal('0.00')) != Decimal('0.00')
            )
            if has_vend_history:
                blocking_labels.append('حساب/حركات مورد مالية')

        if blocking_labels:
            joined = '، '.join(blocking_labels)
            raise ValidationError(
                f"لا يمكن حذف جهة الاتصال '{name}' (#{serial}) لوجود سجلات تاريخية أو مالية مرتبطة بها ({joined}). "
                "يرجى تعطيل جهة الاتصال (تغيير الحالة إلى غير نشط / Inactive) بدلاً من الحذف للحفاظ على سجل العمليات."
            )

        # Safe cleanup of empty, zero-balance auto-created account shells
        if cust_acc is not None:
            cust_acc.delete()
        if vend_acc is not None:
            vend_acc.delete()

        try:
            locked.delete()
        except ProtectedError:
            raise ValidationError(
                f"لا يمكن حذف جهة الاتصال '{name}' (#{serial}) لوجود سجلات مرتبطة بها. "
                "يرجى تعطيل جهة الاتصال (غير نشط) بدلاً من الحذف."
            )

        AuditLogService.log(
            action='delete',
            module='contacts',
            user=user,
            record_id=record_id,
            record_name=f"{name} (#{serial})",
            previous_values={'name': name, 'serial_num': serial, 'status': status_val},
            ip_address=AuditLogService.get_client_ip(request) if request else None,
            user_agent=request.META.get('HTTP_USER_AGENT', '') if request else '',
        )
        return {'id': record_id, 'name': name, 'serial_num': serial}

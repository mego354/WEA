"""
Centralized Contact Classification Service (Specialty & Account Type).

Single source of truth for:
- Approved initial seed definitions (`APPROVED_SPECIALTIES`, `APPROVED_ACCOUNT_TYPES`)
- Explicit legacy canonicalization maps (`LEGACY_SPECIALTY_MAP`, `LEGACY_ACCOUNT_TYPE_MAP`)
- Strict server-side validation for Contact create/edit, Django Admin, VisitTemplate,
  AccountTypeReportGroup, and APIs
- Trusted-import canonicalization (maps explicit legacy/case variants, rejects unknown values)
- Atomic CRUD, rename propagation, safe global reference checks, and SecurityAuditLog emission
"""

from typing import Dict, Iterable, List, Optional, Tuple

from django.core.exceptions import ValidationError
from django.db import transaction

# ---------------------------------------------------------------------------
# Approved Initial Seed Lists (Phase 2B & 2D)
# ---------------------------------------------------------------------------

APPROVED_SPECIALTIES: List[Tuple[str, str]] = [
    ("Gynecology", "نساء وتوليد"),
    ("Physiotherapy", "علاج طبيعي"),
    ("Internal medicine", "باطنة"),
    ("N/A", "غير منطبق"),
    ("Orthopedics", "عظام"),
    ("General practitioner", "ممارس عام"),
    ("Pediatrics", "أطفال"),
    ("Dermatology", "جلدية"),
    ("ENT", "أنف وأذن وحنجرة"),
    ("General surgeon", "جراحة عامة"),
    ("Neurology", "مخ وأعصاب"),
    ("Nutritionist", "تغذية علاجية"),
    ("Oncology", "أورام"),
    ("Cardiologist", "قلب وأوعية دموية"),
    ("Plastic surgeon", "جراحة تجميل"),
    ("Urology", "مسالك بولية"),
    ("Dentist", "أسنان"),
    ("Maxillofacial surgery", "جراحة وجه وفكين"),
    ("Obesity and laparoscopic surgery", "جراحة سمنة ومناظير"),
    ("Andrology", "ذكورة"),
    ("Ophthalmology", "رمد وعيون"),
]

APPROVED_ACCOUNT_TYPES: List[Tuple[str, str]] = [
    ("Clinic", "عيادة"),
    ("Pharmacy", "صيدلية"),
    ("Polyclinic", "مجمع عيادات"),
    ("Hospital", "مستشفى"),
    ("Drug Store", "مخزن أدوية"),
    ("Contract", "تعاقدات"),
    ("Health Unit", "وحدة صحية"),
    ("Distributor", "موزع"),
]

# ---------------------------------------------------------------------------
# Explicit Legacy Canonicalization Mappings (casefolded, whitespace-collapsed keys)
# ---------------------------------------------------------------------------

LEGACY_SPECIALTY_MAP: Dict[str, str] = {
    # Explicit Phase 2A mappings
    "family medicine": "Gynecology",
    "gynaecology": "Gynecology",
    "phyciatery": "Physiotherapy",
    "psychiatry": "Physiotherapy",
    "rheumatologist": "Physiotherapy",
    "nephrology": "Internal medicine",
    "hematology": "Internal medicine",
    "er": "Internal medicine",
    "bariatricians": "Internal medicine",
    "pulmonologist": "Internal medicine",
    "pulmonology": "Internal medicine",
    "endocrinologist": "Internal medicine",
    "gastroenterologist": "Internal medicine",
    "surgery": "Internal medicine",
    "pain management": "Internal medicine",
    "vascular surgeon": "Internal medicine",
    "immunologist": "Internal medicine",
    "intensivists": "Internal medicine",
    "neurosurgeon": "Internal medicine",
    "neuropsychiatrist": "Internal medicine",
    "cardiothoracic": "Internal medicine",
    "surgical oncologist": "Internal medicine",
    "beauty specialist": "Internal medicine",
    "pharmacist": "N/A",
    # Case & wording variants
    "pediatrics": "Pediatrics",
    "internal medicine": "Internal medicine",
    "ent": "ENT",
    "dermatology": "Dermatology",
    "general practice": "General practitioner",
    "general surgeon": "General surgeon",
    "general surgery": "General surgeon",
}

LEGACY_ACCOUNT_TYPE_MAP: Dict[str, str] = {
    # Explicit Phase 2C mappings
    "warehouse": "Drug Store",
    "store": "Drug Store",
    "organization": "Clinic",
    "medical instrument": "Clinic",
    "x-ray lab": "Clinic",
    "medical center": "Clinic",
    "physician": "Clinic",
    "ambulance service company": "Clinic",
    "nursing company": "Clinic",
    "home care company": "Clinic",
    "optics center": "Clinic",
    "center": "Clinic",
    "pharmacist": "Pharmacy",
    "dispensary": "Contract",
    "bank": "Contract",
    # Historical case variants
    "distributor": "Distributor",
    "clinic": "Clinic",
    "pharmacy": "Pharmacy",
    "polyclinic": "Polyclinic",
    "hospital": "Hospital",
    "drug store": "Drug Store",
    "contract": "Contract",
    "health unit": "Health Unit",
    # Historical Arabic literal found in legacy migration scripts
    "عيادة": "Clinic",
    "صيدلية": "Pharmacy",
}


def normalize_classification_key(value: Optional[str]) -> str:
    """Collapse internal whitespace, strip, and casefold for exact lookup matching."""
    if value is None:
        return ""
    return " ".join(str(value).strip().split()).casefold()


def _clean_raw_input(value: Optional[str]) -> str:
    if value is None:
        return ""
    cleaned = " ".join(str(value).strip().split())
    if cleaned.casefold() in ("nan", "none", "null"):
        return ""
    return cleaned


def _get_lookup_maps(kind: str, request=None):
    """
    Return `(active_map, all_map)` where each maps `name_normalized -> canonical name`.
    Backed by `SettingsService` request-scoped cache.
    """
    from master_data.services import SettingsService

    if kind == "specialty":
        all_objs = SettingsService.get_contact_specialties(active_only=False, request=request)
    elif kind == "account_type":
        all_objs = SettingsService.get_contact_account_types(active_only=False, request=request)
    else:
        raise ValueError(f"Unsupported classification kind: {kind}")

    active_map: Dict[str, str] = {}
    all_map: Dict[str, str] = {}
    for obj in all_objs:
        key = obj.name_normalized or normalize_classification_key(obj.name)
        all_map[key] = obj.name
        if obj.is_active:
            active_map[key] = obj.name
    return active_map, all_map


# ---------------------------------------------------------------------------
# Strict Validation for Interactive Write Paths (UI, Forms, Admin, APIs)
# ---------------------------------------------------------------------------

def validate_specialty(
    value: Optional[str],
    *,
    allow_blank: bool = True,
    current_value: Optional[str] = None,
    request=None,
) -> str:
    """
    Validate a Contact.specialty value against active ContactSpecialty rows.
    - Returns canonical name (preserving exact registry casing) or '' when blank is allowed.
    - Allows keeping an existing inactive value ONLY when unchanged (`current_value`).
    - Raises `ValidationError` on unknown or newly chosen inactive values.
    """
    cleaned = _clean_raw_input(value)
    if not cleaned:
        if allow_blank:
            return ""
        raise ValidationError({"specialty": "التخصص حقل إلزامي."})

    key = normalize_classification_key(cleaned)
    active_map, all_map = _get_lookup_maps("specialty", request=request)

    if key in active_map:
        return active_map[key]

    # Permit keeping an unchanged inactive value on an existing contact
    if current_value is not None:
        curr_key = normalize_classification_key(current_value)
        if curr_key and key == curr_key and key in all_map:
            return all_map[key]

    if key in all_map:
        raise ValidationError({
            "specialty": f"التخصص '{all_map[key]}' غير مفعل حالياً. يرجى اختيار تخصص معتمد ومفعل."
        })
    raise ValidationError({
        "specialty": f"التخصص '{cleaned}' غير معتمد. يرجى الاختيار من قائمة التخصصات المعتمدة."
    })


def validate_account_type(
    value: Optional[str],
    *,
    allow_blank: bool = True,
    current_value: Optional[str] = None,
    request=None,
) -> str:
    """
    Validate a Contact.account_type value against active ContactAccountType rows.
    - Returns canonical name or '' when blank is allowed.
    - Allows keeping an existing inactive value ONLY when unchanged (`current_value`).
    - Raises `ValidationError` on unknown or newly chosen inactive values.
    """
    cleaned = _clean_raw_input(value)
    if not cleaned:
        if allow_blank:
            return ""
        raise ValidationError({"account_type": "نوع الحساب حقل إلزامي."})

    key = normalize_classification_key(cleaned)
    active_map, all_map = _get_lookup_maps("account_type", request=request)

    if key in active_map:
        return active_map[key]

    if current_value is not None:
        curr_key = normalize_classification_key(current_value)
        if curr_key and key == curr_key and key in all_map:
            return all_map[key]

    if key in all_map:
        raise ValidationError({
            "account_type": f"نوع الحساب '{all_map[key]}' غير مفعل حالياً. يرجى اختيار نوع حساب معتمد ومفعل."
        })
    raise ValidationError({
        "account_type": f"نوع الحساب '{cleaned}' غير معتمد. يرجى الاختيار من قائمة أنواع الحسابات المعتمدة."
    })


def validate_account_types_list(
    values: Iterable[str],
    *,
    allow_empty: bool = True,
    existing_values: Optional[Iterable[str]] = None,
    field_name: str = "account_types",
    request=None,
) -> List[str]:
    """
    Validate a list of account types (used by AccountTypeReportGroup & VisitTemplateForm).
    - Every value must exist in active ContactAccountType rows (or be an unchanged existing value).
    - Returns deduplicated list of canonical names.
    """
    active_map, all_map = _get_lookup_maps("account_type", request=request)
    existing_keys = {
        normalize_classification_key(v)
        for v in (existing_values or [])
        if _clean_raw_input(v)
    }

    cleaned_list: List[str] = []
    seen = set()
    invalid: List[str] = []

    for raw in (values or []):
        item = _clean_raw_input(raw)
        if not item:
            continue
        key = normalize_classification_key(item)
        if key in active_map:
            canon = active_map[key]
        elif key in existing_keys and key in all_map:
            canon = all_map[key]
        else:
            invalid.append(item)
            continue
        c_key = normalize_classification_key(canon)
        if c_key not in seen:
            seen.add(c_key)
            cleaned_list.append(canon)

    if invalid:
        raise ValidationError({
            field_name: "أنواع حسابات غير معتمدة أو غير مفعلة: " + "، ".join(invalid)
        })
    if not cleaned_list and not allow_empty:
        raise ValidationError({
            field_name: "يجب اختيار نوع حساب معتمد واحد على الأقل."
        })
    return cleaned_list


# ---------------------------------------------------------------------------
# Trusted Import / Sync Canonicalization (Legacy Mapping + Strict Validation)
# ---------------------------------------------------------------------------

def canonicalize_specialty_for_import(
    raw_value: Optional[str],
    *,
    allow_blank: bool = True,
    request=None,
) -> Tuple[str, Optional[str]]:
    """
    Canonicalize an incoming specialty string from Excel/WEA/sync imports:
    1. Empty stays '' (never auto-converted to N/A).
    2. Exact case-insensitive match against active ContactSpecialty rows.
    3. Explicit legacy mapping lookup (`LEGACY_SPECIALTY_MAP`) -> verified against active rows.
    4. Unknown values return ('', error_message) — never silently accepted.
    """
    cleaned = _clean_raw_input(raw_value)
    if not cleaned:
        if allow_blank:
            return "", None
        return "", "التخصص مطلوب."

    key = normalize_classification_key(cleaned)
    active_map, _ = _get_lookup_maps("specialty", request=request)

    if key in active_map:
        return active_map[key], None

    mapped = LEGACY_SPECIALTY_MAP.get(key)
    if mapped:
        mapped_key = normalize_classification_key(mapped)
        if mapped_key in active_map:
            return active_map[mapped_key], None

    return "", f"التخصص '{cleaned}' غير معتمد في دليل التخصصات."


def canonicalize_account_type_for_import(
    raw_value: Optional[str],
    *,
    allow_blank: bool = True,
    request=None,
) -> Tuple[str, Optional[str]]:
    """
    Canonicalize an incoming account_type string from Excel/WEA/sync imports:
    1. Empty stays '' (never auto-assigned).
    2. Exact case-insensitive match against active ContactAccountType rows.
    3. Explicit legacy mapping lookup (`LEGACY_ACCOUNT_TYPE_MAP`) -> verified against active rows.
    4. Unknown values return ('', error_message) — never silently accepted.
    """
    cleaned = _clean_raw_input(raw_value)
    if not cleaned:
        if allow_blank:
            return "", None
        return "", "نوع الحساب مطلوب."

    key = normalize_classification_key(cleaned)
    active_map, _ = _get_lookup_maps("account_type", request=request)

    if key in active_map:
        return active_map[key], None

    mapped = LEGACY_ACCOUNT_TYPE_MAP.get(key)
    if mapped:
        mapped_key = normalize_classification_key(mapped)
        if mapped_key in active_map:
            return active_map[mapped_key], None

    return "", f"نوع الحساب '{cleaned}' غير معتمد في دليل أنواع الحسابات."


# ---------------------------------------------------------------------------
# Settings CRUD, Global Reference Checks, & Atomic Rename Propagation
# ---------------------------------------------------------------------------

def _get_model_for_kind(kind: str):
    from master_data.models import ContactAccountType, ContactSpecialty

    if kind == "specialty":
        return ContactSpecialty
    if kind == "account_type":
        return ContactAccountType
    raise ValueError(f"Unsupported classification kind: {kind}")


def get_classification_reference_counts(kind: str, canonical_name: str) -> Dict[str, int]:
    """
    Return GLOBAL reference counts across the entire database (intentionally ignoring
    user DataScope so an admin cannot delete a classification still referenced in
    another governorate/brick).
    """
    from activities.models import VisitTemplate
    from contacts.models import Contact
    from master_data.models import AccountTypeReportGroup

    target_key = normalize_classification_key(canonical_name)
    if not target_key:
        return {"contacts": 0, "report_groups": 0, "visit_templates": 0, "total": 0}

    if kind == "specialty":
        contacts_count = Contact.objects.filter(specialty__iexact=canonical_name).count()
        templates_count = sum(
            1
            for vals in VisitTemplate.objects.values_list("specialties", flat=True)
            if any(normalize_classification_key(v) == target_key for v in (vals or []))
        )
        return {
            "contacts": contacts_count,
            "report_groups": 0,
            "visit_templates": templates_count,
            "total": contacts_count + templates_count,
        }

    if kind == "account_type":
        contacts_count = Contact.objects.filter(account_type__iexact=canonical_name).count()
        groups_count = sum(
            1
            for vals in AccountTypeReportGroup.objects.values_list("account_types", flat=True)
            if any(normalize_classification_key(v) == target_key for v in (vals or []))
        )
        templates_count = sum(
            1
            for vals in VisitTemplate.objects.values_list("restrict_account_types", flat=True)
            if any(normalize_classification_key(v) == target_key for v in (vals or []))
        )
        return {
            "contacts": contacts_count,
            "report_groups": groups_count,
            "visit_templates": templates_count,
            "total": contacts_count + groups_count + templates_count,
        }

    raise ValueError(f"Unsupported classification kind: {kind}")


def _replace_in_json_list(items, old_key: str, new_name: str) -> Tuple[List[str], bool]:
    if not isinstance(items, list):
        return items, False
    changed = False
    new_list: List[str] = []
    seen = set()
    for val in items:
        s = _clean_raw_input(val)
        if not s:
            continue
        if normalize_classification_key(s) == old_key:
            s = new_name
            changed = True
        k = normalize_classification_key(s)
        if k not in seen:
            seen.add(k)
            new_list.append(s)
    return new_list, changed


@transaction.atomic
def create_classification(
    kind: str,
    *,
    name: str,
    display_name_ar: str = "",
    display_order: Optional[int] = None,
    is_active: bool = True,
    actor=None,
    request=None,
):
    from accounts.services import AuditLogService
    from master_data.services import SettingsService

    model_cls = _get_model_for_kind(kind)
    if display_order is None:
        max_order = model_cls.objects.order_by("-display_order").values_list("display_order", flat=True).first() or 0
        display_order = max_order + 1

    obj = model_cls(
        name=name,
        display_name_ar=display_name_ar or "",
        display_order=max(1, int(display_order)),
        is_active=bool(is_active),
    )
    obj.full_clean()
    obj.save()
    SettingsService.clear_cache()

    label_ar = "التخصص" if kind == "specialty" else "نوع الحساب"
    AuditLogService.log(
        action_type="CLASSIFICATION_CREATED",
        module="settings",
        actor=actor,
        record_id=obj.pk,
        record_name=obj.name,
        new_values={
            "kind": kind,
            "name": obj.name,
            "display_name_ar": obj.display_name_ar,
            "display_order": obj.display_order,
            "is_active": obj.is_active,
        },
        description=f"إضافة {label_ar} جديد: {obj.name}",
        status="SUCCESS",
        request=request,
    )
    return obj


@transaction.atomic
def update_classification(
    kind: str,
    obj,
    *,
    name: str,
    display_name_ar: str = "",
    display_order: Optional[int] = None,
    is_active: Optional[bool] = None,
    actor=None,
    request=None,
) -> Dict[str, int]:
    """
    Update a classification record. If `name` changed, atomically propagates the
    canonical rename to Contact, AccountTypeReportGroup, and VisitTemplate records.
    Returns dict of affected counts.
    """
    from accounts.services import AuditLogService
    from activities.models import VisitTemplate
    from contacts.models import Contact
    from master_data.models import AccountTypeReportGroup
    from master_data.services import SettingsService

    old_name = obj.name
    old_key = obj.name_normalized or normalize_classification_key(old_name)
    old_snapshot = {
        "kind": kind,
        "name": obj.name,
        "display_name_ar": obj.display_name_ar,
        "display_order": obj.display_order,
        "is_active": obj.is_active,
    }

    obj.name = name
    obj.display_name_ar = display_name_ar or ""
    if display_order is not None:
        obj.display_order = max(1, int(display_order))
    if is_active is not None:
        obj.is_active = bool(is_active)

    obj.full_clean()
    obj.save()

    new_name = obj.name
    renamed = (old_name != new_name)
    affected = {"contacts": 0, "report_groups": 0, "visit_templates": 0}

    if renamed:
        if kind == "specialty":
            affected["contacts"] = Contact.objects.filter(specialty__iexact=old_name).update(specialty=new_name)
            for tmpl in VisitTemplate.objects.all():
                updated_list, changed = _replace_in_json_list(tmpl.specialties, old_key, new_name)
                if changed:
                    VisitTemplate.objects.filter(pk=tmpl.pk).update(specialties=updated_list)
                    affected["visit_templates"] += 1
        else:
            affected["contacts"] = Contact.objects.filter(account_type__iexact=old_name).update(account_type=new_name)
            for grp in AccountTypeReportGroup.objects.all():
                updated_list, changed = _replace_in_json_list(grp.account_types, old_key, new_name)
                if changed:
                    AccountTypeReportGroup.objects.filter(pk=grp.pk).update(account_types=updated_list)
                    affected["report_groups"] += 1
            for tmpl in VisitTemplate.objects.all():
                updated_list, changed = _replace_in_json_list(tmpl.restrict_account_types, old_key, new_name)
                if changed:
                    VisitTemplate.objects.filter(pk=tmpl.pk).update(restrict_account_types=updated_list)
                    affected["visit_templates"] += 1
            from master_data.models import LocationSettings
            for loc_cfg in LocationSettings.objects.all():
                updated_list, changed = _replace_in_json_list(loc_cfg.duplicate_visit_account_types, old_key, new_name)
                if changed:
                    LocationSettings.objects.filter(pk=loc_cfg.pk).update(duplicate_visit_account_types=updated_list)

    SettingsService.clear_cache()

    label_ar = "التخصص" if kind == "specialty" else "نوع الحساب"
    action_type = "CLASSIFICATION_RENAMED" if renamed else "CLASSIFICATION_UPDATED"
    desc = (
        f"تعديل وتوحيد اسم {label_ar} من '{old_name}' إلى '{new_name}' (تأثر {affected['contacts']} جهة اتصال)"
        if renamed
        else f"تحديث بيانات {label_ar}: {new_name}"
    )
    AuditLogService.log(
        action_type=action_type,
        module="settings",
        actor=actor,
        record_id=obj.pk,
        record_name=obj.name,
        previous_values=old_snapshot,
        new_values={
            "kind": kind,
            "name": obj.name,
            "display_name_ar": obj.display_name_ar,
            "display_order": obj.display_order,
            "is_active": obj.is_active,
            "affected_contacts": affected["contacts"],
            "affected_report_groups": affected["report_groups"],
            "affected_visit_templates": affected["visit_templates"],
        },
        description=desc,
        status="SUCCESS",
        request=request,
    )
    return affected


@transaction.atomic
def toggle_classification_active(kind: str, obj, *, actor=None, request=None):
    from accounts.services import AuditLogService
    from master_data.services import SettingsService

    prev_active = obj.is_active
    obj.is_active = not obj.is_active
    obj.save(update_fields=["is_active", "updated_at"])
    SettingsService.clear_cache()

    label_ar = "التخصص" if kind == "specialty" else "نوع الحساب"
    AuditLogService.log(
        action_type="CLASSIFICATION_TOGGLED",
        module="settings",
        actor=actor,
        record_id=obj.pk,
        record_name=obj.name,
        previous_values={"kind": kind, "is_active": prev_active},
        new_values={"kind": kind, "is_active": obj.is_active},
        description=f"{'تفعيل' if obj.is_active else 'تعطيل'} {label_ar}: {obj.name}",
        status="SUCCESS",
        request=request,
    )
    return obj


@transaction.atomic
def reorder_classification(kind: str, pk: int, direction: str, *, actor=None, request=None) -> bool:
    from accounts.services import AuditLogService
    from master_data.services import SettingsService

    model_cls = _get_model_for_kind(kind)
    items = list(model_cls.objects.all().order_by("display_order", "name", "id"))
    idx = next((i for i, item in enumerate(items) if item.pk == pk), None)
    if idx is None:
        return False

    direction = (direction or "").strip().lower()
    swap_idx = idx - 1 if direction == "up" else (idx + 1 if direction == "down" else None)
    if swap_idx is None or not (0 <= swap_idx < len(items)):
        return False

    items[idx], items[swap_idx] = items[swap_idx], items[idx]
    for order_num, item in enumerate(items, start=1):
        if item.display_order != order_num:
            item.display_order = order_num
            item.save(update_fields=["display_order", "updated_at"])

    SettingsService.clear_cache()
    AuditLogService.log(
        action_type="CLASSIFICATION_REORDERED",
        module="settings",
        actor=actor,
        record_id=pk,
        record_name=items[swap_idx].name,
        new_values={"kind": kind, "order": [i.id for i in items]},
        description=f"إعادة ترتيب {'التخصصات' if kind == 'specialty' else 'أنواع الحسابات'}",
        status="SUCCESS",
        request=request,
    )
    return True


@transaction.atomic
def delete_classification(kind: str, obj, *, actor=None, request=None):
    """
    Safely delete a classification ONLY if it has zero global references across
    Contact, AccountTypeReportGroup, and VisitTemplate.
    """
    from accounts.services import AuditLogService
    from master_data.services import SettingsService

    refs = get_classification_reference_counts(kind, obj.name)
    if refs["total"] > 0:
        parts = []
        if refs["contacts"]:
            parts.append(f"{refs['contacts']} جهة اتصال")
        if refs["report_groups"]:
            parts.append(f"{refs['report_groups']} مجموعة تقارير")
        if refs["visit_templates"]:
            parts.append(f"{refs['visit_templates']} قالب زيارة")
        raise ValidationError(
            f"لا يمكن حذف '{obj.name}' لأنه مستخدم حالياً في: {'، '.join(parts)}. يمكنك تعطيله بدلاً من الحذف."
        )

    snapshot = {
        "kind": kind,
        "name": obj.name,
        "display_name_ar": obj.display_name_ar,
        "display_order": obj.display_order,
        "is_active": obj.is_active,
    }
    rec_id = obj.pk
    rec_name = obj.name
    obj.delete()
    SettingsService.clear_cache()

    label_ar = "التخصص" if kind == "specialty" else "نوع الحساب"
    AuditLogService.log(
        action_type="CLASSIFICATION_DELETED",
        module="settings",
        actor=actor,
        record_id=rec_id,
        record_name=rec_name,
        previous_values=snapshot,
        description=f"حذف {label_ar}: {rec_name}",
        status="SUCCESS",
        request=request,
    )

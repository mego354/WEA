import json
from django.db import migrations

from master_data.classification_service import (
    APPROVED_ACCOUNT_TYPES,
    APPROVED_SPECIALTIES,
    LEGACY_ACCOUNT_TYPE_MAP,
    LEGACY_SPECIALTY_MAP,
    normalize_classification_key,
)

BATCH_ID = "standardize_contact_classifications_v1"


def _resolve_canonical(raw_value, active_by_key, legacy_map):
    """Resolve raw DB string to canonical active name, or None if unmapped."""
    cleaned = " ".join(str(raw_value or "").strip().split())
    if not cleaned:
        return ""
    key = normalize_classification_key(cleaned)
    if key in active_by_key:
        return active_by_key[key]
    mapped = legacy_map.get(key)
    if mapped:
        m_key = normalize_classification_key(mapped)
        if m_key in active_by_key:
            return active_by_key[m_key]
    return None


def standardize_forward(apps, schema_editor):
    ContactSpecialty = apps.get_model("master_data", "ContactSpecialty")
    ContactAccountType = apps.get_model("master_data", "ContactAccountType")
    AccountTypeReportGroup = apps.get_model("master_data", "AccountTypeReportGroup")
    ClassificationMigrationBackup = apps.get_model("master_data", "ClassificationMigrationBackup")
    Contact = apps.get_model("contacts", "Contact")
    VisitTemplate = apps.get_model("activities", "VisitTemplate")

    # 1. Seed approved active Specialties & Account Types (idempotent)
    active_specialties_by_key = {}
    for order_idx, (name, label_ar) in enumerate(APPROVED_SPECIALTIES, start=1):
        norm = normalize_classification_key(name)
        obj, _ = ContactSpecialty.objects.update_or_create(
            name_normalized=norm,
            defaults={
                "name": name,
                "display_name_ar": label_ar,
                "is_active": True,
                "display_order": order_idx,
            },
        )
        active_specialties_by_key[norm] = obj.name

    active_account_types_by_key = {}
    for order_idx, (name, label_ar) in enumerate(APPROVED_ACCOUNT_TYPES, start=1):
        norm = normalize_classification_key(name)
        obj, _ = ContactAccountType.objects.update_or_create(
            name_normalized=norm,
            defaults={
                "name": name,
                "display_name_ar": label_ar,
                "is_active": True,
                "display_order": order_idx,
            },
        )
        active_account_types_by_key[norm] = obj.name

    backup_rows = []

    # 2. Migrate Contact.specialty (bulk updates per distinct value, preserving empty strings)
    distinct_specialties = list(
        Contact.objects.exclude(specialty="")
        .exclude(specialty__isnull=True)
        .values_list("specialty", flat=True)
        .distinct()
    )
    for raw_val in distinct_specialties:
        target = _resolve_canonical(raw_val, active_specialties_by_key, LEGACY_SPECIALTY_MAP)
        if target is None:
            # Unmapped legacy value: preserve without data loss as an inactive lookup entry
            cleaned = " ".join(str(raw_val).strip().split())
            norm = normalize_classification_key(cleaned)
            ContactSpecialty.objects.get_or_create(
                name_normalized=norm,
                defaults={
                    "name": cleaned,
                    "display_name_ar": "",
                    "is_active": False,
                    "display_order": 999,
                },
            )
            target = cleaned

        if raw_val != target:
            affected_ids = list(
                Contact.objects.filter(specialty=raw_val).values_list("id", flat=True)
            )
            for cid in affected_ids:
                backup_rows.append(
                    ClassificationMigrationBackup(
                        batch_id=BATCH_ID,
                        entity_type="contact",
                        record_id=cid,
                        field_name="specialty",
                        old_value=raw_val,
                        new_value=target,
                    )
                )
            Contact.objects.filter(specialty=raw_val).update(specialty=target)

    # 3. Migrate Contact.account_type (bulk updates per distinct value, preserving empty strings)
    distinct_account_types = list(
        Contact.objects.exclude(account_type="")
        .exclude(account_type__isnull=True)
        .values_list("account_type", flat=True)
        .distinct()
    )
    for raw_val in distinct_account_types:
        target = _resolve_canonical(raw_val, active_account_types_by_key, LEGACY_ACCOUNT_TYPE_MAP)
        if target is None:
            # e.g. 'Others' on 1 existing contact: preserve as inactive so no data is lost
            cleaned = " ".join(str(raw_val).strip().split())
            norm = normalize_classification_key(cleaned)
            ContactAccountType.objects.get_or_create(
                name_normalized=norm,
                defaults={
                    "name": cleaned,
                    "display_name_ar": "",
                    "is_active": False,
                    "display_order": 999,
                },
            )
            target = cleaned

        if raw_val != target:
            affected_ids = list(
                Contact.objects.filter(account_type=raw_val).values_list("id", flat=True)
            )
            for cid in affected_ids:
                backup_rows.append(
                    ClassificationMigrationBackup(
                        batch_id=BATCH_ID,
                        entity_type="contact",
                        record_id=cid,
                        field_name="account_type",
                        old_value=raw_val,
                        new_value=target,
                    )
                )
            Contact.objects.filter(account_type=raw_val).update(account_type=target)

    # 4. Clean AccountTypeReportGroup.account_types (preserving active-group exclusivity)
    claimed_by_active_groups = set()
    groups = list(AccountTypeReportGroup.objects.all().order_by("display_order", "id"))
    for grp in groups:
        orig_types = list(grp.account_types or [])
        cleaned_types = []
        seen_local = set()
        for raw_t in orig_types:
            canon = _resolve_canonical(raw_t, active_account_types_by_key, LEGACY_ACCOUNT_TYPE_MAP)
            if not canon:
                continue
            c_key = normalize_classification_key(canon)
            if c_key in seen_local:
                continue
            if grp.is_active and c_key in claimed_by_active_groups:
                # Already claimed by an earlier active group (e.g. Clinic in Group 2)
                continue
            seen_local.add(c_key)
            cleaned_types.append(canon)
            if grp.is_active:
                claimed_by_active_groups.add(c_key)

        if cleaned_types != orig_types:
            backup_rows.append(
                ClassificationMigrationBackup(
                    batch_id=BATCH_ID,
                    entity_type="report_group",
                    record_id=grp.id,
                    field_name="account_types",
                    old_value=json.dumps(orig_types, ensure_ascii=False),
                    new_value=json.dumps(cleaned_types, ensure_ascii=False),
                )
            )
            AccountTypeReportGroup.objects.filter(pk=grp.pk).update(account_types=cleaned_types)

    # 5. Clean VisitTemplate.restrict_account_types & specialties
    for tmpl in VisitTemplate.objects.all().order_by("id"):
        orig_types = list(tmpl.restrict_account_types or [])
        if orig_types:
            cleaned_types = []
            seen_local = set()
            for raw_t in orig_types:
                canon = _resolve_canonical(raw_t, active_account_types_by_key, LEGACY_ACCOUNT_TYPE_MAP)
                if not canon:
                    continue
                c_key = normalize_classification_key(canon)
                if c_key not in seen_local:
                    seen_local.add(c_key)
                    cleaned_types.append(canon)

            if cleaned_types != orig_types:
                backup_rows.append(
                    ClassificationMigrationBackup(
                        batch_id=BATCH_ID,
                        entity_type="visit_template",
                        record_id=tmpl.id,
                        field_name="restrict_account_types",
                        old_value=json.dumps(orig_types, ensure_ascii=False),
                        new_value=json.dumps(cleaned_types, ensure_ascii=False),
                    )
                )
                VisitTemplate.objects.filter(pk=tmpl.pk).update(restrict_account_types=cleaned_types)

        orig_specs = list(tmpl.specialties or [])
        if orig_specs:
            cleaned_specs = []
            seen_local = set()
            for raw_s in orig_specs:
                canon = _resolve_canonical(raw_s, active_specialties_by_key, LEGACY_SPECIALTY_MAP)
                if not canon:
                    continue
                c_key = normalize_classification_key(canon)
                if c_key not in seen_local:
                    seen_local.add(c_key)
                    cleaned_specs.append(canon)
            if cleaned_specs != orig_specs:
                backup_rows.append(
                    ClassificationMigrationBackup(
                        batch_id=BATCH_ID,
                        entity_type="visit_template",
                        record_id=tmpl.id,
                        field_name="specialties",
                        old_value=json.dumps(orig_specs, ensure_ascii=False),
                        new_value=json.dumps(cleaned_specs, ensure_ascii=False),
                    )
                )
                VisitTemplate.objects.filter(pk=tmpl.pk).update(specialties=cleaned_specs)

    if backup_rows:
        ClassificationMigrationBackup.objects.bulk_create(backup_rows, batch_size=500)

    # 6. Post-migration integrity verification (fail & rollback on any violation)
    all_spec_names = set(ContactSpecialty.objects.values_list("name", flat=True))
    all_at_names = set(ContactAccountType.objects.values_list("name", flat=True))

    bad_specs = (
        Contact.objects.exclude(specialty="")
        .exclude(specialty__isnull=True)
        .exclude(specialty__in=all_spec_names)
        .values_list("specialty", flat=True)
        .distinct()
    )
    if bad_specs.exists():
        raise RuntimeError(f"Post-migration verification failed — unmapped specialties remain: {list(bad_specs)}")

    bad_ats = (
        Contact.objects.exclude(account_type="")
        .exclude(account_type__isnull=True)
        .exclude(account_type__in=all_at_names)
        .values_list("account_type", flat=True)
        .distinct()
    )
    if bad_ats.exists():
        raise RuntimeError(f"Post-migration verification failed — unmapped account types remain: {list(bad_ats)}")


def standardize_backward(apps, schema_editor):
    """
    Safe, non-destructive reverse migration:
    Restores original values from ClassificationMigrationBackup ONLY when the
    current value still matches `backup.new_value`, avoiding silently overwriting
    subsequent user edits.
    """
    ClassificationMigrationBackup = apps.get_model("master_data", "ClassificationMigrationBackup")
    AccountTypeReportGroup = apps.get_model("master_data", "AccountTypeReportGroup")
    Contact = apps.get_model("contacts", "Contact")
    VisitTemplate = apps.get_model("activities", "VisitTemplate")

    backups = list(
        ClassificationMigrationBackup.objects.filter(batch_id=BATCH_ID).order_by("id")
    )

    for b in backups:
        if b.entity_type == "contact" and b.field_name in ("specialty", "account_type"):
            Contact.objects.filter(
                pk=b.record_id,
                **{b.field_name: b.new_value},
            ).update(**{b.field_name: b.old_value})
        elif b.entity_type == "report_group" and b.field_name == "account_types":
            grp = AccountTypeReportGroup.objects.filter(pk=b.record_id).first()
            if grp and json.dumps(list(grp.account_types or []), ensure_ascii=False) == b.new_value:
                AccountTypeReportGroup.objects.filter(pk=b.record_id).update(
                    account_types=json.loads(b.old_value)
                )
        elif b.entity_type == "visit_template" and b.field_name in ("restrict_account_types", "specialties"):
            tmpl = VisitTemplate.objects.filter(pk=b.record_id).first()
            if tmpl and json.dumps(list(getattr(tmpl, b.field_name) or []), ensure_ascii=False) == b.new_value:
                VisitTemplate.objects.filter(pk=b.record_id).update(
                    **{b.field_name: json.loads(b.old_value)}
                )

    ClassificationMigrationBackup.objects.filter(batch_id=BATCH_ID).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("master_data", "0015_contactaccounttype_contactspecialty_and_more"),
        ("contacts", "0015_alter_contact_specialty"),
        ("activities", "0031_visit_outcome_eligibility_and_indexes"),
    ]

    operations = [
        migrations.RunPython(standardize_forward, standardize_backward),
    ]

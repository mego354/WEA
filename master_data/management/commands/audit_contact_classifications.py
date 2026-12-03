"""
Read-only audit & dry-run verification command for Contact Specialty & Account Type
standardization. Safe to run before or after migrations on any environment.

Usage:
    python manage.py audit_contact_classifications
"""

from django.core.management.base import BaseCommand
from django.db.models import Count

from activities.models import VisitTemplate
from contacts.models import Contact
from master_data.classification_service import (
    LEGACY_ACCOUNT_TYPE_MAP,
    LEGACY_SPECIALTY_MAP,
    normalize_classification_key,
)
from master_data.models import (
    AccountTypeReportGroup,
    ClassificationMigrationBackup,
    ContactAccountType,
    ContactSpecialty,
)


class Command(BaseCommand):
    help = "Audit Contact.specialty, Contact.account_type, ReportGroups, and VisitTemplates against the central lookup registry (read-only)."

    def handle(self, *args, **options):
        active_specs = {
            normalize_classification_key(s.name): s.name
            for s in ContactSpecialty.objects.filter(is_active=True)
        }
        all_specs = {
            normalize_classification_key(s.name): s.name
            for s in ContactSpecialty.objects.all()
        }
        active_ats = {
            normalize_classification_key(a.name): a.name
            for a in ContactAccountType.objects.filter(is_active=True)
        }
        all_ats = {
            normalize_classification_key(a.name): a.name
            for a in ContactAccountType.objects.all()
        }

        self.stdout.write(self.style.MIGRATE_HEADING("=== Contact Classification Registry Audit (Read-Only) ==="))
        self.stdout.write(
            f"Registered Specialties: {len(active_specs)} active / {len(all_specs)} total"
        )
        self.stdout.write(
            f"Registered Account Types: {len(active_ats)} active / {len(all_ats)} total"
        )
        self.stdout.write(
            f"Migration Backup Rows: {ClassificationMigrationBackup.objects.count()}"
        )

        # Check Contact.specialty
        unregistered_specs = []
        inactive_specs = []
        for row in Contact.objects.values("specialty").annotate(cnt=Count("id")).order_by("-cnt"):
            val = row["specialty"] or ""
            if not val:
                continue
            key = normalize_classification_key(val)
            if val not in set(all_specs.values()):
                suggested = LEGACY_SPECIALTY_MAP.get(key, "UNMAPPED")
                unregistered_specs.append((val, row["cnt"], suggested))
            elif val not in set(active_specs.values()):
                inactive_specs.append((val, row["cnt"]))

        # Check Contact.account_type
        unregistered_ats = []
        inactive_ats = []
        for row in Contact.objects.values("account_type").annotate(cnt=Count("id")).order_by("-cnt"):
            val = row["account_type"] or ""
            if not val:
                continue
            key = normalize_classification_key(val)
            if val not in set(all_ats.values()):
                suggested = LEGACY_ACCOUNT_TYPE_MAP.get(key, "UNMAPPED")
                unregistered_ats.append((val, row["cnt"], suggested))
            elif val not in set(active_ats.values()):
                inactive_ats.append((val, row["cnt"]))

        # Check AccountTypeReportGroup
        bad_group_entries = []
        for grp in AccountTypeReportGroup.objects.all():
            for t in (grp.account_types or []):
                if t not in set(active_ats.values()):
                    bad_group_entries.append((grp.name, t))

        # Check VisitTemplate
        bad_tmpl_entries = []
        for tmpl in VisitTemplate.objects.all():
            for t in (tmpl.restrict_account_types or []):
                if t not in set(active_ats.values()):
                    bad_tmpl_entries.append((tmpl.name, t))

        self.stdout.write("\n--- Findings ---")
        self.stdout.write(f"Unregistered Contact.specialty values: {len(unregistered_specs)}")
        for val, cnt, sug in unregistered_specs:
            self.stdout.write(f"  [SPECIALTY] {val!r} ({cnt} contacts) -> {sug}")
        if inactive_specs:
            self.stdout.write(f"Inactive (preserved) Contact.specialty values: {inactive_specs}")

        self.stdout.write(f"Unregistered Contact.account_type values: {len(unregistered_ats)}")
        for val, cnt, sug in unregistered_ats:
            self.stdout.write(f"  [ACCOUNT_TYPE] {val!r} ({cnt} contacts) -> {sug}")
        if inactive_ats:
            self.stdout.write(f"Inactive (preserved) Contact.account_type values: {inactive_ats}")

        self.stdout.write(f"Deprecated AccountTypeReportGroup entries: {len(bad_group_entries)}")
        for gname, t in bad_group_entries:
            self.stdout.write(f"  [REPORT_GROUP] {gname}: {t!r}")

        self.stdout.write(f"Deprecated VisitTemplate entries: {len(bad_tmpl_entries)}")
        for tname, t in bad_tmpl_entries:
            self.stdout.write(f"  [VISIT_TEMPLATE] {tname}: {t!r}")

        if not unregistered_specs and not unregistered_ats and not bad_group_entries and not bad_tmpl_entries:
            self.stdout.write(self.style.SUCCESS("\nALL CHECKS PASSED: 100% standardized and consistent."))

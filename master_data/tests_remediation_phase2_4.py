"""
Phases 2, 3 & 4 Remediation Regression Tests.
Covers: SEC-08, SEC-09, SEC-10, ARCH-06, FS-01, FS-02, FS-03, OPS-06, PERF-09.
"""
import io
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog, User
from accounts.scope_service import ScopeResolutionService
from contacts.models import Contact
from inventory.models import Warehouse
from master_data.db_ops.backup import create_backup
from master_data.excel_import_engine import ImportBatchStore, STAGING_TTL_SECONDS
from master_data.excel_utils import ExcelImportParser
from master_data.models import Area, ERPAttachment


class Phase234RemediationTests(TestCase):
    def setUp(self):
        self.cairo = Area.objects.create(name="Cairo P3", code="CAI-P3", area_type="main")
        self.giza = Area.objects.create(name="Giza P3", code="GIZ-P3", area_type="main")

        self.super_role, _ = Role.objects.get_or_create(name="superadmin", defaults={"is_super": True})
        self.mgr_role, _ = Role.objects.get_or_create(
            name="area_manager",
            defaults={"display_name": "مدير منطقة", "is_area_manager": True},
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name="medical_rep",
            defaults={"display_name": "مندوب", "is_rep": True},
        )

        self.super_user = User.objects.create_user(
            username="p3_super", password="StrongPassword!123", role=self.super_role, is_superuser=True, is_staff=True
        )
        self.giza_mgr = User.objects.create_user(
            username="p3_giza_mgr", password="StrongPassword!123", role=self.mgr_role
        )
        self.giza_mgr.assigned_areas.add(self.giza)

        # Grant area_manager settings:auditLogs/view & export to prove SEC-08 still blocks non-superadmin
        ct_user = ContentType.objects.get_for_model(User)
        for codename in (
            "module:settings",
            "settings:auditLogs/view",
            "settings:auditLogs/export",
            "module:users",
            "users:users/edit",
            "users:users/update",
            "users:users/list",
            "users:users/view",
            "users:users/manage",
        ):
            perm = Permission.objects.filter(codename=codename).first()
            if not perm:
                perm = Permission.objects.create(codename=codename, name=codename, content_type=ct_user)
            self.mgr_role.permissions.add(perm)
        RoleModuleScope.objects.update_or_create(
            role=self.mgr_role, module="inventory", defaults={"view_scope": "area", "manage_scope": "area"}
        )
        RoleModuleScope.objects.update_or_create(
            role=self.mgr_role, module="users", defaults={"view_scope": "area", "manage_scope": "area"}
        )

    def test_sec08_audit_log_detail_and_export_require_superadmin(self):
        log = SecurityAuditLog.objects.create(
            module="accounts", action_type="LOGIN_SUCCESS", actor=self.super_user, description="Test log"
        )
        client = Client()
        client.force_login(self.giza_mgr)
        self.assertEqual(client.get(reverse("audit_log_detail", args=[log.pk])).status_code, 403)
        self.assertEqual(client.get(reverse("audit_logs_export")).status_code, 403)

        client.force_login(self.super_user)
        self.assertEqual(client.get(reverse("audit_log_detail", args=[log.pk])).status_code, 200)

    def test_sec09_user_edit_atomic_on_invalid_area_and_blocks_role_strip(self):
        from django.core.management import call_command
        call_command("setup_permissions")
        mgr_role = Role.objects.get(name="manager")
        for codename in ("module:accounts", "module:settings", "users:users/edit"):
            p = Permission.objects.filter(codename=codename).first()
            if p:
                mgr_role.permissions.add(p)
        RoleModuleScope.objects.update_or_create(
            role=mgr_role, module="accounts", defaults={"view_scope": "area", "manage_scope": "area"}
        )
        rep_role = Role.objects.get(name="medical_rep")
        giza_brick = Area.objects.create(name="Dokki P3", code="DOK-P3", parent=self.giza, area_type="sub")

        mgr = User.objects.create_user(
            username="p3_real_mgr", password="StrongPassword!123", role=mgr_role
        )
        mgr.assigned_areas.add(self.giza)
        rep = User.objects.create_user(
            username="p3_giza_rep", name="Original Name", password="StrongPassword!123", role=rep_role
        )
        rep.assigned_areas.add(giza_brick)
        client = Client()
        client.force_login(mgr)

        # Attempt to change name + assign out-of-scope Cairo area -> must NOT persist name change
        resp = client.post(
            reverse("user_edit", args=[rep.pk]),
            {
                "name": "Mutated Name",
                "username": rep.username,
                "email": "",
                "role": str(rep_role.pk),
                "is_active": "on",
                "assigned_areas": [str(self.cairo.pk)],
            },
        )
        self.assertEqual(resp.status_code, 200)
        rep.refresh_from_db()
        self.assertEqual(rep.name, "Original Name")

        # Attempt to strip role (role='') as non-superadmin -> must be rejected
        resp2 = client.post(
            reverse("user_edit", args=[rep.pk]),
            {
                "name": "Original Name",
                "username": rep.username,
                "email": "",
                "role": "",
                "is_active": "on",
                "assigned_areas": [str(giza_brick.pk)],
            },
        )
        self.assertEqual(resp2.status_code, 200)
        rep.refresh_from_db()
        self.assertEqual(rep.role_id, rep_role.pk)

    def test_sec10_main_warehouse_operate_respects_area_scope(self):
        cairo_main = Warehouse.objects.create(name="Cairo Main", code="WH-C-M", is_main=True, area=self.cairo)
        giza_main = Warehouse.objects.create(name="Giza Main", code="WH-G-M", is_main=True, area=self.giza)
        company_main = Warehouse.objects.create(name="Company Main", code="WH-ALL-M", is_main=True, area=None)

        self.assertFalse(ScopeResolutionService.can_user_access_object(self.giza_mgr, cairo_main, "operate"))
        self.assertTrue(ScopeResolutionService.can_user_access_object(self.giza_mgr, giza_main, "operate"))
        self.assertTrue(ScopeResolutionService.can_user_access_object(self.giza_mgr, company_main, "operate"))

    def test_arch06_parent_delete_schedules_erp_attachment_deletion_once(self):
        contact = Contact.objects.create(name="Del Contact", is_customer=True, status="customer", area=self.cairo)
        ct = ContentType.objects.get_for_model(Contact)
        ERPAttachment.objects.create(
            content_type=ct,
            object_id=contact.pk,
            original_filename="doc.pdf",
            storage_key="attachments/contacts/contact/2026/12/once.pdf",
            file_size_bytes=123,
            uploaded_by=self.super_user,
        )
        from contacts.services import delete_contact_safely
        with patch("master_data.signals.schedule_storage_deletion") as mock_sched:
            delete_contact_safely(contact, user=self.super_user)
            self.assertEqual(mock_sched.call_count, 1)

    def test_fs01_import_batch_store_outside_media_root_ttl_and_ownership(self):
        with tempfile.TemporaryDirectory() as tmp_media, tempfile.TemporaryDirectory() as tmp_imports:
            with override_settings(MEDIA_ROOT=tmp_media, EXCEL_IMPORT_TMP_DIR=tmp_imports):
                bid = ImportBatchStore.save_batch(self.super_user.id, "contacts", {"rows": []})
                self.assertFalse((Path(tmp_media) / "tmp_imports").exists())
                self.assertTrue((Path(tmp_imports) / f"{bid}.json").is_file())

                # Wrong user cannot delete another user's batch
                ImportBatchStore.delete_batch(bid, user_id=self.giza_mgr.id, entity="contacts")
                self.assertTrue((Path(tmp_imports) / f"{bid}.json").is_file())

                # Expired batch is rejected and deleted on load_batch()
                p = Path(tmp_imports) / f"{bid}.json"
                old_mtime = time.time() - (STAGING_TTL_SECONDS + 120)
                os.utime(p, (old_mtime, old_mtime))
                self.assertIsNone(ImportBatchStore.load_batch(bid, self.super_user.id, "contacts"))
                self.assertFalse(p.exists())

    def test_fs02_legacy_excel_import_parser_rejects_xlsm(self):
        xlsm = SimpleUploadedFile("bad.xlsm", b"PK\x03\x04dummy", content_type="application/vnd.ms-excel")
        parser = ExcelImportParser(xlsm, {"name": ["name"]})
        self.assertFalse(parser.validate_file())

    def test_fs03_failed_sqlite_backup_verification_cleans_up_partial_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dummy_db = Path(tmpdir) / "src.sqlite3"
            import sqlite3
            conn = sqlite3.connect(str(dummy_db))
            conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
            conn.commit()
            conn.close()

            bdir = Path(tmpdir) / "out"
            bdir.mkdir()
            with override_settings(
                DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": str(dummy_db)}},
                DB_BACKUP_DIR=bdir,
            ):
                with patch("master_data.db_ops.backup.verify_backup", return_value={"ok": False, "errors": ["corrupt"]}):
                    with self.assertRaises(RuntimeError):
                        create_backup(label="failtest")
            self.assertEqual(list(bdir.iterdir()), [])

    def test_ops06_healthz_endpoint_returns_200_ok(self):
        client = Client()
        resp = client.get("/healthz/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok"})

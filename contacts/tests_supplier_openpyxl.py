"""
Automated tests for Stage 4 / Feature 4 — Repository & Hosting Storage Optimization:
- OpenPyXL replacement for pandas in `contacts.services._read_supplier_entries_from_file`
- `.xlsx`, `.csv`, `.txt` supplier reading & `activate_suppliers_from_source`
- Clear Arabic `ValidationError` on legacy `.xls` files
- Zero remaining `pandas`/`numpy` imports across the repository
- `requirements.txt` dependency hygiene (pandas/numpy removed; python-dateutil/six preserved for botocore)
- `scripts/pa_safe_deploy.sh` storage-safe flags (`--no-cache-dir`, `collectstatic --noinput --clear`)
- `staticfiles/` untracked in Git while source assets in `static/` remain intact
"""

import tempfile
from pathlib import Path

import openpyxl
from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from contacts.models import Contact
from contacts.services import (
    _read_supplier_entries_from_file,
    activate_suppliers_from_source,
)


class SupplierOpenPyXLImporterTests(TestCase):
    """Verify supplier file ingestion works identically using openpyxl without pandas."""

    def setUp(self):
        self.c1 = Contact.objects.create(
            serial_num=9701,
            name="شركة النيل للأدوية",
            is_customer=True,
            is_supplier=False,
            status="customer",
        )
        self.c2 = Contact.objects.create(
            serial_num=9702,
            name="مخزن الشروق الطبي",
            is_customer=True,
            is_supplier=False,
            status="customer",
        )

    def test_read_xlsx_and_activate_suppliers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = Path(tmpdir) / "suppliers.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["مسلسل", "اسم المورد", "المعرف"])
            ws.append([9701, "شركة النيل للأدوية", "uuid-nile-01"])
            ws.append([None, "  ", None])  # blank row should be skipped
            ws.append(["9702.0", "مخزن الشروق الطبي", "uuid-shorouk-02"])
            wb.save(xlsx_path)
            wb.close()

            entries = _read_supplier_entries_from_file(xlsx_path)
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0]["name"], "شركة النيل للأدوية")
            self.assertEqual(entries[0]["serial_num"], 9701)
            self.assertEqual(entries[0]["source_uuid"], "uuid-nile-01")
            self.assertEqual(entries[1]["name"], "مخزن الشروق الطبي")
            self.assertEqual(entries[1]["serial_num"], 9702)

            summary = activate_suppliers_from_source(source_path=str(xlsx_path))
            self.assertEqual(len(summary["activated"]), 2)
            self.c1.refresh_from_db()
            self.c2.refresh_from_db()
            self.assertTrue(self.c1.is_supplier)
            self.assertTrue(self.c2.is_supplier)

    def test_read_csv_and_txt_suppliers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "suppliers.csv"
            csv_path.write_text("اسم المورد\nشركة النيل للأدوية\n\n", encoding="utf-8-sig")
            csv_entries = _read_supplier_entries_from_file(csv_path)
            self.assertEqual([e["name"] for e in csv_entries], ["شركة النيل للأدوية"])

            txt_path = Path(tmpdir) / "suppliers.txt"
            txt_path.write_text("مخزن الشروق الطبي\n\nشركة النيل للأدوية\n", encoding="utf-8-sig")
            txt_entries = _read_supplier_entries_from_file(txt_path)
            self.assertEqual([e["name"] for e in txt_entries], ["مخزن الشروق الطبي", "شركة النيل للأدوية"])

    def test_legacy_xls_raises_clear_arabic_validation_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            xls_path = Path(tmpdir) / "legacy_suppliers.xls"
            xls_path.write_bytes(b"fake-legacy-xls")
            with self.assertRaises(ValidationError) as ctx:
                _read_supplier_entries_from_file(xls_path)
            msg = str(ctx.exception)
            self.assertIn(".xlsx", msg)
            self.assertIn(".xls", msg)


class StorageOptimizationSafeguardTests(SimpleTestCase):
    """Static verification of dependency hygiene, deploy script flags, and zero pandas/numpy imports."""

    def test_no_pandas_or_numpy_imports_in_project_python_files(self):
        base = Path(settings.BASE_DIR)
        skip_dirs = {".git", ".venv", "venv", "env", "__pycache__", "staticfiles", "media", "node_modules"}
        offenders = []
        for py_file in base.rglob("*.py"):
            if any(part in skip_dirs for part in py_file.parts):
                continue
            if py_file.name == "tests_supplier_openpyxl.py":
                continue
            text = py_file.read_text(encoding="utf-8", errors="ignore")
            for line_no, line in enumerate(text.splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if (
                    "import pandas" in stripped
                    or "from pandas" in stripped
                    or "import numpy" in stripped
                    or "from numpy" in stripped
                ):
                    offenders.append(f"{py_file.relative_to(base)}:{line_no}: {stripped}")
        self.assertEqual(offenders, [], f"Unexpected pandas/numpy imports found: {offenders}")

    def test_requirements_txt_drops_pandas_numpy_and_keeps_botocore_deps(self):
        req_path = Path(settings.BASE_DIR) / "requirements.txt"
        lines = [
            l.strip().lower()
            for l in req_path.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.strip().startswith("#")
        ]
        self.assertFalse(any(l.startswith("pandas") for l in lines))
        self.assertFalse(any(l.startswith("numpy") for l in lines))
        self.assertTrue(any(l.startswith("openpyxl") for l in lines))
        self.assertTrue(any(l.startswith("python-dateutil") for l in lines))
        self.assertTrue(any(l.startswith("six") for l in lines))

    def test_pa_safe_deploy_script_uses_storage_safe_flags(self):
        script_path = Path(settings.BASE_DIR) / "scripts" / "pa_safe_deploy.sh"
        content = script_path.read_text(encoding="utf-8")
        self.assertIn("pip install --no-cache-dir -r requirements.txt", content)
        self.assertIn("collectstatic --noinput --clear", content)
        self.assertIn("db_backup", content)
        self.assertIn("db_verify_backup", content)
        self.assertIn("db_deploy_check", content)

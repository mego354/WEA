# Temporary Files, Report Generation & Filesystem Cleanup Audit

**Project:** WEA Pharma ERP (`c:\D\Cooding\GENERAL\new\WEA`)  
**Audit Mode:** Read-Only Analysis (Zero files deleted or modified)  
**Audit Date:** 2026-12-05

---

## 1. Executive Summary

**Overall Filesystem Hygiene: GOOD FOR EXPORTS/PDFS, NEEDS HARDENING FOR IMPORT STAGING & BACKUPS.**

- **Excel & PDF Exports Are Clean on Disk:** All single-sheet/multi-sheet Excel exports (`master_data/excel_utils.py`) and ReportLab PDF invoices/statements/reports (`master_data/pdf_core.py`, `pdf_service.py`, `pdf_builder.py`) are generated **100% in-memory (`io.BytesIO`)** and returned directly via `HttpResponse`. They leave **zero** temporary files on disk or in R2, even when a request fails or a user cancels a download.
- **Key Risks Identified (3 MEDIUM, 2 LOW):**
  1. **`FS-01` (MEDIUM):** `ImportBatchStore` (`master_data/excel_import_engine.py`) writes unencrypted temporary staging JSON files inside **`MEDIA_ROOT/tmp_imports/`** (polluting media storage and triggering false-positive orphans in `audit_r2_media`), never enforces the 24h TTL on `load_batch()`, leaks open `openpyxl` ZipFile handles on validation errors, and omits ownership checks on `delete_batch()`.
  2. **`FS-02` (MEDIUM):** Legacy `ExcelImportParser` (`master_data/excel_utils.py:592-660`, used by Contacts & Catalog imports) opens `.xlsx`/`.xlsm` in full write mode (`read_only=False`), has no row limit, and never calls `wb.close()`, posing a WSGI OOM risk.
  3. **`FS-03` (MEDIUM):** `master_data/db_ops/backup.py` leaves corrupted/partial `.sql.gz`/`.sqlite3` files and `.sha256` sidecars on disk when `verify_backup()` or `sqlite3.backup()` fails, and retention cleanup (`db_backup_clean`) is not auto-triggered by `db_backup`.
  4. **Local Disk Accumulation Observed:** Local `reports/wea/` has accumulated **63 files (37.75 MB)** across repeated `wea_import` / `wea_reconcile` runs, and local `backups/` holds **13 files (109.15 MB)**.

---

## 2. File-Generation & File-Processing Workflow Inventory

| Workflow | Code Locations | Where Created | Stored Locally / R2? | Cleanup Mechanism | Failure / Cancel Behavior | Risk Assessment |
|---|---|---|---|---|---|---|
| **Single-Sheet & Multi-Sheet Excel Exports** | `master_data/excel_utils.py` (`ExcelExporter`, `export_multisheet_excel_response`), all `*_export` views, `reports/views_performance.py` | **In-memory** (`io.BytesIO`, `openpyxl.Workbook()`) | Neither (direct `HttpResponse`) | Python GC after response | Zero disk artifacts left behind | **Medium RAM** on large exports (full workbook + `output.getvalue()` copy in RAM) |
| **ReportLab PDF Invoices, Statements & Reports** | `master_data/pdf_core.py`, `pdf_service.py`, `pdf_builder.py` | **In-memory** (`io.BytesIO`, `SimpleDocTemplate`) | Neither (direct `HttpResponse`); logo bytes cached in `_LOGO_BYTES_CACHE` (max 4 entries) | Python GC after response | Zero disk artifacts left behind | Low–Medium RAM |
| **Global Excel Import Engine (10 Entities)** | `master_data/excel_import_engine.py`, `master_data/excel_views.py` | **Disk**: `MEDIA_ROOT/tmp_imports/<uuid>.json`; error/template `.xlsx` in memory | **Local disk inside `MEDIA_ROOT`** (not R2) | Deleted on `confirm`/`cancel`; lazy 24h TTL sweep only on next `save_batch()` | Abandoned imports persist indefinitely if no new upload occurs; `wb` unclosed on exception | **MEDIUM (`FS-01`)** |
| **Legacy Excel Imports (Contacts, Catalog)** | `master_data/excel_utils.py:566-665` (`ExcelImportParser`), `contacts/views.py:2328`, `catalog/views.py:408` | **In-memory** (`openpyxl.load_workbook(file, data_only=True)`) | Neither | **No `wb.close()`** | Unclosed workbook handle; full DOM loaded in RAM | **MEDIUM (`FS-02`)** |
| **CSV Exports & Imports** | `contacts/services.py`, `accounts/views.py:1554`, `catalog/views.py`, `purchases/views.py` | In-memory (`HttpResponse`) or CLI file | Neither | Context managers (`with open`) | Clean | Low |
| **Image Validation & Optimization** | `master_data/media_service.py:47-130` (`PIL.Image`) | **In-memory** (`io.BytesIO`) | Uploaded to R2 via `ContentFile` | GC after upload | Bounded by `MEDIA_MAX_UPLOAD_SIZE_MB` (10 MB) | Low |
| **MySQL / SQLite DB Backups (`db_backup`)** | `master_data/db_ops/backup.py`, `master_data/management/commands/db_backup*.py` | **Disk**: `DB_BACKUP_DIR` (`/home/Projecting/backups/db` or `backups/db`) | Local disk (`.sql.gz` / `.sqlite3` + `.sha256`), streamed in 256 KB chunks | Manual `db_backup_clean` (retention policy) | **Corrupted/partial files NOT unlinked on verification/backup failure** | **MEDIUM (`FS-03`)** |
| **Local SQLite Reset Backups (`wea_reset`)** | `master_data/wea_data/reset_service.py:755`, `master_data/wea_data/utils.py:285-330` | **Disk**: `BASE_DIR/backups/db_pre_wea_reset_<ts>.sqlite3` | Local disk (local-SQLite-only) | Manual | Partial file not unlinked if `PRAGMA integrity_check` fails | **LOW (`FS-04`)** |
| **WEA Import / Reconcile Audit Reports** | `master_data/wea_data/import_service.py`, `reconciliation_service.py` | **Disk**: `BASE_DIR/reports/wea/<run_ts>/` | Local disk (git-ignored) | None (manual) | Accumulates 4–8 MB `unmatched.csv` per run (currently 37.75 MB locally) | Low (local dev only) |
| **Application Logs** | `config/settings.py:315-339` | **Disk**: `BASE_DIR/logs/django.log` | Local disk (`RotatingFileHandler`: 5 MB × 5 = max 30 MB) | Auto-rotation | Unsafe under multi-worker WSGI (see `OPS-02`) | **HIGH (`OPS-02`)** |

---

## 3. Detailed Filesystem & File-Generation Findings

### [FS-01] `ImportBatchStore` Pollutes `MEDIA_ROOT/tmp_imports/`, Ignores TTL on Read, Leaks `openpyxl` Handles, and Lacks Cancel Ownership Check
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `master_data/excel_import_engine.py:118-174, 310-370`; `master_data/excel_views.py:66-70`; `master_data/management/commands/audit_r2_media.py:103-114`
- **Actual Evidence:**
  - `excel_import_engine.py:123-125` writes staged JSON files to `MEDIA_ROOT / 'tmp_imports'`.
  - `load_batch()` (`excel_import_engine.py:154-166`) never checks `STAGING_TTL_SECONDS` (24h); `cleanup_expired()` only runs when a *new* batch is saved.
  - `parse_and_validate_upload()` (`excel_import_engine.py:311`) opens `wb = openpyxl.load_workbook(..., read_only=True)` without `try / finally: wb.close()`.
  - `excel_views.py:66-70` calls `ImportBatchStore.delete_batch(batch_id)` on `action == 'cancel'` without verifying `user_id` or `entity`.
- **Why It Matters:** Sensitive staged business data (contacts, balances, prices) lingers inside `MEDIA_ROOT` until the next upload, gets misclassified as orphan media by `audit_r2_media`, and leaks file handles on parse errors.
- **Affected Modules / Workflows:** `master_data` (all 10 global Excel importers).
- **Expected Impact:** Disk clutter, false-positive R2 audit warnings, stale staging files.
- **Recommended Solution:** Move staging out of `MEDIA_ROOT` to `settings.EXCEL_IMPORT_TMP_DIR` (e.g., `Path(tempfile.gettempdir()) / 'wea_tmp_imports'`), enforce `STAGING_TTL_SECONDS` inside `load_batch()`, verify `user_id`/`entity` inside `delete_batch()`, and wrap `openpyxl.load_workbook` in `try/finally: wb.close()`.
- **Production Access Needed:** No.
- **Verification:** Test `load_batch()` on a 25h-old file (must delete & return `None`), test `delete_batch()` with mismatched `user_id` (must preserve file), and mock `validate_row` error asserting `wb.close()` is called.

---

### [FS-02] Legacy `ExcelImportParser` Loads Workbooks in Write Mode (No `read_only=True`, No Row Cap, No `wb.close()`, Accepts `.xlsm`)
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `master_data/excel_utils.py:592, 614-660`; callers `contacts/views.py:2328`, `catalog/views.py:408`
- **Actual Evidence:** Line 592 permits `.xlsm` despite the Arabic message specifying `.xlsx فقط`; line 615 calls `openpyxl.load_workbook(self.uploaded_file, data_only=True)` without `read_only=True`, without a row cap, and without `wb.close()`.
- **Why It Matters:** A crafted or large `.xlsx` can exhaust PythonAnywhere WSGI worker RAM (OOM crash).
- **Affected Modules / Workflows:** `master_data`, `contacts`, `catalog`.
- **Expected Impact:** Potential WSGI worker OOM on large legacy imports.
- **Recommended Solution:** Restrict to `.xlsx` only, open with `read_only=True, data_only=True` inside `try/finally: wb.close()`, and enforce `MAX_IMPORT_ROWS` (e.g., 5,000).
- **Production Access Needed:** No.
- **Verification:** Upload `.xlsm` and a 5,001-row `.xlsx` to `ExcelImportParser` in tests and assert clean rejection + `wb.close()`.

---

### [FS-03] Failed DB Backups Leave Corrupted/Partial Files on Disk & Retention Is Manual-Only
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `master_data/db_ops/backup.py:143-146, 160-173, 290-374`
- **Actual Evidence:** If `verify_backup(out_path)` fails (line 145) or `src_conn.backup(dst_conn)` raises (line 164), `out_path` and `out_path.sha256` are NOT unlinked. Furthermore, `db_backup` never invokes retention cleanup (`db_backup_clean`).
- **Why It Matters:** Corrupted backup files consume PythonAnywhere disk quota and can even be treated by `plan_retention_cleanup` as the protected "latest" backup!
- **Affected Modules / Workflows:** `master_data/db_ops`, production backup cron.
- **Expected Impact:** Disk quota exhaustion or false confidence in corrupted backups.
- **Recommended Solution:** Unlink `out_path` and `.sha256` in `except` / failed-verification paths inside `create_backup()`; ensure `scripts/pa_daily_backup.sh` runs `db_backup_clean --apply` (already done in `pa_daily_backup.sh`, add `--prune` option for manual runs).
- **Production Access Needed:** No (code fix deployed normally).
- **Verification:** Mock `verify_backup` to fail and assert neither `out_path` nor `.sha256` remains on disk.

---

### [FS-04] `create_verified_sqlite_backup` Retains Failed Backups & Excel Exports Duplicate RAM Buffers
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `master_data/wea_data/utils.py:304-325`; `master_data/excel_utils.py:215-225, 482-490`
- **Actual Evidence:** `create_verified_sqlite_backup` does not unlink `backup_path` when `PRAGMA integrity_check` fails; `ExcelExporter` calls `output.getvalue()` (creating a second full copy of the `.xlsx` bytes in RAM) instead of streaming `output` after `seek(0)` and calling `wb.close()`.
- **Recommended Solution:** Unlink failed SQLite backup files on integrity failure; call `wb.close()` and stream `BytesIO` via `FileResponse` (or `write_only=True` for large exports — see `PERF-14`).
- **Production Access Needed:** No.

---

### [FS-05] Unused `openpyxl` & `FileResponse` Imports in `activities/views.py`
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `activities/views.py:14, 16-17`
- **Actual Evidence:** Top-level imports of `openpyxl`, styling classes, and `FileResponse` are unused (all exports now use `master_data.excel_utils`).
- **Recommended Solution:** Remove unused imports to trim cold-start overhead.
- **Production Access Needed:** No.

---

## 4. Recommended Lifecycle & Retention Policy

| File Category | Intended Location | Lifespan / Retention | Must Preserve? |
|---|---|---|---|
| **Temporary Excel Import Staging JSONs** | Dedicated temp dir outside `MEDIA_ROOT` (`tmp/imports/`) | Max **24 hours** (enforced on read + scheduled sweep) | **No** (transient) |
| **Exported Excel / PDF Reports** | In-memory (`BytesIO` / `write_only` stream) — never written to disk | Single HTTP response only | **No** (regenerated on demand) |
| **User-Uploaded Attachments & Branding/Thumbnails** | Cloudflare R2 (`MEDIA_STORAGE_MODE=r2_strict`) | Permanent while DB-referenced; deleted via `PendingStorageDeletion` only when unreferenced | **YES** (business records) |
| **Production MySQL Backups** | `/home/Projecting/backups/db/` + recommended off-site private R2 backup bucket | `db_backup_clean` retention (e.g., 14 daily + 4 weekly + 3 monthly) | **YES** (within retention window) |
| **Local Dev SQLite Reset Backups & `reports/wea/`** | Local `backups/` & `reports/wea/` (git-ignored) | Manual pruning after local import verification | Local dev only (not prod) |
| **Application Logs** | Production: `stderr` / uWSGI managed logs (`/var/log/projecting.pythonanywhere.com.*.log`); Local: `logs/django.log` (30 MB cap) | OS/PythonAnywhere log rotation | Operational window only |

## 5. Candidate Local Cleanup Locations (Analysis Only — Do NOT Delete Automatically)

| Path | Current Disk Usage | Risk if Cleaned | Recommendation |
|---|---:|---|---|
| `reports/wea/` (63 files, git-ignored) | 37.75 MB | **Low** — historical local `wea_import`/`wea_reconcile` validation CSVs from Nov 30–Dec 1 | Keep latest run only if needed for reference; archive/prune older runs locally |
| `backups/` (13 files, git-ignored) | 109.15 MB | **Medium** — local DB backups | Verify latest backup integrity, retain 2–3 most recent, prune older local dumps |
| `media/tmp_imports/` (if present on prod) | Verify on prod | **Low** — expired staging JSONs (>24h) | Move staging dir out of `MEDIA_ROOT` first, then clean expired files |
| `logs/django.log` (git-ignored) | 0.09 MB | **Low** | Properly capped locally; migrate prod logging off `RotatingFileHandler` (`OPS-02`) |

# Deployment & Maintenance Guide

This document provides instructions for deploying, configuring, and maintaining WEA Pharma ERP in local development and production hosting environments.

---

## 1. System Requirements

- **Python**: 3.12 or higher.
- **Operating System**: Windows / Linux / macOS.
- **Database**: MySQL 8.0/8.4+ (`mysqlclient`) for local development and PythonAnywhere production, with full switchable SQLite portability. See [`docs/DATABASE_HANDLING.md`](DATABASE_HANDLING.md) for the complete database, backup, transfer, and recovery runbook.
- **Web Server**: Gunicorn / uWSGI behind Nginx, or PythonAnywhere WSGI container.

---

## 2. Environment Configuration

The application reads configuration from environment variables with safe development defaults:

| Variable | Development Default | Production Requirement | Description |
|---|---|---|---|
| `DJANGO_SECRET_KEY` | Insecure fallback key (dev only) | **Mandatory** random 50+ char secret (startup fails if default when `DEBUG=False`) | Cryptographic signing key. |
| `DEBUG` | `True` | `False` | Disables debug stack traces and enables secure cookies/HSTS. |
| `ALLOWED_HOSTS` | `*` (when `DEBUG=True`) | Comma-separated hostnames (e.g. `erp.weapharma.com`) | Host header validation. |
| `CSRF_TRUSTED_ORIGINS` | None | Comma-separated origins (e.g. `https://erp.weapharma.com`) | Trusted origins for CSRF over HTTPS. |
| `GOOGLE_MAPS_API_KEY` | None (falls back to Nominatim) | Valid Google Maps API key | Geocoding and map tile services (authenticated users only). |

---

## 3. Fresh Installation & Setup

```bash
# 1. Clone repository
git clone <repository_url>
cd ERP

# 2. Create and activate virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt

# 4. Run database migrations
python manage.py migrate

# 5. Initialize roles, permissions, and territorial areas (FRESH LOCAL/DEV DATABASE ONLY)
# WARNING: Never run setup_permissions or migrate_to_canonical_roles on an existing production database!
python manage.py setup_permissions
python manage.py migrate_to_canonical_roles
python manage.py setup_egypt_areas
python manage.py seed_activities

# 6. Collect static files
python manage.py collectstatic --noinput

# 7. Start development server
python manage.py runserver 0.0.0.0:8000
```

### Safe Routine Production Deployment Sequence (Preserves Hosted DB & Settings)

The hosted PythonAnywhere database is the authoritative source for all roles, custom role permissions, `RoleModuleScope`, `RoleNotificationRule`, and singleton settings (`SalesSettings`, `PurchaseSettings`, `LocationSettings`, etc.). Never reset or overwrite it:

```bash
# 1. Pull latest code (never overwrite hosted DB)
git pull origin main

# 2. Apply additive schema/data migrations
python manage.py migrate --noinput

# 3. Non-destructive permission catalog sync (adds missing permissions only; preserves all roles & scopes)
python manage.py sync_permissions --no-audit

# 4. Additive notification rule seeding (get_or_create only; preserves customized rules)
python manage.py seed_notification_rules

# 5. Collect static files and reload WSGI
python manage.py collectstatic --noinput
```

### HR & Accounting Post-Deploy Notes & Cutover Sequence

1. **Scheduled Meeting Attendance Finalization**: Configure a periodic task on PythonAnywhere **Tasks** tab (recommended: hourly or every 15 minutes if supported by plan) running:
   ```bash
   cd /home/Projecting/WEA && /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py finalize_meeting_attendance
   ```
   (Meeting finalization is intentionally decoupled from HTTP GET views to avoid row locking on page loads.)
2. **Accounting GL Cutover (`auto_post_operational_entries`)**: By default after deployment, `AccountingSettings.auto_post_operational_entries` is `False` so existing Sales, Purchases, Treasury, and Inventory operations continue normally without emitting unaligned GL entries. When ready for the separately approved opening-balance cutover (after taking a verified production MySQL backup):
   ```bash
   # Step A: Dry-run reconciliation report (zero DB writes)
   /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py accounting_init_opening_balances --cutoff-date YYYY-MM-DD

   # Step B: After reconciling all control accounts and verifying backup
   /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py accounting_init_opening_balances --cutoff-date YYYY-MM-DD --apply --confirm "POST OPENING YYYY-MM-DD"
   ```
   Only after the opening-balance entry is verified balanced should a SuperAdmin enable `auto_post_operational_entries = True` in `/settings/accounting/`.

> **Production Safety Guards**: Production detection is strictly based on `DJANGO_ENV == 'production'` (never `DEBUG`, so guards remain active even if `DEBUG=True` temporarily). In production:
> - `setup_permissions` (without `--permissions-only`), `migrate_to_canonical_roles`, and `seed_notification_rules --overwrite` refuse to run unless explicit destructive confirmation flags (`--force-reset-roles --confirm-reset`, `--confirm-destructive`, or `--confirm-overwrite`) are passed.
> - Development/seeding/cleanup commands (`seed_activities`, `setup_egypt_areas`, `cleanup_test_activities`, `hr_bootstrap_employees` without explicit external `--workbook`) are blocked in production.
> - `db_deploy_check` performs read-only host configuration integrity checks (270 registered permissions, active canonical `superadmin` role, readable core singleton settings `CompanyProfile`, `LocationSettings`, `SalesSettings`, `PurchaseSettings`, `AccountingSettings`, seeded 37-account COA, and `auto_post_operational_entries` state) without mutating any records.
> - **Fresh-DB Bootstrap Limitation**: Historical applied migrations `accounts.0005` and `accounts.0011` invoke `setup_permissions`, which is blocked under `DJANGO_ENV=production`. On existing live databases they are already applied and skipped; for a fresh disaster-recovery database, restore from a verified production MySQL backup rather than running `migrate` from scratch under `DJANGO_ENV=production`.

---

## 4. PythonAnywhere & Linux VPS Deployment

### WSGI Configuration (`/var/www/..._wsgi.py` or WSGI handler)
```python
import os
import sys

path = '/home/username/ERP'
if path not in sys.path:
    sys.path.append(path)

os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'
os.environ['DEBUG'] = 'False'
os.environ['DJANGO_SECRET_KEY'] = 'your-secure-production-secret-key'
os.environ['ALLOWED_HOSTS'] = 'username.pythonanywhere.com'

from django.core.wsgi import get_wsgi_application
application = get_wsgi_application()
```

### Static & Media File Mapping
Configure web server static routing:
- **URL**: `/static/` ➔ **Directory**: `/home/Projecting/WEA/staticfiles/` (rebuilt cleanly on every deploy by `collectstatic --noinput --clear --ignore=js/tests/*`; `staticfiles/` is NOT tracked in Git).
- **Media Storage (`MEDIA_STORAGE_MODE=r2_strict`)**: Production media is served exclusively from **Cloudflare R2** via `boto3` (`CLOUDFLARE_R2_*` env vars). Do **not** rely on local filesystem `/media/` in production; local `/media/` is used only in development when `ALLOW_LOCAL_MEDIA_DEV=1`.

---

## 5. Security Hardening Checklist

When deploying to public production:
- [ ] Set `DEBUG = False`.
- [ ] Configure `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`.
- [ ] Enable HTTPS with SSL/TLS certificate.
- [ ] Set `SECURE_SSL_REDIRECT = True`.
- [ ] Set `SESSION_COOKIE_SECURE = True` and `CSRF_COOKIE_SECURE = True`.
- [ ] Verify file permissions on SQLite database (`chmod 600 db.sqlite3`) and media folder (`chmod 755 media`).
- [ ] Ensure `SecurityAuditLog` is active and monitored.

---

## 6. Backup, Recovery & SQLite Safety on PythonAnywhere

- **CRITICAL — Never overwrite a live SQLite database with `git pull`:**
  - `db.sqlite3` is a live binary database. Pulling a modified `db.sqlite3` from Git while PythonAnywhere WSGI workers are running can corrupt the database (`database disk image is malformed`) or overwrite production data.
  - Keep `DATABASES['default']['OPTIONS']['timeout'] = 20` and leave SQLite in its default `DELETE` journal mode (`synchronous = FULL`). **Do not enable `WAL` mode on PythonAnywhere's networked filesystem (NFS).**
  - Before any deployment or schema migration on PythonAnywhere:
    1. Create an online consistent backup outside the repository:
       ```bash
       sqlite3 /home/<user>/ERP/db.sqlite3 ".backup '/home/<user>/backups/db_backup_$(date +%Y%m%d_%H%M%S).sqlite3'"
       sqlite3 /home/<user>/backups/db_backup_<timestamp>.sqlite3 "PRAGMA integrity_check;"
       ```
    2. Never commit local `db.sqlite3` changes when pushing code updates. If untrack-ing `db.sqlite3` from Git in the future, always back up the production `db.sqlite3` outside the repo first, run `git pull`, restore the backup if Git removed the tracked file, run `python manage.py migrate`, and then reload the web app.
- **HTTPS CSRF Configuration:**
  - Always set `CSRF_TRUSTED_ORIGINS=https://<your-domain>` (e.g. `https://projecting.pythonanywhere.com`) in production `.env` / WSGI environment alongside `ALLOWED_HOSTS`.
- **SQLite Database Backup**:
  ```bash
  sqlite3 db.sqlite3 ".backup 'backups/db_backup_$(date +%Y%m%d_%H%M%S).sqlite3'"
  ```
- **Media Assets Backup**:
  Archive the `media/` folder containing user-uploaded attachments and visit photo evidence.

---

## 7. Local SQLite Data Reset, Excel Re-import & Reconciliation (`wea_reset`, `wea_import`, `wea_reconcile`)

> **Local SQLite Development Only**: These commands inspect the active database engine and strictly refuse execution on non-SQLite or `DEBUG=False` production databases. Legacy commands `import_excel_data` and `execute_wea_migration` are deprecated.

The unified package `master_data/wea_data/` exposes three management commands:

1. **`wea_reset`** — Dependency-aware selective or full reset across 9 sections:
   `visits`, `agreements`, `sales`, `customer_accounting`, `purchases`, `vendor_accounting`, `stock`, `vaults`, `contacts`.
   - Defaults to **dry-run** (zero DB writes).
   - Requires `--apply` and exact typed `--confirm "RESET <sections>"` (or `"RESET all"`).
   - Automatically creates an integrity-verified SQLite online backup in `backups/` before deleting.
   - Always preserves **Contact #6489** (`شيماء البقشيشى`) and all master data (`User`, `Role`, `Area`, `Product`, `Warehouse`, `Vault`, settings, `SecurityAuditLog`).
   - Collections belong to `customer_accounting`; Vendor Payments belong to `vendor_accounting`.
   - Stock reset clears `InventoryStock`, `InventoryLot`, `InventoryMemo(+Item)`, and `ProductTransferRequest(+Item)` while preserving `Warehouse` and `Product`.
   - Vault reset clears `VaultTransaction` and sets `Vault.current_balance = 0.00` while preserving `Vault` master records.
2. **`wea_import`** — Streaming, dependency-ordered Excel importer reading from `wea data/`:
   `contacts`, `agreements`, `visits`, `purchases`, `vendor_accounting`, `sales`, `customer_accounting`.
   - Defaults to `--dry-run` (rolls back atomically); supports `--validate-only` (zero writes) and `--apply`.
   - **Strict Non-Empty Target Protection**: refuses to import into non-empty transactional/financial tables (no override) to guarantee zero duplicate financial postings.
   - Never creates missing Areas, Users, Products, Warehouses, Vaults, AgreementTypes, or Contacts; preserves Contact #6489 untouched.
   - Recovers `SalesReturnOrderItem` rows from `backups/sales_return_items_snapshot_*.json` (or `--return-items-snapshot`) and reports any returns missing items or original-order links.
   - Preserves source `VendorPayment` statuses (`pending`/`cleared`) and suppresses notification signals during historical bulk imports.
3. **`wea_reconcile`** — Three-way financial reconciliation comparing **Bricks Reference** vs **Excel Source** vs **Imported DB** (exits non-zero on critical DB-vs-Excel or account/ledger mismatches).

### Standard Runbook Examples

```bash
# 1. Dry-run reset (inspect counts, PROTECT blockers, and consistency warnings)
python manage.py wea_reset --sections sales,customer_accounting

# 2. Apply reset with automatic verified backup and optional pre-reset snapshot
python manage.py wea_reset --sections sales,customer_accounting --apply --confirm "RESET sales,customer_accounting" --snapshot-dir backups/snapshots

# 3. Validate Excel files without writing to the database
python manage.py wea_import --sections sales,customer_accounting --validate-only --report-dir reports/wea

# 4. Dry-run import (full atomic rollback)
python manage.py wea_import --sections sales,customer_accounting --dry-run

# 5. Apply import and generate CSV/JSON reports
python manage.py wea_import --sections sales,customer_accounting --apply --report-dir reports/wea

# 6. Run three-way financial reconciliation
python manage.py wea_reconcile --side all --report-dir reports/wea
```




## Cloudflare R2 Media Storage Configuration (Production: R2-Only)

Production (`DJANGO_ENV=production`) enforces **Cloudflare R2-only media storage** (`MEDIA_STORAGE_MODE=r2_strict`) with **zero local filesystem fallback**. Missing R2 credentials fail startup and `python manage.py db_deploy_check`. Local development (`DJANGO_ENV=local`) requires explicit `ALLOW_LOCAL_MEDIA_DEV=1` to use local `media/`.

Required production environment variables:
- `MEDIA_STORAGE_MODE=r2_strict`
- `CLOUDFLARE_R2_ACCESS_KEY`
- `CLOUDFLARE_R2_SECRET_KEY`
- `CLOUDFLARE_R2_BUCKET_NAME`
- `CLOUDFLARE_R2_ENDPOINT_URL`
- `CLOUDFLARE_R2_CUSTOM_DOMAIN` (optional; used for public media only — private business attachments always use short-lived S3v4 presigned URLs)
- `MEDIA_MAX_UPLOAD_SIZE_MB` (default `10`)

### How Database Media Paths Map to R2 Keys & URLs

Every `FileField`/`ImageField` stores a relative key (e.g., `attachments/sales/salesorder/2026/12/<hash>_IMG.jpg` or `branding/logo.png`). That exact relative path is used verbatim as the Cloudflare R2 object key:

| Media Category | Models | Storage Key Prefix | URL Resolution in Production (`r2_strict`) |
|---|---|---|---|
| **Public branding & catalog** | `master_data.CompanyProfile.logo`, `catalog.Product.thumbnail` | `branding/`, `products/thumbnails/` | Public `CLOUDFLARE_R2_CUSTOM_DOMAIN` URL (or presigned fallback if custom domain is unset) |
| **Private business & accounting attachments** | `master_data.ERPAttachment` (sales, purchases, visits, agreements, contacts, collections, memos, `accounting.ExpenseVoucher`), `contacts.ContactAttachment`, `purchases.PurchaseOrderAttachment`, `accounts.User.avatar` | `attachments/`, `contacts/attachments/`, `purchase_orders/attachments/`, `visits/`, `avatars/` | Authenticated RBAC + DataScope views redirect (`302`) to short-lived (300s) S3v4 presigned R2 URLs |
| **Private HR media & documents** | `hr.Employee.photo`, `hr.EmployeeDocument.file`, `hr.LeaveRequest.attachment` | `hr/employees/photos/`, `hr/employees/documents/`, `hr/leaves/attachments/` | Authenticated RBAC + DataScope HR download endpoints (`/hr/employees/<pk>/documents/<doc_id>/download/`, `/hr/leaves/<pk>/attachment/`) returning presigned R2 URLs |

### Why Pre-R2 Local Media Stops Displaying After Enabling R2

Files uploaded before enabling `MEDIA_STORAGE_MODE=r2_strict` remain in the server's local `media/` folder while Django now checks Cloudflare R2 (`default_storage.exists(key)`). Because local `/media/` serving is disabled in production, those records return `404` until their local files are migrated into R2 under their exact existing DB keys.

### Safe Production Media Recovery & Migration Runbook

All commands below preserve the original `media/` directory, never mutate database paths, and never overwrite differing R2 objects:

```bash
# 1. Create a verified production MySQL backup first (read-only on media)
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_backup --label pre-media-r2-migration

# 2. Record current production media/ file count and total size
find /home/Projecting/WEA/media -type f | wc -l
du -sh /home/Projecting/WEA/media

# 3. Read-only audit: DB references vs local media/ vs live R2 bucket (saves JSON report)
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py audit_r2_media --check-r2-orphans --report-file /home/Projecting/backups/r2_audit_before.json

# 4. Dry-run migration with SHA-256 & size verification (ZERO uploads)
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py migrate_media_to_r2 --dry-run --verify --report-file /home/Projecting/backups/r2_migrate_dryrun.json

# 5. Execute migration (idempotent, resumable, exact DB keys, post-upload size + SHA-256 verification)
#    Optional: add --limit 50 to migrate in batches; re-run until Local-only = 0
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py migrate_media_to_r2 --verify --report-file /home/Projecting/backups/r2_migrate_exec.json

# 6. Post-migration verification audit (confirm Missing in Active Storage = 0)
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py audit_r2_media --check-r2-orphans --report-file /home/Projecting/backups/r2_audit_after.json
```

### Handling Interrupted Migrations, Rollback & Archiving Local `media/`

- **Interrupted or failed migration:** Simply re-run `migrate_media_to_r2 --verify`. Already-uploaded objects are skipped after size/SHA-256 verification, and only remaining `local_only_needs_upload` files are uploaded.
- **Collision protection:** If an object exists in both local `media/` and R2 with a different size or SHA-256, it is classified as `exists_in_both_differs` and **never overwritten**.
- **Rollback:** Because the migration never edits the database and never deletes local `media/` files, rollback requires no DB changes.
- **Future uploads:** All new uploads write directly to Cloudflare R2 via `CloudflareR2Storage._save()` with `ContentMD5`, `Metadata.sha256`, and post-upload `head_object` verification.
- **Archiving local `media/`:** Keep `/home/Projecting/WEA/media/` untouched until `audit_r2_media` reports `0` missing files and live UI verification confirms all attachments/images load from R2; after a 7–14 day burn-in period, archive it off-repo (`tar -czf /home/Projecting/backups/legacy_media_archive.tar.gz /home/Projecting/WEA/media`) before removing the legacy local copies.

Management commands summary:
- `python manage.py db_deploy_check` — validates DB, migrations, Firebase FCM credentials & `google-auth`, and Cloudflare R2-only production storage.
- `python manage.py process_push_queue` — processes queued/retrying FCM push deliveries (Scheduled Task or `--loop` Always-On Task).
- `python manage.py audit_r2_media [--json] [--check-r2-orphans] [--report-file PATH]` — read-only audit of DB media references, local `MEDIA_ROOT`, R2 objects, URL resolution, anomalies, orphans, and pending deletions.
- `python manage.py cleanup_r2_storage` — retries queued deletions in `PendingStorageDeletion`.
- `python manage.py migrate_media_to_r2 [--dry-run] [--verify] [--model APP.MODEL] [--limit N] [--report-file PATH] [--json]` — classifies and migrates existing local media files to R2 under their exact DB storage keys without deleting local files.

### Website Browser Camera vs. External Capacitor Mobile Wrapper
- **Website (HTTPS & `localhost`):** Live camera capture (`التقاط بالكاميرا`) uses `navigator.mediaDevices.getUserMedia()` inside `#erp-camera-modal` (`templates/components/camera_capture_modal.html` + `static/js/attachment_uploader.js`) and works directly in modern desktop and mobile browsers over HTTPS **without** any Capacitor APK/IPA update. Plain HTTP (outside `localhost`) blocks `getUserMedia` by browser security policy; in that case the modal displays an Arabic explanation and offers the fallback file/camera picker.
- **External Capacitor Mobile App Wrapper:** Because the mobile app wrapper is maintained externally and loads `https://projecting.pythonanywhere.com` inside a native WebView, enabling camera access inside the native app requires:
  - **Android (`AndroidManifest.xml` + `MainActivity`/WebChromeClient):** `<uses-permission android:name="android.permission.CAMERA" />`, `WebChromeClient.onPermissionRequest` granting `RESOURCE_VIDEO_CAPTURE` (for `getUserMedia`), `FileProvider` for camera output URIs, and `WebChromeClient.onShowFileChooser` handling `fileChooserParams.isCaptureEnabled()` (for fallback `<input capture>`).
  - **iOS (`Info.plist`):** `NSCameraUsageDescription` and `NSPhotoLibraryUsageDescription` for WKWebView `getUserMedia` and file/camera pickers.

---

## 8. Controlled Accounting Cutover Runbook (Target: January 1, 2027)

> **STRICT PRODUCTION SAFETY**: Never execute opening-balance cutover or enable `AccountingSettings.auto_post_operational_entries` during routine code deployments. Cutover requires explicit owner & accountant sign-off after a verified MySQL backup.

### Prerequisites (Before January 1, 2027)
1. Confirm all 2026 operational transactions (Sales Orders, Sales Returns, Collections, Purchase Orders, Purchase Returns, Vendor Payments, Inventory Memos, Vault Transfers, and December 2026 Payroll) are finalized.
2. Confirm `AccountingSettings.auto_post_operational_entries` is still **`False`**.
3. Verify `InventoryStock` has zero negative quantities and that all stocked items have valid `product_cost` (WAC).
4. Verify AR/AP subledger health (if `accounting_init_opening_balances` dry-run reports any `AR/AP subledger drift`, run `python manage.py reconstruct_wea_financials` on a staging clone first and reconcile before cutover).

### Step-by-Step Authorized Cutover Execution (PythonAnywhere / Production)

```bash
# 1. Create a verified production MySQL backup FIRST
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_backup --label pre-accounting-cutover-2027

# 2. Run READ-ONLY dry-run preview & readiness audit (ZERO database writes)
#    Inspect COA check, AR/AP drift check, zero-cost inventory warnings, vault GL split (1110/1120/1130), and 3300 equity plug.
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py accounting_init_opening_balances --cutoff-date 2027-01-01

# 3. Obtain written accountant sign-off on the dry-run preview numbers, then apply the Opening Balance JE
#    (keeps auto_post_operational_entries=False and prints live 6-account Subledger Reconciliation)
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py accounting_init_opening_balances \
    --cutoff-date 2027-01-01 \
    --apply \
    --confirm "POST OPENING 2027-01-01" \
    --actor <accountant_or_superadmin_username>
```

### Verification & Enabling Live GL Auto-Posting
1. Verify all 6 control accounts (`1200` AR, `2100` AP, `1110+1120+1130` Vaults/Banks/Custody, `1300` Inventory, `1400` Employee Advances, `2200` Salaries Payable) report **`0.00` variance** via `accounting_init_opening_balances` output / `FinancialReportingService.get_subledger_reconciliation()` and confirm `/finance/dashboard/` displays balanced totals (`legacy /finance/statements/` redirects 302 to `/finance/dashboard/`).
2. Confirm Trial Balance and Balance Sheet balance via `FinancialReportingService.get_trial_balance(...)` and `get_balance_sheet(...)` for `2027-01-01`.
3. Only after verification passes, open `/settings/accounting/` and enable **`ترحيل القيود المحاسبية تلقائياً من العمليات`** (`auto_post_operational_entries = True`).
4. Note: Any pre-cutover transaction dated before `2027-01-01` is automatically skipped by `AccountingPostingService.should_auto_post_operational()` so historical 2026 edits cannot double-count balances captured in the `2027-01-01` opening entry.

---

## 10. Hosting Storage Optimization, R2 Parity Hard Gate & Backup Retention

### Safe Automated Deployment Practices (`scripts/pa_safe_deploy.sh`)
- `INSTALL_DEPS=1` runs `pip install --no-cache-dir -r requirements.txt` (prevents pip wheel cache bloat in `~/.cache/pip/`).
- `pandas` and `numpy` have been removed from `requirements.txt` (~115 MB saved in virtualenv; `openpyxl` handles `.xlsx` supplier ingestion while `python-dateutil` and `six` remain pinned for `botocore`). On an existing virtualenv, reclaim space once via:
  ```bash
  /home/Projecting/.virtualenvs/myenv/bin/python -m pip uninstall -y pandas numpy
  rm -rf /home/Projecting/.cache/pip
  ```
- `collectstatic --noinput --clear --ignore=js/tests/*` rebuilds `staticfiles/` cleanly before WSGI reload (`staticfiles/` is untracked in Git; the legacy `git checkout -- staticfiles/` workaround is no longer needed).
- **Never rewrite Git history** (`filter-repo`/`BFG`/force-push). If host `.git/` disk usage must be reduced without altering remote history, an optional fresh shallow single-branch clone (`git clone --single-branch --branch main --depth 1`) can be planned during maintenance.

### Read-Only Host Disk Audit & R2 Media Parity Hard Gate
Before untracking or removing any legacy local `media/` files on PythonAnywhere or in Git, operators MUST run:
```bash
du -h --max-depth=2 /home/Projecting | sort -hr | head -n 40
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py audit_r2_media --check-r2-orphans
```
- **Hard Gate**: Proceed ONLY when `Missing in Active Storage = 0`. If any files are missing in R2, run the project's R2 migration command with `--verify` and re-run `audit_r2_media` first.
- **Backup Retention**: Always inspect backups first with `db_backup_list`, verify the latest valid backup exists with `db_verify_backup --latest`, and run `db_backup_clean` in dry-run mode before pruning old backups. Never delete live MySQL databases, production `.env`, Firebase credentials, active virtualenvs, or the latest verified backup.

### Rollback Procedure (If Cutover Must Be Aborted Before Live 2027 Posting)
1. Keep or switch `auto_post_operational_entries = False` in `/settings/accounting/`.
2. Either reverse the `OPEN-2027-01-01` JournalEntry via `AccountingPostingService.reverse_journal_entry(...)` (preserving immutable audit history) OR, if no post-cutover production transactions were entered, restore the `pre-accounting-cutover-2027` MySQL backup. Never physically delete posted `JournalEntry` rows.

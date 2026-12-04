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

# 5. Initialize roles, permissions, and territorial areas
python manage.py setup_permissions
python manage.py migrate_to_canonical_roles
python manage.py setup_egypt_areas
python manage.py seed_activities

# 6. Collect static files
python manage.py collectstatic --noinput

# 7. Start development server
python manage.py runserver 0.0.0.0:8000
```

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
- **URL**: `/static/` ➔ **Directory**: `/home/username/ERP/staticfiles/`
- **URL**: `/media/` ➔ **Directory**: `/home/username/ERP/media/`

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




## Cloudflare R2 Media Storage Configuration

Set the following environment variables to enable Cloudflare R2 (`master_data.storage.CloudflareR2Storage`). When any required key is omitted, `config/settings.py` falls back to local `FileSystemStorage` for development:

- `CLOUDFLARE_R2_ACCESS_KEY`
- `CLOUDFLARE_R2_SECRET_KEY`
- `CLOUDFLARE_R2_BUCKET_NAME`
- `CLOUDFLARE_R2_ENDPOINT_URL`
- `CLOUDFLARE_R2_CUSTOM_DOMAIN` (optional)
- `MEDIA_MAX_UPLOAD_SIZE_MB` (default `10`)

Management commands for storage operations:
- `python manage.py cleanup_r2_storage` — retries queued deletions in `PendingStorageDeletion`.
- `python manage.py migrate_media_to_r2` — migrates existing local media files (`ERPAttachment`, `CompanyProfile.logo`, `Product.thumbnail`, `User.avatar`) to R2.

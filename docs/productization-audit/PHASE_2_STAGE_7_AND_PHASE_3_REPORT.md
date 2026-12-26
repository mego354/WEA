# Phase 2B Stage 7 (`P1-09`) & Phase 3 (`seed_demo_company`) Implementation Report

**Date:** 2026-12-26  
**Branch:** `feat/p0-hardening-baseline` (uncommitted working tree, ready for review)  
**Scope Executed:** Stage 7A (Commercial Docs Rewrite + Customer Guides), Stage 7B (Clean-Room Release Packager, Zero-Leak Scanner & Optional Offline Ed25519 License Manifest), Stage 7C (MySQL 8.0 / MariaDB 10.11 CI Workflow & `REV-012` Status), and Phase 3 (`seed_demo_company` Isolated Synthetic Demo Seeder, Privacy Verifier & Local Demo Launchers).

---

## 1. Executive Summary

All engineering work required to ship the Commercial ERP & Field CRM product cleanly — both as a **deployed-only / managed installation (Option A)** and as a **clean-room full source code delivery (Option B)** — plus a **100% synthetic, isolated local demo environment** for sales screenshots and walkthrough videos, is complete and empirically verified:

| Verification Gate | Result | Exact Empirical Evidence |
|---|---|---|
| `python manage.py check` | **PASS** | `System check identified no issues (0 silenced).` |
| `python manage.py makemigrations --check --dry-run` | **PASS** | `No changes detected` |
| Node.js Frontend Unit Tests (`node --test static/js/tests/*.mjs`) | **PASS** | `15/15` passed (`0 fail`, `136.7 ms`) |
| Full Isolated Django Test Suite (`:memory:` SQLite) | **PASS** | **`1,295 / 1,295` passed (`0 failures`, `0 errors`, `748.4 s`)** |
| Clean-Room Release Packager — **Option A** (`erp-crm-option-a-v1.0.0`) | **PASS** | `679 files`, **0 findings** (`ZIP` + `TAR.GZ` + `SHA256`) |
| Clean-Room Release Packager — **Option B** (`erp-crm-option-b-v1.0.0`) | **PASS** | `795 files`, **0 findings** (`ZIP` + `TAR.GZ` + `SHA256`) |
| Cold-Start Demo Launcher (`scripts/run_local_demo.ps1 -Mode general -Reset -NoRunServer`) | **PASS** | Migrated isolated `demo_workspace/demo.sqlite3`, seeded 90-day synthetic dataset, **0 privacy violations**, **0 FCM devices** |
| Live Docker MySQL 8.0 / MariaDB 10.11 (`REV-012`) | **AUTOMATED IN CI; DOCKER DAEMON STOPPED LOCALLY** | `.github/workflows/ci.yml` configured for both MySQL 8.0 & MariaDB 10.11; local Docker Desktop engine was not running (exact runnable PowerShell commands provided in §4) |

---

## 2. Stage 7A — Commercial Documentation Rewrite & Customer Guides (`P1-09`)

### 2.1 Rewritten & Reconciled Core Technical Docs
All legacy company PII, obsolete PythonAnywhere instructions, removed route references, and contradictory architectural eras were removed and reconciled against the Stages 1–6B codebase (**13 Django apps, 276 registered permissions, `ModuleEntitlement`, FEFO `InventoryLotService`, GL Web UI, `DocumentSequence`, `bootstrap_company`, local Tailwind/assets**):

- `docs/README.md` — Clean documentation hub organized for end users, administrators, operators, and engineers.
- `docs/ARCHITECTURE.md` — Modular monolith architecture (13 apps, `ModuleEntitlement` 6-choke-point gating, `DocumentSequence`, `local_protected` + R2/S3 storage, zero-CDN bundled assets).
- `docs/AUTHORIZATION.md` — Exact 276 registered permissions, 4-tier DataScope (`OWN`/`BRICK`/`AREA`/`ALL`), `EXPLICIT_ROLE_ONLY_PERMISSIONS`, and module entitlement checks ahead of `is_superuser`.
- `docs/BUSINESS_LOGIC.md` — Stages 1–6B business rules (Sales FEFO lot allocation, customer credit limits, GL Web UI Statements/COA/Manual JE/Year-End Closing, net-delta editing, immutable reversals, HR & Payroll).
- `docs/API_REFERENCE.md` — Verified live HTTP/JSON routes, methods, and exact permission/module gates.
- `docs/DEPLOYMENT.md` — Docker Compose + Ubuntu VPS/systemd + MySQL 8.0 / MariaDB 10.6+, `bootstrap_company`, `local_protected` vs R2/S3, optional FCM, cron sidecar, and backup strategy.
- `docs/TESTING.md` — Isolated SQLite, MySQL 8.0, MariaDB 10.11, Node.js JS suite, clean-install & multi-package testing, and clean-room release verification.
- `docs/UI_UX_GUIDE.md` — Local compiled Tailwind `static/css/app.min.css`, `--brand-*` CSS tokens, `|money` / `{% currency_symbol %}`, self-hosted Cairo/Material Symbols/Leaflet, zero external CDNs.
- `AGENTS.md` — Updated engineering contract reflecting commercial branding, 276 permissions, and Stages 1–7 architecture.

### 2.2 New Commercial Customer-Facing Guides
- `docs/USER_GUIDE_AR.md` — Arabic end-user guide organized by module and role (CRM, Field Visits/GPS, Sales/Collections, Purchases/Suppliers, Inventory/FEFO, Treasury/Vaults, Accounting/GL, HR/Payroll, Reports).
- `docs/ADMIN_GUIDE_AR.md` — Arabic administrator guide (Branding/White-Labeling, Roles & DataScope, Module Entitlements, Settings, Excel Import, Backups, `db_deploy_check`).
- `docs/UPGRADE_RUNBOOK.md` — Zero-data-loss upgrade checklist around `scripts/upgrade_instance.sh` (backup → `migrate` → `sync_permissions` → additive `seed_notification_rules` → `collectstatic` → `db_deploy_check`).
- `docs/SOURCE_DELIVERY_GUIDE.md` — Operational checklist for Option A (deployed-only + optional signed offline license manifest) vs. Option B (clean-room full source code delivery) with explicit legal-review reminder.

### 2.3 Internal Files Safely Preserved in Repo (Excluded from Customer Exports)
- `docs/productization-audit/` and legacy PythonAnywhere operational scripts (`scripts/pa_safe_deploy.sh`, `scripts/pa_daily_backup.sh`, `scripts/local_refresh_from_prod.ps1`, legacy PA docs) remain untouched in the internal repository for existing operations and are strictly stripped by `scripts/build_customer_release.py` and rejected by `scripts/verify_clean_release.py`.
- 35 residual docstring/comment strings in active Python, JS, and secondary docs (`requirements.txt`, `docs/CODING_STANDARDS.md`, `docs/notifications-deep-linking.md`, etc.) were scrubbed so customer exports pass zero-leak scanning cleanly.

---

## 3. Stage 7B — Clean-Room Release Packager, Zero-Leak Scanner & Optional Offline Ed25519 License Manifest

### 3.1 Files Implemented
- `scripts/verify_clean_release.py` — Standalone zero-leak CLI (`--target <dir> --mode option-a|option-b`) rejecting forbidden paths (`.git`, `.env`, `db.sqlite3`, `*.xlsx`, `media/`, `backups/`, `logs/`, `secrets/`, `node_modules/`, `AGENTS.md`, `docs/productization-audit/`, legacy PA scripts/docs, `master_data/wea_data/`), private legal/hosting leak tokens (assembled programmatically so zero raw PII literals appear in source files), and external runtime CDN links in `templates/`.
- `scripts/build_customer_release.py` — Clean-room, history-free (`.git/` excluded) customer bundle builder supporting `--mode option-a` and `--mode option-b`. Automatically invokes `scripts/verify_clean_release.py` before generating `.zip`, `.tar.gz`, and `.sha256` artifacts (aborting immediately on any finding).
- `master_data/license_service.py` — Strictly **optional** offline Ed25519 license manifest verifier (zero phone-home / zero internet dependency):
  - When `LICENSE_MANIFEST_PATH` is unset/blank (default for Option B & unmonitored installs), behaves as a 100% transparent no-op.
  - When configured with a signed JSON manifest + Ed25519 public key (`LICENSE_PUBLIC_KEY_B64`), verifies cryptographic signature, optional `allowed_hosts` match, and optional `expires_at` date, intersecting `licensed_modules` cleanly inside `master_data/module_registry.py::get_enabled_modules()`.

### 3.2 Exact Clean-Room Release Build Output
```text
CLEAN RELEASE VERIFICATION PASSED (0 findings) — target=...\erp-crm-option-a-v1.0.0 mode=option-a
Built erp-crm-option-a-v1.0.0 (679 files):
  ZIP:    ...\erp-crm-option-a-v1.0.0.zip
  TAR.GZ: ...\erp-crm-option-a-v1.0.0.tar.gz
  SHA256: ...\erp-crm-option-a-v1.0.0.sha256

CLEAN RELEASE VERIFICATION PASSED (0 findings) — target=...\erp-crm-option-b-v1.0.0 mode=option-b
Built erp-crm-option-b-v1.0.0 (795 files):
  ZIP:    ...\erp-crm-option-b-v1.0.0.zip
  TAR.GZ: ...\erp-crm-option-b-v1.0.0.tar.gz
  SHA256: ...\erp-crm-option-b-v1.0.0.sha256
```

---

## 4. Stage 7C — MySQL 8.0 / MariaDB 10.11 CI & `REV-012` Status

### 4.1 GitHub Actions CI Workflow
Created `.github/workflows/ci.yml` with three automated jobs on every push/PR:
1. **`static-js-and-release-gate`** — Node.js 20 Tailwind CSS build check (`npm run build:css`), `node --test static/js/tests/*.mjs`, Django `check` + `makemigrations --check --dry-run`, and clean-room `build_customer_release.py` verification for both `option-a` and `option-b`.
2. **`mysql8-full-and-concurrency`** — Live MySQL 8.0 (`utf8mb4` / `STRICT_TRANS_TABLES`) running the full Django test suite AND the multi-threaded InnoDB concurrency suite (`master_data.tests_stage_1c`).
3. **`mariadb1011-clean-install-and-concurrency`** — Live MariaDB 10.11 running clean-slate migrations (`DJANGO_ENV=production`), `bootstrap_company` across all 5 commercial packages, `seed_demo_company --verify-only`, and the InnoDB concurrency suite.

### 4.2 Honest Local `REV-012` Docker Status & Runnable PowerShell Commands
Local `docker info` confirmed that the Docker CLI is installed, but **Docker Desktop's Linux engine daemon is currently stopped** (`//./pipe/dockerDesktopLinuxEngine` unavailable). Per strict safety guardrails, no system services were started and the local `wea_local` database was never touched.

Once Docker Desktop is started locally, run the following exact isolated PowerShell commands to execute `REV-012` locally against fresh disposable containers (zero contact with `wea_local` or production):

```powershell
# 1. Start a disposable MySQL 8.0 container on isolated port 33070
docker run -d --rm --name erp-mysql8-rev012 -p 33070:3306 `
  -e MYSQL_ROOT_PASSWORD=rootpass -e MYSQL_DATABASE=erp_ci_test `
  -e MYSQL_USER=erp_ci -e MYSQL_PASSWORD=erp_ci_pass `
  mysql:8.0 --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci

# 2. Wait ~15s for MySQL 8.0 readiness, then run InnoDB concurrency + full suite
$env:DB_ENGINE='mysql'; $env:DB_NAME='erp_ci_test'; $env:DB_USER='root'; $env:DB_PASSWORD='rootpass'; $env:DB_HOST='127.0.0.1'; $env:DB_PORT='33070'; $env:ALLOW_LOCAL_MEDIA_DEV='1'
python manage.py test master_data.tests_stage_1c --verbosity=2
python manage.py test --verbosity=1

# 3. Stop and remove disposable MySQL 8.0 container
docker stop erp-mysql8-rev012

# 4. Repeat on disposable MariaDB 10.11 container on isolated port 33071
docker run -d --rm --name erp-mariadb1011-rev012 -p 33071:3306 `
  -e MARIADB_ROOT_PASSWORD=rootpass -e MARIADB_DATABASE=erp_ci_test `
  mariadb:10.11 --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci

$env:DB_ENGINE='mysql'; $env:DB_NAME='erp_ci_test'; $env:DB_USER='root'; $env:DB_PASSWORD='rootpass'; $env:DB_HOST='127.0.0.1'; $env:DB_PORT='33071'; $env:ALLOW_LOCAL_MEDIA_DEV='1'
python manage.py test master_data.tests_stage_1c master_data.tests_stage_4_5_productization master_data.tests_stage_7_release_and_demo --verbosity=2
docker stop erp-mariadb1011-rev012
```

---

## 5. Phase 3 — `seed_demo_company` Isolated Demo Environment & Privacy Sign-Off

### 5.1 Files Implemented
- `master_data/demo_privacy.py` — Automated privacy sign-off scanner (`verify_demo_privacy()`) checking `CompanyProfile`, `User`, `Contact`, `ContactAddress`, `Employee`, `SecurityAuditLog`, `ApprovalAuditLog`, `Notification`, `ERPAttachment`, and enforcing strictly **0 `NotificationDevice` rows** (zero FCM risk).
- `master_data/management/commands/seed_demo_company.py` — Idempotent synthetic 90-day demo seeder:
  - **Safety Guards:** Strictly refuses execution when `DJANGO_ENV=production`, `settings.IS_PRODUCTION=True`, DB name matches real company DB markers, or target DB is already populated with non-demo `Contact`/`SalesOrder` data.
  - **Two Fictional Modes:** `--mode general` (**شركة النخبة للتجارة والتوزيع**, Teal `#0d9488`, prefix `NOKHBA`, `general_wholesale` preset) and `--mode pharma` (**ميديكال بلس للتوزيع والمستلزمات الطبية**, Blue `#1d4ed8`, prefix `MEDPLUS`, `pharma_distribution` preset).
  - **Synthetic Media:** Generates crisp SVG brand logo + 4 category-coded Pillow PNG product thumbnails inside the isolated demo `MEDIA_ROOT` (never copies any real company media).
  - **Full 13-App 90-Day Dataset:** 3 governorates → 9 bricks, 3 branches, 3 administrations, 6 departments, 8 job titles, 12 fictional `@demo.local` accounts + 12 linked employees, 4 categories, 20 SKUs (`SKU-101..120`), 8 warehouses (1 main + 2 branch + 5 rep) with FEFO lots and 2 low-stock alerts, 8 vaults, 45 customers (32 active incl. 8 Gold VIP, 10 leads, 3 inactive) + 8 suppliers, balanced opening GL entry + operational sales/collection GL postings, 8 memos, 6 transfers, 14 POs + 2 PRs + 10 vendor payments, 65 SOs + 5 SRs + 42 collections + 2 non-cash settlements, 2 visit templates + 18 plans + 120 visits (incl. 3 active open visits on 3 distinct reps, 12 unsuccessful, 2 GPS-bypassed) + 8 agreements, 28 operating expenses (26 posted, 2 pending approval), 60 days attendance + 2 pending GPS exceptions + 14 leaves + 4 advances (3 vault, 1 `payroll_only`) + 8 adjustments + 2 meetings + 3 payroll runs (2 paid, 1 draft) + 2 sales target rules + 1 incentive award + 3 company policies + 25 in-app notifications, and **0 `NotificationDevice` rows**.
- `scripts/run_local_demo.ps1` & `scripts/run_local_demo.sh` — One-command isolated local demo launchers creating `demo_workspace/demo.sqlite3` + `demo_workspace/media/` (gitignored via `.gitignore`) with `ENABLE_PUSH_NOTIFICATIONS=0` and empty Firebase credentials.

### 5.2 Exact Live Demo Privacy Verification Output
Executed via `powershell -ExecutionPolicy Bypass -File scripts/run_local_demo.ps1 -Mode general -Reset -NoRunServer`:
```text
Seeded fictional demo company 'شركة النخبة للتجارة والتوزيع' (mode=general) successfully!
Demo Privacy Verification PASSED (0 violations) — Company: شركة النخبة للتجارة والتوزيع | Users: 12 | Contacts: 53 | Employees: 12 | FCM Devices: 0
3/3 Verifying 100% demo privacy sign-off...
Demo Privacy Sign-Off: PASSED | Company=شركة النخبة للتجارة والتوزيع (info@nokhba-demo.example) | Users=12 | Contacts=53 | Employees=12 | FCM Devices=0
```

### 5.3 Quick-Start Guide for Capturing the 12 Marketing Screenshots & 4 Demo Videos
1. **Launch General Trading Demo (`شركة النخبة للتجارة والتوزيع`):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts/run_local_demo.ps1 -Mode general -Reset
   ```
   Open `http://127.0.0.1:8010/` and log in with `admin@demo.local` / `Demo@2026!` (or `manager@demo.local`, `accountant@demo.local`, `rep1@demo.local`, `hr@demo.local`, `warehouse@demo.local`).
2. **Capture the 12-Screen Shot List (`1440×900` desktop + `390×844` mobile RTL):**
   1. `/home/` — Executive Home Dashboard
   2. `/contacts/` — Customer & Supplier CRM (with Gold VIP & Area/Brick filters)
   3. `/sales/` — Sales Orders & Order-Linked Remaining Balances
   4. `/sales/customers/accounts/` — Customer Receivables & Statement Ledger
   5. `/inventory/stock/?tab=lots` — Multi-Warehouse Stock, Low-Stock Alerts & FEFO Lots
   6. `/treasury/vaults/` — Vaults & Rep Custody Balances
   7. `/finance/dashboard/` — 7-Source Unified Financial Dashboard
   8. `/finance/statements/` — GL Financial Statements (Trial Balance, P&L, Balance Sheet, Cash Flow, Account Ledger)
   9. `/agenda/` — Field Rep Daily Agenda (Today's vs Actual Visits)
   10. `/planned-visits/` — Territory Visit Planning & Approval Hub
   11. `/hr/attendance/` — GPS Attendance & Exception Queue
   12. `/hr/payroll/` — Monthly Payroll Run & Disbursement
3. **Optional Second Brand Capture (`ميديكال بلس للتوزيع والمستلزمات الطبية` — Pharma Mode):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts/run_local_demo.ps1 -Mode pharma -Reset
   ```
4. **Teardown After Capture:** Delete `demo_workspace/` at any time (`Remove-Item -Recurse -Force demo_workspace`).

---

## 6. Verification Suite Summary (`master_data/tests_stage_7_release_and_demo.py`)

Added 4 comprehensive automated test methods (raising total passing suite from `1,291` → **`1,295`**):
1. `test_clean_room_release_packager_option_a_and_option_b_pass_zero_leak_scan` — Builds both Option A & Option B into temp dirs, verifies zero `.git/`, zero forbidden paths, 0 scanner findings, and confirms the scanner fails non-zero when a forbidden token or `.env` file is injected.
2. `test_optional_ed25519_license_manifest_verify_tamper_and_noop` — Generates a live Ed25519 keypair, signs a manifest restricting modules, verifies valid signature + host/expiry checks, asserts tampered payloads and wrong hosts/expired dates raise `LicenseValidationError`, confirms `get_enabled_modules()` intersects licensed modules, and confirms unset `LICENSE_MANIFEST_PATH` is a pure no-op.
3. `test_production_and_populated_non_demo_db_guards` — Verifies `seed_demo_company` aborts with `CommandError` when `DJANGO_ENV=production` OR when run against a non-demo populated database.
4. `test_seed_demo_company_idempotent_privacy_signoff_views_and_exports` — Runs `seed_demo_company --mode general` twice (idempotency check), runs `--verify-only` (0 violations, 0 FCM devices), verifies HTTP 200 & zero legacy branding across 7 core demo routes, and verifies demo Sales Invoice PDF (`generate_order_pdf`) + Trial Balance Excel & PDF exports carry `NOKHBA` branding.

---

## 7. Frozen & Out-of-Scope Boundaries Respected
- **Zero Production / `wea_local` Contact:** Every test and script ran strictly against isolated `:memory:` SQLite or disposable `demo_workspace/demo.sqlite3` (subsequently removed).
- **Frozen Accounting Policies Untouched:** Tax-After-Order-Discount and GRNI (`2150`) remain strictly frozen pending Owner + CPA sign-off.
- **6 Deferred Backend-Only Models Untouched:** `RevenueVoucher`, `VendorBill`, `accrued` expense mode, `EndOfServiceSettlement`, `VisitSampleItem`, and `VisitExpense` have no new web UI.

---

## 8. Recommended Git Commit Commands (Manual Execution After Review)

Changes from Stages 6A, 6B, Stage 7, and Phase 3 are currently unstaged on `feat/p0-hardening-baseline`. You can commit them cleanly in logical commits after reviewing `git diff --stat`:

```powershell
# Inspect summary of all pending changes
git status
git diff --stat

# Option 1: Single clean milestone commit for Stages 6A, 6B, 7 & Phase 3
git add -A
git commit -m "feat(productization): complete Stage 6A/6B commercial ERP + Stage 7 release/docs/CI + Phase 3 demo seeder"

# Optional: Tag the commercial v1.0.0 release candidate once merged to main
# git tag -a v1.0.0-rc1 -m "Commercial ERP/CRM v1.0.0 Release Candidate"
```

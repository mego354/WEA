# Commercial ERP & Field CRM Platform

A standalone, white-labeled, Arabic RTL **Enterprise Resource Planning (ERP) & Field Force CRM** platform built on Django (modular monolith). Each purchasing company receives an independent installation with its own isolated MySQL 8.0 / MariaDB 10.6+ database, custom company branding, configurable currency, server-side module entitlements, and industry presets.

---

## Key Capabilities

- **Configurable Module Entitlements (`ModuleEntitlement`):** Ship as a complete ERP/CRM suite or as any of 5 canonical commercial packages (`crm_field_force`, `hr_finance`, `commercial_trading`, `complete_distribution`, `complete_erp`), enforced server-side across middleware, RBAC, sidebar navigation, APIs, reports, and Django Admin.
- **Enterprise Security & Governance:** **276 granular permissions**, 4-tier geographic DataScope (`OWN` / `BRICK` / `AREA` / `ALL`), immutable `SecurityAuditLog`, and reversal-only financial integrity (zero physical deletion of posted collections, vendor payments, or journal entries).
- **Commercial Operations:** Customer & Supplier CRM 360° (multi-address GPS, Gold VIP, UDFs), Field Visit Planning & GPS Verification, Sales Orders with Customer Credit Limits (`off` / `warn` / `block`) and automatic **FEFO** batch/expiry allocation, Multi-Warehouse WAC Stock & Atomic Transfers, Purchases & Vendor Payables, Cash/Bank/Wallet/Rep Custody Vaults.
- **Full Accounting General Ledger Web UI:** 6-tab Financial Statements (`Trial Balance`, `Monthly P&L`, `Balance Sheet`, `Cash Flow`, `Subledger Reconciliation`, `Account Ledger`) with HTML/PDF/Excel parity, Chart of Accounts CRUD, Manual Journal Entries, Fiscal Periods & Year-End Closing Wizard, and 8-source Unified Financial Dashboard.
- **HR & Payroll:** GPS Branch Attendance & Exception Queue, Leaves, Advances, Adjustments, Sales Targets & Incentives, Meetings, Company Policies, and Monthly Payroll Runs with vault disbursement.
- **Zero Runtime CDN Dependencies:** Compiled local Tailwind CSS (`static/css/app.min.css`), self-hosted Cairo Arabic fonts, Material Symbols, Leaflet, and ECharts.

---

## Step-by-Step Deployment Quick Start

For full Docker Compose, bare-metal Ubuntu 22.04/24.04 VPS (`systemd` + Gunicorn + Nginx + Certbot SSL), cron schedules, and backups, read **[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)**.

### 1. Deploy ERP/CRM with Docker Compose (Fastest)
```bash
cp .env.example .env
# Edit .env: set DJANGO_SECRET_KEY, ALLOWED_HOSTS, CSRF_TRUSTED_ORIGINS, DB_PASSWORD

BOOTSTRAP_ADMIN_PASSWORD='ChangeMeNow!2026' ./scripts/deploy.sh \
  --name "اسم الشركة" \
  --short-name "الشركة" \
  --currency EGP --currency-symbol "ج.م" \
  --package complete_erp --preset general_wholesale \
  --admin-username admin@yourcompany.com \
  --admin-email admin@yourcompany.com
```
Verify live health: `curl -fsS http://127.0.0.1/healthz/`

### 2. Build Clean-Room Customer Releases (Option A & Option B)
```bash
# Option A: Deployed / vendor-managed bundle
python scripts/build_customer_release.py --mode option-a --version 1.0.0 --output dist/

# Option B: Clean-room full commercial source code delivery
python scripts/build_customer_release.py --mode option-b --version 1.0.0 --output dist/
```

### 3. Preview or Deploy the Standalone Commercial Landing Page
Customize brand name, WhatsApp number, and live EGP pricing in `marketing/landing-page/config.js`, then preview locally:
```powershell
python -m http.server 8080 --directory marketing/landing-page
```
Deploy `marketing/landing-page/` directly to Cloudflare Pages, Netlify, or any Nginx static server (zero build step, zero Django dependency).

### 4. Launch an Isolated Local Demo Environment (Local Development Only — 100% Synthetic Data)
Runs strictly on an isolated SQLite database and media folder under `demo_workspace/` (`0` real data, `0` FCM devices):
```powershell
# Windows PowerShell (General Trading — local development only)
powershell -ExecutionPolicy Bypass -File scripts/run_local_demo.ps1 -Mode general -DemoPassword "<your-local-demo-password>" -Reset

# Pharma / Medical Supplies mode
powershell -ExecutionPolicy Bypass -File scripts/run_local_demo.ps1 -Mode pharma -DemoPassword "<your-local-demo-password>" -Reset
```
Open **`http://127.0.0.1:8010/`** and sign in with the `DEMO_PASSWORD` you configured above (or use the 1-click demo role launcher when `DEMO_MODE=1`; public hosted demos never publish credentials):

| Role | Demo Account | Scope |
|---|---|---|
| SuperAdmin (المدير العام) | `admin@demo.local` | All modules & governorates |
| Area Managers | `manager@demo.local`, `manager2@demo.local` | Assigned governorates (`AREA` scope) |
| Accountants | `accountant@demo.local`, `accountant2@demo.local` | Financial, treasury, sales, purchases & GL |
| Field Representatives | `rep1@demo.local` .. `rep5@demo.local` | Assigned bricks, rep warehouse & custody vault |
| Warehouse Manager | `warehouse@demo.local` | Inventory, FEFO lots & transfers |
| HR Specialist | `hr@demo.local` | Employees, GPS attendance, leaves & meetings |

### 5. Run Automated Tests (Isolated In-Memory SQLite)
```powershell
$env:DB_ENGINE='sqlite'; $env:SQLITE_DB_PATH=':memory:'; $env:ALLOW_LOCAL_MEDIA_DEV='1'
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --verbosity=1
node --test static/js/tests/*.mjs
node --test marketing/landing-page/tests/*.mjs
```

---

## Documentation Index
See **[`docs/README.md`](docs/README.md)** for the complete documentation hub (Arabic User & Admin Guides, Deployment, Upgrade Runbook, Source Delivery Guide, Architecture, Authorization, Business Logic, API Reference, UI/UX, and Testing).

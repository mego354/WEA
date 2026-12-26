# Commercial ERP & Field CRM Platform

A standalone, white-labeled, Arabic RTL **Enterprise Resource Planning (ERP) & Field Force CRM** platform built on Django (modular monolith). Each customer receives an independent installation with its own isolated MySQL 8.0 / MariaDB 10.6+ database, custom company branding, configurable currency, server-side module entitlements, and industry presets.

---

## Key Capabilities

- **Modular Entitlements (`ModuleEntitlement`):** Deploy as a complete ERP/CRM suite or as any of 5 canonical commercial packages (`crm_field_force`, `hr_finance`, `commercial_trading`, `complete_distribution`, `complete_erp`) enforced across middleware, RBAC, navigation, APIs, reports, and Django Admin.
- **Enterprise Governance:** **276 granular permissions**, 4-tier geographic DataScope (`OWN` / `BRICK` / `AREA` / `ALL`), immutable `SecurityAuditLog`, and reversal-only financial integrity (no physical deletion of posted collections, vendor payments, or journal entries).
- **Commercial Operations:** Customer & Supplier CRM 360° (multi-address GPS, Gold VIP, UDFs), Field Visit Planning & GPS Verification, Sales Orders with Customer Credit Limits (`off` / `warn` / `block`) and automatic **FEFO** batch/expiry allocation, Multi-Warehouse WAC Stock & Atomic Transfers, Purchases & Vendor Payables, Cash/Bank/Wallet/Rep Custody Vaults.
- **Full Accounting General Ledger Web UI:** 6-tab Financial Statements (`Trial Balance`, `Monthly P&L`, `Balance Sheet`, `Cash Flow`, `Subledger Reconciliation`, `Account Ledger`) with HTML/PDF/Excel parity, Chart of Accounts CRUD, Manual Journal Entries, Fiscal Periods & Year-End Closing Wizard, and 8-source Unified Financial Dashboard.
- **HR & Payroll:** GPS Branch Attendance & Exception Queue, Leaves, Advances, Adjustments, Sales Targets & Incentives, Meetings, Company Policies, and Monthly Payroll Runs with vault disbursement.
- **Zero Runtime CDN Dependencies:** Local compiled Tailwind CSS (`static/css/app.min.css`), self-hosted Arabic Cairo fonts, Material Symbols, Leaflet, and ECharts.

---

## Quick Start

### 1. Provision a New Customer Installation (Production)
See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for Docker Compose and Ubuntu VPS + systemd/Nginx deployment, then bootstrap the company in one command:
```bash
python manage.py migrate --noinput
python manage.py bootstrap_company \
  --company-name "اسم الشركة" \
  --currency EGP --currency-symbol "ج.م" \
  --package complete_erp --preset general_wholesale \
  --admin-username admin@company.com --admin-email admin@company.com
```

### 2. Launch an Isolated Local Demo Environment (100% Synthetic Data)
Runs strictly on an isolated SQLite database and media folder under `demo_workspace/` (`0` real data, `0` FCM push devices):

```powershell
# Windows PowerShell (General Trading mode — default)
powershell -ExecutionPolicy Bypass -File scripts/run_local_demo.ps1 -Mode general -Reset

# Or Pharma / Medical Supplies mode
powershell -ExecutionPolicy Bypass -File scripts/run_local_demo.ps1 -Mode pharma -Reset
```
```bash
# Linux / macOS
bash scripts/run_local_demo.sh general
```

Open **`http://127.0.0.1:8010/`** and sign in with any synthetic demo account (default password: **`Demo@2026!`**):

| Role | Demo Username / Email | Scope |
|---|---|---|
| SuperAdmin (المدير العام) | `admin@demo.local` | All modules & governorates |
| Area Managers | `manager@demo.local`, `manager2@demo.local` | Assigned governorates (`AREA` scope) |
| Accountants | `accountant@demo.local`, `accountant2@demo.local` | Financial, treasury, sales, purchases & GL |
| Field Representatives | `rep1@demo.local` .. `rep5@demo.local` | Assigned bricks, rep warehouse & custody vault |
| Warehouse Manager | `warehouse@demo.local` | Inventory, lots & transfers |
| HR Specialist | `hr@demo.local` | Employees, GPS attendance, leaves & meetings |

### 3. Run Automated Tests (Isolated In-Memory SQLite)
```powershell
$env:DB_ENGINE='sqlite'; $env:SQLITE_DB_PATH=':memory:'; $env:ALLOW_LOCAL_MEDIA_DEV='1'
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --verbosity=1
node --test static/js/tests/*.mjs
```

---

## Documentation Index
Start with [`docs/README.md`](docs/README.md) for the complete index of Arabic User & Admin Guides, Architecture, Authorization, Business Logic, API Reference, Deployment, Testing, Upgrade Runbook, and Source Delivery guides.

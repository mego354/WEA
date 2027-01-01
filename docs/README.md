# Commercial ERP & Field CRM — Documentation Index

Welcome to the official documentation for the standalone, white-labeled **ERP & Field CRM** platform. Each customer installation runs as an independent Django modular monolith with its own isolated MySQL 8.0 / MariaDB 10.6+ database, branding, module entitlements, and industry configuration.

---

## Customer & Operator Guides

| Document | Audience | Contents |
|---|---|---|
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | DevOps / Infrastructure | **Step-by-step production deployment:** Docker Compose, bare-metal Ubuntu 22.04/24.04 VPS (`systemd` + Gunicorn + Nginx + Certbot SSL), `bootstrap_company`, cron jobs, landing page deployment, and clean-room release builds |
| [`UPGRADE_RUNBOOK.md`](UPGRADE_RUNBOOK.md) | Operators / DevOps | Safe zero-data-loss upgrade procedure via `scripts/upgrade_instance.sh` |
| [`USER_GUIDE_AR.md`](USER_GUIDE_AR.md) | End Users (Sales, Field Reps, Warehouse, Finance, HR) | Complete Arabic operational guide organized by module and role |
| [`ADMIN_GUIDE_AR.md`](ADMIN_GUIDE_AR.md) | System Administrators | Arabic guide to branding, roles & DataScope, module entitlements, settings, Excel import, backups, and deployment health checks |
| [`SOURCE_DELIVERY_GUIDE.md`](SOURCE_DELIVERY_GUIDE.md) | Release Managers / Commercial Delivery | Option A (deployed-only + optional signed Ed25519 license manifest) vs Option B (clean-room full source code delivery) |

---

## Engineering & Architecture References

| Document | Audience | Contents |
|---|---|---|
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | Architects & Developers | 13-app modular monolith, `ModuleEntitlement`, `DocumentSequence`, service layer, `local_protected` + R2 storage, and local asset pipeline |
| [`AUTHORIZATION.md`](AUTHORIZATION.md) | Security & Backend Engineers | 276 registered permissions, 4-tier DataScope (`OWN` / `BRICK` / `AREA` / `ALL`), `EXPLICIT_ROLE_ONLY_PERMISSIONS`, and module gating |
| [`BUSINESS_LOGIC.md`](BUSINESS_LOGIC.md) | Business Analysts & Developers | Authoritative domain rules across CRM, Field Visits/GPS, Sales/FEFO/Credit Limits, Purchases, Inventory, Treasury, Accounting GL, HR/Payroll, and Reports |
| [`API_REFERENCE.md`](API_REFERENCE.md) | Frontend & Mobile Developers | Live HTTP JSON endpoints, methods, query parameters, and permission/module decorators |
| [`TESTING.md`](TESTING.md) | QA & Developers | Isolated SQLite, MySQL 8.0, MariaDB 10.11, Node.js JS tests, concurrency gates, and multi-package testing |
| [`UI_UX_GUIDE.md`](UI_UX_GUIDE.md) | Frontend Engineers | Local compiled Tailwind CSS (`app.min.css`), `--brand-*` CSS theme tokens, currency formatting (`|money`), RTL typography, and zero-CDN architecture |
| [`CODING_STANDARDS.md`](CODING_STANDARDS.md) | Developers | Service-layer transactions, decimal hygiene, security audit logging, and template conventions |
| [`notifications-deep-linking.md`](notifications-deep-linking.md) | Mobile & Backend Engineers | Centralized notification events, Capacitor deep-link routing, and optional FCM HTTP v1 push setup |

---

## Isolated Synthetic Demo Launcher (Local Development Only)

Launch a 100% synthetic, privacy-verified local demo database (`demo_workspace/demo.sqlite3`, `0` FCM devices) on `http://127.0.0.1:8010/`:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/run_local_demo.ps1 -Mode general -DemoPassword "<your-local-demo-password>" -Reset
```

Configure `DEMO_PASSWORD` via `-DemoPassword` (local dev) or in `.env` / environment for hosted demo resets (see [`PYTHONANYWHERE_FREE_DEMO_DEPLOY.md`](PYTHONANYWHERE_FREE_DEMO_DEPLOY.md)); never publish live demo credentials.

| Role | Account | Role | Account |
|---|---|---|---|
| SuperAdmin | `admin@demo.local` | Field Reps | `rep1@demo.local` .. `rep5@demo.local` |
| Area Managers | `manager@demo.local`, `manager2@demo.local` | Warehouse | `warehouse@demo.local` |
| Accountants | `accountant@demo.local`, `accountant2@demo.local` | HR Specialist | `hr@demo.local` |

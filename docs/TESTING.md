# Testing & Quality Assurance Guide

All automated tests run strictly against **isolated test databases** (in-memory SQLite locally, plus MySQL 8.0 and MariaDB 10.11 service containers in CI). Never execute test commands against a production or populated company database.

---

## 1. Fast Isolated Local Verification (In-Memory SQLite)

### Windows PowerShell
```powershell
$env:DB_ENGINE='sqlite'
$env:SQLITE_DB_PATH=':memory:'
$env:ALLOW_LOCAL_MEDIA_DEV='1'

python manage.py check
python manage.py makemigrations --check --dry-run
node --test static/js/tests/*.mjs
python manage.py test --verbosity=1
```

### Linux / macOS
```bash
export DB_ENGINE=sqlite SQLITE_DB_PATH=:memory: ALLOW_LOCAL_MEDIA_DEV=1
python manage.py check
python manage.py makemigrations --check --dry-run
node --test static/js/tests/*.mjs
python manage.py test --verbosity=1
```

---

## 2. Key Productization & Regression Test Suites

| Test Module | Coverage |
|---|---|
| `accounts.tests_stage_1b_security` | Clean-slate production migrations, expense approval security, contact `PROTECT` historical integrity, vault reversal allowlist, open redirects, session revocation, scope validation |
| `master_data.tests_stage_1c` | EOS GL balance, opening balance advance filter, backdated ledger/GL sync, `DocumentSequence` & InnoDB multi-threaded concurrency (runs live on MySQL/MariaDB!) |
| `master_data.tests_stage_2_3_whitelabel_assets` | White-label chrome/PDF/Excel/notifications, dynamic currency, CSS tokens, zero external CDNs |
| `master_data.tests_stage_4_5_packaging_deploy` | All 6 `ModuleEntitlement` choke points, all 5 commercial packages, 4 industry presets, `bootstrap_company`, `local_protected` storage, `db_deploy_check` |
| `master_data.tests_stage_6a_commercial_workflows` | 5 commercial ERP reports (HTML/PDF/Excel + module gating), sales reconciliation, Sales FEFO lot lifecycle, customer credit limits, Contact UDF, HR absence guard, Excel importers, breadcrumbs, wallet vaults |
| `accounting.tests_stage_6b_gl_ui` | Restored 6-tab Financial Statements (HTML/PDF/Excel), Account Ledger math, COA CRUD & system protection, Manual Journal Entries (draft/post/immutability/reversal), Fiscal Periods & Year-End Closing Wizard, GL Settings mappings, RBAC `403`, disabled-module `404` |
| `master_data.tests_stage_7_release_and_demo` | Clean-room release packager (`option-a` & `option-b`), zero-leak scanner, Ed25519 offline license verifier, `seed_demo_company` idempotency, demo privacy sign-off, production safety guards |
| `master_data.tests_phase2_batch0` | Visit template option normalization & safe rendering, branded RTL `500.html`, global template title-block XSS/leak scan, GL `ALL` DataScope enforcement, HR report payroll gating, storage status distinction, `CurrentRequestMiddleware` IP/UA capture |
| `master_data.tests_phase2_batch1` | 7 canonical roles (`warehouse_keeper`, `hr_specialist`) least-privilege & non-destructive upgrade, live payroll totals & clean column labels, centralized Arabic dot-decimal / `dd/mm/yyyy` formatting, PO/Return piece counts, Remaining-first collections, FEFO return reconciliation, print CSS |
| `master_data.tests_phase2_batch2` | Per-line Sales/Purchase VAT UI & `0..100` validation, independent fiscal `INV-YYYY-00001` & `CN-YYYY-00001` numbering + PDF legal data + PNG logo, `/settings/backups/` Web UI, explicit-role-only backup download & path-traversal protection, `BackupRunLog` & `system.backup_failed` notification |
| `master_data.tests_live_demo_branch` | Live demo landing page & 6-role quick login, `DemoSafetyMiddleware` Tier 1 write guardrails (admin, users, roles, branding, storage, accounting/fiscal closing, vaults, backups, upload extensions/caps), canonical `reset_live_demo` path guards, `DEMO_PASSWORD` env/`.env` resolution, logging handler config, and atomic end-to-end demo reset |
| `static/js/tests/*.mjs` | Node.js test runner covering camera capture, multi-select filter, and GPS attendance preview (15 tests) |

---

## 3. MySQL 8.0 & MariaDB 10.11 Concurrency Testing (Docker)

Multi-threaded `TransactionTestCase` InnoDB lock-ordering tests (`master_data.tests_stage_1c`) skip automatically on SQLite and run live against MySQL 8.0 / MariaDB 10.11:

```powershell
# Start disposable MySQL 8.0 container on port 3307
docker run -d --name erp_test_mysql8 -p 3307:3306 `
  -e MYSQL_ROOT_PASSWORD=rootpass -e MYSQL_DATABASE=erp_test `
  mysql:8.0 --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci

$env:DB_ENGINE='mysql'; $env:DB_HOST='127.0.0.1'; $env:DB_PORT='3307'
$env:DB_NAME='erp_test'; $env:DB_USER='root'; $env:DB_PASSWORD='rootpass'
$env:ALLOW_LOCAL_MEDIA_DEV='1'
python manage.py test master_data.tests_stage_1c accounts.tests_stage_1b_security --verbosity=2

docker rm -f erp_test_mysql8
```

The CI workflow in `.github/workflows/ci.yml` executes static checks, clean-release leak verification, full MySQL 8.0 tests, and MariaDB 10.11 clean-install + concurrency tests on every push and pull request.

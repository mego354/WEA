# Phase 2B — Combined Stage 4 & Stage 5 Implementation Report

**Scope:**
- **Stage 4A (`P1-02`):** Configurable Server-Side Module Entitlements (12 canonical modules, 5 commercial packages, dependency resolution, optional env lock, and all 6 defense-in-depth choke points).
- **Stage 4B (`P1-06`):** Pharma Hardcoding Decoupling & Data-Driven Industry Presets (4 vertical presets, flag-driven visit product detailing, configurable HR national ID regex, dynamic geocoding country code + reverse caching, UI pharma-field gating).
- **Stage 5 (`P1-04`):** Independent Deployment Portability, `local_protected` + Nginx `X-Accel-Redirect` Media Storage, Optional Push Notifications, MariaDB 10.6+ / MySQL 8.0+ Backup Compatibility, `bootstrap_company` Command, and Standalone Docker/Nginx/Upgrade Templates.

**Branch:** `feat/p0-hardening-baseline` (uncommitted working tree ready for review; zero automatic commits/pushes)  
**Test Environment:** Isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`) — zero connections or mutations against `Projecting$WEA` (prod) or `wea_local`.

---

## 1. Executive Verification Summary

| Verification Gate | Result | Details |
|---|---|---|
| `npm run build:css` | **PASS** | Rebuilt `static/css/app.min.css` cleanly (`3.4s`) |
| `python manage.py check` | **PASS** | `System check identified no issues (0 silenced).` |
| `python manage.py makemigrations --check --dry-run` | **PASS** | `No changes detected` |
| `node --test static/js/tests/*.mjs` | **PASS** | `15 / 15` JavaScript unit tests passed (`0` failures) |
| `python manage.py test master_data.tests_stage_4_5_packaging_deploy` | **PASS** | `13 / 13` new Stage 4/5 tests passed (`6.9s`) |
| Full Django Test Suite (`python manage.py test --verbosity=1`) | **PASS** | **`1,276 / 1,276` tests passed (`OK`, `0` failures, `0` errors)** — including `test_query_complexity_is_constant_with_representative_count`, `test_visits_tab_and_overview_bounded_query_count_with_25_visits`, and `test_collections_create_constant_query_performance_and_order_search_api` |
| Legacy PythonAnywhere Ops Preservation | **PASS** | `scripts/pa_safe_deploy.sh`, `scripts/pa_daily_backup.sh`, and `scripts/local_refresh_from_prod.ps1` remain 100% untouched |

---

## 2. Stage 4A — Configurable Module Entitlements (`P1-02`)

### 2.1 Registry, Singleton Model & Additive Migration
- **`master_data/module_registry.py`** (New):
  - Canonical 12 module keys: `core` (mandatory), `contacts`, `activities`, `catalog`, `inventory`, `treasury`, `sales`, `purchases`, `accounting`, `hr`, `reports`, `push_notifications`.
  - Transitive dependency resolver (`resolve_enabled_modules_with_dependencies`) with strict `ValueError` validation on unknown keys (e.g., `sales` / `purchases` auto-enable `contacts`, `catalog`, `inventory`, `treasury`; `activities` -> `contacts`; `inventory` -> `catalog`; `accounting` -> `treasury`).
  - 5 canonical commercial packages (`COMMERCIAL_PACKAGES`):
    1. `crm_field_force`: `core`, `contacts`, `activities`, `reports`
    2. `commercial_trading`: `core`, `contacts`, `catalog`, `inventory`, `sales`, `purchases`, `treasury`, `reports`
    3. `complete_distribution`: `commercial_trading` + `activities` + `accounting`
    4. `hr_finance`: `core`, `hr`, `treasury`, `accounting`
    5. `complete_erp`: all 12 modules
  - Optional environment-level read-only lock via `ENABLED_MODULES` (comma-separated module keys or package name in `.env`, overriding DB flags).
  - Strictly read-only, short-TTL (`30s`) process-cached `get_enabled_modules()` / `is_module_enabled()` invalidated immediately on `ModuleEntitlement` `post_save`/`post_delete` and `setting_changed` — zero per-request SQL overhead in steady state and zero write-on-GET behavior.
- **`master_data/models.py` & `master_data/migrations/0023_module_entitlement_and_pharma_flag.py`** (Strictly Additive):
  - Added singleton `ModuleEntitlement` (`id=1`) with all 11 optional boolean flags defaulting to `True` (`active_package='complete_erp'`), preserving 100% backward compatibility on existing populated installations.
  - Added `CompanyProfile.enable_pharma_fields = BooleanField(default=True)`.

### 2.2 All 6 Defense-in-Depth Choke Points Implemented
1. **Middleware (`master_data/middleware.py::ModuleEntitlementMiddleware`, registered in `config/settings.py`):** Maps all module URL prefixes (including `/admin/<app_label>/` and module settings sub-paths) and returns HTTP `404` (JSON for API/AJAX) for disabled modules **even for `is_superuser`**.
2. **Permission Core (`accounts/permissions.py`, `accounts/models.py`):** Enforces `is_module_enabled(...)` **before** the `is_superuser`/`is_super_admin` short-circuit in `has_explicit_role_permission()`, `has_perm_or_admin()`, `can_user_access_module()`, and `User.has_permission()`. Sidebar links and `@require_permission` views automatically hide/block disabled modules.
3. **Executive Home Dashboard (`master_data/views.py`):** `_get_dashboard_visible_modules()` and `home_view()` skip KPI queries, charts, and Warehouse/Vault rep filters for disabled modules.
4. **Role Settings & Notifications (`accounts/views.py`, `notifications/services.py`):** Role create/edit filters out disabled modules from the permission tree and notification rules; `NotificationService.emit()` no-ops (`0`) for disabled modules; `_dispatch_now()` skips `external_push` when `not (settings.ENABLE_PUSH_NOTIFICATIONS and is_module_enabled('push_notifications'))`.
5. **Cross-App Services & Views:**
   - `accounts/services.py`: `ensure_representative_resources()` skips Rep Warehouse when `inventory` disabled and skips Rep Vault when `treasury` disabled.
   - `accounting/erp_integration.py`: `_auto_post_enabled()` returns `False` when `accounting` is disabled.
   - `hr/target_service.py`: Guards `SalesOrder`/`SalesReturnOrder` aggregation when `sales` is disabled.
   - `hr/services.py`: Guards offboarding `Warehouse`/`Vault` checks when `inventory`/`treasury` are disabled.
   - `reports/engine.py` & `reports/views_reports.py`: Filter `ReportDefinition`s and sections by enabled modules.
   - `contacts/detail_service.py`, `contacts/timeline_service.py`, and `catalog/views.py`: Inherit module gating via `has_perm_or_admin`.
6. **Django Admin (`master_data/apps.py`):** Wraps `admin.site.get_app_list` to hide disabled apps while preserving core `accounts` and `master_data` admin.

---

## 3. Stage 4B — Pharma Decoupling & Industry Presets (`P1-06`)

- **Flag-Driven Visit Product Detailing (`activities/models.py`):**
  - `VisitTemplate.is_product_detailing_supported()` now strictly returns `bool(self.enable_product_detailing)` (removed all hardcoded `single_visit_dr` / `pharmacy` / `healthy_day` / `coaching` name heuristics).
  - `VisitTemplate.is_contact_eligible()` no longer guesses medical account types from Arabic/English name prefixes (`د.`, `صيدلية`, `مستشفى`, `عيادة`).
  - Updated `activities/tests.py` fixture `self.tmpl_coaching` to explicitly set `enable_product_detailing=False`.
- **Role Check Generalization (`accounts/permissions.py`):** `is_rep()` / `is_medical_rep()` prioritize `role.is_rep` over hardcoded role-name strings while preserving full backward compatibility with canonical `'medical_rep'`.
- **Configurable HR National ID Validation (`hr/models.py` & `hr/migrations/0013_configurable_national_id_regex.py`):**
  - Added `HRSettings.national_id_regex = CharField(max_length=120, blank=True, default=r'^[23]\d{13}$')` (Egypt default preserved for existing installs; blank disables strict format validation for international staff) and widened `Employee.national_id` to `max_length=32`.
- **Dynamic Geocoding & Reverse Caching (`master_data/views.py`):**
  - `geocoding_search_api` and `geocoding_reverse_api` read `CompanyProfile.country_code` instead of hardcoding Egypt (`eg`), use neutral `ERP-Core-Geocoder/1.0` User-Agent, and `geocoding_reverse_api` now caches responses via `cache.set(cache_key, payload, 86400)`.
- **Pharma UI Gating (`templates/`):**
  - Exposed `enable_pharma_fields` toggle in `templates/settings/branding_settings.html` (and `master_data/services.py` / `master_data/views.py`).
  - Gated pharma-only contact fields (`customer_category`, `specialty`, `is_kol`) across `contact_create.html` (with null-safe JS validator), `contact_edit.html`, `contact_detail.html`, and `contacts_list.html`.
  - Replaced pharma-only catalog labels in `products_list.html` and `product_form.html` with conditional neutral copy when `enable_pharma_fields=False`.
- **4 Data-Driven Industry Presets (`master_data/industry_presets.py`):**
  - `general_wholesale` (default), `pharma_distribution`, `b2b_services`, `retail_trading`.
  - Idempotent `apply_industry_preset()` seeds `ContactAccountType`, `ContactSpecialty`, `AccountTypeReportGroup`, `VisitTemplate` + canonical `visit_outcome` question, `CompanyProfile.enable_pharma_fields`, and `Role(name='medical_rep').display_name`.

---

## 4. Stage 5 — Independent Deployment Portability & `bootstrap_company` (`P1-04`)

- **Portable Environment-Driven Settings (`config/settings.py`):**
  - Removed hardcoded WEA/PythonAnywhere fallback defaults (`Projecting`, `Projecting$WEA`, `projecting.pythonanywhere.com`, `/home/Projecting/backups/db`, `wea-pharma-mobile`, `com.acme.WEA`, WEA insecure secret key).
  - Supports `MEDIA_STORAGE_MODE` in `('r2', 'r2_strict', 's3', 'local_protected', 'local_dev')`: production cleanly supports **`local_protected`** (zero external cloud required) as well as `r2`/`r2_strict`/`s3`, while strictly blocking `local_dev` in production.
  - Added `NGINX_INTERNAL_MEDIA_PREFIX`, `ENABLE_PUSH_NOTIFICATIONS` (defaults `False` in prod/local, `True` during `manage.py test` to preserve existing push unit tests), `ENABLED_MODULES`, `PROD_DB_HOST_MARKERS`, env-driven `CACHES` (`REDIS_URL` / `CACHE_BACKEND=db` / `LocMemCache`), `TIME_ZONE`, `LANGUAGE_CODE`, `MEDIA_ROOT`, and `STATIC_ROOT`.
- **Protected Local Attachment Serving (`master_data/attachment_views.py`, `config/urls.py`):**
  - `_serve_protected_attachment()` enforces RBAC + DataScope and supports:
    1. Presigned URLs when `R2_ENABLED` (`r2`/`r2_strict`/`s3`)
    2. Nginx `X-Accel-Redirect` (zero WSGI memory streaming) when `NGINX_INTERNAL_MEDIA_PREFIX` is set
    3. Authenticated `FileResponse` streaming fallback with `X-Content-Type-Options: nosniff`
  - Direct `/media/` access to private paths remains strictly `403 Forbidden` across all modes; public `branding/` and `products/thumbnails/` serve cleanly in `local_protected` and `local_dev`.
- **MariaDB 10.6+ & MySQL 8.0+ Backup Portability (`master_data/db_ops/backup.py`, `safety.py`):**
  - Added `is_mariadb_mysqldump()` and `build_mysqldump_command()` so `--set-gtid-purged=OFF` is appended **only** for MySQL clients and automatically omitted for MariaDB `mysqldump`.
  - Replaced hardcoded PythonAnywhere host/DB checks in `safety.py` with env-configurable `PROD_DB_HOST_MARKERS` / `PROD_DB_NAME_PREFIXES`.
- **Module-Aware Production Readiness Check (`master_data/management/commands/db_deploy_check.py`):**
  - Passes cleanly in production with `MEDIA_STORAGE_MODE=local_protected` (verifying `MEDIA_ROOT` writable and outside `STATIC_ROOT`) and `ENABLE_PUSH_NOTIFICATIONS=False` (skipping Firebase with 0 errors/warnings).
  - Gates module-specific singleton/COA/open-visit checks on `is_module_enabled(...)`.
- **Idempotent Company Provisioning (`master_data/management/commands/bootstrap_company.py`):**
  - Single idempotent command configuring `CompanyProfile`, `ModuleEntitlement` (`--package` or `--modules`), `apply_industry_preset` (`--preset`), `DocumentSequence`, core singletons, Accounting COA + `FiscalYear`/`FiscalPeriod`s (when `accounting` enabled), HR defaults (when `hr` enabled), non-destructive notification rules, and initial SuperAdmin (reading password from env var, never printed).
- **Standalone Deployment Templates (New — Legacy PA Scripts Untouched):**
  - `.env.example`
  - `Dockerfile` (Python 3.12-slim + `mysqlclient` + `default-mysql-client` + Gunicorn + non-root user + `/healthz/` healthcheck)
  - `docker-compose.yml` (`app`, `db` MariaDB 10.11, optional `redis` profile, `nginx`, `cron` sidecar)
  - `deploy/nginx.conf` (static caching, public branding/thumbnails, 403 block on `/media/`, internal `/protected_media/` for `X-Accel-Redirect`)
  - `scripts/deploy.sh`, `scripts/backup.sh`, `scripts/upgrade_instance.sh`

---

## 5. Complete File Inventory

### Created Files (14)
- `.env.example`
- `Dockerfile`
- `docker-compose.yml`
- `deploy/nginx.conf`
- `hr/migrations/0013_configurable_national_id_regex.py`
- `master_data/industry_presets.py`
- `master_data/management/commands/bootstrap_company.py`
- `master_data/middleware.py`
- `master_data/migrations/0023_module_entitlement_and_pharma_flag.py`
- `master_data/module_registry.py`
- `master_data/tests_stage_4_5_packaging_deploy.py`
- `scripts/backup.sh`
- `scripts/deploy.sh`
- `scripts/upgrade_instance.sh`

### Modified Files (32)
- `accounting/erp_integration.py`
- `accounts/models.py`, `accounts/permissions.py`, `accounts/services.py`, `accounts/views.py`
- `activities/models.py`, `activities/tests.py`
- `config/settings.py`, `config/urls.py`
- `hr/models.py`, `hr/services.py`, `hr/target_service.py`
- `master_data/apps.py`, `master_data/attachment_views.py`, `master_data/context_processors.py`, `master_data/db_ops/backup.py`, `master_data/db_ops/safety.py`, `master_data/management/commands/db_deploy_check.py`, `master_data/models.py`, `master_data/services.py`, `master_data/views.py`
- `notifications/services.py`
- `reports/engine.py`, `reports/views_reports.py`
- `static/css/app.min.css`
- `templates/catalog/product_form.html`, `templates/catalog/products_list.html`
- `templates/contacts/contact_create.html`, `templates/contacts/contact_detail.html`, `templates/contacts/contact_edit.html`, `templates/contacts/contacts_list.html`
- `templates/settings/branding_settings.html`

---

## 6. Backward-Compatibility Verification & Known Assumptions

- **Existing Populated Databases (WEA & Legacy Upgrades):**
  - Both new migrations (`master_data.0023` and `hr.0013`) are strictly additive with backward-compatible defaults (`ModuleEntitlement` defaults all 11 optional modules to `True`; `CompanyProfile.enable_pharma_fields=True`; `HRSettings.national_id_regex=r'^[23]\d{13}$'`).
  - Existing `MEDIA_STORAGE_MODE=r2_strict` configurations continue working unchanged without modifying existing `.env` files.
  - Note for existing PythonAnywhere deployments: `ALLOWED_HOSTS`, `DB_NAME`, `DB_USER`, and `DB_HOST` must be present in `.env` (no hardcoded `Projecting` fallbacks remain in `config/settings.py`).
- **Deferred Out-of-Scope Items (Strictly Unchanged):**
  - Stage 6A (`P1-07` commercial reports, `P1-08` FEFO / credit limit / dead settings), Stage 6B (`P1-03` Accounting GL Web UI), Stage 7 (`P1-09` release packaging & docs refresh), and unapproved accounting policies (Tax-After-Order-Discount and GRNI `2150`).
  - Docker container live build/up was not executed inside this Windows sandbox; Dockerfile, Compose, Nginx, and shell scripts are ready for target Linux/Docker verification.

---

## 7. Recommended Git Commands (Manual Review & Commit)

```powershell
# Inspect diff and untracked files before committing
git status
git diff --stat

# Stage all Stage 4 & Stage 5 changes
git add .env.example Dockerfile docker-compose.yml deploy/nginx.conf `
  scripts/deploy.sh scripts/backup.sh scripts/upgrade_instance.sh `
  accounting/erp_integration.py accounts/ activities/ config/ hr/ master_data/ `
  notifications/services.py reports/ static/css/app.min.css templates/ `
  docs/productization-audit/PHASE_2_STAGE_4_5_IMPLEMENTATION_REPORT.md

# Commit cleanly on current feature branch
git commit -m "feat(productization): implement Stage 4 module entitlements/presets and Stage 5 portable deployment"
```

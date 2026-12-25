# Phase 2 Implementation Plan — Commercial ERP/CRM Productization Blueprint

> **Document Type:** Engineering Implementation Blueprint (Phase 2A — Analysis & Planning Only)
> **Target Audience:** Independent AI Coding Agents & Senior Engineers executing Phase 2 implementation without prior repository familiarity.
> **Commercial Model:** One-time purchase, independently deployed single-company installations with isolated databases (NOT multi-tenant SaaS). Configurable modular monolith with optional source code ownership (Option A: deployed-only; Option B: with source code) and optional third-party hosting/domain/onboarding services.
> **Safety Status:** Read-only analysis. Zero application files, migrations, settings, database records, or Git history were modified.

---

# Part A — Verification of the Previous Audit

## A.1 Current Repository & Git State (Verified)
- **Active Git Branch:** `main` (HEAD `6ee24d3`: *feat(hr,reports): whole-duration shift/meeting attendance with grace/penalty settings & per-responsible visit counts*).
- **Working Tree Status (`git status -s`):** Clean except untracked `docs/productization-audit/` containing the 6 Phase 1 audit files (`PRODUCTIZATION_AUDIT_REPORT.md`, `FEATURE_MODULE_MATRIX.md`, `BUSINESS_WORKFLOW_MATRIX.md`, `PRODUCTIZATION_BACKLOG.md`, `DEMO_PREPARATION_SPEC.md`, `LANDING_PAGE_PRODUCT_BRIEF.md`).
- **Database & Runtime:** Python `3.13.3`, Django `4.2.13`, `mysqlclient==2.3.2`. Local `.env` targets MySQL (`wea_local`); isolated tests run against in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`). `python manage.py check` passes with 0 issues; `makemigrations --check --dry-run` confirms `No changes detected` across all 183 migrations and 132 models.

## A.2 Agent Instructions & Documentation Verification
- **Instruction Files Present:** Only `AGENTS.md` (93 KB, 206 lines) exists at repo root (no `CLAUDE.md`, `GEMINI.md`, or `agent.md`).
- **Documentation Set:** 14 files in `docs/` + `FINAL_RELEASE_READINESS_REPORT.md`. Independently confirmed Phase 1's documentation findings:
  - Contradictory eras in `docs/ARCHITECTURE.md`, `docs/BUSINESS_LOGIC.md`, `docs/AUTHORIZATION.md`, `docs/API_REFERENCE.md`, `docs/DEPLOYMENT.md`, `docs/TESTING.md`, and `docs/notifications-deep-linking.md`.
  - Five internal WEA/PythonAnywhere files (`DATABASE_HANDLING.md`, `DEPLOYMENT_CHECKLIST.md`, `PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md`, `WEA_DATA_RESET_AND_REIMPORT_GUIDE.md`, `FINAL_RELEASE_READINESS_REPORT.md`) MUST be excluded from any commercial customer delivery.

## A.3 Verified Architecture
Independently confirmed via Python AST + Django ORM introspection:
- **13 Django apps, 132 models, 183 migrations, 708 non-admin routes (1,462 total), 269 registered permissions across 14 modules, 117 notification events across 12 modules, 174 templates, 16 JS modules, 41 management commands.**
- **Circular Coupling Confirmed:** `master_data` imports all 12 other apps; `accounts` imports 11; `sales` imports 11; `hr` imports 7 (including top-level `sales.models` in `hr/target_service.py:33` and `inventory.models` in `hr/services.py:29`).
- **Architecture Verdict Confirmed:** Maintaining a **single configurable modular monolith** with server-side **Module Entitlements (`EnabledModules`)** is unequivocally the safest, lowest-risk architecture. Splitting into independently installable Django apps would require dismantling circular FKs and migrations with zero commercial benefit.

## A.4 Verified P0 & P1 Findings — Corrections, Nuances & Additional Discoveries

Independent code inspection confirmed all 9 P0 and 9 P1 findings, **caught 4 inaccuracies/nuances in Phase 1**, and uncovered **5 critical additional issues** that must be included in Phase 2:

| Area | Phase 1 Claim | Independent Phase 2A Verification (Correction / New Discovery) |
|---|---|---|
| **Dead Settings Count (`P1-08`)** | Claimed *"18 of 20 settings flags in `SalesSettings`, `PurchaseSettings`, `LocationSettings`, `CompanyProfile` are unread."* | **INACCURATE COUNT:** Those 4 models define **75 fields total**: **39 actively used** and **36 truly dead/no-op at runtime** (`CompanyProfile`: 5 dead; `LocationSettings`: 12 dead; `SalesSettings`: 11 dead; `PurchaseSettings`: 8 dead). Full verified list in Part C (`P1-08`). |
| **Contact CASCADE Destruction (`P0-04`)** | Flagged `Visit.contact`, `Agreement.customer`, `PlannedVisitItem.contact`. | **CRITICAL NEW DISCOVERY:** `sales.CustomerAccount.customer` (`sales/models.py:12`) -> `CustomerTransaction` (`:55`) AND `treasury.VendorAccount.supplier` (`treasury/models.py:51`) -> `VendorTransaction` (`:95`) -> `VendorInstallment` (`:131`) **ALSO use `on_delete=CASCADE`!** Deleting a contact with opening balances/settlements (no orders/payments) silently wipes its entire financial subledger! |
| **Open Redirects & `user_reset_password` (`P0-06`)** | Flagged 8 raw redirects in `activities/views.py` and said `user_reset_password` lacked `@require_POST`. | **NEW DISCOVERY + NUANCE:** Found **5 additional protocol-relative open redirects** (`next_url.startswith('/')` allowing `//evil.com`) in `contacts/views.py:1909`, `inventory/views.py:1025`, `sales/views.py:2133`, `treasury/views.py:838`, `treasury/views.py:1642`. Nuance: `user_reset_password` (`accounts/views.py:768`) DOES guard with `if request.method == 'POST':` at `L781` (so it's not a GET mutation — the true vulnerability is missing `revoke_user_sessions` + `@require_POST` defense-in-depth). `logout_view` (`accounts/views.py:159`) IS a true GET-CSRF logout bug. |
| **Database Portability (`P1-04`)** | Suggested supporting PostgreSQL alongside MySQL/MariaDB in v1.0. | **REFINED RECOMMENDATION:** ORM/migrations have **0 MySQL-only SQL** (`0 .raw()`, `0 RunSQL`), **BUT** `config/settings.py:137`, `requirements.txt`, and `master_data/db_ops/{backup,safety,transfer}.py` are 100% hardcoded to MySQL + SQLite. **Scope v1.0 officially to MySQL 8.0+ & MariaDB 10.6+** (fixing `backup.py:109` `--set-gtid-purged=OFF` for MariaDB) and **defer PostgreSQL to v1.1**. |
| **Accounting Retired UI (`P1-03`)** | Noted `/finance/statements/` 302-redirects. | **VERIFIED SCOPE:** `templates/accounting/statements.html` was deleted (does NOT exist), while all 5 `FinancialReportingService` methods (`get_trial_balance`, `get_monthly_pnl`, `get_balance_sheet`, `get_cash_flow`, `get_subledger_reconciliation`) are 100% intact in `accounting/reporting_service.py`. |
| **FEFO Sales Mutation Sites (`P1-08`)** | Focused on `SalesOrderService._post_stock`. | **NEW DISCOVERY:** `SalesOrder` mutates `qty_on_hand` in **4** places (`_post_stock`, `_reverse_stock`, net-delta edit `sales/services.py:1118-1145`, and legacy dispatch/cancel `L1824, 1989`). Furthermore, `InventoryMemoItem` ALREADY has `batch_number` & `expiry_date` columns, enabling **zero-schema-change** exact lot slicing without affecting WAC! |
| **Sidebar Module Gate Bypass (`P1-02`)** | Proposed gating `can_user_access_module()`. | **NEW DISCOVERY:** `templates/layouts/base.html` has 5 nav links (`L452, 575, 687, 798, 808`) using `or request.user|has_permission:...` that bypass `can_access_module()`. `is_module_enabled()` MUST be enforced at the top of **BOTH** `can_user_access_module()` AND `has_perm_or_admin()` **before** the `is_superuser` short-circuit! |
| **Partial Unique Constraints (`P0-09`)** | Flagged 3 constraints in `activities/models.py`. | **CONFIRMED COMPLETE:** Full 13-app sweep verified ONLY those 3 partial `UniqueConstraint`s exist. `unique_open_visit_per_owner` IS locked on `User` in `activities/services.py:716,1173`, whereas `unique_template_question_system_key` (`activities/models.py:384`) has **NO `select_for_update()`** in `activities/views.py:5433-5443`! |

## A.5 Verified Baseline: Exact Root Causes of All 18 Existing Test Regressions

Full isolated SQLite suite baseline: **1,225 Django tests (1,207 passed, 4 failed, 14 errors)** + **15 Node.js JS tests (15 passed)**. Independent root-cause analysis classified all 18 regressions into **3 Real Production Defects** and **3 Stale Tests**:

| # | Test(s) | Count | Classification | Exact Verified Root Cause & Required Fix |
|---|---|---:|---|---|
| 1 | `treasury.tests.VaultBalanceExceedingPaymentTestCase.*` (`treasury/tests.py:1038`) | **13 Errors** | **REAL APP BUG** (Migration Duplication) | `accounts/migrations/0005` & `0011` seed all 269 permissions under each module's `ContentType` (`hr.employee`, `contacts.contact`, `accounting.account`). Then `accounts/migrations/0025`, `0026`, `0027` call `Permission.objects.update_or_create(codename=..., content_type=role_ct)` creating **8 duplicate `auth_permission` rows** (`hr:employees/delete`, `contacts:contacts/add_address`, `accounting:expenses/edit`, `accounting:expenses/delete`, `hr:attendance/view_gps_details`, `hr:attendance/delete`, `hr:attendance/run_absence_detection`, `hr:leaves/export`). **Fix:** Update `0025`–`0027` to look up `Permission.objects.filter(codename=...).order_by('id').first()` (matching `0028`) AND add `accounts/migrations/0029_deduplicate_erp_permissions.py` to merge M2M links and remove duplicates on existing DBs! |
| 2 | `reports.tests.test_visit_analytics_phase2.Phase2VisitAnalyticsAndSettingsTests.test_security_tampered_and_malformed_query_params` (`L404`) | **1 Error** | **REAL APP BUG** (Production HTTP 500!) | `templates/settings/report_groups_settings.html:49-50, 71-72, 112-113, 167-170` has Django template tags split across lines (`{%\n endif %}`), causing `TemplateSyntaxError` on `GET /home/settings/report-groups/`! **Fix:** Join the split `{{ ... }}` and `{% ... %}` tags onto single lines. |
| 3 | `hr.tests_improvements.HRImprovementsTests.test_employees_list_defaults_to_active_and_respects_all_and_specific_status` (`hr/tests_improvements.py:92`) | **1 Failure** | **REAL APP BUG** (Filter Regression) | `hr/views.py:107` calls `parse_multi_str(request.GET, 'status')` whose default `exclude_values=('all', '')` (`master_data/filter_utils.py:9`) strips `'all'`, causing `/hr/employees/?status=all` to silently fall back to `['active']`! **Fix:** Call `parse_multi_str(request.GET, 'status', exclude_values=('',))`. |
| 4 | `activities.tests.VisitsScopeGbsTests.test_02_contact_and_address_brick_relationships` (`activities/tests.py:5128`) | **1 Failure** | **Stale Test** | Still posts legacy `'customer_category': 'A'` (replaced by `HH..LL` in `contacts/constants.py:10-14` & `contacts.0016`). **Fix:** Update test payload to `'HL'`. |
| 5 | `master_data.tests_contact_classifications.ContactClassificationsStandardizationTests.test_contact_create_edit_and_admin_enforce_validation` (`L224,238,262`) | **1 Failure** | **Stale Test** | Same root cause: posts legacy `'customer_category': 'A'`. **Fix:** Update test payloads to `'HL'`. |
| 6 | `activities.tests_plan_editing_and_copy.PlanEditingAndCopyTests.test_multiselect_and_smart_search_filters_on_edit_and_copy_pages` (`L795`) | **1 Failure** | **Stale Test** | Asserts retired `'account_type_multiselect.js'` (replaced by `choice_multiselect.js` in `base.html:1581`). **Fix:** Assert `'choice_multiselect.js'` (and `data-alias-account-type="1"`). |

---

# Part B — Target Product Architecture

## B.1 Recommended Reusable Architecture: Configurable Modular Monolith
- **One Core Codebase -> Independent Single-Company Installations.**
- Every installation runs all 13 Django apps in `INSTALLED_APPS` (preserving unified migrations and zero circular-import surgery), while **commercial packaging** is enforced cleanly through a server-side **Module Entitlement Layer** (`EnabledModules`) + **DB-backed Company Configuration** + **Data-Driven Industry Presets**.
- **Repository Separation Strategy (Answer to P0-01 Critical Question):**
  - *Option A (Single repo with WEA legacy layer):* Keeps 7,668L of WEA scripts and Git history containing `__حسابات WEA 2027_.xlsx` and 86 media files inside the product repo -> **REJECTED** (unacceptable Option B privacy leak risk).
  - *Option B (Separate clean Commercial Product repo + retain existing WEA repo independently):* **RECOMMENDED.** Create a clean, squashed-history commercial product repository (e.g., `erp-core-product`) after Stage 1–2 cleanup, completely free of WEA history, spreadsheets, media, and `wea_data/`. Keep the existing `WEA` repo intact for WEA's current production operations; once the clean product reaches v1.0, WEA can optionally migrate onto it as a standard customer instance (preserving its live MySQL DB via additive migrations).

## B.2 Company Configuration & White-Labeling Design
Extend `master_data.CompanyProfile` (singleton `pk=1`, cached per-request via `SettingsService.get_company_profile()`) as the **single source of truth** for company identity:
- **Identity:** `company_name`, `short_name`, `tagline`, `logo`, `favicon`, `commercial_registry`, `tax_id`, `phone`, `address`, `email`, `export_prefix`, `login_domain_suffix` (optional).
- **Theme Tokens:** `primary_color` (hex validated, default `#0d9488` / `#27bebe` preserved for existing DBs), injected as CSS custom properties (`--brand-50` .. `--brand-900`, `--brand-primary`) in `base.html`, `login.html`, `admin/base_site.html`, and print templates.
- **Locale & Currency:** `currency` (`EGP`), `currency_symbol` (`ج.م`), `country_code` (`EG`), `phone_country_code` (`+20`), `week_start_day` (`5` = Saturday default), `default_timezone` (`Africa/Cairo` fallback to `settings.TIME_ZONE`).
- **Centralized Formatting:** Add `master_data/formatting.py::format_money(amount, include_symbol=True)` + template filter `{{ amount|money }}` and `{{ company.currency_symbol }}` — strictly presentation-only; all DB columns and math stay pure `Decimal(0.01)`.

## B.3 Server-Side Module Entitlement Design (`EnabledModules`)
Create `master_data/module_registry.py` + `master_data.ModuleEntitlement` (singleton or env/signed-manifest-backed) defining **12 canonical module keys**:

| Module Key | Status | Auto-Required Dependencies | Optional Integrations (Guarded via `is_module_enabled()`) |
|---|---|---|---|
| `core` (`accounts`, `master_data`, `notifications` in-app) | **Mandatory** | None | — |
| `contacts` | Optional (Required by Commercial/Field) | `core` | Tabs for `activities`, `sales`, `purchases`, `treasury` |
| `activities` | Optional | `core`, `contacts` | `catalog` (detailing), `reports` (field) |
| `catalog` | Optional | `core` | `inventory` (stock widget on product detail) |
| `inventory` | Optional | `core`, `catalog` | `accounting` (manual memo GL) |
| `treasury` | Optional | `core` | `contacts`/`purchases` (vendor payments), `accounting` (GL) |
| `sales` | Optional | `core`, `contacts`, `catalog`, `inventory`, `treasury` | `accounting` (GL), `activities` (approvals) |
| `purchases` | Optional | `core`, `contacts`, `catalog`, `inventory`, `treasury` | `accounting` (GL), `activities` (approvals) |
| `accounting` | Optional | `core`, `treasury` | 8 dashboard sources auto-filter by enabled modules; GL bridge checks `is_module_enabled('accounting')` |
| `hr` | Optional | `core` (+ `treasury` for vault payouts) | `sales` (`target_service.py`), `inventory` (`services.py` offboarding), `accounting` (payroll/advance GL) |
| `reports` | Optional | `core` + ≥1 of (`activities`, `sales`, `inventory`, `purchases`, `hr`) | Dynamically filters `ReportDefinition` & `section_registry` |
| `push_notifications` | Optional | `core` | Firebase FCM HTTP v1 + `process_push_queue` |

**6 Enforcement Choke Points (Defense-in-Depth):**
1. **Middleware (`master_data/middleware.py::ModuleEntitlementMiddleware`):** Maps URL prefixes (`/sales/`, `/purchases/`, `/inventory/`, `/treasury/`, `/finance/`, `/hr/`, `/visits/`, `/planned-visits/`, `/agreements/`, `/agenda/`, `/reports/`, `/performance/`, `/catalog/`, `/contacts/`) -> returns HTTP 404 (or clean "Module Not Activated" 403/404 page) when disabled.
2. **Permission Core (`accounts/permissions.py`):** Enforce `is_module_enabled(module)` at the top of **BOTH** `can_user_access_module()` AND `has_perm_or_admin()` **before** `is_superuser` short-circuiting. This automatically gates sidebar links (including the 5 `or has_permission` links), Contact 360° tabs, and `@require_permission` views.
3. **Home Dashboard (`master_data/views.py::home_view`):** Skip KPI queries & sunbursts for disabled modules.
4. **Role Settings & Notifications (`accounts/views.py`, `notifications/services.py`):** Hide permissions and notification rules belonging to disabled modules; `NotificationService.emit()` no-ops for disabled modules.
5. **Cross-App Service Hooks:** Guard `hr/target_service.py:187` (`is_module_enabled('sales')`), `hr/services.py:327-337` (`is_module_enabled('treasury')`/`('inventory')`), `contacts/timeline_service.py:154` (`ContactActivity.activity_type`), `reports/engine.py:135` (`enabled_sections`), and `accounting/erp_integration.py` (`is_module_enabled('accounting')`).
6. **Django Admin:** Conditionally unregister or hide disabled-module models from non-developer admin views (or display a read-only disabled notice).

## B.4 Data-Driven Industry Presets
Implemented strictly as JSON/Python seed profiles consumed by `python manage.py bootstrap_company --preset=<key>` (zero hardcoded vertical `if` statements in operational views!):
- **`general_wholesale` (Default):** Generic B2B account types (`تاجر جملة`, `موزع`, `تاجر تجزئة`, `شركة`, `عميل مباشر`), generic business sectors, `مندوب مبيعات` role label, `enable_pharma_fields=False`, `is_batch_mandatory=False`, generic Sales Visit template.
- **`pharma_distribution`:** Medical specialties (21), healthcare account types (8: `Clinic`, `Pharmacy`, `Polyclinic`, `Hospital`, `Drug Store`, etc.), `مندوب دعاية طبية` role label, `enable_pharma_fields=True`, `is_batch_mandatory=True`, `is_expiry_mandatory=True`, Medical Detailing Visit template, `duplicate_visit_account_types=['Clinic', 'Polyclinic']`.
- **`b2b_services`:** Corporate client types (`شركة`, `مؤسسة`, `هيئة`, `فرع`), service-visit template, `enable_pharma_fields=False`.
- **`retail_trading`:** Retail/showroom account types, multi-branch warehouse defaults, `enable_pharma_fields=False`.

## B.5 Storage, Financial, Deployment & Source Delivery Architecture
- **Storage Architecture (`P1-04`):** Pluggable `MEDIA_STORAGE_MODE` supporting:
  1. `r2` / `s3` (Cloudflare R2, AWS S3, MinIO via `boto3` S3v4 + presigned URLs).
  2. `local_protected` (production-safe mounted disk/Docker volume outside `STATIC_ROOT`; public `branding/` & `products/thumbnails/` served via Nginx/WhiteNoise, ALL private files served exclusively via authenticated Django RBAC/DataScope views using `FileResponse` / Nginx `X-Accel-Redirect`!).
  3. `local_dev` (local development).
- **Financial Configuration Architecture:** `AccountingSettings` exposes all 20 GL account FKs + new `owner_drawings_account` (`3400`) + optional `grni_clearing_account` (`2150`) + nullable `cutover_date` in `/settings/accounting/`. `DocumentSequence` table provides locked, configurable numbering prefixes (`SO-`, `PO-`, `JE-`, etc.) per company.
- **Deployment Architecture:** Official v1.0 target = **Docker Compose** (`app` Gunicorn + `db` MySQL 8.0 / MariaDB 10.6+ + `redis` Cache + `nginx` TLS/static + `cron` sidecar running `process_push_queue`, `finalize_meeting_attendance`, `hr_detect_absences`, `db_backup`) OR standard **Ubuntu 22.04/24.04 VPS (systemd + Gunicorn + Nginx)**. PythonAnywhere remains supported as an optional legacy host.
- **Source Delivery Architecture:**
  - **Option A (Deployed-Only):** Vendor-hosted VPS (preferred for strongest IP protection + customer DB backup access) OR private container image with offline Ed25519-signed `license.json` binding `company_id`, `allowed_domain`, `enabled_modules` (no SaaS phone-home). *Explicitly note:* Compiled Python (Nuitka/Cython) only deters casual inspection on customer-root servers; contractual IP protection is mandatory.
  - **Option B (With Source Code):** Exported exclusively via automated `scripts/build_customer_release.py` from the clean product repo (squashed archive, zero WEA history/media/spreadsheets/internal docs, passing automated leak scanner + full test suite + legal review required for license terms).

---

# Part C — Detailed Implementation Plan (All 9 P0 + All 9 P1 Items)

> **Execution Prerequisite (Stage 1A — Before P0 Feature Edits):** Fix the **3 real production defects + 3 stale tests** causing the 18 baseline test failures (`accounts/migrations/0025`–`0027` + new `0029_deduplicate_erp_permissions.py`, `templates/settings/report_groups_settings.html:49-170`, `hr/views.py:107`, and the 3 stale test assertions) so the isolated suite starts at **1,225 / 1,225 PASSING (100% green)**!

---

## P0 Items (Critical — Mandatory Before Any Commercial Sale)

### `P0-01` — Remove WEA-Specific Data & Company Privacy Risks
- **Exact Problem & Verified Root Cause:** Tracked `__حسابات WEA 2027_.xlsx` (387 KB) + 86 `media/*` files in Git; WEA legal PII hardcoded in `master_data/models.py:48-54`, `migrations/0001_initial.py:21-26`, and 3 print templates (`templates/{purchases,sales}/*_print.html:32-35`); 7,668L of WEA migration code in `master_data/wea_data/` & `wea_integration_service.py`; `FROZEN_CONTACT_SERIALS=(6489,)` (`contacts/services.py:17`); auto-`'WEA'` category (`catalog/views.py:130`); `@wea.com` login suffix (`accounts/views.py:106`); `historical_archive@wea.com` (`accounts/services.py:269`); real branch address/GPS in `hr_bootstrap_employees.py:200-233,349`; legacy `@mandoby-app.iam.gserviceaccount.com` (`master_data/models.py:544`).
- **Recommended Architecture:** Separate clean Commercial Product repo (`Option B`) exported via `scripts/build_customer_release.py` (never rewrite WEA's working repo history directly!).
- **Exact Affected Files:** `master_data/models.py`, `templates/purchases/purchase_order_print.html`, `templates/purchases/purchase_return_order_print.html`, `templates/sales/sales_return_order_print.html`, `contacts/services.py`, `catalog/views.py:130`, `accounts/views.py:106`, `accounts/services.py:269`, `hr/management/commands/hr_bootstrap_employees.py`, `master_data/wea_data/*`, `master_data/wea_integration_service.py`, `master_data/management/commands/{wea_*,integrate_wea_data,reconstruct_wea_financials}.py`.
- **Required Code Changes & Migrations:**
  1. Change `CompanyProfile` field defaults to neutral blanks (`default=""`, `company_name` default `"اسم الشركة"`). Create standard `AlterField` migration (does NOT modify existing DB rows in WEA!).
  2. Remove hardcoded WEA `|default:` fallbacks from the 3 print templates; read strictly from `company.*`.
  3. Remove `FROZEN_CONTACT_SERIALS = (6489,)` from `contacts/services.py`; replace `'WEA'` auto-category in `catalog/views.py:130` with `'عام'` / `'GENERAL'`; replace `@wea.com` in `accounts/views.py:106` with optional `CompanyProfile.login_domain_suffix`; replace `historical_archive@wea.com` with `archive@system.local`; strip real branch address/coords from `hr_bootstrap_employees.py`.
  4. In the new clean commercial product repo, exclude `master_data/wea_data/`, `wea_integration_service.py`, the 5 WEA commands, `__حسابات WEA 2027_.xlsx`, all `media/*`, and internal release docs.
- **Migration Safety & WEA Compatibility:** `AlterField(default=...)` changes schema defaults only and preserves 100% of existing WEA DB rows. Do NOT edit `master_data/migrations/0001_initial.py` in the live WEA repo; only neutralize defaults in a clean product squash or new migration (and scrub in the clean product repo).
- **Tests & Acceptance Criteria:** Automated leak-scanner test (`tests_clean_release.py`) asserts 0 matches for WEA legal identifiers, `.xlsx`, or `media/` in Git index; fresh DB `CompanyProfile.get_settings()` contains neutral placeholders.
- **Risks & Rollback:** Risk of breaking WEA internal scripts if deleted in WEA's repo -> mitigated by keeping WEA repo untouched and extracting clean product repo. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-02` — Clean-Slate Production Migrations (`accounts.0005` & `0011`)
- **Exact Problem & Verified Root Cause:** `accounts/migrations/0005_seed_erp_permissions.py:6` and `0011_seed_phase2_permissions.py:6` call `call_command('setup_permissions', no_audit=True)`, which raises `CommandError("SAFETY BLOCK")` in `setup_permissions.py:55-63` whenever `DJANGO_ENV == 'production'`. Full 13-app sweep confirmed no other migration calls `call_command`.
- **Recommended Architecture:** Replace direct `setup_permissions` invocation inside historical migrations `0005` and `0011` with safe, non-destructive `sync_registered_permissions()` + initial-only role seeding **only when `Role.objects.count() == 0`**, while keeping CLI `manage.py setup_permissions` strictly blocked on populated production databases!
- **Exact Affected Files:** `accounts/migrations/0005_seed_erp_permissions.py`, `accounts/migrations/0011_seed_phase2_permissions.py`, `accounts/management/commands/setup_permissions.py`.
- **Required Code Changes:**
  1. In `setup_permissions.py`, add an internal non-CLI flag or helper `seed_initial_roles_if_empty()` that runs ONLY when `Role.objects.count() == 0` (empty DB), and never touches existing roles/scopes. Keep the `DJANGO_ENV == 'production'` hard block intact for CLI `setup_permissions` whenever `Role.objects.exists()`.
  2. Update `0005` and `0011` `RunPython` functions to call `sync_registered_permissions()` + `seed_initial_roles_if_empty()`.
- **Migration Safety & WEA Compatibility:** Already-applied migrations `0005` and `0011` are skipped by Django on existing WEA DBs (100% backward compatible); new empty production DBs migrate cleanly without crashing.
- **Tests & Acceptance Criteria:** Automated test (`override_settings(IS_PRODUCTION=True, DJANGO_ENV='production')`) runs `migrate` from zero on an isolated DB and succeeds with 269 permissions + 5 roles; calling `setup_permissions` on a populated production DB still raises `CommandError`.
- **Risks & Rollback:** Minimal; revert 3 files if needed. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-03` — Expense Approval Security & Permission Tightening
- **Exact Problem & Verified Root Cause:** `accounting/views.py:457` (`expense_edit`) allows `accounting:expenses/create`; `accounting/views.py:609` (`expense_delete`) allows `accounting:expenses/reverse`; `ExpenseService.update_expense()` (`accounting/services.py:345-708`) never checks `AccountingSettings.require_expense_approval_above`; mobile cards in `templates/accounting/expenses_list.html:246-256` omit `manageable_ids` and use wrong perm flags.
- **Exact Affected Files:** `accounting/views.py`, `accounting/services.py`, `templates/accounting/expenses_list.html`, `accounting/tests_*.py`.
- **Required Code Changes (Zero Migrations):**
  1. `accounting/views.py:457`: Enforce `@require_permission('accounting:expenses/edit')` (or allow `expenses/create` ONLY if `voucher.status in ('draft', 'pending_approval') and voucher.created_by_id == request.user.id`).
  2. `accounting/views.py:609`: Enforce strictly `@require_permission('accounting:expenses/delete')`.
  3. `accounting/services.py` (`ExpenseService.update_expense`): After validating `voucher.amount`, fetch `threshold = AccountingPostingService.get_settings().require_expense_approval_above or Decimal('0.00')` and `can_approve = has_perm_or_admin(user, 'accounting:expenses/approve') and can_user_access_object(user, voucher, 'approve')`. If `threshold > 0 and voucher.amount > threshold and not can_approve`: raise `ValidationError` if `was_posted` (cannot escalate a posted voucher past threshold without approval permission), or set `voucher.status = 'pending_approval'` if `draft`.
  4. Align mobile cards in `templates/accounting/expenses_list.html:246-256` with desktop `manageable_ids`, `can_edit`, `can_delete`, and Cancel button.
- **Tests & Acceptance Criteria:** Regression tests verify: `create`-only user gets 403 editing posted voucher; `edit`-only user cannot raise a posted voucher above `require_expense_approval_above`; `reverse`-only user gets 403 on `expense_delete`; approver can edit above threshold cleanly.
- **Risks & Rollback:** Zero schema risk; fully reversible via Git revert. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-04` — Contact Deletion & Historical/Financial Data Integrity
- **Exact Problem & Verified Root Cause:** `activities.Visit.contact` (`activities/models.py:678`), `activities.Agreement.customer` (`:33`), `activities.PlannedVisitItem.contact` (`:1188`), **`sales.CustomerAccount.customer` (`sales/models.py:12`)**, and **`treasury.VendorAccount.supplier` (`treasury/models.py:51`)** all use `on_delete=models.CASCADE`. `contact_delete` (`contacts/views.py:1758-1790`) assumes `ProtectedError` protects them, silently wiping visits, agreements, and financial ledgers!
- **Exact Affected Files:** `activities/models.py`, `sales/models.py`, `treasury/models.py`, new migrations in `activities`, `sales`, `treasury`, `contacts/views.py`, `templates/contacts/contact_detail.html` / `contacts_list.html`.
- **Required Code Changes & Migrations:**
  1. Change `on_delete=models.PROTECT` on `Visit.contact`, `Agreement.customer`, `PlannedVisitItem.contact`, `CustomerAccount.customer` (and `CustomerTransaction.account`), `VendorAccount.supplier` (and `VendorTransaction.account`, `VendorInstallment.transaction`).
  2. In `contacts/views.py::contact_delete`: Before calling `contact.delete()`, explicitly check for any related `Visit`, `Agreement`, `PlannedVisitItem`, `SalesOrder`, `SalesReturnOrder`, `Collection`, `PurchaseOrder`, `PurchaseReturnOrder`, `VendorPayment`, `ExpenseVoucher`, `VendorBill`, or non-empty `CustomerTransaction`/`VendorTransaction`. If any exist, block deletion with a clear Arabic message listing blocking modules and guiding the user to **تعطيل جهة الاتصال (`status='inactive'`)** instead! If the contact only has an empty zero-balance `CustomerAccount`/`VendorAccount` with 0 transactions (auto-created by `Contact.save()`), delete the empty shell account inside `@transaction.atomic` before deleting the contact so brand-new mistaken contacts remain deletable!
- **Migration Safety & WEA Compatibility:** `on_delete` is a Django ORM-level behavior (no destructive SQL DDL on MySQL); 100% safe on existing WEA DBs.
- **Tests & Acceptance Criteria:** Deleting a contact with any Visit, Agreement, PlannedVisitItem, or opening-balance CustomerTransaction/VendorTransaction fails cleanly with HTTP 302/400 error message and preserves all records; deleting a freshly created contact with zero history/transactions still succeeds.
- **Risks & Rollback:** Ensure empty auto-created `CustomerAccount`/`VendorAccount` rows don't accidentally block deleting unused contacts -> handled explicitly in step 2. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-05` — Vault Reversal Explicit Allowlist
- **Exact Problem & Verified Root Cause:** `TreasuryService.reverse_vault_transaction` (`treasury/services.py:1484-1522`) uses an incomplete blocklist that misses `expense_voucher_edit`, `vendor_payment_adjustment`, `vendor_payment_transfer_out`, `vendor_payment_transfer_in`, `collection_adjustment`, and `opening_balance`.
- **Exact Affected Files:** `treasury/services.py`, `treasury/views.py`, `templates/treasury/vault_transactions_list.html`, `treasury/tests*.py`.
- **Required Code Changes (Zero Migrations):**
  1. Define `MANUALLY_REVERSIBLE_VAULT_TX_TYPES = frozenset({'deposit', 'withdrawal', 'manual_entry', 'vault_zero_balance'})` in `treasury/services.py`.
  2. In `reverse_vault_transaction()`, reject ANY `tx.reference_type not in MANUALLY_REVERSIBLE_VAULT_TX_TYPES` with a clear Arabic `ValidationError` instructing the user to reverse/edit from the parent module (Collection, Vendor Payment, Expense, Payroll, Advance).
  3. Use the same constant in `vault_transactions_list` template context to hide the manual Reverse button on non-allowlisted rows.
- **Tests & Acceptance Criteria:** Parametrized test verifies all 26 non-allowlisted `reference_type`s raise `ValidationError`, while `deposit`, `withdrawal`, `manual_entry`, and `vault_zero_balance` reverse cleanly with GL parity. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-06` — Security Defect Bundle
- **Exact Affected Files & Required Fixes (Zero Migrations):**
  1. **Shared Safe Redirect Helper:** Add `master_data/url_utils.py::safe_redirect_url(request, candidate, fallback_url_name)` using `django.utils.http.url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()}, require_https=request.is_secure())` AND rejecting `//`-prefixed protocol-relative URLs. Apply to all 8+ plan views in `activities/views.py` (`L1646-2187, 4071, 4107, 4196, 4398, 4429, 4687`) AND the 5 protocol-relative `startswith('/')` views (`contacts/views.py:1909`, `inventory/views.py:1025`, `sales/views.py:2133`, `treasury/views.py:838, 1642`).
  2. **Block Editing `'started'` Visits:** `activities/views.py:3578` -> change POST guard to `if visit.status in ('started', 'finished', 'cancelled'):` matching GET (`L3737`).
  3. **POST-Only Logout:** Add `@require_POST` on `accounts/views.py:159` (`logout_view`) and update logout buttons in `templates/layouts/base.html` to `<form method="post">{% csrf_token %}`.
  4. **Password Reset Session Revocation:** Add `@require_POST` to `accounts/views.py:768` (`user_reset_password`) and call `revoke_user_sessions(target_user)` inside the reset handler so compromised sessions terminate immediately.
  5. **Allowlist Role Scope Values & Fix `is_active` Boolean:** Validate `view_scope_{m}` / `manage_scope_{m}` against `{'own', 'brick', 'area', 'all'}` inside `@transaction.atomic` in `accounts/views.py:1148, 1333`; fix `accounts/views.py:424` to `request.POST.get('is_active') in ('on', 'true', '1', 'True')`.
  6. **Gate Audit Log Search & Clamp Contact API Limit:** In `master_data/list_search_api.py:298`, require `is_super_admin(request.user)` for `module == 'audit_logs'`; in `contacts/views.py:3062-3071`, safely parse `limit` with `try/except ValueError` clamped to `1..200`.
  7. **Scope `owner_id` in Duplicate Check:** In `activities/views.py:3120-3124`, verify `owner_id` belongs to `get_visible_assignees_queryset(request.user)` before running `check_duplicate_visit`.
  8. **Scope `areas` in `user_edit`:** Replace `Area.objects.all()` (`accounts/views.py:604`) with `ScopeResolutionService.get_scoped_choices(request.user, 'areas', 'accounts', 'manage')`.
- **Tests & Acceptance Criteria:** Dedicated `accounts/tests_security_p0.py` tests every single item (external/protocol-relative redirect rejected, GET `/logout/` -> 405, password reset invalidates active session cookie, POST `/visits/<started>/edit/` rejected, `?limit=abc`/`?limit=99999` safe, non-superadmin `audit_logs` search -> 403). | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-07` — Financial & Accounting Integrity Fixes (7 Sub-Items)
- **Exact Affected Files & Required Code Changes:**
  1. **EOS GL Imbalance (`hr/payroll_service.py:3025-3160`):** Compute `payroll_only_adv_recovered = _q2(eos.advance_recovery - vault_adv_recovered)` after iterating advances; debit `6100` (`salaries_expense_account`) for `_q2(gross_ent - payroll_only_adv_recovered)` (matching `PayrollService` at `L2279-2280`). Add `can_user_access_object` guard.
  2. **Opening Balance Advance Filter (`accounting/management/commands/accounting_init_opening_balances.py:234`):** Add `payout_mode='vault_disbursement'` to `EmployeeAdvance.objects.filter(...)` so GL `1400` matches `FinancialReportingService.get_subledger_reconciliation()`.
  3. **Vendor Installment Concurrency (`treasury/services.py:679, 702`):** Add `.select_for_update()` to both `order_installments` and `open_installments` queries inside `record_vendor_payment` (matching `update_vendor_payment` at `L1152`).
  4. **Backdated Sales Ledger Dates (`sales/services.py:1387, 3201`):** Stamp `CustomerTransaction.transaction_date = order.order_date` (fallback `timezone.localdate()`) instead of UTC `now_dt.date()` so subledger dates match GL `JournalEntry.entry_date`.
  5. **Purchase AJAX Multi-Step Atomicity & Transition Bug (`purchases/views.py:826-845`):** Wrap `purchase_order_update_status` in `@transaction.atomic` and skip `stock_order` if `approve_order` already transitioned the PO to `'settled'` (checking `order.stock_posted` / `order.financial_posted` flags instead of blindly chaining legacy steps!).
  6. **Order-Level Discount vs. Tax (`sales/models.py:445-512`, `purchases/models.py:125-150, 470-498`):** Add opt-in boolean `SalesSettings.apply_tax_after_order_discount` & `PurchaseSettings.apply_tax_after_order_discount` (default `True` on new installs via `bootstrap_company`, `False` on existing WEA DB so historical orders are NEVER silently recalculated!). When `True`, prorate `custom_discount_amount` across taxable lines before calculating `tax_amount` on new/edited orders only.
  7. **GRNI (Goods Received Not Invoiced) Policy (`purchases/services.py:926-1055`, `accounting/erp_integration.py`):** Compare 2 clean options:
     - *Option 1 (Recommended for v1.0):* Add optional `AccountingSettings.grni_clearing_account` (`2150 بضاعة مستلمة غير مفوترة`, Liability). When `auto_post_operational_entries=True` and PO posts stock (`_post_stock`) before invoice (`_post_financials`), post `DR 1300 Inventory / CR 2150 GRNI`; then on `_post_financials`, post `DR 2150 GRNI + DR 2220 Tax / CR 2100 AP` (clearing variance to `5300`). When both stock & financial post simultaneously (auto-approved PO), post direct `DR 1300 + DR 2220 / CR 2100` as today.
     - *Option 2 (Simpler Fallback):* When `auto_post_operational_entries=True`, require simultaneous stock+invoice posting unless GRNI is configured.
     - *Note:* Document tax-after-discount and GRNI accounting treatment for final sign-off by the company's external CPA/accountant.
- **Migrations:** Additive nullable FK `AccountingSettings.grni_clearing_account` + 2 boolean fields on `SalesSettings`/`PurchaseSettings` (default `False` for zero historical mutation).
- **Tests & Acceptance Criteria:** Full GL reconciliation test proves 0.00 variance across all 6 subledgers (AR, AP, Inventory, Vaults, Advances, Salaries Payable) including `payroll_only` EOS, concurrent vendor payments, backdated SOs, picked-then-invoiced POs, and discounted taxed invoices. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-08` — Notification Deduplication & Push Queue Retention
- **Exact Problem & Verified Root Cause:** `notifications/hooks.py:165-171` omits `:log{log_entry.pk}` on all repeatable audit actions except `VISIT_PLAN_APPROVED/DISAPPROVED`, dropping 2nd+ edits/approvals for 90 days; `prune_old_notifications` (`notifications/services.py:751-754`) never prunes `PushDeliveryAttempt`.
- **Exact Affected Files:** `notifications/hooks.py`, `notifications/services.py`, `notifications/management/commands/prune_old_notifications.py`, `notifications/tests.py`.
- **Required Code Changes (Zero Migrations):**
  1. In `notifications/hooks.py:165-171`, include `:log{log_entry.pk}` in `dedupe_key` for every `SecurityAuditLog`-driven event (each committed mutation has a unique `log_entry.pk`, so retries of the SAME `log_entry` still deduplicate cleanly while legitimate 2nd/3rd edits emit distinct notifications!).
  2. In `prune_old_notifications`, delete `PushDeliveryAttempt` rows in terminal statuses (`sent`, `failed_permanent`, `invalid_token`, `dead_letter`, `skipped`) older than `--days` (default 90).
  3. Add a lightweight `NotificationQueueHealth` check in `db_deploy_check` & Settings Dashboard warning if `PushDeliveryAttempt(status='pending')` is older than 15 minutes when `ENABLE_PUSH_NOTIFICATIONS=True`.
- **Tests & Acceptance Criteria:** Editing a `SalesOrder` twice produces 2 `Notification` rows; re-running `dispatch_from_audit_log` on the same `log_entry` produces 0 duplicates; `prune_old_notifications` cleans aged `PushDeliveryAttempt` rows. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-09` — MySQL-Safe Concurrency & Configurable `DocumentSequence`
- **Exact Problem & Verified Root Cause:** MySQL silently drops all 3 partial `UniqueConstraint`s in `activities/models.py:384,624,823`; `VisitTemplateQuestion` lacks `select_for_update()` at `activities/views.py:5433-5443`; `Contact.save`, `Visit.save`, `Agreement.save`, `VisitPlan.save` use unlocked `Max('serial_num') + 1`; `_next_entry_number`/`_next_doc_number` lock only the last row (gap-lock race).
- **Recommended Architecture:**
  1. **MySQL-Compatible Open-Visit Invariant:** Add nullable integer column `Visit.active_open_owner_id = models.BigIntegerField(null=True, blank=True, unique=True, db_index=True)` (standard MySQL `UNIQUE` index allows unlimited `NULL`s and enforces at most ONE non-NULL `owner_id`!). Set `active_open_owner_id = owner_id` when `status == 'started' and ended_at is None`, else `None` inside `Visit.save()`. Apply the same nullable unique sentinel pattern to `VisitTemplateQuestion` (`unique_together` on `(template, active_system_key)` where `active_system_key` is `NULL` when blank) and `VisitPlanEditRequest` (`pending_plan_id` unique nullable)! Backfill via reversible `RunPython` migration.
  2. **Centralized `master_data.DocumentSequence` Model:** Columns: `doc_type` (unique, e.g., `'sales_order'`, `'purchase_order'`, `'journal_entry'`, `'contact'`, `'visit'`, `'agreement'`), `prefix` (configurable per company, e.g. `'SO-'`, `'JE-'`), `include_year` (bool), `padding` (int, default 5), `next_number` (BigInteger), `last_reset_year` (int, nullable). Service `DocumentSequenceService.next_number(doc_type, for_date=None)` locks the single `DocumentSequence` row with `select_for_update()` inside `@transaction.atomic` (or short sub-transaction), increments atomically, and returns `(serial_int, formatted_code)` — zero gap-lock races, 100% MySQL-safe, and gives customers configurable document prefixes!
- **Exact Affected Files:** `master_data/models.py`, `master_data/sequence_service.py` (new), `activities/models.py`, `activities/views.py:5433`, `contacts/models.py`, `accounting/posting_service.py`, `accounting/services.py`, `sales/models.py`, `purchases/models.py`, `treasury/models.py`, additive migrations.
- **Migration Safety & WEA Compatibility:** Data migration initializes every `DocumentSequence.next_number = Max(existing_serial) + 1` so existing WEA numbering continues seamlessly without collisions.
- **Tests & Acceptance Criteria:** MySQL/SQLite `IntegrityError` raised if two open visits are inserted for the same owner even via raw `.update()`; concurrent `DocumentSequenceService.next_number()` calls return strictly unique monotonic numbers; `VisitTemplateQuestion` creation locks `template` via `select_for_update()`. | **Priority:** P0 | **Deps:** Stage 1A.

---

## P1 Items (Required for Commercial Release v1.0)

### `P1-01` — Complete White-Labeling, Branding, Dynamic Currency & CSS Theme Tokens
- **Problem & Root Cause:** `base.html`, `login.html`, `admin/base_site.html`, and `config/urls.py:27-29` ignore `CompanyProfile` and hardcode `WEA Pharma`; `company.currency` is used in 0/170 templates while `ج.م` appears 904 times (154 files) and `#27bebe` appears 1,150 times (106 files).
- **Exact Affected Files:** `master_data/models.py` (`CompanyProfile`), `master_data/context_processors.py`, `master_data/formatting.py` (new), `master_data/templatetags/erp_tags.py`, `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `templates/settings/branding_settings.html`, `config/urls.py`, `master_data/pdf_core.py`, `master_data/excel_utils.py`, `notifications/formatters.py`, `static/js/notifications_client.js` (rename `wea_erp_*` storage keys with migration fallback), ~100 templates & service messages.
- **Required Migrations:** Additive fields on `CompanyProfile` (`short_name`, `tagline`, `currency_symbol`, `primary_color`, `export_prefix`, `country_code`, `phone_country_code`, `login_domain_suffix`, `week_start_day`, `default_timezone`), defaulting safely so existing WEA rows keep `WEA Pharma`, `EGP`, `ج.م`, `#27bebe`, `EG`, `+20`.
- **Tests & Acceptance Criteria:** Changing `CompanyProfile` to fictional name + `ر.س` + `#1d4ed8` renders new branding/currency/color across login, sidebar, admin, PDF invoice, Excel export, and notifications with zero hardcoded `WEA`/`ج.م`/`#27bebe`. | **Priority:** P1 | **Deps:** `P0-01`.

### `P1-02` — Configurable Module Entitlements (`EnabledModules`)
- **Problem & Root Cause:** Zero module-gating layer exists; 5 sidebar links bypass `can_access_module()`; `hr` directly queries `sales` and `inventory` without guards; `reports` does not filter sections by active modules.
- **Exact Affected Files:** `master_data/models.py` (`ModuleEntitlement` singleton), `master_data/module_registry.py` (new), `master_data/middleware.py` (new), `config/settings.py` (register middleware), `accounts/permissions.py:51-133`, `master_data/context_processors.py`, `master_data/views.py` (`home_view`), `accounts/views.py` (`role_create`/`role_edit`), `contacts/timeline_service.py:154`, `hr/services.py:327-337`, `hr/target_service.py:187`, `reports/engine.py:135`, `notifications/services.py`.
- **Required Migrations:** Additive `ModuleEntitlement` table (defaults all 12 modules to `True` on existing WEA DB for 100% backward compatibility; `bootstrap_company --package=...` sets exact purchased modules on fresh installs).
- **Tests & Acceptance Criteria:** Package test matrix tests all 5 commercial packages — direct URL access to disabled modules returns 404 even for SuperAdmin; sidebar, `/home/`, Contact 360°, Role Settings, and Reports cleanly omit disabled modules with 0 errors. | **Priority:** P1 | **Deps:** `P0-02`.

### `P1-03` — Restore Accounting Web UI (COA, Manual JE, Fiscal Periods, Financial Statements)
- **Problem & Root Cause:** `/finance/statements/` 302-redirects to `/finance/dashboard/` (`accounting/views.py:729-749`); `templates/accounting/statements.html` was deleted; COA, Manual JEs (also immutable in Admin), Fiscal Period/Year Closing, and `AccountingSettings` GL mappings have zero web UI.
- **Recommended Scope (Split Clearly: v1.0 Accounting Essentials vs. Deferred):**
  - **Mandatory for v1.0 Accounting Package:**
    1. Restore `/finance/statements/` & `/finance/statements/export/` with 6 tabs backed by existing `FinancialReportingService` (`Trial Balance`, `Monthly GL P&L`, `Balance Sheet`, `Cash Flow`, `Subledger Reconciliation`, plus new **`Account Ledger / كشف حساب أستاذ`** method) with HTML/PDF/Excel parity.
    2. Build ERP web UI for **Chart of Accounts** (`/finance/accounts/` list/tree + create/edit/toggle, protecting `is_system` accounts).
    3. Build ERP web UI for **Manual Journal Entries** (`/finance/journals/` list, detail, create balanced draft/post, reverse) reusing `AccountingPostingService`.
    4. Build ERP web UI for **Fiscal Years & Periods** (`/finance/periods/` list, create year, close/reopen period via `FiscalPeriodService`, plus **Year-End Closing Wizard** posting P&L net income to `3200 Retained Earnings` and setting `FiscalYear.is_closed=True`).
    5. Expose `AccountingSettings` GL account mappings (including `owner_drawings_account` `3400` and `grni_clearing_account` `2150`) and `cutover_date` inside `/settings/accounting/`.
    6. Remove dead `accounting:cashflow/view` permission and dead `payroll_expense_presentation` field (or wire explicitly).
  - **Explicitly Deferred (Decision #5 in Part E):** `RevenueVoucher`, `VendorBill`, and `accrued` expense settlement UI — keep backend-only/hidden until requested.
- **Exact Affected Files:** `accounting/urls.py`, `accounting/views.py`, `accounting/views_dashboard.py`, `accounting/reporting_service.py`, `accounting/posting_service.py`, `templates/accounting/{statements,accounts_list,journals_list,journal_form,journal_detail,periods_list}.html` (new), `templates/layouts/base.html`.
- **Tests & Acceptance Criteria:** End-to-end accounting test creates manual JE, views Trial Balance/P&L/BS/CF/Account Ledger/Subledger Recon in HTML/PDF/Excel, closes a period (blocking backdated posting), and runs Year-End Closing. | **Priority:** P1 | **Deps:** `P0-03`, `P0-07`.

### `P1-04` — Independent Installation, Deployment Portability & `bootstrap_company`
- **Problem & Root Cause:** `config/settings.py` hardcodes WEA/PythonAnywhere defaults, crashes in prod without R2, has no `CACHES`, rejects non-PA paths; `db_deploy_check` fails without Firebase FCM; `pdf_core.py` breaks without OS Arabic TTFs; `backup.py:109` crashes on MariaDB; no Docker/VPS/onboarding tooling.
- **Official v1.0 DB Support Scope:** **MySQL 8.0+ and MariaDB 10.6+** (SQLite for dev/tests only; PostgreSQL deferred to v1.1 due to `db_ops/` MySQL coupling).
- **Exact Affected Files:** `config/settings.py`, `master_data/pdf_core.py`, `master_data/db_ops/{backup,safety}.py`, `master_data/management/commands/db_deploy_check.py`, `master_data/management/commands/bootstrap_company.py` (new), `master_data/attachment_views.py` (`local_protected` serving), `Dockerfile` (new), `docker-compose.yml` (new), `.env.example` (new), `scripts/{deploy,backup,upgrade_instance}.sh` (new), `static/fonts/` (bundled Cairo/DejaVu Arabic TTF).
- **Key Implementation Details:**
  1. Support `MEDIA_STORAGE_MODE` in `('r2', 's3', 'local_protected', 'local_dev')`; make `ENABLE_PUSH_NOTIFICATIONS=False` default so `db_deploy_check` only requires Firebase when enabled.
  2. Configure env-driven `CACHES` (`REDIS_URL` -> RedisCache, fallback `DatabaseCache` in production so multi-worker rate limiting works reliably!).
  3. Detect MariaDB vs. MySQL in `backup.py:109` before passing `--set-gtid-purged=OFF`.
  4. Build idempotent `python manage.py bootstrap_company --name ... --currency ... --preset ... --package ... --admin-email ... --admin-password-env ...` initializing `CompanyProfile`, `ModuleEntitlement`, `DocumentSequence`, SuperAdmin user, canonical roles, industry classifications/templates, COA, and current `FiscalYear`.
  5. Ship Docker Compose stack (`app`, `db`, `redis`, `nginx`, `cron` sidecar running `process_push_queue`, `finalize_meeting_attendance`, `hr_detect_absences`, `db_backup`) while keeping `scripts/pa_safe_deploy.sh` untouched for WEA until WEA migrates.
- **Tests & Acceptance Criteria:** Clean Docker/isolated DB boot test runs `DJANGO_ENV=production migrate` -> `bootstrap_company` -> `db_deploy_check` -> renders Arabic PDF -> passes `/healthz/` without R2 or Firebase credentials. | **Priority:** P1 | **Deps:** `P0-01`, `P0-02`, `P1-01`, `P1-02`.

### `P1-05` — Local Compiled Frontend Assets (Zero Runtime CDN Dependencies)
- **Problem & Root Cause:** Runtime Tailwind Play CDN (`cdn.tailwindcss.com`), Google Fonts CDN (`Cairo` + `Material Symbols`), and global Leaflet 1.9.4 CDN break offline and add browser compilation overhead on every page load.
- **Exact Affected Files:** `package.json` & `tailwind.config.js` (new, dev build only), `static/css/app.min.css` (generated), `static/fonts/{cairo,material-symbols}/*.woff2`, `static/libs/leaflet/*`, `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `templates/{sales,purchases}/*_print.html`, `config/settings.py` (WhiteNoise `CompressedManifestStaticFilesStorage` option).
- **Key Details:** Load Leaflet locally ONLY on map-enabled pages via `{% block extra_head %}` instead of globally on every page; keep live OpenStreetMap tiles as optional external map tiles. Verify open-source licenses (SIL OFL for Cairo, Apache 2.0 for Material Symbols, BSD-2-Clause for Leaflet, MIT for Tailwind).
- **Tests & Acceptance Criteria:** App renders identically with zero external CDN requests (verified by template audit asserting 0 `cdn.tailwindcss.com` / `fonts.googleapis.com` / `unpkg.com` links). | **Priority:** P1 | **Deps:** `P1-01`.

### `P1-06` — Decouple Pharma Hardcoding & Implement Industry Presets
- **Problem & Root Cause:** `VisitTemplate.is_product_detailing_supported()` (`activities/models.py:293-329`) overrides the DB boolean with hardcoded pharma strings (`dr`/`pharmacy`/`طبيب`/`صيدلية`); `is_contact_eligible()` (`:249-260`) matches Arabic medical prefixes; `accounts` hardcodes `medical_rep` role name; `hr/models.py:12` hardcodes Egypt 14-digit NID regex; `master_data/views.py:1311-1474` locks geocoding to Egypt.
- **Exact Affected Files:** `activities/models.py`, `accounts/models.py`, `accounts/permissions.py`, `accounts/management/commands/setup_permissions.py`, `master_data/classification_service.py`, `master_data/industry_presets.py` (new), `master_data/views.py`, `hr/models.py`, `templates/catalog/products_list.html`, `templates/accounts/login.html`.
- **Required Code Changes:**
  1. `VisitTemplate.is_product_detailing_supported()` strictly returns `bool(self.enable_product_detailing)`.
  2. Replace hardcoded `medical_rep` string checks in `accounts/permissions.py` with `role.is_rep` / permissions; allow `bootstrap_company` to set role display names per preset (`مندوب مبيعات` vs `مندوب دعاية طبية`).
  3. Add `HRSettings.national_id_regex` (default Egypt 14-digit pattern for backward compatibility, configurable/blank for international staff) and `CompanyProfile.country_code` driving geocoding bounds in `master_data/views.py:1311-1474`.
  4. Gate pharma-only contact fields (`specialty`, `is_kol`, `customer_category` `HH..LL`) in UI behind `CompanyProfile.enable_pharma_fields` (default `True` on existing WEA DB, `False` on `general_wholesale` preset).
- **Tests & Acceptance Criteria:** Bootstrapping with `general_wholesale` preset shows zero medical terminology/specialties, honors `VisitTemplate.enable_product_detailing` strictly, and allows non-Egyptian IDs when configured. | **Priority:** P1 | **Deps:** `P1-02`, `P1-04`.

### `P1-07` — Commercial ERP Reports & Sales Report Reconciliation
- **Problem & Root Cause:** `reports/` has 0 Inventory, Purchase, Profitability/Margin, AR/AP Aging, or HR reports; Performance Overview & `financial_per_rep_statistics` count pending Sales Orders while `sales_and_returns` counts only `delivered`/`invoiced`; `reports/services.py:72` hardcodes Fri/Sat weekend.
- **Exact Affected Files:** `reports/services.py`, `reports/section_registry.py`, `reports/filter_registry.py`, `reports/engine.py`, `reports/migrations/0008_seed_commercial_reports.py` (new).
- **Required Code Changes:**
  1. Reconcile Sales Order status filter consistently across Performance Overview (`reports/services.py:278`), `build_financial_per_rep_breakdown` (`section_registry.py:113`), and `_handle_sales_and_returns` (`:677`) — report **Invoiced/Delivered Net Sales** as authoritative total and show **Pending Orders** as a separate non-additive metric!
  2. Read weekend days from `HRSettings.weekend_days` instead of hardcoded `(4, 5)`.
  3. Add 5 new allowlisted commercial report sections + built-in `ReportDefinition`s (gated by `EnabledModules`):
     - `inventory_valuation_and_lots` (Stock on hand, WAC valuation, low-stock, lot/expiry aging)
     - `sales_margin_breakdown` (Sales, COGS, Gross Profit & Margin % by Product, Category, Customer)
     - `ar_ap_aging_buckets` (0–30 / 31–60 / 61–90 / 90+ days for Customers & Suppliers)
     - `purchases_vendor_summary` (POs, Returns, Net Spend & Payments by Supplier)
     - `hr_attendance_payroll_summary` (Attendance rate, late/absent counts, Payroll cost by Department/Branch)
- **Tests & Acceptance Criteria:** HTML/PDF/Excel parity tests pass for all 5 new reports; sales totals reconcile 100% between Performance Overview, `financial_per_rep_statistics`, and `sales_and_returns`. | **Priority:** P1 | **Deps:** `P1-02`.

### `P1-08` — High-Impact Business Workflow Defects & Dead Settings Cleanup
- **Exact Scope & Verified Fixes:**
  1. **FEFO `InventoryLot` Deduction on Sales Orders (Zero Schema Change!):**
     - Reuse existing `InventoryMemoItem.batch_number` & `expiry_date` columns (`inventory/models.py:193-206`).
     - Add `InventoryLotService.allocate_fefo_lots(stock, qty, enforce_mandatory)` locking `InventoryLot.objects.select_for_update().filter(stock=stock, quantity__gt=0).order_by(F('expiry_date').asc(nulls_last=True), 'id')`. Deduct valid non-expired lots first (`expiry_date >= today` or `NULL`), creating one `InventoryMemoItem` per consumed lot slice. If `is_batch_mandatory=False` and lots < qty, unbatched stock covers remainder cleanly.
     - Wire into all **4** `SalesOrder` stock mutation paths (`_post_stock`, `_reverse_stock`, net-delta edit `sales/services.py:1118-1145`, and legacy dispatch/cancel `L1824, 1989`) while keeping WAC (`InventoryStock.product_cost`) 100% untouched!
     - Add a **Lots & Expiry** tab/drawer to `templates/inventory/stock_list.html`.
  2. **Customer Credit Limit Enforcement:** Add `SalesSettings.enforce_customer_credit_limit` (`'off'` / `'warn'` / `'block'`, default `'off'` for WEA compatibility) checked in `SalesOrderService.create_order` & `update_order` when `credit_limit > 0` and `current_balance + new_order_delta > credit_limit`.
  3. **Fix Contact UDF Save Path:** Import `ContactFieldSetting` in `contacts/views.py`, wire `extract_custom_values_from_post()` into `contact_create` (`L1003`) and `contact_edit` (`L1400`), and render active UDF inputs on create/edit forms.
  4. **Fix Contact Timeline Visit Rejection Filter:** Update `contacts/timeline_service.py:249` to `action__in=['approved', 'rejected', 'edited_reapproval_required']`.
  5. **Fix `detect_absences_for_date`:** Change `hr/attendance_service.py:1968` from `employment_end_date`/`termination_date` to `emp.leaving_date`, and filter `employment_status='active'` (`L1919`).
  6. **Fix Excel Importers (`master_data/excel_importers.py`):** Map Arabic `'شيك'` -> `'cheque'` (`L958`), validate required `category`/`sku_code`/`code` cleanly before save (returning row errors instead of 500 `IntegrityError`), and make `ImportBatchStore` directory configurable via `EXCEL_IMPORT_TMP_DIR` (or DB cache).
  7. **Fix Breadcrumbs (`master_data/breadcrumbs.py`):** Fix all 4 unregistered permission codenames (`L172-182, 237`) and 5 mismatched URL names (`notifications_inbox`, `report_detail`, `reports_settings_list`, `agreements_settings`, `r2_storage_settings`).
  8. **Fix Wallet Vaults & Vault Form Fields:** Complete `'wallet'` support across `treasury/views.py`, `treasury/admin.py`, and `templates/treasury/vault_form.html`, and expose `bank_name`, `account_number`, `iban`, and `gl_account` in `VaultService` & `vault_form.html`.
  9. **Prune/Hide All 36 Verified Dead Settings Fields:** Remove from Settings UI templates (and deprecate/drop in clean migration or hide behind comments with deprecation note) the **36 verified no-op fields** across `CompanyProfile` (5: `use_batch_number` [or wire to FEFO toggle!], `use_expiry_date`, `roles_can_stock_in/out/transfer`), `LocationSettings` (12), `SalesSettings` (11), and `PurchaseSettings` (8), plus `HRSettings.allow_visit_attendance_sync`. *(Keep `CompanyProfile.use_batch_number` & `use_expiry_date` ONLY if explicitly wired as the master FEFO toggle in item 1 above!)*
- **Tests & Acceptance Criteria:** Comprehensive FEFO test (multi-batch sale -> partial return -> net-delta edit -> cancel restores exact lots while WAC stays exact); credit limit block test; UDF round-trip test; timeline rejection visibility test; absence detection respects `leaving_date`; zero unwired toggles visible in Settings UI. | **Priority:** P1 | **Deps:** `P0-07`.

### `P1-09` — Commercial Documentation & Clean Release Packager
- **Exact Affected Files:** Rewrite `docs/{README,ARCHITECTURE,AUTHORIZATION,BUSINESS_LOGIC,API_REFERENCE,DEPLOYMENT,TESTING,UI_UX_GUIDE}.md`; create `docs/{USER_GUIDE_AR,ADMIN_GUIDE_AR,UPGRADE_RUNBOOK,SOURCE_DELIVERY_GUIDE}.md`; create `scripts/build_customer_release.py` (automated leak verification + clean tarball/Docker manifest builder) and optional `master_data/license_service.py` (offline Ed25519 manifest verifier for Option A).
- **Acceptance Criteria:** `scripts/build_customer_release.py` fails automatically if any WEA string, `.xlsx`, `media/`, `.env`, `db.sqlite3`, or internal report is present; a fresh engineer can deploy from `docs/DEPLOYMENT.md` alone. | **Priority:** P1 | **Deps:** `P0-01`, `P1-01`..`P1-08`.

---
# Part D — Stage-by-Stage Roadmap, Package Strategy & Testing Plan

## D.1 Dependency-Aware Implementation Sequence (Stages 1–7)

> **Sequence Adjustment vs. Phase 1:** We split Stage 1 into **Stage 1A (Fix 18 Baseline Test Regressions first)** and **Stage 1B (P0-02..P0-09 Security & Financial Integrity)** so every P0 edit is guarded by a 100% passing 1,225-test baseline! We also place **Stage 6A (Commercial Reports + Operational Fixes + FEFO)** before or in parallel with **Stage 6B (Accounting GL Web UI)** so Packages 1 & 2 can launch commercially without waiting on full GL UI if approved (Decision #3).

| Stage | Tasks Included | Affected Modules | Prerequisites | Complexity | Required Testing & Completion Criteria | Approval Gate |
|---|---|---|---|---|---|---|
| **Stage 1A: Baseline Green** | Fix 3 real bugs (`accounts.0025–0027` + `0029_deduplicate_erp_permissions`, `report_groups_settings.html` split tags, `hr/views.py:107` `?status=all`) + 3 stale tests | `accounts`, `hr`, `master_data`, `activities`, `treasury`, `reports` | None | Small | **1,225/1,225 Django tests + 15/15 JS tests PASS (0 failures, 0 errors)** | None (Safe to start immediately) |
| **Stage 1B: P0 Security & Integrity** | `P0-02` (clean-slate `migrate`), `P0-03` (expense approval bypass), `P0-04` (Contact/Account `CASCADE`->`PROTECT`), `P0-05` (vault reversal allowlist), `P0-06` (13 open redirects, started-visit edit, POST logout, password-reset session revocation, scope/limit/audit-search guards), `P0-07` (EOS GL, opening balance filter, vendor installment lock, backdated SO date, PO AJAX, tax-after-discount, GRNI), `P0-08` (notification dedupe + queue prune), `P0-09` (MySQL unique sentinels + `DocumentSequence`) | `accounts`, `accounting`, `activities`, `contacts`, `hr`, `master_data`, `notifications`, `purchases`, `sales`, `treasury` | Stage 1A | Large | Full 1,225+ suite + new `tests_security_p0.py` + 6-subledger GL reconciliation = 0.00 variance + `DJANGO_ENV=production migrate` clean-install test | **Gate 1:** CPA sign-off on GRNI (`2150`) & tax-after-discount default |
| **Stage 2: WEA Isolation & Clean Product Repo** | `P0-01` — Neutralize `CompanyProfile` defaults & print templates, remove `#6489`/auto-`'WEA'`/`@wea.com`/branch GPS; create clean squashed commercial repo excluding `wea_data/`, WEA commands, `__حسابات WEA 2027_.xlsx`, 86 `media/*`, and internal docs | `master_data`, `contacts`, `catalog`, `accounts`, `hr`, `templates/*`, Git repo | Stage 1B | Medium | Automated leak-scanner asserts **0** WEA PII/media/`.xlsx` hits in clean product repo; WEA repo stays intact & untouched | **Gate 2:** Approval of Decision #2 (separate clean product repo) |
| **Stage 3: White-Labeling & Local Assets** | `P1-01` (branding chrome, CSS `--brand-*` tokens, `{% money %}` / `currency_symbol` replacing 904 `ج.م` & 1,150 `#27bebe`, `export_prefix`) + `P1-05` (local Tailwind CLI build, self-hosted Cairo/Material Symbols/Leaflet, bundled Arabic PDF TTF fonts) | `master_data`, `templates/*`, `static/*`, `config/urls.py`, `notifications` | Stage 2 | Large | Multi-brand test swaps name/logo/currency/color; 0 external CDN tags; Arabic PDF renders cleanly without OS fonts | **Gate 3:** Approval of Decision #1 (product brand name, logo & default color) |
| **Stage 4: Module Entitlements & Industry Presets** | `P1-02` (`ModuleEntitlement`, middleware, `has_perm_or_admin` + `can_user_access_module` gate before superuser, `/home/`, Contact 360°, HR `sales`/`inventory` guards, Role Settings, Reports) + `P1-06` (remove pharma template-name overrides, configurable NID regex & geocoding country, 4 data-driven presets) | `master_data`, `accounts`, `activities`, `contacts`, `hr`, `reports`, `notifications`, `config/settings.py` | Stage 3 | Large | All 5 commercial package configs pass end-to-end; direct URL to disabled module returns 404 even for SuperAdmin | None |
| **Stage 5: Independent Deployment & Onboarding** | `P1-04` (clean `config/settings.py`, `local_protected` + R2/S3 storage, optional FCM, Redis/DB `CACHES`, MariaDB `backup.py` fix, `bootstrap_company` CLI, `Dockerfile`, `docker-compose.yml` + cron sidecar, generic `deploy.sh`/`upgrade_instance.sh`) | `config`, `master_data`, `scripts/*`, `Dockerfile`, `docker-compose.yml` | Stage 4 | Large | Fresh `docker compose up` + `bootstrap_company` boots in <5 min on MySQL 8 & MariaDB 10.6 without R2/FCM; passes `/healthz/` & `db_deploy_check` | **Gate 4:** Approval of Decision #4 (Option A hosting/licensing policy) |
| **Stage 6A: Commercial Workflows & Reports** | `P1-07` (reconcile Sales report status + 5 commercial ERP reports) + `P1-08` (Sales FEFO lot deduction + Lots UI, credit limit enforcement, UDF save fix, timeline actions, absence `leaving_date`, Excel importers, breadcrumbs, wallet vaults, prune 36 dead settings) | `reports`, `inventory`, `sales`, `contacts`, `hr`, `treasury`, `master_data` | Stage 4 | Very Large | FEFO sale/edit/return/cancel preserves exact lots & WAC; all 5 new reports pass HTML/PDF/Excel parity; 0 dead settings in UI | None *(Packages 1 & 2 ready for early commercial launch after 6A!)* |
| **Stage 6B: Accounting Web UI Restoration** | `P1-03` (restore `/finance/statements/` 6 tabs + Account Ledger, COA CRUD UI, Manual JE create/post/reverse UI, Fiscal Period/Year Closing UI, `AccountingSettings` GL mapping UI, remove dead `accounting:cashflow/view` & `payroll_expense_presentation`) | `accounting`, `templates/accounting/*`, `templates/layouts/base.html` | Stage 1B, Stage 4 | Very Large | Full accounting lifecycle test (COA -> Manual JE -> TB/P&L/BS/CF/Ledger/Subledger Recon HTML/PDF/Excel -> Period Close -> Year-End Close) | **Gate 5:** Approval of Decision #3 & #5 (Accounting UI launch scope + backend-only models) |
| **Stage 7: Multi-Package QA, MySQL CI & Clean Release** | `P1-09` (rewrite technical docs, author Arabic User/Admin/Deploy guides, `scripts/build_customer_release.py`, optional Ed25519 manifest) + MySQL 8.0 CI workflow + cross-package regression matrix | `docs/*`, `scripts/*`, `.github/workflows/*`, test suites | Stages 5, 6A, 6B | Medium | 100% pass on **real MySQL 8.0** + MariaDB 10.6 + Node JS tests; release builder passes zero-leak check across Option A & B | **Final v1.0 Release Gate** |

### Deferred Backlogs (Do NOT Delay v1.0)
- **P2 (v1.1 Commercial Amplifiers):** Wire catalog `ProductPriceList`/`ProductVolumeDiscountTier`/multi-UOM (`P2-01`), Quotations & partial deliveries (`P2-02`), 10 N+1/in-memory scaling bottlenecks (`P2-03`), financial double-submit idempotency tokens (`P2-04`), Egypt payroll income tax/statutory social insurance & EOS UI (`P2-05`), PDC cheques & bank reconciliation (`P2-06`), giant view refactoring & Django Forms (`P2-07`), UI token/terminology consolidation (`P2-08`), remaining 12 JS module unit tests (`P2-09`), dead-model removal (`P2-10`), PostgreSQL `db_ops` support.
- **P3 (v2.0+ Verticals):** Egyptian ETA E-Invoicing (`P3-01`), Full English LTR i18n (`P3-02`), Multi-Currency/FX (`P3-03`), Retail POS (`P3-04`), Fixed Assets/Budgets (`P3-05`), Manufacturing/BOM (`P3-06`), JWT/Offline Mobile API (`P3-07`), WhatsApp/Customer Portal (`P3-08`).

## D.2 Commercial Package Engineering & Testing Matrix

| Package | Required `EnabledModules` | Optional Add-Ons | Launch Ready After | Mandatory Package Test Scenario |
|---|---|---|---|---|
| **1. CRM & Field Force** | `core`, `contacts`, `activities`, `reports` | `catalog`, `push_notifications` | **Stage 5** | Create customer -> Bulk plan -> GPS start/end -> Performance Overview & PDF/Excel; verify `/sales/`, `/purchases/`, `/inventory/`, `/finance/`, `/hr/` all return 404. |
| **2. Commercial Trading ERP** | `core`, `contacts`, `catalog`, `inventory`, `sales`, `purchases`, `treasury`, `reports` | `push_notifications` | **Stage 6A** | PO -> Stock -> Vendor Payment -> Sales Order (credit limit + FEFO optional) -> Collection -> Commercial Reports (Inventory/Margin/Aging); verify `/visits/`, `/finance/`, `/hr/` return 404. |
| **3. Complete Distribution ERP** | Package 2 + `activities` + `accounting` | `push_notifications` | **Stage 6B** | Full Order-to-Cash + Procure-to-Pay + Field GPS Visits + Operating Expenses + Financial Dashboard + GL Statements (0.00 reconciliation variance); verify `/hr/` returns 404. |
| **4. HR & Financial Management** | `core`, `hr`, `treasury`, `accounting` | `push_notifications` | **Stage 6A/6B** | Employee -> GPS Attendance -> Auto-Penalty -> Leave -> Advance -> Payroll Run -> Vault Disbursement -> Expense Voucher -> Financial Dashboard; verify HR offboarding & targets work cleanly with `sales`/`inventory` disabled! |
| **5. Complete ERP + CRM** | **All 12 modules** | — | **Stage 7** | Full cross-module integration across all 13 apps on MySQL 8.0 with 0.00 GL variance. |

## D.3 Comprehensive Verification & Testing Strategy
1. **Financial Integrity Suite:** Double-entry `DR == CR`, 6-account subledger reconciliation (`1110/1120/1130`, `1200`, `1300`, `1400`, `2100`, `2200`), GRNI clearing, EOS `payroll_only` advance balance, backdated SO/PO dates, concurrent vendor installment allocation (`TransactionTestCase`), tax-after-order-discount on new orders (preserving historical orders untouched), immutable reversals.
2. **Security Suite:** Direct URL access to disabled modules (including SuperAdmin), expense edit approval-threshold bypass, vault manual reversal allowlist, 13 open redirect vectors (external + `//evil.com`), GET `/logout/` -> 405, password-reset session invalidation, `visit_edit` POST on `'started'`, `audit_logs` search non-superadmin -> 403, `customers_search_api?limit=` bounds, DataScope cross-area IDOR checks.
3. **Productization & Clean-Install Suite:** Empty DB -> `DJANGO_ENV=production migrate` -> `bootstrap_company` across all 4 industry presets and all 5 commercial packages; white-label swap (branding/currency/theme); `local_protected` storage without R2; boot without Firebase FCM; zero-CDN HTML check; Arabic PDF rendering check.
4. **Database Matrix:** Minimum viable CI matrix = **MySQL 8.0** (primary production target — runs full suite including partial-constraint replacement & `select_for_update`), **MariaDB 10.6** (backup/restore + smoke suite), **SQLite** (fast local dev feedback).
5. **Frontend & Regression Suite:** Expand `node --test` to cover `smart_select.js`, `notifications_client.js`, `order_form_calc.js`, `area_brick_multiselect.js`; verify RTL mobile views, drawers, modals, camera uploads, and PDF/Excel exports across all 16 core workflows.

---

# Part E — Unresolved Decisions Register

| # | Decision | Available Options | Recommended Option | Reason & Technical Consequence | Approval Required? | Can Proceed Without Decision? |
|---|---|---|---|---|---|---|
| **1** | **Commercial Product Brand Name, Logo & Default Primary Color** | A. Generic Arabic/English brand (e.g., `Nizam ERP` / custom chosen name) + Teal `#0d9488`<br>B. Neutral placeholder `"ERP System"` until finalized | **Option A** (owner supplies final brand before Stage 3/Phase 4) | Affects default logo, `<title>`, Docker image name, package repo name, and Phase 4 landing page. Neutral placeholders work cleanly through Stages 1–2. | **Yes** | **Yes** for Stages 1–2; needed before Stage 3 & Phase 4 |
| **2** | **Repository Strategy (Single Repo vs. Separate Clean Product Repo)** | A. Keep one repo with WEA legacy layer<br>B. **Separate clean squashed Commercial Product repo** while retaining existing `WEA` repo independently | **Option B** | Eliminates 100% of Git history PII leakage (`__حسابات WEA 2027_.xlsx`, 86 `media/*` files) for Option B source deliveries and keeps live WEA deployment completely unrisked. | **Yes** | **Yes** for Stage 1; **required before Stage 2** |
| **3** | **First Commercial Launch Scope (Staged vs. All-in-One v1.0)** | A. Launch **Packages 1 & 2** (Field CRM & Commercial Trading ERP) after Stage 6A, then ship Accounting GL UI (`Stage 6B`) in v1.0.1<br>B. Wait for **Stage 6B** (Full Accounting GL UI) to launch all 5 packages together | **Option A** | Gets commercial revenue flowing ~3–4 weeks sooner using the strongest verified modules while Stage 6B completes COA/JE/Statements UI cleanly without rushing financial code. | **Yes** | **Yes** (Stages 1–5 are identical for both!) |
| **4** | **Option A (No-Source-Code) Hosting & IP Protection Policy** | A. Exclusively vendor-managed VPS/cloud (customer gets domain + full DB backups, no SSH root)<br>B. Also allow customer on-prem Linux servers (requires Docker + offline Ed25519 license + contractual IP protection; optional Nuitka) | **Option A** (with Option B by enterprise contract only) | Pure Python on customer-root servers cannot be 100% technically protected; vendor-managed isolated VPS gives 100% source privacy + zero-friction upgrades while preserving customer data ownership. | **Yes** | **Yes** through Stage 4; needed before Stage 5 packaging |
| **5** | **Disposition of 6 Backend-Only Models (`RevenueVoucher`, `VendorBill`, `accrued` expenses, `EndOfServiceSettlement`, `VisitSampleItem`, `VisitExpense`)** | A. Keep backend-only/hidden in v1.0 and build UI in v1.1 (`P2`)<br>B. Build full web UI for all 6 in v1.0 | **Option A** (except fix the EOS GL imbalance bug in `P0-07` now!) | Prevents massive v1.0 scope creep; keeps the financial & field core focused on proven production workflows. | **Yes** | **Yes** (Stages 1–6A unaffected) |
| **6** | **Accounting Policy Sign-Off (GRNI `2150` & Tax-After-Order-Discount)** | A. Implement configurable GRNI clearing account `2150` + opt-in `apply_tax_after_order_discount=True` for new installs (`False` on WEA)<br>B. Require simultaneous PO stock+invoice when `auto_post=True` | **Option A** (reviewed by external CPA) | Keeps `1300 Inventory` GL reconciled at 0.00 variance even when POs are received before invoicing, and complies with Egyptian VAT on discounted invoices without altering historical WEA records. | **Yes (CPA)** | **Yes** for Stage 1A; confirm before Stage 1B `P0-07` |
| **7** | **Commercial Pricing Variables (for Phase 4 Calculator)** | Supply `P_CORE`, `P_MOD[k]`, `M_SOURCE` (1.8x–2.5x), `S_SETUP`, `R_ANNUAL` | Owner commercial input | Required only for Phase 4 landing page calculator; zero impact on Phase 2 engineering. | **Yes** | **Yes** (Phase 2 completely unblocked) |

---

# Part F — Explicit Instructions for the Phase 2 Implementation Agent

Every AI coding agent executing Phase 2 MUST obey these engineering guardrails without exception:

1. **Read First:** Read `AGENTS.md`, `docs/productization-audit/PHASE_2_IMPLEMENTATION_PLAN.md`, and the target app's models/services/views/tests before editing a single line.
2. **Stage-by-Stage Discipline:** Implement **one stage at a time** (starting with Stage 1A -> Stage 1B). Do NOT mix P1 refactoring into P0 bugfix commits. Verify 100% passing tests at the end of every stage before advancing.
3. **Database & WEA Safety Rules:**
   - **NEVER** connect to or migrate the live production MySQL database (`Projecting$WEA`).
   - **NEVER** alter existing WEA database rows during schema migrations (new settings/defaults must be strictly additive and backward-compatible).
   - **NEVER** run destructive Git history rewrites on the existing `WEA` repository.
   - All automated tests MUST run against isolated test databases (`DB_ENGINE=sqlite` locally; MySQL 8.0 test container in CI).
4. **Migration Rules:**
   - Every schema or data migration must be reversible (`reverse_code` provided) and safe on **both** an empty database (`DJANGO_ENV=production migrate`) AND a populated database.
   - Never call `setup_permissions` unconditionally inside migrations; use `sync_registered_permissions()` + empty-DB-only initial role seeding.
   - Run `python manage.py makemigrations --check --dry-run` after every change.
5. **Authorization, Security & Service-Layer Rules:**
   - Enforce permissions, DataScope (`ScopeResolutionService`), approval thresholds, and `is_module_enabled()` **in the service layer and view decorators/middleware** — never rely solely on hiding buttons in templates.
   - Wrap all multi-table financial, stock, payroll, and sequence mutations in `@transaction.atomic` with canonical-order `select_for_update()` locking.
   - Preserve `EXPLICIT_ROLE_ONLY_PERMISSIONS` (zero SuperAdmin auto-bypass) on vault overdraft and vault zero-settlement.
   - Use `master_data/url_utils.py::safe_redirect_url()` for ALL dynamic `next`/`HTTP_REFERER` redirects (rejecting external hosts and `//` protocol-relative URLs).
   - Never use `timezone.now().date()` for Cairo business dates — always use `timezone.localdate()`.
   - Log all mutations to `SecurityAuditLog` via `AuditLogService`.
6. **Financial & Inventory Integrity Rules:**
   - Maintain strict `Decimal` precision (`ROUND_HALF_UP`, `0.01`), `|unlocalize` on numeric HTML inputs, and `parse_decimal_input()` on backend decimal parsing.
   - Never physically delete `Collection`, `VendorPayment`, `VaultTransaction`, or `JournalEntry` rows — always use audited immutable reversals.
   - Keep `InventoryLot` FEFO allocation strictly decoupled from WAC (`InventoryStock.product_cost`) so COGS and `GL 1300` remain 100% consistent.
7. **Admin Panel & Code Quality Rules:**
   - Keep Django Admin aligned with domain services (`ImmutableAdminMixin`, `ProtectedMasterAdminMixin`, `ControlledServiceDeleteAdminMixin`) so Admin can never bypass business invariants.
   - Do not introduce Django REST Framework, Celery, or a heavy JS SPA framework; keep the existing Django MTV + vanilla JS + compiled Tailwind architecture clean and maintainable.
   - Keep Arabic RTL compact UI conventions (`docs/UI_UX_GUIDE.md`) and avoid native browser `alert()`/`confirm()`.
8. **Testing & Documentation Rules:**
   - Never claim a test passed unless you actually executed it and observed green output.
   - Run `python manage.py test` (relevant apps + full suite at stage completion) AND `node --test static/js/tests/*.mjs`.
   - Update `docs/` and `AGENTS.md` whenever behavior, permissions, settings, or APIs change.
   - **Never** start Phase 3 (Demo DB/screenshots) or Phase 4 (Stitch landing page) during Phase 2.

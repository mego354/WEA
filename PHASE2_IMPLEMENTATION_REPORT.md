# Phase 2 — Full Implementation, Optimization, Testing & Documentation Report

**Project:** WEA Pharma ERP (`Django 4.2.13`, Arabic RTL, EGP, `Africa/Cairo`, MySQL + Cloudflare R2 `r2_strict`)  
**Branch:** `main` (strictly single-branch work; zero other branches created, modified, merged, or rebased)  
**Starting Commit:** `6ee24d3`  
**Status:** All 4 Stages implemented, verified, and documented; conditional production-host / R2 / workbook cleanups preserved behind mandatory operator hard gates.

---

## A. Executive Summary

All five approved requirements from `phase1_audit_and_implementation_plan.md` (with confirmed product decisions **D1–D4**) have been implemented in order across four stages:

| Stage | Feature | Status | Key Outcome |
|---|---|---|---|
| **Stage 1A** | **Feature 5 — Actual Company Logo in Navbar** | **Completed & Verified** | Real `CompanyProfile.logo` displayed via reusable `company_brand_logo.html` across desktop sidebar, mobile drawer, mobile sticky topbar (`375px`-safe), login screen, and favicon, with exception-safe R2 URL resolution, monogram fallback, `clear_logo` option, safe Django Admin preview, and dual cache invalidation (`SettingsService` + `pdf_core.clear_logo_cache`). |
| **Stage 1B** | **Feature 3 — Unified PDF Design System** | **Completed & Verified** | Centralized `master_data/pdf_core.py` (`12mm/12mm/17mm` margins, margin-aligned `NumberedCanvas`, Pillow RGBA/PNG/JPEG/WEBP logo normalization, bundled open-license `DejaVuSans` Arabic TTF fonts, shared headers/banners/KPIs/RTL tables, `ar_multiline` & `fmt_money_rtl` statement fixes) powering all 11 ReportLab PDFs with 100% business content preserved; active HTML print templates unified via `print_document_header.html`; 3 dead print templates removed. |
| **Stage 2** | **Feature 2 — Collection Statement PDFs (D2)** | **Completed & Verified** | Single-collection (`GET /sales/collections/<pk>/pdf/`) and filtered-list (`GET /sales/collections/pdf/`) PDFs in Simplified & Detailed formats with inline Preview & Download via `#collectionPdfModal`, registered `sales:collections/pdf` permission (**270** total permissions via additive idempotent `accounts.0029`), full DataScope/IDOR isolation, opt-in `sales:customers/accounting` balance gate, and `PDF_GENERATED` audit logging. |
| **Stage 3** | **Feature 1 — Previous Visit Info on Visit Start (D1)** | **Completed & Verified** | Shared `activities.services.get_previous_visit_payload()` + `GET /visits/api/previous-visit/` + `previous_visit_card.html` wired into all 3 visit-start entry points (`visit_form.html`, `visit_detail.html`, `agenda.html`). Reuses `visit_answers_modal.html` upgraded to `z-[70]` with XSS-safe DOM/`textContent` rendering, Arabic empty state, capture-phase `Escape` handling, and two-layer Contact + Visit DataScope isolation. |
| **Stage 4** | **Feature 4 — Repository & Hosting Storage Optimization (D4)** | **Completed (Safe Scope) / Hard-Gated Items Pending** | Replaced sole `pandas` import in `contacts/services.py` with `openpyxl` (`read_only=True, data_only=True`); removed `pandas` + `numpy` from `requirements.txt` (~115.27 MB saved in virtualenv while preserving `python-dateutil`/`six` for `botocore`); untracked 135 generated `staticfiles/` files from Git; hardened `scripts/pa_safe_deploy.sh` (`--no-cache-dir`, `collectstatic --noinput --clear --ignore=js/tests/*`). **Pending Operator Hard Gates:** live PythonAnywhere `du` audit, `audit_r2_media` (`Missing in Active Storage = 0`) before untracking `media/`, and owner offline-copy confirmation for `__حسابات WEA 2027_.xlsx`. |

---

## B. Git Status

- **Active branch:** `main`
- **Starting commit:** `6ee24d3`
- **Current HEAD commit:** `6ee24d3` (all Phase 2 edits remain cleanly staged/unstaged in the `main` working tree ready for user review and commit)
- **Other branches touched:** None (confirmed — zero checkouts, merges, deletes, rebases, or branch creations)
- **Git history rewritten:** None (confirmed — zero `filter-repo`, `BFG`, `reset --hard`, or force-push operations)

### Modified Files (37)
- `AGENTS.md`
- `accounts/management/commands/setup_permissions.py`
- `accounts/permission_registry.py`
- `activities/services.py`
- `activities/urls.py`
- `activities/views.py`
- `contacts/services.py`
- `docs/API_REFERENCE.md`
- `docs/ARCHITECTURE.md`
- `docs/AUTHORIZATION.md`
- `docs/BUSINESS_LOGIC.md`
- `docs/DEPLOYMENT.md`
- `docs/DEPLOYMENT_CHECKLIST.md`
- `docs/TESTING.md`
- `docs/UI_UX_GUIDE.md`
- `master_data/admin.py`
- `master_data/context_processors.py`
- `master_data/pdf_builder.py`
- `master_data/pdf_core.py`
- `master_data/pdf_service.py`
- `master_data/pdf_views.py`
- `master_data/services.py`
- `master_data/signals.py`
- `requirements.txt`
- `sales/urls.py`
- `scripts/pa_safe_deploy.sh`
- `templates/accounts/login.html`
- `templates/activities/agenda.html`
- `templates/activities/visit_detail.html`
- `templates/activities/visit_form.html`
- `templates/components/pdf_export_modal.html`
- `templates/components/visit_answers_modal.html`
- `templates/hr/payroll_payslip.html`
- `templates/layouts/base.html`
- `templates/sales/collections_list.html`
- `templates/sales/sales_order_print.html`
- `templates/settings/branding_settings.html`

### Added Files (14 files across 10 paths + this report)
- `PHASE2_IMPLEMENTATION_REPORT.md`
- `accounts/migrations/0029_add_collections_pdf_permission.py`
- `activities/tests_previous_visit.py`
- `contacts/tests_supplier_openpyxl.py`
- `master_data/fonts/DejaVuSans.ttf`
- `master_data/fonts/DejaVuSans-Bold.ttf`
- `master_data/fonts/LICENSE_DEJAVU.txt`
- `master_data/fonts/README.md`
- `master_data/tests_navbar_branding.py`
- `master_data/tests_pdf_unification.py`
- `sales/tests_collection_pdf.py`
- `templates/components/company_brand_logo.html`
- `templates/components/previous_visit_card.html`
- `templates/components/print_document_header.html`

### Removed / Untracked Files
- **Deleted verified-dead templates (3):**
  - `templates/sales/sales_return_order_print.html`
  - `templates/purchases/purchase_order_print.html`
  - `templates/purchases/purchase_return_order_print.html`
- **Untracked generated static build files via `git rm -r --cached staticfiles/` (135 tracked files removed from Git index; local working files preserved and cleanly regenerated via `collectstatic --noinput --clear --ignore=js/tests/*`):**
  - `git ls-files staticfiles/` -> `0` files.

---

## C. Stage-by-Stage Implementation

### Stage 1 — Company Branding + Unified PDF Architecture
- **Dynamic Company Branding:**
  - `master_data/context_processors.py`: Added `_safe_resolve_logo_url(profile)` catching storage/`R2StorageError` exceptions so R2 outages never cause site-wide HTTP 500s. Exports `company_logo_url`, `company_display_name`, and `company_monogram` from cached `CompanyProfile.get_settings()` (zero extra SQL queries).
  - `templates/components/company_brand_logo.html`: Single reusable branding partial (`variant='sidebar'|'topbar'|'login'`) using `object-contain` on clean white containers with `onerror` monogram fallback.
  - `templates/layouts/base.html` & `templates/accounts/login.html`: Dynamic `<link rel="icon">`, dynamic `<title>`, desktop sidebar, mobile drawer, mobile sticky topbar (`lg:hidden`, 375px-safe), and login header.
  - `master_data/services.py`, `master_data/signals.py`, `master_data/admin.py`, `templates/settings/branding_settings.html`: Added `clear_logo=1` support, safe `CompanyProfileAdmin` `logo_thumbnail`/`logo_preview`, and `post_save`/`post_delete`/`save_model` invalidation of both `SettingsService` and `pdf_core.clear_logo_cache()`.
- **Unified PDF Visual System:**
  - Bundled open-license `DejaVuSans.ttf` (756 KB) & `DejaVuSans-Bold.ttf` (704 KB) under `master_data/fonts/` with full Arabic Presentation Forms-B coverage (`U+FE70–U+FEFD`) and `ARABIC LIGATURE ALLAH` disabled in `_build_fast_reshaper()` so names like `عبد الله` render crisply without tofu glyphs across Windows, Linux, and PythonAnywhere.
  - Refactored `master_data/pdf_core.py` as single visual truth: `PDF_THEME` (`12mm` L/R, `12mm` top, `17mm` bottom), `TONE_STYLES`, `create_erp_pdf_doc()`, margin-aligned `NumberedCanvas(margin_x=...)`, Pillow-normalized `_load_logo_flowable()` (PNG/RGBA/JPEG/WEBP flattened cleanly onto `SLATE_50`), `build_erp_header()`, `build_section_banner()`, `build_kpi_strip()`, `build_rtl_table()`, `resolve_footer_user()`, and centralized `pdf_http_response()`.
  - Refactored `master_data/pdf_builder.py`, `master_data/pdf_service.py` (fixing `ar_multiline` & `fmt_money_rtl` on account statements), and `master_data/pdf_views.py` (eliminating duplicate `_pdf_response` body).
  - Created `templates/components/print_document_header.html` and wired it into `templates/sales/sales_order_print.html` and `templates/hr/payroll_payslip.html`; removed the 3 confirmed-dead print templates.

### Stage 2 — Collection Statement PDFs
- **Permissions & Migration:**
  - Registered `sales:collections/pdf` (`إصدار وطباعة بيان / سند التحصيل PDF`) in `accounts/permission_registry.py` under `sales.pages.collections.actions` (total registered permissions: **270** across 14 modules).
  - Added additive, idempotent data migration `accounts/migrations/0029_add_collections_pdf_permission.py` under canonical `ContentType(accounts, role)`, seeding `superadmin` and active roles already holding `sales:orders/pdf` or `sales:collections/export` without modifying custom roles or existing role settings.
  - Updated `accounts/management/commands/setup_permissions.py` (`acc_codenames`).
- **Generators & Endpoints:**
  - `master_data/pdf_service.py`: Added `generate_collection_pdf(collection, fmt='simple', options=None, user=None)` (reusing `build_order_invoice_context()`, separate `can_user_access_object` check on linked `SalesOrder`, indexed `VaultTransaction` + `CustomerTransaction` refs, filename-only attachments, strict opt-in `include_customer_balance` gated on `sales:customers/accounting` + `CustomerAccount` view scope) and `build_collections_list_pdf_payload(qs, f_state, fmt='simple', user=None)` (portrait simple + landscape detailed with Vault × Payment Method breakdown, active totals excluding reversed collections, respecting `DEFAULT_MAX_PDF_ROWS=2500`).
  - `master_data/pdf_views.py` & `sales/urls.py`: Added `collection_pdf` (`GET /sales/collections/<pk>/pdf/`) and `collections_list_pdf` (`GET /sales/collections/pdf/` reusing `_apply_collections_list_filters`), both decorated with `@require_permission("sales:collections/pdf")` and writing `PDF_GENERATED` audit logs.
  - `templates/components/pdf_export_modal.html` & `templates/sales/collections_list.html`: Added `#collectionPdfModal`, `openCollectionPdfModal(pdfUrl, title, mode, canIncludeBalance)`, toolbar `طباعة PDF` button (preserving full active query string), and per-row `more_vert` `طباعة بيان التحصيل PDF` action.
- **Notifications:** Zero new notification events added (confirmed unnecessary).

### Stage 3 — Previous Visit Information During Visit Initiation
- **Shared Service & API (Zero DB Migrations Needed — Existing Composite Indexes Reused):**
  - `activities/services.py`: Added `get_previous_visit_payload(user, contact, exclude_visit_id=None, include_answers=True)` enforcing Decision D1 (`status='finished'`, `approval_status!='disapproved'`, including unsuccessful finished visits with explicit badges `زيارة ناجحة` / `زيارة غير ناجحة` / `مكتملة`, canonical `apply_visits_ordering`, `ScopeResolutionService` `visit` view scope, `preload_visit_qa_product_map`, `Visit.get_qa_display_list`, `extract_visit_notes`, and gated `detail_url`).
  - `activities/views.py` & `activities/urls.py`: Added `GET /visits/api/previous-visit/` (`visit_previous_info_api`) enforcing two-layer authorization (contact access first with non-disclosing empty response, then `visit` view scope), and server-side preload in `visit_detail` for eligible planned visits.
- **Reusable UI & All 3 Entry Points:**
  - Created `templates/components/previous_visit_card.html` with singleton `window.ERPPreviousVisit` (`AbortController`, per-contact cache `Map`, `X-Skip-Global-Loader: 1`, safe `textContent` rendering, non-blocking error fallback).
  - Upgraded `templates/components/visit_answers_modal.html` to `z-[70]`, added XSS-safe DOM/`textContent` `openVisitAnswersModalWithData()`, Arabic empty state (`لا توجد إجابات مسجلة في استبيان هذه الزيارة.`), and capture-phase `Escape` interception preserving underlying start modals and GPS coordinates.
  - Wired into `templates/activities/visit_form.html`, `templates/activities/visit_detail.html` (via XSS-safe `json_script`), and `templates/activities/agenda.html` (async in parallel with GPS; zero extra SQL on initial `/agenda/` load).

### Stage 4 — Repository & Hosting Storage Optimization
- `contacts/services.py`: Replaced the sole `pandas` import (`_read_supplier_entries_from_file`) with `openpyxl.load_workbook(..., read_only=True, data_only=True)` inside `try/finally: wb.close()`, preserving `.xlsx`/`.csv`/`.txt` behavior and raising a clear Arabic `ValidationError` on legacy `.xls`.
- `requirements.txt`: Removed `pandas==2.2.3` and `numpy==2.2.6` (~115.27 MB virtualenv savings), preserving `python-dateutil==2.9.0.post0` and `six==1.17.0` required transitively by `botocore`.
- `scripts/pa_safe_deploy.sh`: Updated `pip install` to `--no-cache-dir` and `collectstatic` to `--noinput --clear --ignore=js/tests/*`.
- Untracked `staticfiles/` (`git rm -r --cached staticfiles/`; `0` tracked files) and verified clean regeneration of all 141 static files (`echarts.min.js`, Django admin assets, zero JS test specs).
- **Hard Gates Respected:** `media/` (86 tracked files) and `__حسابات WEA 2027_.xlsx` (370 KB) remain untouched pending operator verification; Git history untouched.

---

## D. PDF Verification Report

| # | PDF / Print Document Type | Generator / Template | Shared Visual Core | Arabic TTF & RTL | Margins & Aligned Footer | Business Content Preserved | Multi-Page & Preview/Download |
|---|---|---|---|---|---|---|---|
| 1 | Sales Order PDF | `pdf_service.generate_order_pdf` | `pdf_core.py` | `DejaVuSans` embedded + `ar()`/`ar_multiline()` | `12/12/17mm` + `NumberedCanvas` | Verified (`tests_invoice_rtl_and_financials`, `tests_pdf_unification`) | Yes (`repeatRows=1`, inline & `download=1`) |
| 2 | Sales Return PDF | `pdf_service.generate_order_pdf` | `pdf_core.py` | `DejaVuSans` embedded + RTL | `12/12/17mm` + `NumberedCanvas` | Verified (all return fields & totals unchanged) | Yes |
| 3 | Purchase Order PDF | `pdf_service.generate_order_pdf` | `pdf_core.py` | `DejaVuSans` embedded + RTL | `12/12/17mm` + `NumberedCanvas` | Verified (all PO fields & totals unchanged) | Yes |
| 4 | Purchase Return PDF | `pdf_service.generate_order_pdf` | `pdf_core.py` | `DejaVuSans` embedded + RTL | `12/12/17mm` + `NumberedCanvas` | Verified (all PR fields & totals unchanged) | Yes |
| 5 | Customer Account Statement PDF | `pdf_service.generate_account_statement_pdf` | `pdf_core.py` | `DejaVuSans` + **fixed `ar_multiline` & `fmt_money_rtl`** | `12/12/17mm` + `NumberedCanvas` | Verified (opening/running/closing balances intact) | Yes |
| 6 | Vendor Account Statement PDF | `pdf_service.generate_account_statement_pdf` | `pdf_core.py` | `DejaVuSans` + **fixed `ar_multiline` & `fmt_money_rtl`** | `12/12/17mm` + `NumberedCanvas` | Verified (opening/running/closing balances intact) | Yes |
| 7 | Composable Reports PDF | `pdf_builder.render_report_payload_to_pdf` | `pdf_core.py` | `DejaVuSans` embedded + RTL | `12/12/17mm` + portrait/landscape `NumberedCanvas` | Verified (`test_pdf_builder`, `test_pdf_excel_parity`, `include_company_legal_info=False` preserved) | Yes (`DEFAULT_MAX_PDF_ROWS=2500`) |
| 8 | Performance Overview PDF | `pdf_builder.render_report_payload_to_pdf` | `pdf_core.py` | `DejaVuSans` embedded + RTL | `12/12/17mm` + `NumberedCanvas` | Verified (`test_report_headers_and_responsible`, `test_pdf_excel_parity`) | Yes |
| 9 | Financial Dashboard PDF | `pdf_builder.render_report_payload_to_pdf` | `pdf_core.py` | `DejaVuSans` embedded + RTL | `12/12/17mm` + `NumberedCanvas` | Verified (`accounting.tests_dashboard*` passed) | Yes |
| 10 | **Single Collection Statement PDF (New)** | `pdf_service.generate_collection_pdf` | `pdf_core.py` | `DejaVuSans` embedded + RTL | `12/12/17mm` + `NumberedCanvas` | Verified (`sales.tests_collection_pdf` 10/10) | Yes (Simple/Detailed, inline & download) |
| 11 | **Filtered Collections List PDF (New)** | `pdf_service.build_collections_list_pdf_payload` -> `pdf_builder` | `pdf_core.py` | `DejaVuSans` embedded + RTL | `12/12/17mm` Portrait (Simple) / Landscape (Detailed) | Verified (`sales.tests_collection_pdf` 10/10; active totals exclude reversed) | Yes (`DEFAULT_MAX_PDF_ROWS=2500`, inline & download) |
| 12 | HTML Browser Print (Orders/Returns & Payroll Payslip) | `sales_order_print.html`, `payroll_payslip.html` | `print_document_header.html` | Arabic RTL Cairo + `@page { size: A4; margin: 12mm }` | `12mm` CSS print margins + footer bar | Verified (`tests_pdf_unification`, `hr.tests_adjustments_allowance`) | Browser print pagination |

**Remaining PDF Issues:** None identified.

---

## E. Storage Optimization Report (Actual Measurements Only)

| Storage Category | Before Phase 2 | After Phase 2 | Delta / Status | Notes |
|---|---:|---:|---|---|
| **Installed Python dependencies (`pandas` + `numpy`)** | `115.27 MB` (`pandas` 63.73 MB + `numpy` 51.54 MB) | `0 MB` in `requirements.txt` | **~115.27 MB recoverable** on virtualenv after `pip uninstall -y pandas numpy` | `python-dateutil` & `six` retained for `botocore`. |
| **Git-tracked `staticfiles/`** | `135` tracked files (`2.381 MB`) | **`0` tracked files** | **135 files removed from Git index** | Rebuilt cleanly on deploy via `collectstatic --noinput --clear --ignore=js/tests/*` (`141` local files, `2.455 MB`, excluded from Git). |
| **Bundled Arabic TTF Fonts (`master_data/fonts/`)** | `0 MB` | `1.398 MB` (4 files) | `+1.398 MB` | Required for deterministic Arabic PDF rendering on PythonAnywhere Linux. |
| **Local Workspace Total (incl. `.git`, untracked `staticfiles`, caches)** | `141.44 MB` | `153.086 MB` (incl. `__pycache__` from 1,261-test run + fonts) | Tracked source slimmed cleanly | Working-tree `.pyc` caches are gitignored. |
| **Git Metadata (`.git/`)** | `119.07 MB` | `119.056 MB` | Unchanged (by Decision D4 — no history rewrite) | Optional maintenance-window shallow single-branch clone can shrink host `.git/` without rewriting remote history. |
| **Git-tracked `media/` (HARD GATE)** | `5.542 MB` (`86` tracked files) | `5.542 MB` (`86` tracked files) | **Pending Operator Gate** | Preserved until PythonAnywhere `audit_r2_media --check-r2-orphans` confirms `Missing in Active Storage = 0`. |
| **Root Workbook `__حسابات WEA 2027_.xlsx` (HARD GATE)** | `0.370 MB` (`1` tracked file) | `0.370 MB` (`1` tracked file) | **Pending Operator Gate** | Preserved until owner confirms offline archival copy exists. |
| **PythonAnywhere Hosting Disk (~1.3 GB total)** | *Not directly accessible from local workspace* | *Pending live Bash audit* | **Pending Operator Action** | Pip cache (`~/.cache/pip`), old virtualenvs, DB backups, old SQLite files, and legacy local media must be audited on host before cleanup (no fabricated figures). |

---

## F. Testing Report (Executed Commands & Real Results)

All commands below were actually executed in this environment (`DB_ENGINE=sqlite` for Django tests):

| Command | Passed | Failed | Errors | Skipped | Notes |
|---|---:|---:|---:|---:|---|
| `python manage.py check` | PASS | 0 | 0 | 0 | `System check identified no issues (0 silenced).` |
| `python manage.py makemigrations --check --dry-run` | PASS | 0 | 0 | 0 | `No changes detected` |
| `node --test static/js/tests/*.test.mjs` | **15** | 0 | 0 | 0 | All 15 JS tests passed (`194.8ms`). |
| `python manage.py test master_data.tests_navbar_branding master_data.tests_pdf_unification` (via Stage 1 + Stage 2 runs) | **10** | 0 | 0 | 0 | 5 navbar branding + 5 PDF unification tests passed. |
| `python manage.py test sales.tests_collection_pdf` | **10** | 0 | 0 | 0 | All 10 Collection Statement PDF tests passed. |
| `python manage.py test activities.tests_previous_visit` | **10** | 0 | 0 | 0 | All 10 Previous Visit feature tests passed. |
| `python manage.py test contacts.tests_supplier_openpyxl contacts.tests` | **51** | 0 | 0 | 0 | 6 new OpenPyXL/storage safeguard tests + 45 existing contacts tests passed. |
| `python manage.py test master_data.tests_navbar_branding sales.tests accounts.tests_deployment_safety` | **51** | 0 | 0 | 0 | All 51 passed (`270` permissions verified). |
| `python manage.py db_deploy_check` (isolated temp migrated SQLite DB) | Partial (expected on blank DB) | 1 expected | 0 | 0 | Verified `Permissions: OK (270 registered codenames verified)`, `SuperAdmin: OK`, `Accounting COA: OK (37 accounts, auto_post=OFF)`, `System check: 0 issues`. Sole error was missing `id=1` singleton rows on an empty blank DB (already present in live DB). |
| **`python manage.py test --verbosity=1` (Full Suite — 1,261 tests)** | **1,242** | **5** *(pre-existing)* | **14** *(pre-existing)* | 0 | **100% of all 36 new Phase 2 tests and every test covering modified Phase 2 features passed.** All 19 failures/errors are confirmed pre-existing on base commit `6ee24d3` (details below). |

### Breakdown of Pre-Existing Failures/Errors in Full Suite (Zero Caused by Phase 2)
1. `treasury.tests.VaultBalanceExceedingPaymentTestCase` (**13 errors**): Pre-existing `Permission.MultipleObjectsReturned` in `treasury/tests.py:1038` caused by legacy migrations `accounts.0005` + `accounts.0021`/`0022` creating 2 `Permission` rows under different `ContentType`s on fresh test DBs. (Our new `accounts.0029` explicitly queries `.order_by('id').first()` and creates zero duplicates.)
2. `reports.tests.test_visit_analytics_phase2.test_security_tampered_and_malformed_query_params` (**1 error**): Pre-existing `KeyError: 'endblock'` in untouched `templates/settings/report_groups_settings.html`.
3. `activities.tests.VisitsScopeGbsTests.test_02_contact_and_address_brick_relationships` (**1 failure**) & `master_data.tests_contact_classifications.test_contact_create_edit_and_admin_enforce_validation` (**1 failure**): Pre-existing legacy test fixtures posting `'customer_category': 'A'` after `contacts.0016` replaced choices with `HH..LL`.
4. `activities.tests_plan_editing_and_copy.test_multiselect_and_smart_search_filters_on_edit_and_copy_pages` (**1 failure**): Pre-existing assertion for `'account_type_multiselect.js'` retired in a prior commit (`AGENTS.md` Rule 37).
5. `hr.tests_improvements.test_employees_list_defaults_to_active_and_respects_all_and_specific_status` (**1 failure**): Pre-existing in untouched `hr/`.
6. `hr.tests_vacation_rules_settings.test_per_leave_type_restrictions_...` (**1 failure**): Pre-existing year-end date-sensitivity on `2026-12-30` where `today + 5 days` crosses into 2027, triggering the cross-year leave validation before the min-notice check.

---

## G. Documentation Report

All 9 authoritative documentation files were updated AND contradictory/obsolete sections were pruned:

1. `AGENTS.md`: Added Rule 39 covering Dynamic Company Branding, Unified PDF Core & bundled Arabic TTFs, Collection Statement PDFs (`sales:collections/pdf`, 270 permissions), Previous Visit Info (D1), and Storage Optimization (`openpyxl`, untracked `staticfiles/`, `--no-cache-dir`).
2. `docs/ARCHITECTURE.md`: Updated permission count (`270`), pruned contradictory legacy `8 Standalone Reports` & `analysis`/`daily`/`detailed` subsections, and documented Unified PDF Core, Dynamic Branding, Previous Visit Service, and `openpyxl`/staticfiles hygiene.
3. `docs/AUTHORIZATION.md`: Updated permission catalog count to **270** (`accounts.0029`), documented `sales:collections/pdf` & Collection PDF DataScope/balance gates, and documented Previous Visit API two-layer authorization.
4. `docs/BUSINESS_LOGIC.md`: Replaced obsolete Section 17 ("8 Standalone Reports") with authoritative rules for **Previous Visit Selection (Decision D1)** and **Collection Statement PDFs (Decision D2)** while confirming unchanged financial rules.
5. `docs/API_REFERENCE.md`: Pruned retired standalone/performance export endpoints and documented `GET /visits/api/previous-visit/`, `GET /sales/collections/<pk>/pdf/`, and `GET /sales/collections/pdf/`.
6. `docs/UI_UX_GUIDE.md`: Pruned contradictory Phase 2.4 section and documented `company_brand_logo.html`, mobile topbar logo, `previous_visit_card.html`, `visit_answers_modal.html` (`z-[70]`, XSS-safe DOM rendering, Escape handling), `#collectionPdfModal`, and `print_document_header.html`.
7. `docs/DEPLOYMENT.md`: Updated `db_deploy_check` count (`270`), corrected Static & Media File Mapping to `r2_strict`, updated retired `/finance/statements/` verification steps, and added Section 10 (Storage Optimization, R2 Parity Hard Gate & Backup Retention).
8. `docs/DEPLOYMENT_CHECKLIST.md`: Removed obsolete `git checkout -- staticfiles/` workaround, documented `--no-cache-dir` / `collectstatic --noinput --clear`, one-time `pandas`/`numpy` uninstall, and periodic R2/disk/backup checks.
9. `docs/TESTING.md`: Fixed stale `reports` table row & Phase 2.4 reference and registered all 5 new Phase 2 test suites (`36` new tests).

---

## H. Security and Performance Report

- **RBAC & Settings Authority:** `sales:collections/pdf` lives in `accounts/permission_registry.py`, surfaces in Role Settings → Sales → Collections, and is enforced server-side via `@require_permission`. Zero hardcoded role-name checks introduced.
- **DataScope & IDOR Protection:**
  - Single Collection PDF verifies `get_scoped_queryset(..., 'collection', 'view')`, `can_user_access_object(collection, 'view')`, separate `can_user_access_object(sales_order, 'view')`, and strict opt-in `sales:customers/accounting` + `CustomerAccount` view scope before exposing overall customer balances.
  - Filtered Collections List PDF reuses `_apply_collections_list_filters` so tampered `customer`/`vault`/`area`/`brick` IDs fail closed.
  - Previous Visit API enforces Contact access first (returning identical non-disclosing `{'has_previous': False, 'visit': None}` for missing or out-of-scope contacts) and independently enforces `visit` view DataScope (`OWN` / `AREA` / `ALL`).
- **XSS & Data Exposure Protection:**
  - `visit_answers_modal.html::openVisitAnswersModalWithData` builds DOM strictly via `document.createElement` + `textContent` (zero raw `innerHTML` on user-entered answers).
  - `visit_detail.html` serializes preloaded previous-visit data via Django's `|json_script` filter (safe against `</script>` breakouts).
  - Collection PDFs render attachment filenames only (zero private R2 URLs or storage keys).
  - `company_context` shields all pages from R2 storage exceptions when resolving `company_logo_url`.
- **Query & Frontend Performance:**
  - `collections_list_pdf` executes bounded queries (`<= 18` SQL queries even with 19+ collections; verified via `CaptureQueriesContext`) and enforces `DEFAULT_MAX_PDF_ROWS=2500`.
  - `visit_previous_info_api` executes bounded queries (`<= 15` SQL queries with multi-question & `suggested_products` resolution) reusing existing composite `Visit` indexes (no migration) and adds **zero** initial SQL queries to `/agenda/`.
  - `ERPPreviousVisit` uses per-slot `AbortController`, in-memory `Map` caching, and `X-Skip-Global-Loader: 1` so visit initiation and GPS capture are never blocked.

---

## I. Outstanding Operator Actions (Hard-Gated — Not Executed Locally)

1. **PythonAnywhere Disk Audit (Read-Only):** Run on PythonAnywhere Bash to measure actual 1.3 GB breakdown (`.cache/pip/`, virtualenvs, backups, legacy media, old SQLite files):
   ```bash
   du -h --max-depth=2 /home/Projecting | sort -hr | head -n 40
   ```
2. **Cloudflare R2 Media Parity Hard Gate (Before Any `media/` Cleanup):**
   ```bash
   /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py audit_r2_media --check-r2-orphans
   ```
   - Proceed to untrack local `media/` from Git ONLY after verifying `Missing in Active Storage = 0` (if any files are missing, migrate them to R2 with `--verify` and re-audit first).
3. **Owner Offline Copy Confirmation for `__حسابات WEA 2027_.xlsx`:** Confirm an offline archival copy exists before running `git rm --cached "__حسابات WEA 2027_.xlsx"`.
4. **Production Virtualenv & Backup Cleanup (After Deploy):**
   ```bash
   # Reclaim ~115 MB virtualenv + pip cache space after deploying openpyxl replacement:
   /home/Projecting/.virtualenvs/myenv/bin/python -m pip uninstall -y pandas numpy
   rm -rf /home/Projecting/.cache/pip

   # Audit backups safely before any cleanup (always keep latest verified backup):
   /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_backup_list
   /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_verify_backup --latest
   /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_backup_clean   # dry-run first
   ```

---

## J. Deployment Readiness Sequence

After reviewing and committing changes on `main` and pushing `origin main`, deploy on PythonAnywhere Bash using:

```bash
cd /home/Projecting/WEA
sed -i 's/\r$//' /home/Projecting/WEA/.env
INSTALL_DEPS=1 bash /home/Projecting/WEA/scripts/pa_safe_deploy.sh
```

**Execution guarantees & precautions:**
1. `pa_safe_deploy.sh` verifies `DJANGO_ENV=production` and a clean tracked working tree, pulls `origin/main` fast-forward only, and installs dependencies with `--no-cache-dir`.
2. Creates and checksum-verifies a pre-deploy MySQL backup (`db_backup` + `db_verify_backup --latest`) before applying additive migration `accounts.0029_add_collections_pdf_permission`.
3. Runs non-destructive `sync_permissions --no-audit` and `seed_notification_rules` (preserving all customized Role Settings and notification rules).
4. Rebuilds `staticfiles/` cleanly via `collectstatic --noinput --clear --ignore=js/tests/*` **before** touching the WSGI file (`projecting_pythonanywhere_com_wsgi.py`).
5. Runs `db_check` and `db_deploy_check` (verifying all **270** permissions, active `superadmin`, COA, and singleton settings).
6. **Note on first deploy after untracking `staticfiles/`:** Because `git pull` removes the 135 previously tracked `staticfiles/` entries before Step 7 runs `collectstatic --noinput --clear`, expect a brief few-second window during deploy until Step 7 finishes rebuilding `staticfiles/` and Step 8 reloads WSGI. Do not run `setup_permissions` on production.

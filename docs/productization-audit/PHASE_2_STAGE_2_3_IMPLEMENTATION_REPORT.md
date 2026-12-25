# Phase 2B — Combined Stage 2 & Stage 3 Implementation Report
## (WEA Isolation `P0-01` + `REV-011` + White-Labeling `P1-01` + Local Assets & Bundled PDF Fonts `P1-05`)

- **Date:** 2026-12-25
- **Branch:** `feat/p0-hardening-baseline` (Baseline prior to Stage 2/3: `6ee24d3` → Stage 1A–1D locked; working commits `14d073f` / `ab17f08` + remaining working-tree query-complexity refinement + this report)
- **Verdict:** **PASS — Stage 2 (`P0-01`, `REV-011`) and Stage 3 (`P1-01`, `P1-05`) Complete & Empirically Verified**
- **Database Isolation:** Strictly isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`). Zero connections to `Projecting$WEA` (production) or `wea_local`.

---

## 1. Executive Summary

Stages 2 and 3 were executed together in a single cohesive pass so `CompanyProfile`, core chrome templates, print layouts, PDF/Excel generators, notification formatters, CSS theme tokens, and self-hosted frontend/PDF assets were refactored cleanly once with zero double work.

| Verification Gate | Command / Scope | Empirical Result |
|---|---|---|
| Django System Check | `python manage.py check` | **0 issues (0 silenced)** (`models.W036` removed from `config/settings.py`) |
| Migration Drift Check | `python manage.py makemigrations --check --dry-run` | **`No changes detected`** |
| Local Tailwind CSS Build | `npm run build:css` (`tailwindcss@3.4.17`) | **Built `static/css/app.min.css` (89,744 bytes minified)** |
| JavaScript Unit Tests | `node --test static/js/tests/*.mjs` | **15 / 15 passed (0 failed)** |
| Focused Stage 2 & 3 + Regression Suite | `tests_stage_2_3_branding_assets`, `tests_branding_default_branch`, `accounting.tests_dashboard`, `hr.tests_audit_remediation`, `test_report_headers_and_responsible`, `test_visit_analytics_phase2` | **All passed (0 failures, 0 errors)** |
| Full Isolated Django Test Suite | `python manage.py test --verbosity=1` (`:memory:` SQLite) | **1,263 / 1,263 passed in 763.973s (0 failures, 0 errors)** |

---

## 2. Inventory of Removed, Added, and Modified Files

### 2.1 Untracked Sensitive Files (Git Index Cleanup via `git rm --cached`)
- Untracked `__حسابات WEA 2027_.xlsx` (0 tracked `.xlsx` files remain in `git ls-files`)
- Untracked all 86 legacy files under `media/` (0 tracked `media/` files remain in `git ls-files`)
- Updated `.gitignore` to ignore `node_modules/` alongside `*.xlsx`, `media/`, `backups/`, `logs/`, `secrets/`, and `db.sqlite3`.

### 2.2 Removed WEA-Only Scripts, Modules & Exclusive Tests
- `master_data/wea_data/` (entire package: `__init__.py`, `constants.py`, `import_service.py`, `reconciliation_service.py`, `reset_service.py`, `utils.py`)
- `master_data/wea_integration_service.py`
- `master_data/management/commands/wea_reset.py`
- `master_data/management/commands/wea_import.py`
- `master_data/management/commands/wea_reconcile.py`
- `master_data/management/commands/integrate_wea_data.py`
- `master_data/management/commands/reconstruct_wea_financials.py`
- `master_data/tests_wea_data.py`
- Removed `WeaDataIntegrationTests` from `master_data/tests.py` and `test_contact_6489_completely_frozen_during_address_merge` from `contacts/tests.py`.

### 2.3 New Files Added
- **Formatting & Dynamic Theme Engine:** `master_data/formatting.py` (`format_money`, `get_currency_symbol`, `get_currency_code`, `get_export_prefix`, `build_export_filename`, `build_brand_palette`, strictly read-only `get_company_profile_safe`)
- **Additive Migration:** `master_data/migrations/0022_companyprofile_whitelabel_and_neutral_defaults.py`
- **Shared Template Partials:**
  - `templates/components/brand_theme_vars.html` (injects `:root` hex & RGB channel CSS variables plus `window.ERP_BRAND_COLOR`, `window.ERP_CURRENCY_SYMBOL`, `window.ERP_CURRENCY_CODE`)
  - `templates/components/leaflet_assets.html` (page-scoped local Leaflet 1.9.4 include)
- **Local Frontend Build & Self-Hosted Assets (`P1-05`):**
  - `package.json`, `package-lock.json`, `tailwind.config.js`, `static/css/src/app.css`
  - `static/css/app.min.css` (compiled, minified Tailwind v3 CSS wired to `rgb(var(--brand-*-rgb) / <alpha-value>)`)
  - `static/css/fonts.css` (self-hosted `@font-face` declarations with zero external URLs)
  - `static/fonts/cairo/cairo-1.woff2`, `cairo-2.woff2`, `cairo-3.woff2` (SIL OFL 1.1)
  - `static/fonts/material-symbols/MaterialSymbolsOutlined.woff2` (Apache 2.0)
  - `static/fonts/dejavu/DejaVuSans.ttf`, `DejaVuSans-Bold.ttf` (DejaVu/Bitstream Vera open-source license — verified **0 missing reshaped Arabic Presentation Forms glyphs** out of 5,918/5,898 cmap glyphs for ReportLab PDFs)
  - `static/libs/leaflet/leaflet.css`, `leaflet.js`, `images/{marker-icon,marker-icon-2x,marker-shadow,layers,layers-2x}.png` (Leaflet 1.9.4, BSD-2-Clause)
- **Automated Verification Suite:** `master_data/tests_stage_2_3_branding_assets.py` (11 comprehensive tests covering Zero-Leak, Multi-Brand Swap, Zero-CDN, and OS-Independent Bundled Arabic PDF rendering)
- **Report:** `docs/productization-audit/PHASE_2_STAGE_2_3_IMPLEMENTATION_REPORT.md`

### 2.4 Key Modified Files by Workstream
- **Stage 2 (`P0-01` + `REV-011`):**
  - `config/settings.py`: removed obsolete `'models.W036'` from `SILENCED_SYSTEM_CHECKS`.
  - `contacts/services.py`: removed `FROZEN_CONTACT_SERIALS = (6489,)` and `#6489` bypass.
  - `catalog/views.py`: replaced `'WEA'` auto-category creation with `ProductCategory.objects.get_or_create(code='GENERAL', defaults={'name': 'عام'})`.
  - `accounts/views.py`: replaced hardcoded `@wea.com` login suffix with optional `CompanyProfile.login_domain_suffix`.
  - `accounts/services.py`: replaced `historical_archive@wea.com` with `archive@system.local` (gracefully resolving existing `historical_archive@wea.com` rows on upgraded legacy DBs and protecting both from deletion).
  - `hr/management/commands/hr_bootstrap_employees.py`: replaced `WEA-EXEC/ADMIN/COMM` with `ORG-EXEC/ADMIN/COMM`, defaulted `--sheet` to `''` (auto-selecting active worksheet), stripped hardcoded real office address/coordinates.
  - `accounting/management/commands/accounting_init_opening_balances.py`: neutralized `reconstruct_wea_financials` & preview heading and used dynamic `CompanyProfile.currency`.
  - `static/js/notifications_client.js` & `templates/layouts/base.html`: renamed `wea_erp_*` / `wea_sidebar_expanded` storage keys to `erp_*` with clean one-way read fallback.
  - Updated affected unit test expectations in `accounts/tests.py`, `accounts/tests_stage_1b_security.py`, `accounting/tests_dashboard.py`, `hr/tests_audit_remediation.py`, `master_data/tests_branding_default_branch.py`, and `reports/tests/test_report_headers_and_responsible.py`.
- **Stage 3A (`P1-01`):**
  - `master_data/models.py`, `master_data/services.py`, `master_data/views.py`, `templates/settings/branding_settings.html`: added and exposed `short_name`, `tagline`, `currency_symbol`, `primary_color`, `export_prefix`, `country_code`, `phone_country_code`, `login_domain_suffix`, `week_start_day`, `default_timezone` with validation and `SecurityAuditLog`.
  - `master_data/context_processors.py` & `master_data/templatetags/erp_tags.py`: injected request-cached `company`, `brand_palette`, `brand_initials`, `currency_symbol`, `currency_code`, plus `|money` filter and `{% currency_symbol %}` tag.
  - `config/urls.py`, `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `templates/admin/index.html`, and 4 print templates (`sales_order_print.html`, `sales_return_order_print.html`, `purchase_order_print.html`, `purchase_return_order_print.html`): dynamic white-label chrome & print rendering.
  - `master_data/pdf_core.py`, `master_data/pdf_builder.py`, `master_data/pdf_service.py`, `master_data/excel_utils.py`, `master_data/excel_import_engine.py`, `accounting/{dashboard_service,views,views_dashboard}.py`, `hr/views.py`, `notifications/formatters.py`: dynamic company name, `primary_color`, `currency_symbol`, and `export_prefix`.
  - Bulk template & runtime sweeps: **1,362** arbitrary `#27bebe`/hover hex Tailwind classes converted across **94 templates** (+ 9 inline CSS/JS/SVG templates, `activities/forms.py`, `contacts/views.py`, 4 JS modules); **488** hardcoded `ج.م` replaced across **79 templates**; **290** runtime `ج.م` strings replaced across **28 Python service/view/report files** (all AST-verified).
- **Stage 3B (`P1-05`):**
  - Removed all runtime CDN `<link>` / `<script>` references from `base.html`, `login.html`, `admin/base_site.html`, `location_picker.html`, `dashboard/home.html`, and all 4 print templates.
  - Removed global Leaflet loading from `base.html`; loaded local Leaflet only on map-enabled pages (`contact_detail.html`, `hr/attendance_list.html`, and lazy-loaded inside `location_picker.html`).
  - Updated `master_data/pdf_core.py::_ensure_arabic_fonts()` to prioritize bundled `static/fonts/dejavu/DejaVuSans.ttf` & `DejaVuSans-Bold.ttf` ahead of OS font paths.

---

## 3. Migration & Existing Database Compatibility Verification

- **New Migration:** `master_data/migrations/0022_companyprofile_whitelabel_and_neutral_defaults.py`
  - **10 Additive `AddField` operations on `CompanyProfile`:** `short_name`, `tagline`, `currency_symbol` (`default='ج.م'`), `primary_color` (`default='#0d9488'`), `export_prefix` (`default='ERP'`), `country_code` (`default='EG'`), `phone_country_code` (`default='+20'`), `login_domain_suffix` (`default=''`), `week_start_day` (`default=5`), `default_timezone` (`default='Africa/Cairo'`).
  - **7 Default-Only `AlterField` operations:** neutralizes `CompanyProfile` (`company_name`, `commercial_registry`, `tax_id`, `phone`, `address`, `email`) and `DataSyncConfig.service_account_email` defaults for **new** installations only.
  - **Populated-DB Safety:** Contains zero `RunPython` mutations and zero destructive DDL; existing WEA or customer `CompanyProfile` rows retain 100% of their saved company name, legal IDs, phone, address, email, and logo untouched.
  - **Historical Migrations Preserved:** `master_data/migrations/0001_initial.py` and `0003_*` were NOT edited in-place.

---

## 4. Residual Grep Audit Counts (Active Codebase, Excl. Historical `migrations/` & `docs/`)

| Audit Metric | Scope | Residual Count | Notes |
|---|---|---:|---|
| Tracked `.xlsx` files in Git index | `git ls-files '*.xlsx' '*/*.xlsx'` | **0** | Clean |
| Tracked `media/` files in Git index | `git ls-files media/` | **0** | Clean |
| External CDN URLs (`tailwindcss`, `fonts.googleapis`, `fonts.gstatic`, `unpkg`, `jsdelivr`, `cdnjs`) | `templates/**/*.html` + `static/css/fonts.css` | **0** | Zero runtime CDN dependencies |
| Hardcoded `#27bebe` / `27BEBE` | All templates, JS, CSS, and non-test Python | **0** | 100% replaced by CSS variables / `brand-*` / `CompanyProfile.primary_color` |
| WEA Legal PII (`184791`, `978-339-684`, `01111787179`, `01024070412`, `حدائق الأهرام`, `wea.pharm2020`, `mandoby-app.iam.gserviceaccount.com`) | All non-test Python, HTML, JS, CSS | **0** | Clean |
| Hardcoded `WEA` / `WEA Pharma` text | All `templates/**/*.html` | **0** | Clean |
| Literal `ج.م` in HTML templates | All `templates/**/*.html` | **2** | Both intentional non-display defaults: `placeholder="ج.م"` in `branding_settings.html:106` and `default:'ج.م'` fallback in `brand_theme_vars.html:33` |
| Literal `ج.م` in non-test, non-model/admin Python | Runtime services/views/commands | **9** (in 7 files) | 3 intentional defaults/sanitizers (`formatting.py` constant, `services.py` blank fallback, `excel_import_engine.py` input stripper) + 6 minor CLI/import/search strings (non-UI/legacy) |

*(Note: Static Django model `verbose_name` strings in `*/models.py` and `*/admin.py` were intentionally left untouched in this stage to avoid generating dozens of noisy label-only migrations across 13 apps.)*

---

## 5. Performance / Regression Note Resolved During Full-Suite Verification

During the first full-suite run (`1,262/1,263`), `reports.tests.test_visit_analytics_phase2.Phase2VisitAnalyticsAndSettingsTests.test_query_complexity_is_constant_with_representative_count` caught an extra 4 SQL queries (`37 != 33`) on the first call when `CompanyProfile(id=1)` had not yet been created, because `get_company_profile_safe()` called `CompanyProfile.get_settings()` (which ran `get_or_create(id=1)`) and `reports/services.py` invoked `_curr()` three separate times.

**Resolution:**
1. Made `master_data/formatting.py::get_company_profile_safe()` strictly **read-only** (reuses `SettingsService._get_cache()` when available and queries `CompanyProfile.objects.filter(id=1).first()` without implicit writes).
2. Deduplicated the currency symbol lookup to a single `_curr()` call in `reports/services.py`.
3. Re-ran the full isolated SQLite suite (`1,263 / 1,263 OK in 763.973s`).

---

## 6. Frozen & Out-of-Scope Boundaries Confirmed

- **Stage 4 (`P1-02` Module Entitlements, `P1-06` Industry Presets), Stage 5 (`P1-04` Docker/Storage), Stage 6 (`P1-03`/`P1-07`/`P1-08`):** Not started.
- **Unapproved Accounting Policies:** Tax-After-Order-Discount and GRNI (`2150`) remain **100% untouched** pending Owner + CPA sign-off.
- **Database Safety:** Zero connections to `Projecting$WEA` or `wea_local`.

---

## 7. Recommended Git Commands

Most Stage 2 & 3 files are already committed on `feat/p0-hardening-baseline` (`ab17f08`). To commit the remaining query-complexity fix (`master_data/formatting.py`, `reports/services.py`) and this report cleanly:

```powershell
git status
git add master_data/formatting.py reports/services.py docs/productization-audit/PHASE_2_STAGE_2_3_IMPLEMENTATION_REPORT.md
git diff --cached --stat
git commit -m "chore(stage2-3): finalize read-only formatting lookup and Stage 2/3 implementation report"
git status
git log -n 3 --oneline
```

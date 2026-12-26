# Phase 2B — Stage 6B Implementation Report (`P1-03`: Restore Accounting General Ledger Web UI)

**Date:** 2026-12-26  
**Branch:** `feat/p0-hardening-baseline` (working tree unstaged for manual review; includes Stage 6A + Stage 6B changes since base HEAD `22349c7`)  
**Scope:** Restore Accounting General Ledger Web UI (`P1-03`): Financial Statements (6 tabs + HTML/PDF/Excel exports), Chart of Accounts CRUD, Manual Journal Entries CRUD/Post/Reverse, Fiscal Years/Periods & Year-End Closing Wizard, Accounting Settings GL Mappings, Permissions, Navigation & Breadcrumbs.  
**Verification Database:** Isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`) — zero production or `wea_local` contact.

---

## 1. Executive Summary

Stage 6B (`P1-03`) is complete and verified across all quality gates:

| Gate | Command / Scope | Result |
|---|---|---|
| Tailwind Local CSS Build | `npm run build:css` | **PASS** (`static/css/app.min.css` rebuilt in `3.457s`, 0 CDN deps) |
| Template Hygiene Sweep | `#27bebe`, hardcoded `ج.م`, CDNs, `alert()`/`confirm()` across all 8 accounting templates | **PASS** (`0` hits) |
| Django System Check | `python manage.py check` | **PASS** (`0 issues (0 silenced)`) |
| Migration Drift Check | `python manage.py makemigrations --check --dry-run` | **PASS** (`No changes detected`) |
| JavaScript Unit Tests | `node --test static/js/tests/*.mjs` | **PASS** (`15/15`) |
| Stage 6B + 6A + Accounting Suite | `python manage.py test accounting.tests_stage_6b_gl_ui master_data.tests_stage_6a_commercial_workflows accounting` | **PASS** (`90/90` in `39.850s`) |
| Full Isolated Django Suite | `python manage.py test --verbosity=1` | **PASS** (`1,291/1,291` in `781.693s`, 0 failures, 0 errors) |

---

## 2. Implemented Capabilities (`P1-03`)

### 2.1 Restored Financial Statements UI & HTML / PDF / Excel Exports (`/finance/statements/`, `/finance/statements/export/`)
- Removed the unconditional `302` redirect in `accounting/views.py` and implemented `accounting_statements` and `accounting_statements_export` in `accounting/views_gl.py` + `templates/accounting/statements.html`.
- All **6 tabs** render HTTP `200` directly and export with full **HTML / PDF / Excel parity** via `render_report_payload_to_pdf` and `export_structured_report_excel` using `company.export_prefix` and `company.currency_symbol`:
  1. **Trial Balance (`ميزان المراجعة`)** — `FinancialReportingService.get_trial_balance(...)` with clickable Account Ledger drill-down links.
  2. **Monthly GL P&L (`قائمة الدخل الشهرية`)** — `FinancialReportingService.get_monthly_pnl(...)` with year and expense-category filtering + auto-post/pre-cutover notices.
  3. **Balance Sheet (`الميزانية العمومية`)** — `FinancialReportingService.get_balance_sheet(...)` (enriched with `account_id` for direct Account Ledger drill-down).
  4. **Cash Flow (`التدفقات النقدية`)** — `FinancialReportingService.get_cash_flow(...)` (accessible to both `accounting:reports/view` AND `accounting:cashflow/view`).
  5. **Subledger Reconciliation (`مطابقة الدفاتر المساعدة`)** — `FinancialReportingService.get_subledger_reconciliation(...)` comparing live GL control balances vs. AR, AP, Vaults, Inventory WAC, Vault Advances, and Salaries Payable.
  6. **Account Ledger (`كشف حساب أستاذ`)** — New `FinancialReportingService.get_account_ledger(account_id, date_from, date_to)` in `accounting/reporting_service.py` returning opening balance before `date_from`, chronological posted/reversed `JournalEntryLine`s with running balance, period debits/credits, and closing balance.

### 2.2 Chart of Accounts Web UI (`/finance/accounts/*`)
- Added `ChartOfAccountsService` (`create_account`, `update_account`, `toggle_active`, `delete_account`) in `accounting/posting_service.py` inside `@transaction.atomic` with `SecurityAuditLog`.
- Added views in `accounting/views_gl.py` and templates `templates/accounting/accounts_list.html` and `templates/accounting/account_form.html`:
  - Hierarchical grouped view by account type (`asset`, `liability`, `equity`, `revenue`, `expense`), search, active/inactive filtering, live SQL-aggregated account balance, and direct Account Ledger links.
  - Strict protection on `is_system=True`, `is_control_account=True`, and accounts referenced by `AccountingSettings` (blocks code/type mutation, deactivation, and deletion), plus circular-parent rejection and deletion blocking when child accounts, `JournalEntryLine`s, or linked vouchers/vaults exist.

### 2.3 Manual Journal Entries Web UI (`/finance/journals/*`)
- Extended `AccountingPostingService` with `update_draft_entry()` and `delete_draft_entry()` (strictly rejecting edits/deletions of `posted` or `reversed` entries).
- Added views (`accounting_journals_list`, `accounting_journals_export`, `accounting_journal_create`, `accounting_journal_detail`, `accounting_journal_pdf`, `accounting_journal_edit`, `accounting_journal_post`, `accounting_journal_reverse`, `accounting_journal_delete`) and templates (`journals_list.html`, `journal_form.html`, `journal_detail.html`):
  - Dynamic multi-line DR/CR form with live client-side balanced-totals badge, optional `contact`/`area` analytical tagging, Save Draft or Post Now, and server-side validation (`DR == CR`, open fiscal period, ≥2 lines, active non-control accounts, `DocumentSequenceService` numbering).
  - Immutable posted entries: reverse-only workflow via `AccountingPostingService.reverse_journal_entry()` with reason modal and cross-linked original ↔ reversing entries.

### 2.4 Fiscal Years, Periods & Year-End Closing Wizard (`/finance/periods/*`)
- Extended `FiscalPeriodService` in `accounting/posting_service.py`:
  - `create_fiscal_year(year, user)` — creates a new `FiscalYear` and auto-generates all 12 monthly `FiscalPeriod`s with `FISCAL_YEAR_CREATED` audit log.
  - `close_fiscal_year(fiscal_year, actor, retained_earnings_account=None, closing_date=None, close_open_periods=False)` — atomically validates no drafts exist, guards against double-closing, zeroes out every non-zero `revenue` and `expense` account for the fiscal year, posts a balanced `source_type='year_end_closing'` `JournalEntry` transferring exact Net Profit/Loss to Retained Earnings (`3200` / configured `AccountingSettings.retained_earnings_account`), closes all periods, marks `FiscalYear.is_closed = True`, and logs `FISCAL_YEAR_CLOSED`.
- Added views and `templates/accounting/periods_list.html` with expandable period tables, Create Fiscal Year modal, Close/Reopen period actions, and Year-End Closing Wizard modal.

### 2.5 `AccountingSettings` GL Mappings & Dead Config Cleanup
- **Additive Schema Migration:** `accounting/migrations/0008_stage6b_gl_settings_and_closing_source.py` adds nullable `AccountingSettings.owner_drawings_account`, nullable `AccountingSettings.retained_earnings_account`, and `'year_end_closing'` choice on `JournalEntry.source_type` (both FKs auto-seeded in `AccountingSeedService` to `'3400'` and `'3200'`).
- **`accounting/erp_integration.py`:** Replaced hardcoded `'3400'` in `on_vault_manual_tx` with `cfg.owner_drawings_account or '3400'` (100% backward-compatible on existing DBs).
- **`/settings/accounting/` (`accounting/views_dashboard.py`, `templates/accounting/settings_accounting.html`):**
  - Exposed `cutover_date` on Tab 1 (`general`).
  - Added Tab 2 (`gl_mappings` — `ربط حسابات الأستاذ العام`) exposing all 22 `AccountingSettings` GL account FKs with active-account and account-type validation + `SecurityAuditLog`.
  - Non-destructively hid deprecated `AccountingSettings.payroll_expense_presentation` from UI and POST handler and annotated it `# DEPRECATED (no-op)` in `accounting/models.py` (no destructive `RemoveField`).

---

## 3. Permissions, Navigation & Breadcrumbs

### 3.1 Permissions (`276` total registered; `+7` additive Stage 6B GL permissions)
Seeded via `accounts/permission_registry.py`, `accounts/management/commands/setup_permissions.py`, and additive migration `accounts/migrations/0029_seed_accounting_gl_permissions.py` (assigned to canonical `superadmin` and `accountant` roles under `ContentType(accounting, account)`):
- `accounting:accounts/view` — عرض شجرة ودليل الحسابات العامة
- `accounting:accounts/manage` — إنشاء وتعديل وتعطيل وحذف الحسابات المخصصة في دليل الحسابات
- `accounting:journals/list` — عرض سجل قيود اليومية العامة وتفاصيلها
- `accounting:journals/create` — إنشاء وتعديل المسودات وترحيل قيود اليومية اليدوية
- `accounting:journals/reverse` — عكس قيود اليومية المرحلة
- `accounting:periods/view` — عرض السنوات والفترات المحاسبية
- `accounting:periods/manage` — إنشاء السنوات المالية وإغلاق وإعادة فتح الفترات وإقفال السنة المالية

**`accounting:cashflow/view` disposition:** Retained and wired into active runtime enforcement on `/finance/statements/?tab=cash_flow` (users holding `accounting:cashflow/view` without `accounting:reports/view` receive `200` on `tab=cash_flow` and `403` on all other statement tabs), eliminating dead permission status while preserving 100% backward compatibility with existing role assignments.

### 3.2 Sidebar Navigation & Breadcrumbs
- **`templates/layouts/base.html` & `master_data/templatetags/erp_tags.py`:** Added permission-gated, module-gated links under `الحسابات والمصروفات` for القوائم المالية (`/finance/statements/`), دليل الحسابات (`/finance/accounts/`), القيود اليومية (`/finance/journals/`), and السنوات والفترات المالية (`/finance/periods/`).
- **`master_data/breadcrumbs.py`:** Registered all 8 new GL routes (`accounting_accounts_list`, `accounting_account_create`, `accounting_account_edit`, `accounting_journals_list`, `accounting_journal_create`, `accounting_journal_detail`, `accounting_journal_edit`, `accounting_periods_list`) plus `gl_mappings` tab label on `accounting_settings`. Verified 100% by `test_all_breadcrumbs_resolve_reverse_and_use_registered_permissions`.

---

## 4. Scope Boundaries Confirmed Untouched

- **6 Deferred Backend-Only Models:** `RevenueVoucher`, `VendorBill` (`/finance/vendor-bills/` verified HTTP `404`), `accrued` expense mode, `EndOfServiceSettlement`, `VisitSampleItem`, and `VisitExpense` remain strictly untouched (no web UI built).
- **Frozen Accounting Policies:** Tax-After-Order-Discount and GRNI (`2150`) remain strictly untouched pending Owner + CPA sign-off.
- **Future Stages:** Stage 7 (`P1-09` documentation rewrite & release packager) and Phase 3 (`seed_demo_company`) were not started.

---

## 5. Stage 6B File & Migration Inventory

### New Files (11)
- `accounting/migrations/0008_stage6b_gl_settings_and_closing_source.py` (additive schema migration)
- `accounts/migrations/0029_seed_accounting_gl_permissions.py` (additive data migration)
- `accounting/views_gl.py`
- `accounting/tests_stage_6b_gl_ui.py`
- `templates/accounting/statements.html`
- `templates/accounting/accounts_list.html`
- `templates/accounting/account_form.html`
- `templates/accounting/journals_list.html`
- `templates/accounting/journal_form.html`
- `templates/accounting/journal_detail.html`
- `templates/accounting/periods_list.html`

### Modified Files (Stage 6B)
- **Backend & Services:** `accounting/models.py`, `accounting/posting_service.py`, `accounting/reporting_service.py`, `accounting/erp_integration.py`, `accounting/urls.py`, `accounting/views.py`, `accounting/views_dashboard.py`
- **Permissions, Nav & Breadcrumbs:** `accounts/permission_registry.py`, `accounts/management/commands/setup_permissions.py`, `master_data/breadcrumbs.py`, `master_data/templatetags/erp_tags.py`, `templates/layouts/base.html`, `templates/accounting/settings_accounting.html`, `static/css/app.min.css`
- **Updated Legacy Redirect/Removed-Route Assertions:** `accounting/tests_audit_remediation.py`, `accounting/tests_cutover_2027.py`, `accounting/tests_dashboard_and_operational_statements.py`, `accounting/tests_improvements.py`, `accounting/tests_phase2_comprehensive.py`, `accounting/tests_phase2_finance.py`, `accounting/tests_unified_financials.py`, `accounts/tests_integration_security.py`, `hr/tests_lifecycle_and_detail_fixes.py`, `master_data/tests_breadcrumbs.py`

---

## 6. Recommended Git Commands (Manual Review Required — Not Executed)

*(Note: Stage 6A was also left unstaged in this working tree per Stage 6A guardrails; you may commit Stage 6A and Stage 6B together or separately.)*

```powershell
# Inspect working tree
git status
git diff --stat

# Option A — Single clean commit for Stage 6A + Stage 6B
git add .
git commit -m "feat(stage-6): commercial reports, FEFO/credit-limit workflows, and full Accounting GL Web UI (P1-07, P1-08, P1-03)"

# Option B — Separate Stage 6B commit after committing Stage 6A first
git add accounting/ accounts/migrations/0029_seed_accounting_gl_permissions.py accounts/permission_registry.py accounts/management/commands/setup_permissions.py accounts/tests_integration_security.py hr/tests_lifecycle_and_detail_fixes.py master_data/breadcrumbs.py master_data/templatetags/erp_tags.py master_data/tests_breadcrumbs.py templates/accounting/ templates/layouts/base.html static/css/app.min.css docs/productization-audit/PHASE_2_STAGE_6B_IMPLEMENTATION_REPORT.md
git commit -m "feat(stage-6b): restore Accounting GL Web UI — statements, COA, manual journals, fiscal periods & closing wizard (P1-03)"
```

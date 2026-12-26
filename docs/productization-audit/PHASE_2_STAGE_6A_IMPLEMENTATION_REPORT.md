# Phase 2B — Stage 6A Implementation Report (`P1-07` & `P1-08`)

**Date:** 2026-12-26  
**Branch:** `feat/p0-hardening-baseline` (base HEAD: `22349c7`, working tree unstaged for manual review)  
**Scope:** Commercial ERP Reports & Sales Reconciliation (`P1-07`) + Operational Workflow Fixes, Sales FEFO, Customer Credit Limits, Wallet Vaults & Dead Settings Cleanup (`P1-08`)  
**Verification Database:** Isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`) — zero production or `wea_local` contact.

---

## 1. Executive Summary

Stage 6A is complete and verified across all quality gates:

| Gate | Command / Scope | Result |
|---|---|---|
| Tailwind Local CSS Build | `npm run build:css` | **PASS** (`static/css/app.min.css` compiled, 0 CDN deps) |
| Django System Check | `python manage.py check` | **PASS** (`0 issues (0 silenced)`) |
| Migration Drift Check | `python manage.py makemigrations --check --dry-run` | **PASS** (`No changes detected`) |
| JavaScript Unit Tests | `node --test static/js/tests/*.mjs` | **PASS** (`15/15`) |
| Stage 6A Dedicated Suite | `master_data.tests_stage_6a_commercial_workflows` | **PASS** (`10/10` in `5.257s`) |
| Full Isolated Django Suite | `python manage.py test --verbosity=1` | **PASS** (`1,286/1,286` in `714.283s`, 0 failures, 0 errors) |

All schema changes are strictly additive and backward-compatible with existing WEA/populated installations. Frozen accounting policies (Tax-After-Order-Discount and GRNI `2150`), Stage 6B (`P1-03` Accounting GL Web UI), Stage 7 (`P1-09` Release Packager/Docs), and Phase 3 (`seed_demo_company`) remain untouched.

---

## 2. Part 1 — `P1-07`: Commercial ERP Reports & Sales Report Reconciliation

### 2.1 Sales Order Status Reconciliation & Dynamic Weekend Days
- **Reconciled Net Realized Sales (`status__in=('delivered', 'invoiced')` minus eligible returns):**
  - `reports/services.py` (`get_performance_overview_data`): Computes Net Realized Sales from `delivered`/`invoiced` orders minus eligible `SalesReturnOrder`s in constant `O(1)` queries (preserving `test_query_complexity_is_constant_with_representative_count`), while exposing `pending_sales_count` and `pending_sales_total` separately as non-additive operational visibility.
  - `reports/section_registry.py` (`build_financial_per_rep_breakdown` & `_handle_sales_and_returns`): Aligned to identical Net Realized Sales (`delivered`/`invoiced`) + separate non-additive Pending Orders so Performance Overview, Per-Rep Financial Breakdown, and Customer Financial Reports reconcile 100%.
- **Dynamic Weekend Days:**
  - `reports/services.py` (`get_configured_weekend_days`, `calculate_expected_working_days`): Reads `HRSettings.weekend_days` when the `hr` module is enabled, with safe read-only fallback `(4, 5)` (Friday/Saturday) when `hr` is disabled or unconfigured.

### 2.2 Five New Commercial ERP Report Sections & Built-In Reports
All 5 sections are allowlisted in `reports/section_registry.py`, enforce `ScopeResolutionService` (DataScope), dynamic `CompanyProfile.currency_symbol`, module gating via shared `is_section_module_enabled()` (also wired into `reports/engine.py` and `reports/views_reports.py`), and full **HTML / PDF / Excel export parity**:

| Section Key | Built-In Slug | Required Modules | Metrics & Grouping |
|---|---|---|---|
| `inventory_valuation_and_lots` | `inventory-valuation-lots` | `inventory` | On-hand qty, WAC unit cost, total valuation, low-stock flags, active `InventoryLot` batches & expired/near-expiry breakdown |
| `sales_margin_breakdown` | `sales-margin-analysis` | `sales`, `inventory` | Net Sales (proportional custom-discount allocation, minus returns), COGS (`InventoryMemoItem.unit_cost` / WAC fallback, resalable return COGS reversal), Gross Profit, Gross Margin % grouped by Product, Category, and Customer |
| `ar_ap_aging_buckets` | `ar-ap-aging` | any of `sales`, `treasury`, `purchases` | 0–30, 31–60, 61–90, and 90+ day aging buckets for Customer AR and/or Supplier AP (each group independently gated by enabled modules & permissions) |
| `purchases_vendor_summary` | `purchases-vendor-summary` | `purchases`, `treasury` | Purchase Orders, eligible Purchase Returns, Net Spend, cleared non-reversed Vendor Payments, and authoritative Remaining Balance by Supplier |
| `hr_attendance_payroll_summary` | `hr-attendance-payroll` | `hr` | Attendance rate %, late & absent counts, overlapping approved leave days, and Payroll Gross (`gross_earnings`) & Net (`net_salary`) cost grouped by Department and Branch |

- **Additive Reversible Migration:** `reports/migrations/0008_seed_commercial_reports.py` idempotently seeds the 5 built-in `ReportDefinition` rows (total built-in reports: `9`) and cleanly deletes them on reverse migration.

---

## 3. Part 2 — `P1-08`: Operational Workflow Fixes, Sales FEFO & Dead Settings Cleanup

### 3.1 FEFO `InventoryLot` Deduction & Restoration (Zero Schema Change on `InventoryMemoItem`)
- **`inventory/services.py` (`InventoryLotService`):**
  - `is_fefo_enabled(profile)` checks `CompanyProfile.use_batch_number` or `CompanyProfile.use_expiry_date`.
  - `is_lot_mandatory(profile)` checks `CompanyProfile.is_batch_mandatory` or `CompanyProfile.is_expiry_mandatory` (defaults `False`, preserving 100% compatibility with existing unbatched stock in populated DBs).
  - `allocate_fefo_lots(stock, qty, enforce_mandatory=..., as_of_date=...)`: Under `@transaction.atomic`, locks `InventoryLot.objects.select_for_update().filter(stock=stock, quantity__gt=0).order_by(F('expiry_date').asc(nulls_last=True), 'id')`, strictly skips expired lots (`expiry_date < localdate()`), allocates earliest-expiring non-expired lots first, decrements lot quantities, and returns `(batch_number, expiry_date, quantity)` slices. Raises Arabic `ValidationError` when mandatory and valid lots are insufficient; otherwise allows unbatched remainder from `qty_on_hand`.
  - `restore_fefo_lots(stock, memo_items)` and `restore_lots_from_parent_memo(stock, parent_memo, product_id, qty)`: Atomically restore exact batch/expiry lot quantities on reversals, net-delta edits, cancellations, and resalable sales returns.
- **`sales/services.py`:** Wired `InventoryLotService` into all sales stock mutation paths (`_post_stock`, `_reverse_stock`, `update_order` restore-then-reallocate, `deliver_order`, `delete_order`, and `SalesReturnOrderService._post_stock` using `locked_order.sales_order.memo`). **WAC (`InventoryStock.product_cost`) and GL `1300`/`5100` postings remain untouched.**
- **Lots & Expiry UI (`inventory/views.py`, `templates/inventory/stock_list.html`):** Added `التشغيلات وتواريخ الصلاحية` (`?tab=lots`) tab displaying active lots, warehouse/product info, remaining quantities, expiry dates, and expired / near-expiry (≤ 30 days) status badges.

### 3.2 Customer Credit Limit Enforcement
- **Additive Migration:** `master_data/migrations/0024_sales_credit_limit_enforcement.py` adds `SalesSettings.enforce_customer_credit_limit` (`'off'` | `'warn'` | `'block'`, default `'off'`).
- **Settings UI & Audit:** Exposed in `/settings/sales/` (`templates/settings/sales_settings.html`, `master_data/services.py::update_sales_settings`) with `SecurityAuditLog`.
- **Enforcement (`sales/services.py`, `sales/views.py`):** `_check_customer_credit_limit()` runs on `SalesOrderService.create_order()` and `update_order()` whenever `CustomerAccount.credit_limit > 0` and `current_balance + net_order_delta > credit_limit`:
  - `'block'`: raises Arabic `ValidationError` with exact limit, current balance, and projected balance.
  - `'warn'`: allows save and attaches `order._credit_limit_warning`, surfaced via `messages.warning()` in `sales_order_create` and `sales_order_edit`.
  - `'off'`: disabled (preserves legacy behavior on existing DBs).

### 3.3 Contact UDF (`custom_values`) Save & Render Path
- **`contacts/views.py`:** Imported `ContactFieldSetting`, wired `extract_custom_values_from_post(request.POST)` into `contact_create` and `contact_edit`, and added `_build_udf_fields_context()` using `ContactFieldSetting.display_name`.
- **`templates/contacts/contact_create.html` & `templates/contacts/contact_edit.html`:** Rendered active UDF inputs (`text`, `textarea`, `number`, `date`, `boolean`, `single_choice`, `multi_choice`) round-tripping cleanly with `contacts/detail_service.py`.

### 3.4 Contact Timeline Visit Rejection Filter
- **`contacts/timeline_service.py`:** Updated `ApprovalAuditLog` query to include `'rejected'` and `'edited_reapproval_required'` alongside `'approved'`, `'disapproved'`, and `'reapproval_required'` so rejected visits appear accurately in Contact Timeline.

### 3.5 HR Absence Detection Guard
- **`hr/attendance_service.py` (`detect_absences_for_date`):** Filtered active employee queryset strictly to `employment_status='active'` and added explicit `emp.leaving_date < target_date` skip tracking (`skipped_reasons['terminated']`) so resigned/terminated or past-leaving-date employees are never marked absent.

### 3.6 Global Excel Importers Hardening
- **`master_data/excel_importers.py`:**
  - `CollectionsExcelImporter`: Mapped `'شيك'` → `'cheque'` (fixing Arabic cheque imports).
  - `ProductsExcelImporter`: Added explicit required/uniqueness validation for `sku_code` and `category` on new products (preventing `IntegrityError` crashes).
  - `CategoriesExcelImporter` & `WarehousesExcelImporter`: Added explicit required/uniqueness validation for `code` on new records.
  - `ImportBatchStore._dir()` (`master_data/excel_import_engine.py`): Already uses configurable `settings.EXCEL_IMPORT_TMP_DIR` with neutral `'erp_tmp_imports'`.

### 3.7 Breadcrumbs Registry Cleanup
- **`master_data/breadcrumbs.py`:** Replaced all 4 unregistered permission codenames (`inventory:stocks/view`, `inventory:warehouses/manage`, `inventory:memos/manage`, `reports:hub/view`) and fixed every mismatched URL name (`notifications_inbox`, `plan_edit_page`, `plan_copy_page`, `approvals_hub`, `report_detail`, `reports_settings_list`, `reports_settings_create`, `reports_settings_edit`, `agreements_settings`, `r2_storage_settings`). Verified 100% of `BREADCRUMB_ROUTES` reverse cleanly and reference only registered permissions.

### 3.8 Wallet Vault Support & Bank/GL Fields
- **`treasury/services.py`, `treasury/views.py`, `treasury/admin.py`, `templates/treasury/vault_form.html`:**
  - Added full `'wallet'` (`محفظة إلكترونية`) support in `VaultService.create_vault` / `update_vault`, `vault_create` / `vault_edit`, and `vault_form.html`.
  - Exposed and persisted `bank_name`, `account_number`, `iban`, and `gl_account` (scoped to active asset accounts) on vault create/edit forms and Django Admin.

### 3.9 Dead Settings Cleanup (Non-Destructive)
Per Stage 6A guardrails, zero destructive `RemoveField` migrations were generated. Instead, active FEFO toggles were wired and dead no-op toggles were removed from Settings UI templates and POST handlers and annotated `# DEPRECATED (no-op)` in models:

- **Wired to Active Runtime Behavior (`CompanyProfile`, `/settings/inventory/`):**
  - `use_batch_number`, `use_expiry_date`, `is_batch_mandatory`, `is_expiry_mandatory` → now actively drive `InventoryLotService` FEFO allocation and mandatory batch/expiry enforcement on Sales Orders.
- **Hidden/Removed from Settings UI & POST Handlers and Marked `# DEPRECATED (no-op)`:**
  - `LocationSettings` (`master_data/models.py`, `master_data/services.py::update_location_settings`): `max_verified_accuracy`, `max_verified_warn_accuracy`, `auto_start_location_tracking_service`, `auto_set_customer_location_in_visit`, `verify_sales_orders`, `verify_sales_returns`, `verify_collections`, `verify_purchase_orders`, `verify_purchase_returns`, `allow_all_users_to_create_visits`, `require_manager_approval_for_visits`, `allow_all_users_to_create_agreements`, `allow_visit_deletion_before_end` (13 fields).
  - `SalesSettings` (`master_data/models.py`, `master_data/services.py::update_sales_settings`): `require_verification_manager`, `require_verification_accountant`, `require_verification_store_keeper`, `require_verification_delivery_agent`, `auto_invoice_on_dispatch`, `auto_invoice_on_return`, `collect_payment_on_invoicing`, `auto_link_accounting_on_payment`, `auto_close_cash_payment`, `auto_close_payment_on_full_settlement`, `tax_mode`, `default_packaging_unit`, `allow_all_users_to_create` (13 fields).
  - `PurchaseSettings` (`master_data/models.py`, `master_data/services.py::update_purchase_settings`): `auto_invoice_on_dispatch`, `auto_invoice_on_return`, `collect_payment_on_invoicing`, `auto_link_accounting_on_payment`, `auto_close_cash_payment`, `auto_close_payment_on_full_settlement`, `tax_mode`, `default_packaging_unit`, `allow_all_users_to_create` (9 fields).
  - `HRSettings` (`hr/models.py`): `allow_visit_attendance_sync` (1 field).
  - **Total deprecated no-op fields cleaned from UI/handlers:** **36 fields** (all DB columns preserved non-destructively for rollback & legacy compatibility).

### 3.10 Bonus Timezone Reliability Fix Discovered During Full-Suite Execution
- **`sales/services.py` (`CollectionService.record_collection`):** Replaced `collection_date or timezone.now().date()` with `_coerce_local_date(collection_date)` so collections created between `00:00` and `02:00` `Africa/Cairo` time are stamped with the Cairo business date rather than yesterday's UTC date.
- **`activities/tests.py` & `activities/tests_phase2.py`:** Replaced 10 UTC `timezone.now().date()` test dates with `timezone.localdate()` so the full 1,286-test suite passes 24 hours a day regardless of Cairo/UTC midnight offset.

---

## 4. Complete File & Migration Inventory

### New Files (3)
- `reports/migrations/0008_seed_commercial_reports.py` (additive, reversible data migration)
- `master_data/migrations/0024_sales_credit_limit_enforcement.py` (additive schema migration)
- `master_data/tests_stage_6a_commercial_workflows.py` (10 end-to-end tests covering all Stage 6A requirements)

### Modified Files (32)
- **Reports (`P1-07`):** `reports/services.py`, `reports/section_registry.py`, `reports/engine.py`, `reports/views_reports.py`, `reports/tests/test_new_reports_system.py`
- **Inventory & Sales FEFO / Credit Limits (`P1-08`):** `inventory/services.py`, `inventory/views.py`, `templates/inventory/stock_list.html`, `sales/services.py`, `sales/views.py`
- **Contacts UDF & Timeline (`P1-08`):** `contacts/views.py`, `contacts/timeline_service.py`, `contacts/tests.py`, `templates/contacts/contact_create.html`, `templates/contacts/contact_edit.html`
- **HR Absence Detection & Settings (`P1-08`):** `hr/attendance_service.py`, `hr/models.py`
- **Treasury Wallet Vaults (`P1-08`):** `treasury/services.py`, `treasury/views.py`, `treasury/admin.py`, `templates/treasury/vault_form.html`
- **Settings, Breadcrumbs & Excel Importers (`P1-08`):** `master_data/models.py`, `master_data/services.py`, `master_data/breadcrumbs.py`, `master_data/excel_importers.py`, `templates/settings/sales_settings.html`, `templates/settings/inventory_settings.html`, `master_data/tests.py`, `accounts/tests.py`
- **Local CSS & Cairo-Midnight Test Alignment:** `static/css/app.min.css`, `activities/tests.py`, `activities/tests_phase2.py`

---

## 5. Known Risks & Deferred Scope

1. **Frozen Accounting Policies:** Tax-After-Order-Discount and GRNI (`2150`) remain intentionally unchanged pending Owner + CPA sign-off.
2. **Next Authorized Stage:** Stage 6B (`P1-03` Accounting GL Web UI: Chart of Accounts, Manual Journal Entries, Fiscal Years/Periods, and Financial Statements UI) followed by Stage 7 (`P1-09` Commercial Documentation & Release Packager).

---

## 6. Recommended Git Commands (Manual Review Required — Not Executed)

```powershell
# 1. Inspect staged/unstaged changes
git status
git diff --stat

# 2. Stage Stage 6A files
git add accounts/tests.py activities/tests.py activities/tests_phase2.py contacts/ hr/ inventory/ master_data/ reports/ sales/ static/css/app.min.css templates/ treasury/ docs/productization-audit/PHASE_2_STAGE_6A_IMPLEMENTATION_REPORT.md

# 3. Commit Stage 6A
git commit -m "feat(stage-6a): commercial ERP reports, sales FEFO lots, credit limits, and workflow hardening (P1-07, P1-08)"
```

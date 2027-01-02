# Testing Strategy & Reference

This document details the test suite structure, execution workflows, standards, and coverage inventory for WEA Pharma ERP.

---

## 1. Test Suite Layout

The test suite spans all 13 Django apps (`*/tests.py`, `activities/tests_phase2.py`, `activities/tests_erp_updates.py`, `master_data/tests_excel.py`, `hr/tests.py`, `accounting/tests*.py`, and `reports/tests/`):

```text
ERP/
├── accounting/tests.py            # COA, Fiscal Years/Periods, GL Posting, Trial Balance, P&L, Balance Sheet, Cash Flow, Subledger Reconciliation, Financial Dashboard, Expenses
├── accounting/tests_integration_gl.py # ERP-to-GL bridge, auto_post_operational_entries=False guard, SO/PO delta & contact reclassification JEs, Opening Balance Cutover safety
├── accounting/tests_cutover_2027.py # Jan 1, 2027 accounting cutover, pre-cutover date guard, full 2027 Sales/Purchases/Treasury/HR GL cycle, P&L/BS/CF/Reconciliation 0.00 variance, concurrency & cross-period reversals
├── accounting/tests_phase2_finance.py # Phase 2 v6.4 Finance Dashboard accuracy/scope/toggle, Settings-driven GL P&L, Cash Flow & Supplier Statement reversal fixes, GL picker & export auth
├── accounting/tests_dashboard_charts_and_navigation.py # Finance Dashboard ECharts payload, `dates_meta`, top-12 `أخرى` donut aggregation, Cash-Flow/Donut/KPI drill-downs, quarterly presets & mobile legend/touch-action guards
├── accounts/tests.py              # RBAC, Scopes, Security Hardening, Audit, Provisioning, Safe Deletion
├── accounts/tests_integration_security.py # HR/Accounting RBAC, Accountant Financial-HR scopes, RoleSalaryDefault guard, IDOR & Settings Hub 8 tests
├── accounts/tests_user_employee_link.py # User Detail HR Employee Profile integration, DataScope, sensitive-field isolation & create CTA
├── accounts/tests_phase2_1_security.py # Phase 2.1 Security, POST-Only Mutations, Profitability & Scope Isolation, Stock Memo Atomicity
├── activities/tests.py            # Visits, Bulk Planning, Reapproval, GPS, Agreements, Templates
├── activities/tests_phase2.py     # Phase 2 Visits, Templates & Arabic QA Display
├── activities/tests_phase2_3_question_products.py # Phase 2.3 Per-Question Product Restrictions, Search API, Validation & Historical Compatibility
├── activities/tests_erp_updates.py# Any-Stage Deletion, Customer Search, Statuses, Agenda Counts, GPS Bypass, Atomic Create+Start, Open Visit Constraint, Notifications
├── catalog/tests.py               # Products, Categories, Discounts, Packaging, Filtered Stats
├── contacts/tests.py              # Contacts, Edit Prepopulation, GPS Persistence, Multiselect APIs, sync_contact_statuses
├── hr/tests.py                    # Employees, Documents, Branches, Schedules, GPS Attendance, Leaves, Payroll, Advances, Adjustments, Targets, Meetings, Policies
├── hr/tests_phase2_history_docs.py# Phase 2 v6.4 Status/Branch History editing & chain propagation, IDOR/scope, branch delete Q fix, Documents camera modal & optional title/notes
├── hr/tests_hr_crud_and_safety.py # 8 baseline HR bug regressions, HR lifecycle CRUD/cancel/archive/reverse, PayrollEntry/Disbursement DataScope, Org Structure CRUD, concurrency & Admin safety
├── hr/tests_adjustments_allowance.py # `بدل` (allowance) lifecycle, Payroll Column E breakdown, manual edit survival, balanced GL, historical preservation, UI & DataScope
├── hr/tests_attendance_leaves_penalties_cycle.py # Configurable working-period cycle, overnight & monotonic attendance, multi-branch/GPS snapshots & privacy, auto-absence CLI/UI, auto-penalties, half-day & cross-year leaves, live draft payroll sync (23 tests)
├── hr/tests_payroll_deletion.py   # Full 6-status Payroll deletion (`PayrollService.delete_payroll_run`), custody/advance/adjustment/award/GL restoration, closed-period & reason guards, DataScope, single notification & Admin delegation
├── hr/tests_advances_edit_delete.py # Full Advance editing (`update_advance`, `advance_date`, net-delta Vault/GL, reopening repaid) & 7-status deletion (one-step cash-repaid unwinding, finalized payroll & EOS blockers, Treasury double-reversal guards)
├── hr/tests_vacation_rules_settings.py # Configurable global & per-LeaveType vacation rules, `hr:leaves/override_rules`, historical `policy_snapshot`, monthly accrual, partial-pay payroll & settings validation bug fixes
├── hr/tests_attendance_meeting_ux.py # Shift & Meeting attendance visibility, prescheduled states, overnight checkout, half-day leave fix, rejection/override reasons, live GPS preview endpoints, meeting GPS bypass (`hr:attendance/bypass_gps`), and notification deep links
├── contacts/tests_responsible_export.py # Brick-based `مسؤول` resolver (`contacts/responsibility_service.py`), main-address fallback, custom `is_rep=True` & governorate-only reps, DataScope peer-rep isolation, O(1) query scaling, and `/contacts/` + `/contacts/export/` parity
├── master_data/tests_responsible_roles.py # `Role.is_rep=True` eligibility, Role Settings UI & audit trail, decoupled `المسؤول` vs `المنشئ` filters, Sales customer search API, and Decision 4 Reports `rep` unrestricted verification
├── reports/tests/test_report_headers_and_responsible.py # Reports PDF/Excel header cleanup (`include_company_legal_info=False`, keeping address/email in PDF & preserving invoices/statements) and brick-based `مسؤول` columns across Reports & Performance Overview
├── static/js/tests/choice_multiselect.test.mjs # Node.js unit tests (`node --test`) for shared `choice_multiselect.js` (Arabic search, Select All, Clear All, count badge, idempotent init)
├── static/js/tests/attachment_uploader.test.mjs # Node.js unit tests (`node --test`) for WebRTC camera modal, multi-file accumulation & single-file document replacement
├── static/js/tests/hr_attendance_gps.test.mjs # Node.js unit tests (`node --test`) for `hr_attendance_gps.js` (GPS preview requests, permission denied & retry, double-click concurrency lock, HTTP 429 & malformed response handling)
├── inventory/tests.py             # Warehouses, Stock, Lots, Transfers, Memos, Filtered Stats
├── master_data/tests.py           # Areas, Dashboard Stats, Settings, Pagination, Filters, PDF/R2
├── master_data/tests_global_multiselect_filters.py # Global multi-select filters (single/repeated/comma/`[]`), `تصنيف العميل` Contacts + Planned Visits/Plan Edit/Copy, `url_remove_param`, all 7 export-parity fixes, Accounts Geo APIs, DataScope fail-closed, HR & Notifications
├── master_data/tests_branding_default_branch.py # Branding Default Branch Location CRUD, validation, Google Maps helper, preselection, branch protection, isolation & notifications
├── master_data/tests_form_consistency.py # Full-app form localization (|unlocalize), zero native confirm/alert, bfcache pageshow, Expense uploader
├── master_data/tests_r2_hr_accounting.py # 9-model R2 media inventory, HR document/leave downloads, ExpenseVoucher attachments
├── master_data/tests_phase2_2_settings.py # 8 Settings Hubs, Obsolete Role Control Removal, Branding Validation, Unplanned GPS Enforcement, Retired Pages
├── master_data/tests_excel.py     # Global Excel Import/Export Engine (10 importers + scoped exports)
├── notifications/tests.py         # Notification registry (119 events across 12 modules), Role rules, DataScope, FCM & deep links
├── purchases/tests.py             # Purchase Orders, Returns, Receiving, Supplier Payments
├── reports/tests/                 # Calculations, Performance Dashboards, Permissions/Scope, Composable Reports Engine, Phase 2 Visit Analytics & Selective Export
├── sales/tests.py                 # Sales Orders, Returns, Collections, Rep Scoping
└── treasury/tests.py              # Vaults, Transfers, Reversals, Vendor Payments, Auth Security
```

---

## 2. Test Execution Commands

### Run Entire Test Suite
```bash
python manage.py test
```

### Run Specific App Test File
```bash
python manage.py test accounts
python manage.py test activities
python manage.py test contacts
python manage.py test sales
```

### Run Specific Test Case Class
```bash
python manage.py test activities.tests.AgreementWorkflowTests
python manage.py test accounts.tests.ConfigurableAuthorizationScopeTests
```

### Run Individual Test Method
```bash
python manage.py test activities.tests.AgreementWorkflowTests.test_agreement_anti_self_approval_and_audit
```

---

## 3. Testing Standards & Quality Requirements

1. **Deterministic Test Isolation**:
   - Every test runs inside a database transaction that rolls back automatically upon completion (`django.test.TestCase`).
   - Zero dependence on pre-existing development or production databases.
2. **Real Business Workflows**:
   - Tests execute real status transitions, permissions resolution, and calculations rather than asserting trivial mock states.
3. **No External Network Calls**:
   - Geocoding, Google Maps APIs, and external web services are strictly mocked or bypassed in test environments.
4. **Comprehensive Scoping Verification**:
   - Every module verifies data isolation across roles (SuperAdmin, Manager, Accountant, Representative) and confirms that IDOR attacks on URL `pk` endpoints fail closed with HTTP 403 or 404.
5. **Audit Trail Verification**:
   - Mutation tests assert the creation of corresponding `SecurityAuditLog` or `ApprovalAuditLog` records.

---

## 4. Test Class Coverage Map

| App | Test Classes | Test Responsibilities |
|---|---|---|
| `accounts` | `AccountsModelTests`, `UserManagementViewTests`, `RoleManagementViewTests`, `ERPAuthorizationSecurityTests`, `AreaBasedApprovalsAndVisibilityTests`, `AuditLoggingTests`, `ConfigurableAuthorizationScopeTests`, `AppWideDataScopingTests`, `GeographicAreaSelectorTests`, `SettingsServiceArchitectureTests`, `PermissionSimplificationTests`, `OrganizationalDataScopingAndSecurityTests`, `RepresentativeProvisioningTests`, `UserRoleConsolidationTests`, `UserDedicatedPagesAndLocationTests`, `UserPermissionsGranularControlTestCase`, `Phase2SafeUserDeletionAndExportsTests` | Authentication, canonical roles, 4 configurable scopes (`OWN`, `BRICK`, `AREA`, `ALL`), `view_scope` vs `manage_scope`, role-exclusive permission/notification settings, representative warehouse/vault auto-provisioning, safe user deletion, scoped exports, audit logging. |
| `activities` | `ActivitiesModuleTestCase`, `VisitAndLocationParityTestCase`, `VisitTemplatesManagementTestCase`, `VisitTemplatesWorkflowIntegrationTestCase`, `VisitWorkflowsAndPermissionsComprehensiveTestCase`, `VisitManagementImprovementsTestCase`, `RefinedVisitRequirementsTestCase`, `GPSValidationAndToleranceTestCase`, `AgendaWorkflowTests`, `RoleBasedTemplatesAndRegionalApprovalsTestCase`, `VisitSuggestedProductsTests`, `ComprehensiveUserWorkflowsTestCase`, `VisitsScopeGbsTests`, `AgreementWorkflowTests`, `Phase2VisitsTemplatesAndQADisplayTests`, `PlannedVisitDeletionAndApprovalStateTests`, `ApprovedErpUpdatesTests` | Any-stage visit & planned-item deletion, atomic unplanned visit create+start, `unique_open_visit_per_owner` DB constraint, GPS bypass (`activities:visits/bypass_gps`), unified visits table, agenda planned/unplanned counts, `contact_status` filtering, bulk planning & reapproval, agreements anti-self-approval, Arabic QA display. |
| `catalog` | `ProductCatalogModelTests`, `ProductManagementViewTests`, `ProductCategoryTests`, `VolumeDiscountTests` | Products, SKU codes, categories, pricing, volume discounts, sellable flags, packaging units. |
| `contacts` | `ContactModelTests`, `ContactViewsTests`, `CustomerSearchAPITests`, `ContactUDFTodoTimelineTests`, `ContactERPIntegrationTests`, `ContactStatusSyncCommandTests` | Client directory, standardized statuses (`Customer`/`Lead`/`Inactive`), `sync_contact_statuses`, UDF custom fields, todos, timeline, `customers_search_api` (name/code/mobile/specialty/serial_num), subareas API scoping. |
| `inventory` | `InventoryModelTests`, `WarehouseViewTests`, `ProductTransferRequestTests`, `InterWarehouseTransferWorkflowTests` | Warehouses, stock levels, lot tracking, same-main-area transfer workflows, available stock validation, Stock In/Out memos. |
| `master_data` | `AreaModelTests`, `CompanyProfileTests`, `DashboardAndSettingsTests`, `AreaManagementTests`, `DashboardRolePermissionsTests`, `EgyptAreasStructureTests`, `PaginationAndFiltersTests`, `DashboardStatsAndLifecycleTests`, `R2StorageAndAttachmentsTests`, `GlobalExcelImportExportTests`, `ScopedUserFiltersComprehensiveTests` (`master_data/tests_user_filters.py`) | Two-level territorial hierarchy (Governorate / Brick), company settings, dashboard KPIs, `SettingsService` request caching, R2 deduplication, Excel import/export engine, and Phase 2 scoped creator/responsible-user filters + dynamic customer dropdown narrowing + export parity across Contacts, Visits, Sales, Returns, and Collections. |
| `notifications` | `ArabicNotificationAndDeepLinkingTests` | Notification registry (119 events across 12 modules), `RoleNotificationRule`, 4-layer DataScope, bulk plan vs single visit emission, FCM HTTP v1 payload, device registration & `/open/` deep linking. |
| `purchases` | `PurchaseOrderModelTests`, `PurchaseOrderViewsTests`, `PurchaseOrderLifecycleTests`, `VendorPaymentSettlementTests` | Purchase order creation, pricing validation, supplier approval, stock receiving memos, vendor ledger settlement. |
| `reports` | `CalculationTests`, `PerformanceDashboardTests`, `PermissionsAndScopeTests`, `VisitAnalyticsPhase2Tests`, `NewReportsSystemTests`, `PDFBuilderTests`, `PDFExcelParityTests` | Qualifying completed visit rules, working days, Saturday→Friday & full-month date ranges, eligible/visited/unvisited invariants, exclusive `AccountTypeReportGroup` CRUD & reconciliation, AJAX drill-down, selective multi-sheet Excel/PDF export + formula sanitization + audit logging, dashboard sunburst/scope integrity, `O(1)` query scaling, DB-driven composable Reports Engine & per-representative parity. |
| `sales` | `SalesOrderModelTests`, `SalesOrderViewsTests`, `SalesOrderWorkflowTests`, `RepresentativeSalesScopingTests` | Sales orders, discounts, taxes, rep warehouse stock validation, delivery transactions, collections into cash vaults. |
| `treasury` | `VaultModelTests`, `VaultViewsTests`, `TreasuryTransactionTests`, `TreasuryRbacAndStatsTests`, `VaultAuthorizationSecurityTests`, `VaultBalanceExceedingPaymentTestCase` | Cash vaults, deposits, withdrawals, internal transfers, balance locking (`select_for_update`), deposit/withdraw permissions, controlled vault balance exceeding (`treasury:payments/allow_vault_balance_exceeding`), SuperAdmin/superuser non-bypass, strict workflow isolation, idempotency, and negative-balance UI/formatting. |



## Redesigned Reporting & Unified PDF/Excel Test Suites

- `reports/tests/test_pdf_builder.py` (4 tests): Unified `ERPReportPDFBuilder` (Arabic/English/mixed, KPI grids, key-value, empty states, grouped tables, multi-page repeated headers, large-table cap, auto-landscape) + regression for existing order & statement PDFs.
- `reports/tests/test_new_reports_system.py` (7 tests): Legacy 404 removal verification, Performance Overview Coverage List Excel (single sheet, `المجموعة` column, formula sanitization) & PDF export with group filtering and cross-area scope isolation, 4 built-in reports, Customer Field Activity vs. Customer Financial strict section-level permission separation, required-input validation, and `/settings/reports/` global CRUD + built-in delete protection + invalid filter/section rejection.
- `reports/tests/test_visit_analytics_phase2.py` (9 tests): Visit analytics formulas, dynamic groups, constant query complexity, and scoped dashboard stats.
- `master_data/tests_wea_data.py`: Controlled WEA data reset (`wea_reset` dry-run, typed confirmation, local SQLite & production guard, PROTECT blockers, dependency order, Contact #6489 preservation, master-data preservation, stock/vault clearing, audit log & dangling notification cleanup), Excel re-import (`wea_import` contacts/areas/statuses/GPS, non-empty target refusal, sales/returns/snapshot items, customer/vendor accounting, visits/agreements fixtures & missing-source refusal), and three-way reconciliation (`wea_reconcile` conventions, discrepancies, non-zero exit).
- `contacts/tests.py`: Extended with per-address GPS tests (multiple addresses with distinct coordinates on create/edit, in-place PK preservation keeping `Visit.contact_address` and `SalesOrder.delivery_address` intact, invalid coordinate & IDOR rejection, out-of-scope brick rejection, Contact Detail GPS & Google Maps links, main-address deletion promotion, audit logging).
- `treasury/tests_vault_settlement.py` (10 tests): Vault zero-balance settlement (`treasury:vaults/settle`, positive/negative/zero balances, forged target-balance rejection, scope/IDOR enforcement, zero inflow/outflow impact, settlement reversal restoring original balance, `عجز` negative-balance display across views & exports).
- `contacts/tests_gold_classification.py` (6 tests): Independent `Contact.is_gold` classification, `contacts:contacts/manage_gold` permission/scope/IDOR, preservation on `contact_edit` without permission, Gold filtering across `/contacts/`, `/contacts/export/`, `/visits/`, `/visits/export/`, and `/planned-visits/` AJAX drawer.
- `activities/tests_plan_editing_and_copy.py` (15 tests): Controlled plan editing approval workflow across all 3 plan statuses (`approved`/`pending`/`disapproved`), dedicated Edit Plan page (`/planned-visits/plan/<pk>/edit/`) with reused `area_brick_multiselect` & `account_type_multiselect` smart-search autocomplete APIs (`plan_edit_search_areas_api`/`bricks_api`), multi-value & combined plan-scoped filtering, hidden-item preservation, stale-revision rejection, bulk visit selection & atomic bulk removal (including tampered cross-plan ID & mixed started-visit rejection + narrow editing-session exception), strict `activities:visits/delete` enforcement on `/planned-visits/` (`planned_visit_item_delete`) for all planned visits vs isolated edit-session removal exception, visit execution blocking while editing, abandoned edit-session manager cancellation, direct editing for approvers, dedicated Copy Plan page (`/planned-visits/plan/<pk>/copy/`) with dual-scoped smart-search autocomplete APIs (`plan_copy_search_areas_api`/`bricks_api`), filtered working-set selection, empty-selection rejection, draft bulk removal, zero out-of-scope leakage, source-plan immutability, entire plan deletion (`POST /planned-visits/plan/<pk>/delete/`, `activities:visits/delete`, scope isolation, atomic preservation of executed visits, `VISIT_PLAN_DELETED` audit), and side-by-side Edit/Copy/Delete icon button UI verification.
- `activities/tests_visits_ordering.py` (2 tests): Default `/visits/` and `/visits/export/` ordering (`date DESC`, `ended_at DESC NULLS LAST`, `started_at DESC NULLS LAST`, `-serial_num`).
- `master_data/tests_contact_classifications.py` (7 tests): Global Contact Specialty & Account Type standardization — seeded canonical lookup models (`ContactSpecialty`, `ContactAccountType`), case-insensitive uniqueness, `master_data/classification_service.py` legacy canonicalization & unknown-value rejection, Contact create/edit/Admin validation & unchanged-inactive preservation, `/settings/contact-classifications/` CRUD, atomic rename propagation (`Contact`, `AccountTypeReportGroup`, `VisitTemplate`), global reference delete guard across DataScopes, `settings:contactClassifications/manage` RBAC, `VisitTemplateForm` forged POST rejection, `ContactsExcelImporter` canonicalization, `audit_contact_classifications` CLI, and non-destructive `ClassificationMigrationBackup` rollback.
- `master_data/tests_full_implementation.py` (6 end-to-end tests): Full verification of Stages 1–6 — 5 new SuperAdmin-only permissions & pruned legacy permissions, `notifications:notifications/view` gating, `/sales/` UI status removal with backend `?status=` compatibility & Customer Accounts Responsible/Account Type filters + export parity, Performance & Reports navigation rename (`الأداء والتقارير`), completed unsuccessful visits drill-down & report section, Coverage List (`all`) visit-count descending ordering, multi-rep multiselect, Excel/PDF parity & openpyxl formatting verification, Bulk Planning unvisited-customers-by-period filter (`~Exists` on `COMPLETED_VISIT_Q` + DataScope), Contact Detail quick add address + Brick-Rep scope validation, Collection edit / delete-as-reversal / `CollectionAdmin`, and Manual Inventory Memo net-delta edit / reverse / delete (no double-reversal) + strict blocking of system-generated memos in service & `InventoryMemoAdmin`.
- `reports/tests/test_pdf_excel_parity.py` (8 comprehensive parity tests): Compares structured canonical report payloads across `/performance/overview/export/` and `/reports/<slug>/export/` (`user-performance`, `account-status`, `customer-field-activity`, `customer-financial`) and inspects actual `openpyxl` workbooks + PDF outputs across all 8 required scenarios (successful-only, unsuccessful completed visits excluded from counted totals & visible in both routes, multi-rep, multi-area/multi-brick, custom date boundaries, empty results, multi-page >20 records with zero pagination truncation, and multi-role DataScope isolation + formula sanitization).
- `contacts/tests_address_workflow.py` (3 end-to-end address workflow tests): Verifies Contact Detail Add/Reopen/Edit Address modal + `/contacts/api/subareas/?area_id=...` + immediate Area & Brick persistence/display + mismatched Area/Brick rejection on both Detail and Edit pages + permission & DataScope enforcement without existence leaks + `contact_edit` regression.
- Run: `python manage.py test reports contacts master_data.tests_full_implementation master_data.tests_admin_deletion sales purchases inventory treasury notifications accounts.tests --verbosity=1`


## Additional Regression Test Modules (Stages 1–6)

- `accounts/tests_deployment_safety.py`: Verifies non-destructive `sync_permissions` (preserves canonical/custom roles, scopes, notification rules, singleton settings) and production guards on `setup_permissions`, `migrate_to_canonical_roles`, and `seed_notification_rules --overwrite`.
- `master_data/tests_excel_freeze_panes.py`: Inspects generated OpenXML inside `.xlsx` workbooks across single-sheet, multi-sheet, stacked, KPI-ribbon, structured report, and import-template exports — asserting **no frozen panes** (`ws.freeze_panes is None` and zero `<pane>` elements) for legacy Excel compatibility while preserving `tabSelected="1"` on Sheet 1 only, RTL (`rightToLeft="1"`), `print_title_rows`, `auto_filter`, and formula sanitization.
- `master_data/tests_r2_media_hardening.py` + `static/js/tests/attachment_uploader.test.mjs` (`node --test static/js/tests/attachment_uploader.test.mjs`): Covers Cloudflare R2 strict storage, upload verification, rollback cleanup, in-page WebRTC `getUserMedia` camera modal (permission granted/denied, no camera, `OverconstrainedError` fallback, unsupported/HTTP errors, capture/retake/confirm, `MediaStream` track cleanup on cancel/Escape/pagehide, multi-file accumulation & removal), dual File/Camera upload inputs across all 6 uploaders (excluding `excel_import.html`), EXIF orientation transpose (`ImageOps.exif_transpose`), zero local files written on R2 uploads, and isolated temporary `MEDIA_ROOT` during `_IS_TEST_RUN` (`config/settings.py`).
- `sales/tests_discount_filter.py`: Covers `/sales/` and `/sales/export/` total discount percentage range filtering (`discount_pct_min` / `discount_pct_max`), combined line-item + custom discounts, `subtotal <= 0` guard, Arabic-Indic numerals, invalid/inverted bounds, active filter chips, search preservation, KPI consistency, and multi-role DataScope isolation.
- `sales/tests_account_type_filters.py`: Multi-select `account_type` filters on `/sales/`, `/sales/returns/`, `/sales/export/`, and `/sales/returns/export/` with search, pagination, and DataScope isolation.
- `reports/tests/test_account_group_defaults.py`: `AccountTypeReportGroup.default_selected`, `CompanyProfile.unclassified_report_group_default_selected`, integrated filter grid, and explicit empty-selection (`groups_selective=1`) parity across HTML, KPIs, coverage, PDF, and Excel.
- `activities/tests_gps_notifications_and_duplicates.py`: All 3 GPS bypass notification toggles & default values, explicit & implicit missing-GPS bypass audit/notifications, same-area DataScope & actor exclusion, dedup keys, and authoritative 7-day same-owner finished-only duplicate visit detection, account-type rename propagation, forged-flag rejection, and absence of 7-day warnings in Bulk Planning & Plan Copy.
- `master_data/tests_invoice_rtl_and_financials.py`: Shared RTL PDF helpers (`base_dir='R'`, `ar_multiline`, `rtl_kv_paragraph`), `build_order_invoice_context`, active non-reversed payment totals, exclusion of overall customer/vendor account balances, and Sales Order HTML print view (`/sales/<pk>/print/`).
- `sales/tests_submission_lifecycle.py` & `purchases/tests_submission_lifecycle.py`: Full 4-combination `(apply_stock_on_submission, apply_financial_on_submission)` matrix across `SalesOrder`, `SalesReturnOrder`, `PurchaseOrder`, and `PurchaseReturnOrder`, covering submission, approval (no double-posting), return approval alignment, pending edits, rejection/cancellation reversal, negative-stock guards, mid-flight settings changes, WAC/lot/installment accuracy, and atomic partial-failure rollback.

- `master_data/test_decimal_parsing.py` (5 tests): `parse_decimal_input()` & `parse_positive_integer_quantity()` across English/Arabic-Indic digits, comma decimals, ambiguous thousands rejection, bounds, and empty required/optional handling.
- `accounts/test_scoped_choices_manage.py` (3 tests): `ScopeResolutionService.get_scoped_choices(..., scope_type='manage')` vs default `'view'` and fail-closed invalid/inactive handling.
- `sales/test_order_edit_regression.py` (3 tests): Arabic locale (`LANGUAGE_CODE='ar'`) dot-decimal edit rendering, tax preservation, `10% -> 0%` discount reset, standalone (`sales_order=None`) Sales Return edit + URL alias, linked return price/discount/tax lock, and `SalesOrderAdmin`/`SalesReturnOrderAdmin` read-only protection.
- `purchases/test_order_edit_regression.py` (3 tests): PO edit with cleared + reversed payments & active returns, payment debit `VendorTransaction` integrity + purchase credit tx & `VendorInstallment` sync, Purchase Return edit + URL alias + linked price lock, HTTP 400 validation data preservation, and `PurchaseOrderAdmin`/`PurchaseReturnOrderAdmin` read-only protection.
- `contacts/test_area_brick_smart_select.py` (6 tests): SmartSelect single-select markup (no `cloneNode`), multi-card disabled-select index alignment, atomic rollback on invalid parent-child or fail-closed empty `manage_scope`, `contact_edit` atomicity, `contacts:contacts/edit` + Arabic-normalized search APIs, and `Contact`/`ContactAddress` `clean()` + Admin form queryset validation.
- `activities/test_visit_detail_contact_link.py` (4 tests): Visit Detail same-tab `contact_detail` link gated on `contacts:contacts/view` + object scope (including active `started` visits and plain-text GPS modal).
- `reports/test_parity_and_per_rep.py` (4 tests): Per-representative visit statistics across Performance Overview & Reports (Web + PDF + Excel openpyxl cells) under Decision 1, single-rep omission, deduplicated `working_days`, M2M `top_detailed_products` anti-double-count, explicit Lead auto-visibility, `credit_info` isolation, `ReportDefinition.default_filters` preservation, and fail-closed mixed `area` tampering.
- Isolated test runner command (PowerShell): `$env:DB_ENGINE="sqlite"; python manage.py test`
- Financial integrity, overdue debt, discounted returns, collection delete-only, vendor payment editing, corporate-supplier DataScope parity, `50069` ledger-serial search/display/export, and double-debit prevention suite: `treasury/tests_financial_integrity.py` (`$env:DB_ENGINE="sqlite"; python manage.py test treasury.tests_financial_integrity`).
- HR, Payroll, Accounting, Integration Security, User–Employee Profile Integration, 9-Model R2 Media & Form Consistency suites (validated on both SQLite and MySQL 9.0.1 `utf8mb4` / `STRICT_TRANS_TABLES`):
  `python manage.py test hr accounting accounts.tests_integration_security accounts.tests_user_employee_link master_data.tests_r2_hr_accounting master_data.tests_form_consistency --verbosity=1`
- HR Lifecycle CRUD, `بدل` (Allowance) Payroll Integration & Branding Default Branch suites (30 tests):
  `$env:DB_ENGINE="sqlite"; python manage.py test hr.tests_hr_crud_and_safety hr.tests_adjustments_allowance master_data.tests_branding_default_branch --verbosity=2`
- HR Approved-Record Editing, Employee Detail, Finance Dashboard Advances & Operational Cash-Basis Statements suites (44 tests):
  `$env:DB_ENGINE="sqlite"; python manage.py test hr.tests_lifecycle_and_detail_fixes hr.tests_hr_crud_and_safety hr.tests_adjustments_allowance accounting.tests_dashboard_and_operational_statements accounting.tests_dashboard accounting.tests_financial_reports accounting.tests_audit_remediation --verbosity=1`
- JavaScript WebRTC camera & attachment uploader unit tests (`node --test static/js/tests/attachment_uploader.test.mjs`).

## Branding, Unified PDF, Collection Statement PDFs, Previous Visit & Storage Optimization Suites
- `master_data/tests_navbar_branding.py` (5 tests): Dynamic `CompanyProfile.logo` rendering across desktop/mobile sidebar, mobile sticky topbar, login, and favicon; storage/R2 exception resilience (`_safe_resolve_logo_url` never HTTP 500s); monogram fallback; `clear_logo` & signal/admin cache invalidation.
- `master_data/tests_pdf_unification.py` (5 tests): Bundled `DejaVuSans` TTF Arabic Presentation Forms-B & `عبد الله` ligature rendering, Pillow RGBA/PNG/JPEG/WEBP logo normalization, unified `12mm/12mm/17mm` margins & aligned `NumberedCanvas` across portrait/landscape generators, HTML print header alignment (`sales_order_print.html`, `payroll_payslip.html`), and removal of the 3 dead print templates.
- `sales/tests_collection_pdf.py` (10 tests): Single collection & filtered-list PDFs (simplified/detailed, preview/download, active totals excluding reversed, filter preservation, Vault × Payment Method breakdown), `sales:collections/pdf` catalog & idempotent `accounts.0029` seeding, RBAC 403 enforcement, DataScope & IDOR isolation (Rep `OWN`, Manager `AREA`, tampered filters), separate linked `SalesOrder` access check, opt-in `sales:customers/accounting` customer balance gate, attachment filename-only protection, `PDF_GENERATED` audit logs, and bounded query count (no N+1).
- `activities/tests_previous_visit.py` (10 tests): `get_previous_visit_payload` & `GET /visits/api/previous-visit/` across answers/no-answers/`suggested_products`/successful/unsuccessful/none, status & disapproval exclusions, `exclude_visit_id`, all 3 UI entry points (`visit_form.html`, `visit_detail.html` with XSS-safe `json_script`, `agenda.html` async without extra initial queries), malformed parameter safety, Rep `OWN` & Manager `AREA` isolation, non-disclosing unauthorized contact response, and bounded query counts.
- `contacts/tests_supplier_openpyxl.py` (6 tests): `openpyxl` `.xlsx`/`.csv`/`.txt` supplier ingestion & activation, clear Arabic `ValidationError` for legacy `.xls`, repository-wide zero `pandas`/`numpy` import guard, `requirements.txt` dependency hygiene (`python-dateutil`/`six` retained for `botocore`), and `scripts/pa_safe_deploy.sh` flag verification.

## Unified Treasury Vault Transaction Management & HR Payroll Remaining / Posted-Row Editing Suites
- `treasury/tests_vault_tx_management.py` (16 tests): Complete linked/adjustment/opening/reversal blocklist + fail-closed `STANDALONE_REVERSIBLE_REFERENCE_TYPES` allowlist, pre-cutover protection, standalone manual tx edit (`update_manual_vault_transaction`) & reverse-only permission fix, paired vault transfer FK + backfill + ambiguous legacy rejection (and hidden UI actions) + insufficient balance + dual-vault manage scope + reversal/editing from either leg, delegated reversal/deletion across `VendorPayment`, `Collection`, `ExpenseVoucher`, `RevenueVoucher`, `PayrollDisbursement`, and `EmployeeAdvance` with original VT `is_reversed` synchronization, Decision 2 cross-period open posting dates, strict owning-module RBAC isolation (including VP/Revenue rejection under `treasury:transactions/reverse` only), HTTP edit/delete/custody-block checks, and `O(1)` zero-N+1 `resolve_batch` scaling (5 vs 20+ rows).
- `hr/tests_payroll_remaining_and_editing.py` (9 tests): Authoritative per-entry & run remaining calculations (Decision 3: draft+approved included, reversed = `0.00`, full-queryset KPI aggregation across >20 paginated runs, filter responsiveness, DataScope isolation), Payroll Detail 5 KPI cards + clean `<title>` + Excel export `المتبقي` parity + `employee_detail` `?tab=financials` parity, posted & fully paid row editing (`hr:payroll/edit_posted`), Decision 1 strict overpayment safeguard (`new_net < paid_amount` rejection with exact excess & post-reversal recovery), partially paid valid decrease preserving multiple disbursements, Column L custody adjustment + explicit overdraft permission, Column M FIFO/LIFO advance reconciliation (`vault_disbursement` & `payroll_only`, preserving prior cash repayments and other runs' installments), Decision 2 closed-period delta JE + pre-cutover run guard, full unwind in both `reverse_payroll_run()` and `delete_payroll_run()`, zero GL variance across `1130`/`1400`/`2200`, and cross-area IDOR rejection.
- Run: `$env:DB_ENGINE="sqlite"; python manage.py test treasury.tests_vault_tx_management hr.tests_payroll_remaining_and_editing --verbosity=2`

## Unified Payroll/Payslip PDF & Agreements v2 Suites
- `hr/tests_payroll_pdf.py` (5 tests): Payroll Run PDF (`detailed`/`simple`, inline/download, `PDF_GENERATED` audit, `hr:payroll/export` reuse per Q1-B, area-scoped manager totals isolation, reversed run `0.00` remaining), Individual Payslip PDF (employee self-service eligible statuses vs draft 403 vs cross-employee IDOR 403, HR `hr:payroll/view` + area DataScope IDOR 403, adjustments & disbursements rendering), UI button presence, and `base.html` `print:hidden` shell rules.
- `activities/tests_agreements_v2_and_pdf.py` (6 tests): Seeded `AgreementPositionOption` (`In advance`, `After 50% ROI`, `After 100% ROI`) and `AgreementFieldSetting` defaults (all 4 functional fields enabled+required, core non-disableable, `description` reused as `المدة والتفاصيل`), multi-client & multi-product creation/editing (whole-number quantity validation, duplicate/inactive/out-of-scope rejection, historical product & position snapshots preserved across edits, retained inactive products editable), `/settings/agreements/` CRUD/`ProtectedError`/disabling historical value preservation, `GET /catalog/api/search/` (excluding purchase cost) & `customers_search_api?is_customer=1`, Q6 multi-client DataScope + privacy redaction on Detail, Finance Dashboard (non-double-counting), & PDF, IDOR HTTP 400 contact enumeration protection, fail-closed `?customer=` filter, `contacts:contacts/view` link gating, multi-client notification `_extract_target_areas`, model guards, legacy pre-Phase 2 agreement compatibility, multi-page long Arabic PDF wrapping, `activities:agreements/pdf` permission & IDOR checks, Contact Detail & Timeline zero-duplicate parity, and filtered Excel export parity.
- `master_data/tests_pdf_unification.py` (6 tests): Extended with `test_payroll_payslip_and_agreement_pdfs_embed_truetype_and_follow_unified_theme` verifying `DejaVuSans` TrueType embedding across Payroll Run (detailed + simple), Individual Payslip, and Agreement PDFs.
- Run: `$env:DB_ENGINE="sqlite"; python manage.py test hr.tests_payroll_pdf activities.tests_agreements_v2_and_pdf activities.tests_agreements_and_planned_day master_data.tests_pdf_unification --verbosity=2`

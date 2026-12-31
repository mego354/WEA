# System Architecture

This document describes the concrete system architecture and technical design of the WEA Pharma ERP application.

---

## 1. Directory Structure

```text
ERP/
├── accounting/             # Chart of Accounts, fiscal periods, immutable double-entry GL, ERP-to-GL bridge, consolidated 8-source financial dashboard (with visible charts, monthly operational breakdown, category breakdown, drill-downs), expenses, supplier statement
├── accounts/               # Users, canonical roles, 270 granular permissions, RBAC/ABAC scope resolution, security audit trail
├── activities/             # Field visits, visit templates, GPS verification, agenda, approval workflows
├── catalog/                # Pharmaceutical products, categories, volume discounts, packaging units
├── contacts/               # Healthcare professionals (doctors), pharmacies, suppliers, UDF, timeline, todos
├── hr/                     # Employees, branches, work schedules, GPS attendance, leaves, payroll, advances, adjustments, targets/incentives, meetings, policies
├── inventory/              # Multi-warehouse management, lot/batch tracking, transfers, stock in/out memos
├── master_data/            # Territorial hierarchy (governorate/brick), singleton system settings, executive dashboard, 9-model R2 media service
├── purchases/              # Purchase orders, stock receiving, supplier invoice settlement, return orders
├── sales/                  # Sales orders, collections, customer ledgers, payment terms, returns
├── treasury/               # Cash vaults, deposits, withdrawals, internal transfers, vendor payments
├── notifications/          # Centralized Capacitor-ready notifications (117 events across 12 modules, RoleNotificationRule, /api/v1/notifications/, device registry)
├── reports/                # Performance dashboards and DB-driven composable Reports Engine (HTML/PDF/Excel parity)
├── config/                 # Django settings, root URL routing, WSGI/ASGI handlers
├── templates/              # Server-rendered HTML templates (Tailwind RTL, components, layouts)
├── static/                 # Static assets (JS table column manager, styles)
├── media/                  # User uploads (avatars, product imagery, visit attachments)
└── docs/                   # Authoritative technical documentation
```

### Application Dependencies and Layering

```mermaid
flowchart TD
    Config["config (Settings & Root URLs)"]
    Accounts["accounts (Auth, RBAC, Scopes)"]
    MasterData["master_data (Areas, Settings, Dashboard)"]
    Contacts["contacts (CRM, Doctors, Clients)"]
    Catalog["catalog (Products, Categories)"]
    Inventory["inventory (Warehouses, Lots, Stock)"]
    Purchases["purchases (PO, Stock Receiving)"]
    Sales["sales (Orders, Collections)"]
    Treasury["treasury (Vaults, Transactions)"]
    Activities["activities (Visits, Agendas)"]

    Config --> Accounts & MasterData & Contacts & Catalog & Inventory & Purchases & Sales & Treasury & Activities
    MasterData --> Accounts
    Contacts --> Accounts & MasterData
    Catalog --> Accounts
    Inventory --> Catalog & Accounts & MasterData
    Purchases --> Contacts & Catalog & Inventory & Treasury & Accounts
    Sales --> Contacts & Catalog & Inventory & Treasury & Accounts
    Treasury --> Accounts & MasterData
    Activities --> Contacts & Catalog & MasterData & Accounts
```

---

## 2. Core Domain Models & Relationships

```mermaid
erDiagram
    User ||--o{ Area : "assigned_areas (M2M)"
    Area ||--o{ Area : "parent (governorate -> subarea)"
    User }|--|| Role : "role"
    Role ||--o{ RoleModuleScope : "module_scopes (sole scope authority)"
    Contact }|--|| Area : "area (governorate)"
    Contact }|--o| Area : "brick (subarea)"
    Contact }|--o| User : "assigned_team / created_by"
    Visit }|--|| Contact : "customer"
    Visit }|--|| User : "created_by / owner"
    Visit }|--o| VisitTemplate : "template"
    Warehouse }|--o| User : "assigned_user"
    Warehouse }|--o| Area : "area"
    Vault }|--o| User : "assigned_user"
    Vault }|--o| Area : "area"
    SalesOrder }|--|| Contact : "customer"
    SalesOrder }|--|| Warehouse : "source_warehouse"
    SalesOrder ||--o{ SalesOrderItem : "items"
    SalesReturnOrder }|--|| SalesOrder : "sales_order"
    SalesReturnOrder }|--|| Contact : "customer"
    SalesReturnOrder }|--|| Warehouse : "target_warehouse"
    PurchaseOrder }|--|| Contact : "supplier"
    PurchaseOrder }|--|| Warehouse : "target_warehouse"
    PurchaseOrder ||--o{ PurchaseOrderItem : "items"
    PurchaseReturnOrder }|--o| PurchaseOrder : "purchase_order"
    PurchaseReturnOrder }|--|| Contact : "supplier"
    PurchaseReturnOrder }|--|| Warehouse : "warehouse"
    ProductTransferRequest }|--|| Warehouse : "source_warehouse"
    ProductTransferRequest }|--|| Warehouse : "destination_warehouse"
```

### Key Entity Invariants

1. **User (`accounts.User`)**:
   - Custom user model extending `AbstractUser`.
   - Single canonical `Role` (`superadmin`, `manager`, `accountant`, `rep`, `medical_rep`).
   - Many-to-Many `assigned_areas` representing authorized territorial boundaries.
   - Permissions and module scopes are inherited strictly from the assigned `Role` (managed via the 3-tab Role Settings UI: Basic & Scopes, Permissions Matrix, and Notification Rules). Individual per-user permission override screens (`UserModuleScope`) have been removed.
   - Optionally linked 1:1 to `hr.Employee` (`Employee.user`, single source of truth); surfaced in `accounts/views.py::user_detail` via a permission- and DataScope-gated HR Profile card without exposing sensitive employee PII or auto-creating records.
   - Automatically provisions dedicated warehouse and cash vault for representatives on user creation or role assignment (`ensure_representative_resources`).

2. **Area (`master_data.Area`)**:
   - Two-level hierarchical geographical model:
     - **Governorate / Main Area**: `parent is None` (`area_type='governorate'`).
     - **Brick / Subarea**: `parent is not None` (`area_type='subarea'`).
   - Represents the fundamental unit of organizational scoping and data isolation.

3. **Contact (`contacts.Contact`)**:
   - Real database ForeignKeys to both `area` (governorate) and `brick` (subarea).
   - Strictly standardized status choices (`customer`, `lead`, `inactive`) with English display labels (`Customer`, `Lead`, `Inactive`), synchronized from workbook sources via `python manage.py sync_contact_statuses [--add-missing]`.
   - Support for dynamic User-Defined Fields (UDF), customer todos, and interaction timeline.

4. **Visit Plan (`activities.VisitPlan` & `activities.VisitPlanEditRequest`)**:
   - Represents a distinct bulk visit planning submission with a unique auto-generated `plan_id` (e.g. `PLAN-YYYYMMDD-0001`), revision counter (`revision`), controlled edit session fields (`edit_status`, `editing_by`, `editing_started_at`), saved `filter_snapshot` / `templates_snapshot`, and `copied_from` lineage.
   - Dedicated workflows live in `activities/plan_service.py`: Edit Plan (`/planned-visits/plan/<pk>/edit/`), Copy Plan (`/planned-visits/plan/<pk>/copy/`), Entire Plan Deletion (`/planned-visits/plan/<pk>/delete/`), and plan-scoped smart-search autocomplete endpoints (`.../edit/api/search-areas|bricks/`, `.../copy/api/search-areas|bricks/`).
   - Enforces approval workflow: plans created by representatives lacking `activities:visits/approve` are created as `pending` approval and can be approved/rejected at the plan level (`/planned-visits/plan/<pk>/action/<action>/`).

5. **Visit (`activities.Visit`)**:
   - Workflow state: `planned` → `started` → `finished` (or `cancelled`).
   - Approval state: `pending` → `approved` / `disapproved`.
   - Unplanned visits created directly via `/visits/create/` (`is_planned=False`) lock `date` to `timezone.localdate()`, auto-approve (`'approved'`), and atomically create and start (`create_and_start_unplanned_visit`) in a single transaction—rolling back completely on GPS/answer/conflict failure.
   - Database partial `UniqueConstraint` (`unique_open_visit_per_owner`) guarantees at most one open visit (`status='started'`, `ended_at IS NULL`) per `owner` across all roles.
   - Planned visits created via bulk planning (`is_planned=True`) require manager approval (`pending`) if creator lacks `activities:visits/approve`.
   - Date validation: Visits can only be started when `visit.date == timezone.localdate()`. Time fields and time setting have been completely removed.
   - Outcome and comments: `visit_outcome` and `feedback` removed from direct model fields; outcome is collected via Question #1 (`نتيجة الزيارة`) in every `VisitTemplate` and accessed via `visit.outcome_display`.
   - GPS verification & forced bypass: Enforces 3 independent stage-specific GPS bypass permissions (`activities:visits/bypass_gps_start_unplanned`, `activities:visits/bypass_gps_start_planned`, `activities:visits/bypass_gps_end`) via `LocationSettings.can_user_bypass_gps` and `verify_visit_location`; records separate forced GPS tracking (`gps_forced_start`, `gps_forced_end`) with audit logs.
   - Any-stage deletion: Authorized users holding `activities:visits/delete` within DataScope can delete visits at any lifecycle stage (`planned`, `started`, `finished`, `cancelled`), decoupled from `LocationSettings`, cleaning up linked `PlannedVisitItem`s, empty `VisitPlan`s, and unshared attachments while preserving snapshot + `ApprovalAuditLog` history in `SecurityAuditLog`.
   - Evidence photo capture completely removed: `location_photo`, `photo_captured_at`, and `activities:visits/evidence` removed across the application.

6. **Agreement (`activities.Agreement`)**:
   - Rep-to-doctor contractual commitments with approval workflow: `new` (قيد الانتظار) → `approved` (معتمد) / `rejected` (مرفوض) → `done` (مكتمل).
   - Edit and Delete operations restricted strictly to unapproved agreements (`status in ['new', 'rejected']`). Once approved, modifying or deleting is blocked on backend and IDOR checks.
   - Customer picker is dynamically scoped via `get_visit_eligible_contacts_queryset`.
   - Complete visual Arabic timeline built via `build_agreement_timeline`.

6. **SalesOrder (`sales.SalesOrder`) & SalesReturnOrder (`sales.SalesReturnOrder`)**:
   - Multi-stage sales pipeline: `pending` → `manager_approval` → `preparing` → `delivered` → `invoiced`.
   - Server-side available stock validation (`qty_on_hand - qty_reserved`) at creation and delivery.
   - `SalesReturnOrder`: Strictly references eligible delivered/invoiced original sales order. Enforces `Returnable Quantity = Original Quantity - Previously Returned Quantity`.
   - Inward warehouse receipt differentiates between resalable stock (re-added to `InventoryStock` and `InventoryLot`) and damaged goods (documented in memo without sellable inventory inflation).
   - Financial settlement posts credit transaction decreasing customer outstanding balance in `CustomerAccount`.
   - Permission-driven approval (with auto-approval for authorized approvers) and POST-only action endpoints enforced.

7. **PurchaseOrder (`purchases.PurchaseOrder`) & PurchaseReturnOrder (`purchases.PurchaseReturnOrder`)**:
   - Pipeline: `pending` → `approved` → `picked` → `settled`.
   - Receipt of inventory creates atomic inward inventory memos and recalculates weighted average unit cost.
   - `PurchaseReturnOrder`: Enforces original PO returnable quantity bounds. Dispatches goods via outward memo, reducing `InventoryStock` and batch lots.
   - Financial settlement creates a debit note decreasing vendor accounts payable in `VendorAccount`.

8. **VendorPayment (`treasury.VendorPayment`) & Collection (`sales.Collection`)**:
   - Direct disbursement/collection flows with backend order-linked overpayment cap (`select_for_update()`), uncapped free payments/collections, and immutable atomic reversals (`reverse_vendor_payment`, `reverse_collection`) restoring vault, account, installment settlements, and linked order balances. The obsolete `VendorPaymentRequest` model and routes have been removed.

9. **ProductTransferRequest (`inventory.ProductTransferRequest`)**:
   - Moves inventory between warehouses within the same canonical root Main Area.
   - Validates available stock strictly before reserving and executing transfer.
   - Creates balanced, immutable Stock In and Stock Out memos upon completion.
   - Automatically recalculates destination warehouse `Stock.product_cost` via weighted-average and transfers `InventoryLot` batches.

---

## 3. Layered Design and Separation of Concerns

```text
[ Browser / HTTP Client ]
         │
         ▼
[ URL Routing (config/urls.py & app/urls.py) ]
         │
         ▼
[ Authentication & Authorization Layer ]
  - @require_permission / RequirePermissionMixin
  - get_scoped_queryset(qs, user, model_name)
  - can_user_access_object(user, obj, action)
         │
         ▼
[ Views (app/views.py) ]
  - Validates request payload & form inputs
  - Orchestrates domain services
  - Handles HTTP status codes & template rendering
         │
         ▼
[ Service Layer (app/services.py) ]
  - Business rules, invariants, and mathematical calculations
  - Multi-table database operations inside @transaction.atomic
  - Concurrency control via select_for_update()
  - Emits SecurityAuditLog and ApprovalAuditLog entries
         │
         ▼
[ Persistence Layer (app/models.py & ORM) ]
  - Schema constraints, indexes, cascade policies
  - Model properties and helper queries
```

---

## 4. Centralized Settings Architecture (`SettingsService`)

Singleton configuration records and report-group definitions are managed through `master_data.services.SettingsService`:
- `CompanyProfile`: Enterprise profile, tax configuration, packaging units, memo role permissions.
- `LocationSettings`: GPS visit tolerance, distance verification enforcement, bypass permissions.
- `SalesSettings`: Order creation flags, mandatory manager approval requirement.
- `PurchaseSettings`: Purchase creation flags, supplier approval requirement.
- `UserSettings`: Representative auto-provisioning flags for warehouses and cash vaults.
- `AccountTypeReportGroup`: Configurable, ordered, mutually-exclusive account-type reporting groups (seeded by default with `الصيدليات` → `['Pharmacy']` and `المنشآت الطبية` → `['Clinic', 'Polyclinic']`), managed via `/settings/report-groups/` (`settings:reportGroups/manage`) and request-cached via `SettingsService.get_account_type_report_groups()`.
- `ContactSpecialty` & `ContactAccountType`: Centralized, DB-backed Single Source of Truth lookup registries for `Contact.specialty` (21 approved initial specialties) and `Contact.account_type` (8 approved initial account types), enforcing case-insensitive uniqueness via `name_normalized`, request-cached via `SettingsService.get_contact_specialties()` / `get_contact_account_types()` / `get_specialty_names()` / `get_account_type_names()`, validated centrally via `master_data/classification_service.py` across Contact create/edit, Django Admin, Visit Templates, Report Groups, and all Excel/WEA/sync importers, and managed via `/settings/contact-classifications/` (`settings:contactClassifications/manage`, Hub 4) with atomic rename propagation and global reference delete protection. Original pre-standardization values are preserved in `ClassificationMigrationBackup` for safe non-destructive rollback.

**Thread-Safe Request Caching:**
- Settings instances are resolved and cached per thread in `threading.local()`.
- Automatically cleared on Django's `request_started` and `request_finished` signals.
- Cleanly invalidated on database save/delete signals (`post_save`, `post_delete`).
- Non-request execution (e.g. CLI management commands and unit tests) bypasses cache, ensuring zero cross-test state pollution.

---

## 5. Audit Logging Infrastructure

The system maintains two distinct, non-overlapping audit stores:

1. **`accounts.SecurityAuditLog`** (Managed by `AuditLogService`):
   - System-wide enterprise security trail.
   - Add/Change/Delete disabled in Django Admin to prevent tampering.
   - Captures actor, IP address, timestamp, action type (`USER_LOGIN`, `PERMISSION_CHANGED`, `ORDER_CREATED`, `AGREEMENT_APPROVED`, `SETTINGS_UPDATED`, etc.), record ID, and JSON payload of `previous_values` and `new_values`.

2. **`activities.ApprovalAuditLog`**:
   - Operational workflow history specifically for state machines (Visits, Sales Orders, Purchase Orders).
   - Tracks transition timestamps, approving manager, previous status, next status, and optional decision notes.

---

## 6. Field Performance Analytics & Enterprise Reports (`reports` App)

The `reports` app provides real-time field performance tracking, analytical comparisons, daily monitoring, and multi-domain financial/commercial reports, fully integrated with the multi-tenant data-scope architecture.

### Architectural Structure:
- **Models**:
  - `SalesTarget`: Representative monthly quotas for sales volume (EGP), collections (EGP), and visit counts.
  - `CustomerCall`: Telesales and remote medical detailing phone logs with duration, purpose, outcome, and linked sales order.
  - `CoachingEvaluation`: Joint double-visit field evaluations assessing product knowledge, selling skills, detailing clarity, objection handling, and action plans.
- **Centralized Visit Analytics Engine (`reports/visit_analytics.py`)**:
  - Single source of truth for qualifying completed visit predicates (`COMPLETED_VISIT_Q`, `PLANNED_COMPLETED_Q`, `PLANNED_INCOMPLETE_Q`, `UNPLANNED_COMPLETED_Q`, `UNPLANNED_IN_PROGRESS_Q`, `UNLINKED_PLANNED_ITEM_Q`), strictly scope-validated filter resolution (`resolve_performance_filters`), set-based `VisitAnalyticsService.get_analytics_bundle()`, correlated-subquery accounts drill-down (`get_accounts_drilldown_queryset`), and visit-detail inspection (`get_account_visit_details_queryset`).
  - Reused consistently across `/performance/overview/`, `/reports/<slug>/`, and `/home/` dashboard visit statistics.
- **Data Scoping**: Every report, KPI, drill-down API, and export strictly enforces `ScopeResolutionService` (`get_scoped_queryset` and validated filter choices), ensuring complete data isolation across governorates, bricks, and representatives.


---

## Redesigned Reporting & Performance Architecture (Current Authoritative State)

- **Removed Legacy System**: `performance/analysis/`, `performance/daily/`, `performance/detailed/`, and all 8 legacy standalone reports (`ar-aging`, `trial-balance`, `agreements-roi`, `customer-360`, `delivery-stock`, `net-sales`, `item-purchases`, `item-sales-by-customer`) along with their templates, views, services, and 14 obsolete permissions have been completely removed. Historical models (`SalesTarget`, `CustomerCall`, `CoachingEvaluation`) are preserved.
- **Performance Overview (`/performance/overview/`)**: Sole performance workspace powered by `reports/visit_analytics.py` (`VisitAnalyticsService`, `get_grouped_coverage_accounts`). Supports selective **Excel** (single `قائمة التغطية` sheet with `المجموعة` column, sorted by group, top summary table) and **PDF** (visually grouped sections with headers & counts) export with server-validated Account Group multi-select.
- **Composable Reports Engine (`reports/`)**:
  - `reports.models.ReportDefinition`: Global, database-driven definitions shared across all authorized users (`is_builtin=True` protected against deletion; `is_builtin=False` full admin CRUD).
  - `reports/filter_registry.py` (7 allowlisted filters) & `reports/section_registry.py` (12 allowlisted section handlers with independent module permission gates).
  - `reports/engine.py` (`execute_report`): Single execution path producing one structured payload rendered identically to HTML (`report_runner.html`), PDF (`master_data/pdf_builder.py`), and Excel (`master_data/excel_utils.py:export_structured_report_excel`).
  - **4 Seeded Built-in Reports**: `user-performance`, `customer-field-activity` (strictly non-financial), `customer-financial` (independently permission-gated financial sections), and `account-status`.
- **Global Reports Settings (`/settings/reports/`)**: Admin UI (permission `settings:reports/manage`) + Django Admin (`ReportDefinitionAdmin`) for creating, renaming, customizing filters/sections, reordering, toggling, and deleting custom definitions.
- **Unified Export Infrastructure**:
  - `master_data/pdf_core.py`: Centralized ReportLab Arabic RTL primitives (`ar()`, fonts, `NumberedCanvas` for Portrait/Landscape, branding).
  - `master_data/pdf_builder.py`: Declarative `ERPReportPDFBuilder` + `render_report_payload_to_pdf` + `pdf_http_response`.
  - `master_data/pdf_service.py`: Specialized invoice/return/statement PDFs refactored to share `pdf_core.py`.
  - `master_data/excel_utils.py`: Standardized RTL Excel engine including `export_structured_report_excel` and `top_summary_table` support.
- **Extending the System**:
  - *Add a section*: Register a new entry + handler in `reports/section_registry.py` (`SECTION_REGISTRY`) with explicit `required_any_perms` and scoped querysets.
  - *Add a filter*: Register in `reports/filter_registry.py` (`FILTER_REGISTRY`), parse/validate in `resolve_performance_filters`, and wire in `reports/engine.py` & `templates/reports/report_runner.html`.


## Canonical Reporting Parity, Per-Representative Statistics & Shared Foundations (Updated)

- **Database Runtime**: Local development runs against MySQL (`wea_local` via `.env`, `utf8mb4` / `STRICT_TRANS_TABLES`); isolated automated test runs use `DB_ENGINE=sqlite`.
- **Canonical Report Data Flow (`reports/visit_analytics.py`, `reports/section_registry.py`, `reports/engine.py`, `reports/views_performance.py`)**:
  - `Validated filters (resolve_performance_filters)` → `Scoped querysets (VisitAnalyticsService.build_scoped_querysets)` → `Shared section handlers & O(1) per-representative aggregations` → `HTML (overview.html / report_runner.html) + PDF (master_data/pdf_builder.py) + Excel (master_data/excel_utils.py)`.
  - Both `/performance/overview/` and `/reports/<slug>/` automatically inject `per_rep_statistics` (`VisitAnalyticsService.get_per_rep_statistics`) and `financial_per_rep_statistics` (`build_financial_per_rep_breakdown`) whenever >1 representative qualifies.
  - `grouped_table` sections render per-group subtotals, consolidated summary table, and Grand Total identically across HTML, PDF, and Excel.
  - `top_detailed_products` flattens `period_visits` by ID before M2M aggregation (preventing Cartesian double-counting from `contact__addresses` joins) and is included in Overview exports.
- **Shared Utilities**:
  - `master_data/validation_utils.py`: `parse_decimal_input()` (English + Arabic-Indic digits, unambiguous comma/dot normalization, rejects ambiguous thousands & malformed strings).
  - `static/js/order_form_calc.js`: `window.ERPOrderCalc` shared client-side line/order preview math for Sales & Purchase Orders/Returns (backend services remain authoritative).
  - `static/js/smart_select.js` + `static/js/contact_address_area_brick.js`: unified searchable single-select Area→Brick lifecycle across Contact Create, Edit, and Detail modals.
  - `master_data/gps_utils.py`: `validate_gps_coordinates()` + `extract_coords_from_google_maps_url()` supporting standard Google Maps coordinate URL patterns while explicitly rejecting shortened redirect links (`maps.app.goo.gl`).
- **HR Lifecycle & Branding Default Branch Extensions (`hr.0007`, `master_data.0020`)**:
  - `hr/urls.py` exposes **95 routes** including 12 lifecycle endpoints (`hr_employee_schedule_history_delete`, `hr_employee_document_edit`, `hr_employee_document_archive`, `hr_attendance_delete`, `hr_meeting_delete`, `hr_advance_edit`, `hr_advance_reverse`, `hr_target_rule_delete`, `hr_incentive_award_cancel`, `hr_payroll_delete_draft`, `hr_payroll_update_notes`, `hr_payroll_entry_remove`).
  - `hr/views_settings.py` provides Org Structure CRUD (`Administration`, `Department`, `JobTitle`) under `/settings/hr/?tab=org` alongside dedicated `hr_settings_item_form` create/edit pages returning HTTP `400` with preserved inputs on validation errors.
  - `master_data.CompanyProfile.default_branch` (`ForeignKey('hr.CompanyBranch', on_delete=SET_NULL, related_name='+')`) is cached via `SettingsService.get_company_profile()` (`select_related('default_branch')`), edited atomically through `SettingsService.update_company_profile()`, and consumed strictly as a default-selection convenience by `hr.views.employee_create`, `hr.views_meetings.meeting_create`, and `hr/management/commands/hr_bootstrap_employees.py`.


---

## Finance Charts Lifecycle, HR Payroll/Advances Deletion, Configurable Vacation Rules & Global Multi-Select Filters

- **Reusable ECharts Lifecycle (`static/js/erp_charts.js`)**: `window.ERPCharts.mount(el, getOption, { onClick })` centralizes `ResizeObserver`, `document.fonts.ready`, reflow resizing, click registration, and disposal across Finance Dashboard, Home Sunbursts, and Performance Overview.
- **HR Service Lifecycle Extensions (`hr/payroll_service.py`, `hr/leave_service.py`)**:
  - `PayrollService.delete_payroll_run(...)`: status-aware atomic deletion across all 6 statuses (`draft`, `submitted`, `approved`, `partially_paid`, `paid`, `reversed`) preserving immutable `VaultTransaction`/`JournalEntry` rows.
  - `EmployeeAdvanceService.update_advance(...)` & `delete_advance(...)`: net-delta Vault/GL editing across eligible statuses, plus 7-status atomic deletion including one-step disbursement-first unwinding for cash-repaid advances while blocking deletion on finalized payroll or End-of-Service settlement recovery.
  - `LeaveService._evaluate_policy_rules(...)` & `_build_policy_snapshot(...)`: settings-driven global (`HRSettings`) and per-`LeaveType` validation with immutable `LeaveRequest.policy_snapshot`, monthly prorated accrual (`accrual_mode='monthly_prorated'`), per-type `paid_percentage`, and audited soft-rule override (`hr:leaves/override_rules`).
- **Global Multi-Select Filter Standard (`templates/components/choice_multiselect.html`, `static/js/choice_multiselect.js`, `master_data/filter_utils.py`, `master_data/templatetags/erp_tags.py`)**:
  - Unified local + remote AJAX multi-select component (`account_type_multiselect.html` is a thin compatibility wrapper; legacy `static/js/account_type_multiselect.js` retired).
  - Backward-compatible query parsing across single, repeated, comma-separated, and bracketed (`[]`) params, paired with `url_remove_param` single-token removal and fail-closed `ScopeResolutionService` validation.
  - Total registry counts: **271 permissions across 14 modules** (`accounts.0030`), **119 notification events across 12 modules** (`notifications.0014`), paired vault transfer FK (`treasury.0014`), and additive HR vacation/timing schema (`hr.0010`–`hr.0012`).

---

## Unified Treasury Transaction Orchestration & Posted HR Payroll Reconciliation (`treasury.0014`, `accounts.0030`, `notifications.0014`)

- **Treasury Transaction Orchestrator (`treasury/transaction_orchestrator.py`)**:
  - `VaultTransactionOrchestrator.resolve_batch(tx_list, user)` resolves parent domain records (`VendorPayment`, `Collection`, `ExpenseVoucher`, `RevenueVoucher`, `PayrollDisbursement`, `PayrollEntry`, `EmployeeAdvance`, `EndOfServiceSettlement`, paired `VaultTransaction`) in constant `O(1)` queries for `/treasury/vault-transactions/` and `/treasury/vaults/<pk>/`.
  - `reverse_transaction()` and `delete_linked_record()` enforce owning-module RBAC and object-level `manage` DataScope before delegating to the authoritative domain service.
  - `VaultTransaction.paired_transaction` (`OneToOneField('self', SET_NULL)`, `treasury.0014`) links outgoing and incoming internal transfer legs (`transfer_funds()`), powering `TreasuryService.reverse_vault_transfer()` and `update_vault_transfer()`, alongside immutable reverse-and-repost `update_manual_vault_transaction()`.
- **HR Payroll Remaining & Posted-Row Editing (`hr/payroll_service.py`)**:
  - Centralized SQL `Case/When` remaining engine (`_remaining_entry_expr`, `compute_runs_financial_summary`, `hydrate_runs_remaining`) powers `/hr/payroll/` (full-queryset KPIs across pagination), `/hr/payroll/<ID>/`, Excel export, and `employee_detail.html`.
  - `PayrollService.update_posted_payroll_entry()` enables audited net-delta editing on `approved`, `partially_paid`, and `paid` rows (including fully paid rows) with canonical lock ordering (`PayrollRun -> PayrollEntry -> Vault -> EmployeeAdvance/Installment`), strict overpayment prevention, Column L/M reconciliation, balanced open-period GL delta JEs, `_recompute_run_status()`, and full unwind in `reverse_payroll_run()` / `delete_payroll_run()`.


---

## Unified PDF Design System, Dynamic Branding, Collection PDFs & Previous Visit Service

- **Dynamic Company Branding (`master_data/context_processors.py`, `templates/components/company_brand_logo.html`)**:
  - Single branding source (`CompanyProfile.get_settings()`, cached via `SettingsService`) resolves `company_logo_url` through exception-safe `_safe_resolve_logo_url()` (shielding all pages from R2/storage outages), `company_display_name`, and `company_monogram`.
  - Rendered via `company_brand_logo.html` (`object-contain` + `onerror` monogram fallback) across desktop sidebar, mobile sidebar, mobile topbar, login screen, and favicon. `master_data/signals.py` + `CompanyProfileAdmin.save_model` invalidate both `SettingsService` and `pdf_core.clear_logo_cache()`.
- **Unified PDF Visual Core (`master_data/pdf_core.py`, `master_data/fonts/`)**:
  - Single visual truth (`PDF_THEME` with `12mm` horizontal / `12mm` top / `17mm` bottom margins, margin-aligned `NumberedCanvas`, Pillow RGBA/PNG/JPEG/WEBP logo normalization, `create_erp_pdf_doc()`, `build_erp_header()`, `build_section_banner()`, `build_kpi_strip()`, `build_rtl_table()`, `resolve_footer_user()`, centralized `pdf_http_response()`).
  - Bundles open-license `DejaVuSans.ttf` / `DejaVuSans-Bold.ttf` (`master_data/fonts/LICENSE_DEJAVU.txt`) for deterministic cross-platform Arabic Presentation Forms-B rendering (Windows/Linux/PythonAnywhere).
  - Powers all 11 ReportLab PDF types across `pdf_service.py` (Orders, Returns, Customer/Vendor Statements, Single Collection Statement, Filtered Collections List Statement) and `pdf_builder.py` (Composable Reports, Performance Overview, Financial Dashboard). Active HTML print views (`sales_order_print.html`, `payroll_payslip.html`) share `templates/components/print_document_header.html`; 3 dead print templates were removed.
- **Previous Visit Service (`activities/services.py::get_previous_visit_payload`)**:
  - Centralized `O(1)` scoped lookup (`ScopeResolutionService` `visit` view scope + `apply_visits_ordering` + `preload_visit_qa_product_map` + `Visit.get_qa_display_list` + `extract_visit_notes`) consumed by `GET /visits/api/previous-visit/` (`visit_form.html`, `agenda.html`) and server-side preload on `visit_detail.html` (via XSS-safe `json_script`), backed by existing composite indexes on `activities.Visit` (zero DB migration needed).
- **Dependency & Staticfiles Hygiene**:
  - `contacts/services.py::_read_supplier_entries_from_file` uses `openpyxl` (`read_only=True, data_only=True`) instead of `pandas`; `pandas` and `numpy` removed from `requirements.txt` while keeping `python-dateutil` and `six` for `botocore`. Generated `staticfiles/` is untracked in Git and rebuilt cleanly by `collectstatic --noinput --clear --ignore=js/tests/*`.

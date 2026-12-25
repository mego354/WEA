# Feature & Module Matrix — ERP/CRM Productization Audit

> **Companion to:** [`PRODUCTIZATION_AUDIT_REPORT.md`](PRODUCTIZATION_AUDIT_REPORT.md)
> **Scope:** Complete, code-verified inventory of all 13 Django applications (132 models, 708 non-admin URL routes, 269 permissions across 14 modules, 117 notification events across 12 modules, 174 templates, 16 JS modules).
> **Status Legend:**
> - **Full** — End-to-end UI, service logic, DB persistence, RBAC/DataScope, audit logging, and export working.
> - **Partial** — Implemented with material functional gaps, missing UI screens, broken edge paths, or incomplete cross-module sync.
> - **Backend-Only** — Models, services, and/or Admin exist, but zero ERP web UI/routes exist (or UI was retired via redirect).
> - **UI/DB-Only (Unwired)** — Stored in DB and/or editable in UI/Admin, but never consumed by operational workflows.
> - **Company-Specific / Remove** — Tied strictly to the original WEA deployment; must be removed or isolated before productization.

---

## 1. Product Section & Module Summary Matrix

| # | Product Section | Django App(s) | Models | Non-Admin URLs | Mandatory vs Optional | Technical Coupling | Current Quality | Current Completeness | Commercial Reusability | Independent Selling Value |
|---|---|---|---:|---:|---|---|---|---|---|---|
| 1 | **Core Platform & Security (RBAC/ABAC/Audit)** | `accounts`, `config` | 6 | 63 | **Mandatory Core** | Imports 11 apps via `scope_service.py` & `user_detail` | High (with targeted security fixes needed) | ~88% | High (after removing `@wea.com`, `medical_rep`, `rep_bypass_gps`) | Platform foundation (not sold alone) |
| 2 | **System Configuration, Geography, Files & Dashboards** | `master_data` | 18 | 131 | **Mandatory Core** | Imports all 12 other apps (hub/god-app) | Mixed (strong R2/PDF/Excel; 7,668L WEA dead weight) | ~75% | Medium until WEA data/branding/Egypt locks are decoupled | Platform foundation |
| 3 | **CRM & Customer/Supplier Master** | `contacts` | 7 | 32 | **Core Commercial** (required by Sales, Purchases, Activities) | Imports 6 apps (`activities`, `sales`, `purchases`, `treasury`, `reports`, `master_data`) | Good (critical CASCADE delete bug & broken UDF save) | ~82% | High for B2B distribution; pharma fields (`specialty`, `is_kol`, `HH..LL`) need toggle | High (bundled with Field Ops or Sales) |
| 4 | **Field Operations & Visit Management** | `activities` | 13 | 114 | **Optional Module** (Field Sales / Medical Detailing) | Imports `contacts`, `catalog`, `master_data`, `accounts`, `notifications`, `reports`; `ApprovalAuditLog` has FKs to `sales`/`purchases` | Mature workflows, monolithic 6,164L `views.py`, open redirects, MySQL partial-index gap | ~85% | High for pharma & field-rep distribution; ~25% pharma-hardcoded | **Very High** (flagship differentiator!) |
| 5 | **Product Catalog & Pricing** | `catalog` | 4 | 25 | **Optional (Required by Sales, Purchases, Inventory)** | Imports `accounts`, `inventory`, `master_data` | Basic; volume discounts & price lists are unwired | ~60% | High (needs UOM conversion, active price lists, remove WEA auto-category) | Core commercial foundation |
| 6 | **Inventory & Multi-Warehouse Management** | `inventory` | 7 | 21 | **Optional (Required by Sales & Purchases as built)** | Imports `accounts`, `catalog`, `master_data`, `accounting`, `notifications`, `purchases`, `sales` | Strong WAC & transfers; `InventoryLot` batch/expiry broken on Sales | ~72% | High for trading/distribution; needs FEFO/lot enforcement for pharma | High (bundled with Sales/Purchases) |
| 7 | **Sales, Returns, Collections & AR** | `sales` | 7 | 50 | **Optional Commercial Module** | Imports 11 apps (hub of commercial flow) | Strong net-delta editing & overdue calc; credit limit unenforced, tax-after-discount bug | ~84% | Very High for B2B wholesale/distribution; lacks POS & quotations | **Very High** |
| 8 | **Purchasing, Returns & AP** | `purchases` | 6 | 63 | **Optional Commercial Module** | Imports 8 apps | Strong net-delta editing & landed cost; broken AJAX status view, no GRNI/3-way match | ~80% | High for wholesale/distribution/trading | High (bundled with Inventory/Sales) |
| 9 | **Treasury, Vaults & Vendor Payments** | `treasury` | 7 | 31 | **Optional (Required by Sales Collections, Purchases Payments, Expenses, HR Payroll)** | Imports 7 apps | Strong locking & overdraft control; missing PDC/cheque lifecycle, `wallet` UI half-wired | ~82% | Very High (central + rep custody vaults are a strong differentiator) | High (bundled with Finance/Commercial) |
| 10 | **Accounting, General Ledger & Expenses** | `accounting` | 9 | 22 | **Optional Module** (currently forced by tight imports) | Imports 9 apps | Strong GL engine, **but COA/JE/Fiscal/Financial Statements UI is missing or retired!** | ~55% (UI), ~80% (Backend) | Low-Medium until GL Statements, COA, Manual JE, and Fiscal UI are restored | Very High once statements/COA UI restored |
| 11 | **Human Resources, Attendance & Payroll** | `hr` | 40 | 114 | **Optional Module** | Imports `accounts`, `master_data`, `treasury`, `accounting`, `inventory`, `sales`, `notifications` | Deep feature set; giant views (3,781L), no Egypt income tax/statutory social insurance, EOS UI missing | ~82% | High for Egyptian SMEs; needs decoupling from `sales`/`inventory` & tax engine | **Very High** (major commercial add-on) |
| 12 | **Performance Analytics & Composable Reports** | `reports` | 4 | 20 | **Optional Module** | Imports `activities`, `contacts`, `sales`, `purchases`, `inventory`, `master_data`, `accounts` | Excellent HTML/PDF/Excel parity, **but 62% pharma-visit specific & 0 Inventory/Purchase/HR/Margin reports** | ~65% | High for field-sales; weak for general ERP without commercial reports | High (bundled with CRM/Activities/ERP) |
| 13 | **Centralized Notifications & Native Push (FCM)** | `notifications` | 4 | 22 | **Core Cross-Cutting Service** (FCM optional) | Imports 7 apps via signals/hooks | Strong 117-event 4-layer DataScope; dedupe bug drops repeat events, external worker required | ~80% | High once FCM is optional and dedupe/pruning bugs are fixed | Value-add platform feature |

---

## 2. Detailed Feature Inventory & Maturity Matrix

### 2.1 Core Platform (`accounts/`, `config/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Login / Logout | `/auth/login/`, `/auth/logout/`, `/login/`, `/logout/` (`accounts/views.py:57-165`) | Public / Authenticated | **Partial** | Hardcodes `@wea.com` suffix (`L106`); `logout_view` accepts GET (CSRF); `LocMemCache` rate limit breaks across multi-worker WSGI; weak 6-char password policy (`config/settings.py:210`). |
| Users List, Create, Detail, Edit, Export | `/users/*`, `/auth/users/*` (`accounts/views.py:168-760`) | `users:users/{list,create,view,edit,delete,export}` | **Full** | `user_create` boolean bug (`L424`); `user_edit` overwrites `username = email` (`L648`) and passes unscoped `Area.objects.all()` (`L604`); existence oracle (404 vs 403). |
| Password Reset & Session Revocation | `/users/<pk>/reset-password/` (`accounts/views.py:762`) | `users:users/edit` | **Partial** | Lacks `@require_POST`; does **not** revoke target user's active sessions (`revoke_user_sessions` not called). |
| Safe User Deletion (Archive Reassignment) | `/users/<pk>/delete/` (`accounts/services.py:310-483`) | `users:users/delete` | **Full** | Hardcodes `historical_archive@wea.com` (`L269-277`); `revoke_user_sessions` scans all DB sessions in Python (`O(N)`). |
| Role Settings & Permission Matrix (269 perms) | `/roles/*`, `/settings/roles/*` (`accounts/views.py:920-1650`) | `@require_super_admin` | **Full** | `role_create` non-atomic; POST `view_scope`/`manage_scope` unvalidated against enum; GET `/roles/create/` mutates `auth_permission` rows; `RoleTag` UI is legacy/unused; 117+ sequential DB queries on save. |
| Configurable 4-Tier DataScope (`OWN`/`BRICK`/`AREA`/`ALL`) | `accounts/scope_service.py` (86 mapped models) | Per-role `RoleModuleScope` | **Full** | Mature fail-closed engine. Minor drift: `is_manager_eligible_for_user` (`L419`) still has anti-self-approval; `purchaseorder` missing `is_company_area=True`. |
| Rep Resource Auto-Provisioning (Warehouse & Vault) | `/settings/users/settings/` (`accounts/signals.py`, `accounts/services.py`) | SuperAdmin / `users:users/edit` | **Full** | Couples `accounts` directly to `inventory.Warehouse` and `treasury.Vault`; N+1 queries in `users_settings_view` (`L1807`). |
| Security Audit Log UI & Export | `/settings/audit-logs/*` (`accounts/views.py:1653-1790`) | `@require_super_admin` + `settings:auditLogs/view` | **Partial** | `ACTION_CHOICES` (`models.py:654-738`) missing recent HR/Accounting/Plan/Vault actions (cannot filter them in UI); `list_search_api.py:298` lacks `@require_super_admin`. |
| Health Check | `/healthz/` (`config/urls.py:7-15`) | Public | **Full** | Executes `SELECT 1`; exposes zero secrets. |

### 2.2 Master Data, Settings, Dashboard & Utilities (`master_data/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Executive Home Dashboard (`/home/`) | `/`, `/home/` (`master_data/views.py:298-725`) | Authenticated (cards scoped by module perms) | **Full** | Multi-module DataScope union + ECharts sunbursts (Gov->Brick, Rep->Area). Heavy ~25+ queries; loads all Customer/Vendor accounts into Python. |
| Branding & Default Branch Settings | `/settings/branding/` (`master_data/views.py:728-830`) | `settings:branding/edit` | **Partial** | Saves `CompanyProfile` & `default_branch`, **but `base.html`, `login.html`, `admin/base_site.html` ignore `CompanyProfile`**; currency & brand theme color are not exposed in UI! |
| Location & Geofence Settings | `/settings/location/`, `/api/v1/geofence/settings` (`master_data/views.py:833-940`) | `settings:location/manage` | **Full** | Contains dead legacy columns (`auto_set_customer_location_in_visit`, `allow_visit_deletion_before_end`, `roles_can_bypass_*`). |
| Geographic Areas (Governorate -> Brick) | `/settings/areas/*` (`master_data/views.py:943-1120`) | `settings:areas/manage` | **Full** | `setup_egypt_areas.py` hardcodes 27 Egypt governorates + WEA company area codes `29/30/31/99999999`. |
| Contact Classifications (Specialties & Account Types) | `/settings/contact-classifications/*` (`classification_service.py`) | `settings:contactClassifications/manage` | **Full** | Excellent atomic rename propagation & delete protection. Initial seed is 100% healthcare/pharma (21 medical specialties, 8 healthcare account types). |
| Account-Type Report Groups | `/settings/report-groups/*` (`master_data/views.py:1600-1850`) | `settings:reportGroups/manage` | **Full** | Mutations lack `@require_POST`; seeded defaults are pharma groups. |
| Sales / Purchase / Inventory Workflow Settings | `/settings/{sales,purchase,inventory}/` (`master_data/views.py`) | `settings:{sales,purchase,inventory}/manage` | **Partial** | `require_manager_approval`, `apply_stock_on_submission`, `apply_financial_on_submission` work; **18 other settings flags are completely unwired/dead!** |
| Agreement Types Settings | `/settings/agreements/*` (`master_data/views.py:1122-1200`) | `settings:agreements/manage` | **Partial** | Missing `AuditLogService.log` on create/edit (`L1141-1168`); duplicate `AgreementType` model exists in both `master_data` and `activities`. |
| Retired Settings (Expenses, Tickets, Requests) | `/settings/{expenses,tickets,requests}/` (`master_data/urls.py:34-54`) | Dead perms still registered | **Retired** | Redirect stubs remain; `TicketType`, `ApprovalRequestType`, `DataSyncConfig` models are dead/unused. |
| Unified R2/Local Attachments & Storage Calculator | `/attachments/*`, `/settings/storage/` (`attachment_views.py`, `media_service.py`, `storage.py`) | Per-parent RBAC + `settings:storage/manage` | **Full** | Excellent SHA-256 dedupe, presigned private URLs, 9-model lifecycle. Production crashes if R2 is not configured; `usd_to_egp_rate` hardcoded to EGP. |
| Global Excel Import Engine (10 Entities) | `/excel/import/<entity>/*` (`excel_import_engine.py`, `excel_importers.py`) | Per-entity `*:import` | **Partial** | Preview + error report works. Staging in OS `/tmp/wea_tmp_imports` breaks multi-container; bugs in `CollectionsExcelImporter` (`'check'`), `Products/Categories/Warehouses` blank-field `IntegrityError`. |
| Arabic RTL PDF & Invoice Engine | `pdf_core.py`, `pdf_builder.py`, `pdf_service.py`, `invoice_context.py` | Per-document `view`/`export` | **Full** | Relies on OS fonts (`C:\Windows\Fonts\arial.ttf` / `/usr/share/fonts/...`) — breaks on minimal Docker/Linux without bundled Arabic TTF. |
| Geocoding Proxy APIs | `/api/geocoding/{search,reverse}/` (`master_data/views.py:1295-1538`) | Authenticated | **Partial** | Strictly locked to Egypt (`countrycodes=eg`, Egypt viewbox, 22 Egypt govs); `reverse` never calls `cache.set()`; N+1 in `search`. |
| DB Ops & Backup/Transfer CLI | `db_backup`, `db_restore`, `db_transfer`, `db_deploy_check`, `db_check`, `db_compare`, `db_status` | CLI | **Partial** | Strong SHA-256 backup/verify; `mysqldump --set-gtid-purged=OFF` crashes on MariaDB; PA host strings hardcoded in `safety.py`. |
| WEA Data Reset / Import / Reconcile Suite | `master_data/wea_data/*`, `wea_integration_service.py`, `wea_*`, `integrate_wea_data`, `reconstruct_wea_financials` | CLI | **Company-Specific / Remove** | **7,668 lines (~355 KB)** of WEA-only Bricks-Rep migration code (`#6489`, `W0047`, `WH-REP-0095`); `integrate_wea_data.py` lacks prod guard! |

### 2.3 CRM & Contacts (`contacts/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Contacts List (Table + Kanban), Search & Export | `/contacts/`, `/contacts/export/` (`contacts/views.py:1-500, 2930`) | `contacts:contacts/{list,export}` | **Full** | 5 COUNT queries per list; Kanban silently truncates at 250; export loads full queryset in RAM; brick-based `مسؤول` resolver is O(1). |
| Contact Create / Edit / Status / Toggle Gold | `/contacts/create/`, `/contacts/<pk>/{edit,status,toggle-gold}/` | `contacts:contacts/{create,edit,manage_gold}` | **Partial** | **UDF `custom_values` save path is completely broken** (`extract_custom_values_from_post` uncalled & missing import); `serial_num` race condition; `contact_edit` recreates all `ContactCommunicationMethod` rows on every save. |
| Contact Delete | `/contacts/<pk>/delete/` (`contacts/views.py:1700-1755`) | `contacts:contacts/delete` | **Broken / Dangerous** | **CRITICAL:** `Visit.contact`, `Agreement.customer`, `PlannedVisitItem.contact` use `on_delete=CASCADE` — deleting a contact silently wipes all visits/agreements! |
| Contact Detail (Tabs: Overview, Visits, Sales, Purchases, Agreements, Timeline, Todos, Branches) | `/contacts/<pk>/`, `visits/api/`, `timeline/events/` (`detail_service.py`, `timeline_service.py`) | `contacts:contacts/view` + per-tab perms | **Full** | Well-scoped across tabs. Bug: `timeline_service.py:249` filters wrong `ApprovalAuditLog` action strings (`'disapproved'` instead of `'rejected'`), hiding visit rejections! |
| Multi-Address & Per-Address GPS Management | `/contacts/<pk>/addresses/{add,edit,delete}/` (`contacts/views.py`) | `contacts:contacts/{add_address,edit,delete_address}` | **Full** | Main address delete strictly blocked; shared Area->Brick smart-select & Leaflet GPS picker. |
| Communication Methods, Comments, Attachments, Todos | `/contacts/<pk>/{communications,comments,attachments,todos}/*` | `contacts:contacts/edit` | **Full** | Missing `@require_POST` on several mutation routes; 404-vs-403 existence oracle before scope check. |
| Customer / Area / Brick Search APIs | `/contacts/api/{search,areas,bricks,subareas}/` | `contacts:contacts/{list,edit}` / `activities:visits/*` | **Partial** | `customers_search_api` `?limit=` has no cap and no `try/except` (`?limit=abc` -> 500; `?limit=100000` dumps table). |
| Custom Fields (UDF) | `master_data.ContactFieldSetting` + `Contact.custom_values` | — | **UI/DB-Only (Broken)** | Read in `detail_service.py`, never saved on create/edit. |

### 2.4 Field Operations & Visits (`activities/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Agenda (Today's Visits, Actual Visits, Todos) | `/agenda/` (`activities/views.py:5650-6164`) | `activities:visits/list` | **Full** | Mutually exclusive Today vs Actual sections. Uses UTC `timezone.now().date()` (Cairo midnight bug); stale anti-self-approval check at `L5728`. |
| Unplanned Visits (Atomic Create + Start) | `/visits/create/` (`activities/services.py:create_and_start_unplanned_visit`) | `activities:visits/create`, `bypass_gps_start_unplanned` | **Full** | Locks single open visit per owner in Python, **but MySQL drops partial `UniqueConstraint` `unique_open_visit_per_owner`**. |
| Planned Visits, Bulk Planning & Unvisited Filter | `/planned-visits/`, `bulk-add/` (`activities/plan_service.py`) | `activities:planned/{list,create}` | **Full** | Open redirects on `next`/`HTTP_REFERER` in 8 plan views; `Max('serial_num') + 1` race condition. |
| Controlled Plan Editing & Plan Copy | `/planned-visits/plan/<pk>/{request-edit,review-edit,edit,finish-editing,cancel-editing,copy,delete}/` | `activities:visits/approve`, `planned/copy`, `visits/delete` | **Full** | Atomic edit-session state machine & dual-scope copy. MySQL ignores `unique_pending_edit_req_per_plan` partial index. |
| Visit Execution (Start, Q&A, End, GPS Integrity, Duplicate Check, Delete) | `/visits/<pk>/*` (`activities/services.py`) | `activities:visits/{view,edit,delete,approve,bypass_gps_*}` | **Partial** | **BUGS:** `visit_edit` POST allows editing `'started'` visits (`L3578`); `update_visit_questionnaire_answers` corrupts audit log when auto-approved (`L2270`); invalid `action='bypass'` logged; `visit_check_duplicate_api` allows cross-scope `owner_id` probe. |
| Visit Templates & Question Builder | `/settings/visits/templates/*` (`activities/views.py`) | `settings:visitTemplates/manage` | **Full** | `is_product_detailing_supported()` (`models.py:293-329`) hardcodes pharma template names (`dr`/`pharmacy`/`طبيب`/`صيدلية`), overriding DB boolean flag! |
| Agreements (Commercial / Medical) | `/agreements/*` (`activities/views.py:250-850`) | `activities:agreements/{list,create,edit,approve,delete,export}` | **Full** | Stale anti-self-approval warnings (`L505,555,744`); `AgreementAdmin.mark_as_approved` writes invalid `'approved'` status. |
| Visit Samples (`VisitSampleItem`) & Visit Expenses (`VisitExpense`) | `activities/models.py:1200-1225`, `activities/admin.py` | Django Admin only | **Backend-Only** | Zero create/edit/delete web UI; `VisitExpense` is disconnected from `accounting.ExpenseVoucher`, Vaults, and Financial Dashboard. |

### 2.5 Catalog (`catalog/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Products CRUD, Detail, Export & Excel Import | `/catalog/products/*`, `/products/*` (`catalog/views.py`) | `catalog:products/{list,view,create,edit,delete,export,import}` | **Full** | `product_create` auto-creates `ProductCategory('WEA')` when empty (`L130`)! Unhandled 500 `IntegrityError` on duplicate SKU; missing audit log on delete. |
| Product Categories CRUD & Export | `/catalog/categories/*`, `/product-categories/*` | `catalog:categories/{list,create,edit,delete,export}` | **Full** | Unhandled 500 on duplicate code/name; missing audit log on edit/delete. |
| Volume Discount Tiers & Price Lists | `ProductVolumeDiscountTier`, `ProductPriceList` (`catalog/models.py:67-92`) | Admin + Product Edit | **UI/DB-Only (Unwired)** | Saved to DB, **never read anywhere in `sales/`, `purchases/`, or `inventory/`**. |
| Packing (`packing_boxes`, `packing_cartons`) & Barcode | `Product` fields (`catalog/models.py:30-45`) | Product Edit | **UI/DB-Only (Unwired)** | Free-text strings; no numeric UOM conversion, no barcode uniqueness/index, no scanner flow. |

### 2.6 Inventory & Warehousing (`inventory/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Warehouses CRUD & Export (Central / Branch / Rep) | `/inventory/warehouses/*` (`inventory/views.py:197-460`) | `inventory:warehouses/manage`, `stocks/view`, `export` | **Full** | Strong scoping & `WarehouseService`. |
| Stock Levels, WAC Valuation & Export | `/inventory/stock/*`, `/inventory/api/warehouse-stock/` | `inventory:stocks/{view,export}` | **Full** | Order-aware `EffectiveAvailable` API. Low-stock threshold hardcoded to `<= 5`. |
| Batch & Expiry Lots (`InventoryLot`) | `inventory/models.py:91-102`, `inventory/admin.py` | Admin only | **Partial / Broken on Sales** | Created on PO/returns/inward memos, **NEVER deducted on SalesOrder** (`SalesOrderItem` lacks batch/expiry), zero FEFO/FIFO, zero expiry blocking, zero UI screen! |
| Manual Inventory Memos (Inward / Outward) | `/inventory/memos/*` (`inventory/services.py:234-750`) | `inventory:memos/{manage,edit,reverse,delete,export}` | **Full** | Protects all 6 system-linked parents; net-delta edit/reverse/delete synced with GL (`1300` vs `5300`). Dead notification calls (`notify_memo_*`) silently swallowed. |
| Inter-Warehouse Stock Transfers | `/inventory/transfers/*` (`inventory/services.py:759-1525`) | `inventory:transfers/{list,create,edit,view,approve,export}` | **Full** | Executes atomically on create with WAC transfer, net-delta edit, and destination-stock-validated reversal. |

### 2.7 Sales, Collections & Customer AR (`sales/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Sales Orders (Create, All-Status Net-Delta Edit, Approve, Deliver, Invoice, Cancel, Delete, Print/PDF, Export) | `/sales/*` (`sales/views.py`, `sales/services.py`) | `sales:orders/{list,view,create,edit,delete,approve,deliver,invoice,export}` | **Full** | Very mature net-delta engine + submission posting flags. **Gaps:** `CustomerAccount.credit_limit` never enforced; line tax ignores order-level custom discount; backdated `CustomerTransaction.transaction_date` uses `today` (diverges from GL); `deliver_order`/`delete_order` reservation edge bugs; `delivery_address` missing from UI. |
| Sales Returns (Linked & Standalone, Resalable vs Damaged) | `/sales/returns/*`, `/sales-return-orders/*` | `sales:returns/{list,view,create,edit,delete,approve,export}` | **Full** | Prorates order custom discount; locks linked prices; posts GL `4110`/`5300`/`1300`. Missing `resubmit_return_order`; `approve_return_order` lacks in-service perm guard. |
| Customer Collections (Create, Edit, Delete-as-Reversal, Export) | `/sales/collections/*` | `sales:collections/{list,create,edit,delete,export}` | **Full** | Enforces order-linked remaining cap; immutable reversal on delete; no double-submit token; `CollectionsExcelImporter` writes invalid `'check'`. |
| Customer Accounts, Ledger, Non-Cash Settlements & PDF Statements | `/sales/customers/{accounts,transactions}/*` | `sales:customers/{accounting,transactions}` | **Full** | Bulk O(1) `overdue_balance` + `due_this_month_balance`; non-cash settlements with zero vault/stock impact; no 30/60/90+ aging report. |

### 2.8 Purchases & Supplier AP (`purchases/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Purchase Orders (Create, All-Status Net-Delta Edit, Approve, Receive, Invoice, Undo Invoice, Split, Cancel, Delete, Print/PDF, Export) | `/purchases/*`, `/purchase-orders/*` (`purchases/services.py`) | `purchases:orders/{list,view,create,edit,delete,approve,stock,invoice,export}` | **Full** | IAS 2 landed cost WAC allocation; checks `VendorAccount.credit_limit`. **Gaps:** `purchase_order_update_status_ajax` always fails on `pending -> picked/settled` (`views.py:828`); no GRNI GL accrual on `picked` (causes GL 1300 vs subledger gap until invoiced); missing `is_company_area=True` in PO DataScope. |
| Purchase Returns (Linked & Standalone) | `/purchases/returns/*`, `/purchase-return-orders/*` | `purchases:returns/{list,view,create,edit,delete,approve,export}` | **Full** | WAC variance booked to `5300`; `resubmit_return_order` exists in service but unwired in view; PDF/print drops `discount_total` (`invoice_context.py:168`). |

### 2.9 Treasury, Vaults & Vendor Payments (`treasury/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Vaults CRUD, Detail, Zero-Balance Settlement & Export | `/treasury/vaults/*` (`treasury/views.py`, `treasury/services.py`) | `treasury:vaults/{view,manage,settle,export}` | **Partial** | Explicit-role-only zero settlement + deficit `عجز` styling. **Gaps:** `'wallet'` type broken in form/list/export/admin; `bank_name`, `account_number`, `iban`, `gl_account` are Admin-only; changing `vault_type`/`is_rep_vault` does not reclassify GL. |
| Vault Deposits, Withdrawals, Transfers & Transaction Reversals | `/treasury/{transactions,transfer,deposit,withdraw}/*` | `treasury:transactions/{list,create,reverse,export}` | **Partial** | **Gaps:** `reverse_vault_transaction` fails to block `expense_voucher_edit`, `vendor_payment_adjustment`, `vendor_payment_transfer_*`, `collection_adjustment`, `opening_balance`; `VaultTransaction` has no `transaction_date` (backdated GL drift); vault transfers cannot be reversed; no double-submit token. |
| Vendor Payments (Create, Full Edit, Reverse, Export) | `/treasury/payments/*`, `/vendor-payments/*` | `treasury:payments/{list,create,edit,reverse,export}`, `allow_vault_balance_exceeding` | **Full** | Explicit-role-only overdraft; installment FIFO + PO-link reallocation. **Gaps:** `record_vendor_payment` queries `VendorInstallment` without `select_for_update()`; cheques immediately clear (no PDC workflow). |
| Vendor Accounts, Ledger & Non-Cash Settlements | `/accounting/vendors/*`, `/accounting/vendor-transactions/*` | `treasury:vendors/{accounting,transactions}` | **Full** | Live overdue balance; no `due_this_month_balance` (asymmetric with CustomerAccount). |

### 2.10 Accounting & General Ledger (`accounting/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Unified Financial Dashboard (8 Sources + ECharts + Export) | `/finance/dashboard/*` (`views_dashboard.py`, `dashboard_service.py`) | `accounting:dashboard/{view,export}` | **Full** | Strong cash vs accrual vs contractual clarity & drill-downs. N+1 `can_user_access_object` per customer row (`L1003`); ~35–50 queries per GET; `accounting:cashflow/view` is a dead permission. |
| Operating Expenses (`ExpenseVoucher`) | `/finance/expenses/*` (`accounting/views.py`, `accounting/services.py`) | `accounting:expenses/{list,create,edit,approve,reverse,delete,export}` | **Partial (Security Bug)** | **CRITICAL BUG:** `expense_edit` allows `expenses/create` only AND `update_expense()` never checks `require_expense_approval_above` -> bypasses approval threshold! `'accrued'` mode hard-disabled; mobile cards leak buttons. |
| Supplier Account Statement | `/finance/suppliers/<id>/statement/` (`accounting/views.py:573`) | `accounting:reports/view` OR `treasury:vendors/accounting` | **Full** | Scoped subledger statement with Excel export. |
| Accounting Settings & Expense Categories | `/settings/accounting/*` (`views_dashboard.py:356-584`) | `settings:accounting/manage` | **Partial** | Only 3 toggles + `ExpenseType` CRUD in UI; 20 GL account FKs & `cutover_date` are Admin-only; `payroll_expense_presentation` is a dead no-op setting; deleting `ExpenseType` orphans reversed JEs. |
| Chart of Accounts (`Account`) | `accounting/models.py:9`, `posting_service.py` | Admin only | **Backend-Only** | 35 WEA accounts seeded; **zero ERP web UI**. |
| General Ledger & Manual Journal Entries (`JournalEntry`) | `accounting/posting_service.py` | None (Immutable in Admin!) | **Backend-Only (Inaccessible)** | Zero web UI AND blocked in Django Admin (`ImmutableAdminMixin`) — manual JEs require Python shell! |
| Fiscal Years & Periods (`FiscalYear`, `FiscalPeriod`) | `accounting/posting_service.py:224-312` | None (Read-only in Admin) | **Partial / Backend-Only** | Period open/close services exist with zero UI; **year-end closing to Retained Earnings is unimplemented**. |
| Financial Statements (TB, P&L, Balance Sheet, Cash Flow, Subledger Recon) | `/finance/statements/*` (`views.py:665-685`, `reporting_service.py`) | — | **Retired UI (302 Redirect)** | Backend service methods fully coded (1,234L), **but URLs unconditionally 302-redirect to `/finance/dashboard/`!** No Account Ledger drill-down exists at all. |
| Other Revenues (`RevenueVoucher`) & Vendor Bills (`VendorBill`) | `accounting/services.py:827-1169` | Admin read-only | **Backend-Only** | Zero views, URLs, or templates. |
| ERP-to-GL Bridge & Opening Balance Cutover | `erp_integration.py`, `accounting_init_opening_balances.py` | CLI / `auto_post_operational_entries` (default OFF) | **Partial** | 18 operational hooks; **bugs:** opening balance advance filter mismatch vs subledger recon, EOS `payroll_only` imbalance, PO `picked` GRNI gap, hardcoded `'3400'` & `'2027-01-01'`. |

### 2.11 Human Resources & Payroll (`hr/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| HR Dashboard & Employee Self-Service | `/hr/`, `/hr/my-profile/` (`hr/views.py`) | `hr:dashboard/view`, `hr:self_service/view` | **Full** | Clean self-service profile, leaves, attendance, and approved payslip download. |
| Employees CRUD, Org Structure, Branches, History & Versioned Documents | `/hr/employees/*`, `/settings/hr/?tab=org` (`hr/services.py`) | `hr:employees/*`, `hr:documents/*` | **Full** | Strong sensitivity masking & history editing. Hardcodes Egypt 14-digit NID regex; offboarding queries `inventory` & `treasury`. |
| Work Schedules, GPS Attendance, Overnight Shifts, Exceptions & Auto-Absence | `/hr/attendance/*`, `hr_detect_absences` (`hr/attendance_service.py`) | `hr:attendance/*` | **Full** | Rich GPS preview, snapshots & exception flow. **Bug:** `detect_absences_for_date` checks non-existent `employment_end_date`/`termination_date` instead of `leaving_date` (`L1968`); requires external cron. |
| Meetings & GPS Check-in | `/hr/meetings/*`, `finalize_meeting_attendance` (`hr/meeting_service.py`) | `hr:meetings/*` | **Full** | Requires external OS cron for auto-finalization & reminders (docstring falsely claims lazy view run). |
| Vacations / Leaves (Policies, Entitlement Rules, Half-Day, Carryover, Export) | `/hr/leaves/*` (`hr/leave_service.py`) | `hr:leaves/*` | **Full** | Deep Egypt Labor Law 14/2025 opt-in preset + 17 configurable rules + payroll lock. |
| Configurable Automatic Attendance & Meeting Penalties | `/settings/hr/?tab=penalties` (`hr/penalty_service.py`) | `settings:hr/manage` | **Full** | Idempotent progressive tier engine with caps & draft payroll auto-sync. |
| Employee Advances (`vault_disbursement` & `payroll_only`) | `/hr/advances/*` (`hr/payroll_service.py:97-1635`) | `hr:advances/*` | **Full** | Full edit/disburse/repay/reverse/delete lifecycle with vault & GL sync. |
| Adjustments (`reward`, `allowance`/`بدل`, `penalty`) | `/hr/adjustments/*` (`hr/adjustment_service.py`) | `hr:adjustments/*` | **Full** | Cleanly separated across Payroll Column E, G, K. |
| Sales Targets & Incentives | `/hr/targets/*` (`hr/target_service.py`) | `hr:targets/{view,manage}` | **Full** | Top-level hard import on `sales.models` (`SalesOrder`, `SalesReturnOrder`). |
| Payroll Runs (Generate, Sync, Approve, Custody Offset, Disburse, Reverse, Delete, Payslip, Excel) | `/hr/payroll/*` (`hr/payroll_service.py:1637-2986`) | `hr:payroll/*` | **Partial** | Strong vault/GL integration & custom working periods. **Gaps:** Zero automated income tax or statutory social insurance (manual flat column only); `'submitted'` status unwired; N+1 queries (~9-12/emp) in `generate_payroll_run`. |
| End-of-Service Settlements (`EndOfServiceSettlement`) | `hr/payroll_service.py:2989-3168` | Admin only | **Backend-Only (Buggy)** | **Zero web UI/URLs/templates**; unbalanced GL JE bug when `payroll_only` advance is recovered; lacks reversal method & object DataScope check. |
| Company Policies / Lists (Versioned) | `/hr/company-lists/*` (`hr/policy_service.py`) | `hr:company_lists/{view,manage}` | **Full** | Role-scoped policy library with revision history. |

### 2.12 Performance Analytics & Composable Reports (`reports/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| Performance Overview Dashboard & AJAX Drill-Downs | `/performance/overview/*` (`reports/views_performance.py`) | `performance:overview/{view,export}` | **Full** | Counted vs Unsuccessful visits, coverage, per-rep O(1) stats, HTML/PDF/Excel parity. **Bugs:** Sales KPI counts pending orders while `sales_and_returns` counts only `delivered`/`invoiced`; hardcodes Fri/Sat weekend (`services.py:72`). |
| Reports Hub & Composable Report Runner (4 Built-In Reports + Custom Builder) | `/reports/`, `/reports/<slug>/*`, `/settings/reports/*` (`engine.py`, `section_registry.py`) | `reports:hub/{view,export}`, `settings:reports/manage` | **Partial (Scope Gap)** | Strong engine & export parity, **but only 13 sections (8 pharma-visit, 4 customer-sales, 1 profile) — ZERO Inventory, Purchase, Profitability/Margin, AR Aging, Treasury, or HR reports!** In-memory full-dataset pagination (`views_reports.py:101`). |
| Legacy Pharma Models (`SalesTarget`, `CustomerCall`, `CoachingEvaluation`) | `reports/models.py:7-156` | Admin only | **Orphaned / Legacy** | Zero UI; `CoachingEvaluation` is still queried by Performance Overview KPI card! `SalesTarget` conflicts with `hr.RoleSalesTargetRule`. |

### 2.13 Notifications & Native Push (`notifications/`)

| Feature / Page | Route(s) / Code Location | Primary Permissions | Maturity | Gaps / Notes |
|---|---|---|---|---|
| In-App Notification Inbox & Deep-Link Opening | `/notifications/`, `/notifications/<pk>/open/` | `notifications:notifications/view` | **Full** | 117 events across 12 modules, 4-layer DataScope, target re-validation on open. |
| Role Notification Rules Matrix | Embedded in `/settings/roles/<pk>/edit/` | `@require_super_admin` | **Full** | Seeded rules hardcode `medical_rep`/`rep`/`manager`/`accountant`. |
| JSON API & Capacitor FCM Push Delivery | `/api/v1/notifications/*`, `fcm_provider.py`, `process_push_queue` | Session+CSRF + `notifications:notifications/view` | **Partial** | **Bugs:** Repeatable audit actions dropped for 90 days by dedupe key (`hooks.py:157`); `PushDeliveryAttempt` never pruned; prod requires external `process_push_queue` worker (`MAX_DEVICES=0`); `LocMemCache` rate limiting; hardcodes `wea-pharma-mobile` / `com.acme.WEA` / `ج.م`. |

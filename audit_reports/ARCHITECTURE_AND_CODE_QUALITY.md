# Architecture, Code Quality & Cross-Module Workflow Audit

**Project:** WEA Pharma ERP (`c:\D\Cooding\GENERAL\new\WEA`)  
**Audit Mode:** Read-Only Analysis (No code modified)  
**Audit Date:** 2026-12-05

---

## 1. Executive Summary

WEA Pharma ERP is a modular Django `4.2.13` monolith (11 domain apps + `config`, Arabic RTL, EGP, `Africa/Cairo`) with strong foundational patterns in its core transactional services (`sales/services.py`, `purchases/services.py`, `inventory/services.py`, `treasury/services.py`, `reports/visit_analytics.py`) and a well-structured RBAC/DataScope engine (`accounts/scope_service.py`).

However, the audit identified **11 concrete architectural, code-quality, and cross-module consistency findings** (**5 HIGH**, **4 MEDIUM**, **2 LOW**):

- **Cross-Module Financial Drift (HIGH):** Reversed `Collection` and `VendorPayment` records are still counted in `/home/`, `/performance/`, `/reports/`, and list KPI cards; `overdue_balance` / `due_this_month_balance` drift stale on normal collections/returns/payments; and Net Sales / Eligible Returns are calculated with three different definitions across `/home/`, `/reports/`, and `/performance/`.
- **Routing Integrity (HIGH):** Duplicate unnamespaced `include()` mounts in `config/urls.py` create **186 duplicate URL names**, cause `reverse('login')` to resolve to `'/settings/login/'` and `reverse('erp_attachment_view', args=[1])` to resolve to `'/home/attachments/1/view/'`, and shadow 3 routes.
- **Fat Views & Missing Atomicity (HIGH):** Multi-step ORM mutations in `activities/views.py` (5,393 lines), `contacts/views.py` (2,284 lines), `catalog/views.py`, and `accounts/views.py` execute directly in views without `@transaction.atomic`.
- **Coupling & Duplication (MEDIUM):** `master_data` acts as a circular god-app hub (10 mutual `TOP<->TOP` cycles), three parallel attachment tables coexist (`ERPAttachment`, `ContactAttachment`, `PurchaseOrderAttachment`), `master_data/signals.py` runs an unfiltered global `post_delete` signal that double-schedules storage deletions, and 25+ distinct JSON API response envelopes exist.

---

## 2. Django Application Inventory & Architecture Map

### 2.1 Runtime & Infrastructure Stack

| Layer | Actual Implementation |
|---|---|
| Framework & Language | Django `4.2.13`, Python `3.13.3` (target `3.12`/`3.13`), no DRF, no Celery, no pytest |
| Database | Dual switchable via `DB_ENGINE`: MySQL (`mysqlclient==2.3.2`) in production (PythonAnywhere) & local dev (`wea_local`), SQLite (`db.sqlite3`) for isolated local testing/reset workflows |
| Media Storage | Cloudflare R2 via `boto3==1.44.5` (`master_data.storage.CloudflareR2Storage`, strict mode in prod), `FileSystemStorage` in local dev/tests |
| Middleware | Standard 7 Django middlewares (`config/settings.py:97-105`), no custom middleware |
| Context Processors | `master_data.context_processors.company_context` (`config/settings.py:120`) |
| Builtin Template Tags | `master_data.templatetags.erp_tags` (647 lines, globally auto-loaded via `TEMPLATES[0]['OPTIONS']['builtins']`) |
| Signals | `accounts/signals.py` (User/Area auto-warehouse & vault), `master_data/signals.py` (global `post_delete` storage cleanup), `notifications/signals.py` (13 event receivers) |
| Frontend | Django Templates (`124` HTML files), Tailwind Play CDN, Cairo font, Material Symbols, Leaflet, Vanilla JS (`9` modules in `static/js/`), ECharts (`static/libs/echarts.min.js`) |
| Push & Integrations | Firebase Cloud Messaging HTTP v1 (`google-auth`, `requests`), Google Maps / Nominatim / Photon geocoding |
| Reporting & I/O | `openpyxl==3.1.5`, `pandas==2.2.3`, `reportlab==4.4.4` + `arabic-reshaper` + `python-bidi`, `Pillow==10.4.0` |

### 2.2 Application Inventory (11 Domain Apps + `config`)

| App | Primary Responsibility | Largest Files (LOC) | Service Layer | Mgmt Commands |
|---|---|---|---|---|
| `config` | Settings, root URL routing, WSGI/ASGI | `settings.py` (393), `urls.py` (110) | — | 0 |
| `accounts` | Custom `User`, canonical `Role`, `Permission`, `RoleModuleScope`, DataScope, `SecurityAuditLog` | `views.py` (1,461), `scope_service.py` (1,119), `models.py` (633), `permission_registry.py` (606), `permissions.py` (458) | `services.py` (424), `audit_service.py` | 3 (`setup_permissions`, `migrate_to_canonical_roles`, `backfill_representative_resources`) |
| `master_data` | `Area`, `CompanyProfile`, settings singletons, `ERPAttachment`, R2 storage, Excel/PDF engines, dashboard `/home/`, DB ops, WEA data reset/import | `wea_data/import_service.py` (1,958), `wea_integration_service.py` (1,829), `views.py` (1,780), `excel_importers.py` (1,184), `models.py` (791), `excel_utils.py` (711) | `services.py` (494), `classification_service.py` (630), `media_service.py` (342), `db_ops/*` | 21 (`wea_reset`, `wea_import`, `wea_reconcile`, `reconstruct_wea_financials`, `integrate_wea_data`, `db_*`, `migrate_media_to_r2`, `audit_*`, `setup_egypt_areas`) |
| `contacts` | Customers/Suppliers, `ContactAddress`, `ContactPerson`, `ContactAttachment`, `ContactTodo`, UDFs, timeline | `views.py` (2,284), `models.py` (380) | `services.py` (457) | 2 (`sync_contact_statuses`, `activate_suppliers`) |
| `catalog` | `Product`, `ProductCategory`, `VolumeDiscount`, price lists | `views.py` (509), `models.py` (72) | **None** | 0 |
| `inventory` | `Warehouse`, `InventoryStock`, `InventoryLot`, `InventoryMemo`, `ProductTransferRequest` | `views.py` (1,157), `services.py` (1,170), `models.py` (216) | `services.py` (1,170) | 0 |
| `purchases` | `PurchaseOrder`, `PurchaseReturnOrder`, `PurchaseOrderAttachment`, stock receive & invoicing | `services.py` (2,072), `views.py` (1,520), `models.py` (454) | `services.py` (2,072) | 1 (`repair_purchase_invoice_links`) |
| `treasury` | `Vault`, `VaultTransaction`, `VendorAccount`, `VendorTransaction`, `VendorInstallment`, `VendorPayment` | `views.py` (1,315), `services.py` (1,150), `models.py` (186) | `services.py` (1,150) | 0 |
| `sales` | `SalesOrder`, `SalesReturnOrder`, `Collection`, `CustomerAccount`, `CustomerTransaction` | `services.py` (2,655), `views.py` (2,463), `models.py` (544) | `services.py` (2,655) | 1 (`backfill_accounting_postings`) |
| `activities` | `Visit`, `VisitPlan`, `PlannedVisitItem`, `VisitPlanEditRequest`, `Agreement`, `VisitTemplate`, `CoachingEvaluation`, `SalesTarget`, agenda | `views.py` (5,393), `services.py` (1,961), `plan_service.py` (1,381), `models.py` (1,158), `forms.py` (415) | `services.py`, `plan_service.py`, `visit_outcome.py`, `gps_integrity.py` | 2 (`cleanup_test_activities`, `seed_activities`) |
| `reports` | Performance analytics (`/performance/*`), 8 standalone reports (`/reports/*`), `VisitAnalyticsService` | `visit_analytics.py` (1,012), `section_registry.py` (620), `views_performance.py` (516), `views_reports.py` (438), `services.py` (454) | `visit_analytics.py`, `services.py`, `engine.py` | 0 |
| `notifications` | 61 notification events, `Notification`, `NotificationRule`, `NotificationDevice`, `PushDeliveryAttempt`, FCM HTTP v1 | `fcm_provider.py` (768), `services.py` (686), `registry.py` (670), `formatters.py` (630), `views.py` (476), `signals.py` (350) | `services.py`, `channels.py`, `hooks.py` | 3 (`process_push_queue`, `prune_old_notifications`, `seed_notification_rules`) |

### 2.3 Dependency Graph Summary

```mermaid
flowchart TD
    config --> master_data
    config --> accounts
    config --> contacts
    config --> catalog
    config --> inventory
    config --> purchases
    config --> treasury
    config --> sales
    config --> activities
    config --> reports
    config --> notifications

    master_data <-->|10 mutual TOP-level cycles| accounts
    master_data <--> contacts
    master_data <--> sales
    master_data <--> purchases
    master_data <--> treasury
    master_data <--> inventory
    master_data <--> activities
    master_data <--> reports

    purchases <--> treasury
    contacts <--> sales
    contacts <--> treasury
    catalog <--> inventory
    activities <--> reports
```

---

## 3. Detailed Architectural & Code Quality Findings

### [ARCH-01] Reversed Collections & Vendor Payments Are Included in Dashboard, Performance, Reports, and List KPI Totals
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:**
  - `master_data/views.py:402, 532` (`home_view` — `التحصيلات`)
  - `master_data/views.py:426, 540` (`home_view` — `المدفوع للموردين`)
  - `reports/services.py:255, 304` (`get_performance_overview_data`)
  - `reports/section_registry.py:401-410` (`_handle_collections_summary`)
  - `sales/views.py:968, 997-1002` (`collections_list` KPI cards)
  - `treasury/views.py:47, 80-86` (`vendor_payments_list` KPI cards)
- **Actual Evidence:**
  - `reports/services.py:255`: `collections_qs = get_scoped_queryset(Collection.objects.all(), user, 'collection')` (missing `.filter(is_reversed=False)`).
  - `reports/section_registry.py:401-409`: `Collection.objects.filter(collection_date__gte=start_d, collection_date__lte=end_d)` aggregates `Sum('amount')` including reversed rows.
  - `master_data/views.py:402, 426`: `Collection.objects.all()` and `VendorPayment.objects.all()` without `is_reversed=False`.
  - `sales/views.py:997-1002` and `treasury/views.py:80-86`: aggregate `Sum('amount')` over the full list queryset (which includes reversed rows).
  - By contrast, `sales/models.py:203`, `purchases/models.py:194`, `sales/services.py:1475`, `treasury/services.py:410`, and `master_data/wea_data/reconciliation_service.py:293,363` all explicitly filter `is_reversed=False`.
- **Why It Matters:** Reversing an erroneous collection or vendor payment properly reverses the vault, account ledger, and order remaining balance, yet executive KPIs and financial reports stay permanently inflated by the reversed amounts.
- **Affected Modules / Workflows:** `master_data` (`/home/`), `reports` (`/performance/`, `/reports/`), `sales` (`/sales/collections/`), `treasury` (`/treasury/payments/`).
- **Expected Impact:** Overstated cash collection and supplier payment totals whenever any reversal occurs.
- **Recommended Solution:** Add an `.active()` queryset method (`filter(is_reversed=False)`) on `Collection` and `VendorPayment`, use it across all dashboard/report aggregations, and use conditional `Sum('amount', filter=Q(is_reversed=False))` for list-page KPI summary cards (while still showing reversed rows in the table with a reversed badge).
- **Production Access Needed:** No.
- **Verification:** Create and reverse a `Collection` and a `VendorPayment`; assert `/home/`, `/performance/overview/`, `/reports/` collections summary, `/sales/collections/`, and `/treasury/payments/` KPI totals exclude the reversed amounts.

---

### [ARCH-02] `overdue_balance` and `due_this_month_balance` Drift Stale on Normal Collections, Returns, and Vendor Payments
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:**
  - `sales/services.py:1543-1545` (`CollectionService.record_collection`)
  - `treasury/services.py:529-531` (`TreasuryService.record_vendor_payment`)
  - `master_data/views.py:150, 563-569` (`home_view` sunburst & KPI cards)
- **Actual Evidence:**
  - `CollectionService.record_collection` (`sales/services.py:1543-1545`) saves only `['current_balance', 'last_transaction_date']`.
  - `TreasuryService.record_vendor_payment` (`treasury/services.py:529-531`) saves only `['current_balance', 'last_transaction_date', 'updated_at']`.
  - Only `zero_customer_balance()` (`sales/services.py:117-118`), `record_settlement()` (`sales/services.py:223-229`), and `record_vendor_settlement()` (`treasury/services.py:167-169`) clamp `overdue_balance` / `due_this_month_balance` against `current_balance`.
- **Why It Matters:** When a customer settles their debt via a normal `Collection` or `SalesReturnOrder`, `current_balance` drops to `0.00` while `overdue_balance` and `due_this_month_balance` retain their old non-zero values. `/home/` KPI cards (`المديونية المتأخرة للعملاء`, `واجب السداد الشهر الحالي`) and `_build_reps_sunburst_pair` (`Q(current_balance__gt=0) | Q(overdue_balance__gt=0)`) then report phantom overdue balances for paid-off accounts.
- **Affected Modules / Workflows:** `sales`, `treasury`, `master_data`, `reports`.
- **Expected Impact:** Phantom overdue receivables/payables on dashboards after real payments.
- **Recommended Solution:** Add a shared `clamp_aging_buckets()` helper on `CustomerAccount` and `VendorAccount` and invoke it in every balance-reducing service method (collections, sales returns, order edits/deletes, vendor payments, purchase returns, settlements) so `overdue_balance <= max(0, current_balance)` and `due_this_month_balance <= max(0, current_balance)`.
- **Production Access Needed:** No (optional one-time reconciliation script if existing prod accounts already drifted).
- **Verification:** Set `current_balance=1000`, `overdue_balance=500`, `due_this_month_balance=500`; record a `1000` collection via `CollectionService.record_collection`; assert both aging buckets clamp to `0.00`.

---

### [ARCH-03] Inconsistent Net Sales & Eligible Returns Definitions Across `/home/`, `/reports/`, and `/performance/`
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:**
  - `master_data/views.py:480-488, 528` (`home_view`)
  - `reports/section_registry.py:327-352` (`_handle_sales_and_returns`)
  - `reports/services.py:251, 298` (`get_performance_overview_data`)
- **Actual Evidence:**
  - `/home/` (`master_data/views.py:480-488, 528`): Delivered sales (`delivered`, `invoiced`) filtered by `delivery_date` (fallback `order_date`); accepted returns (`settled`, `delivered`, **`approved`**) filtered by `settled_at__date` (fallback `order_date`); `net_sales = max(0, so_deliv - ro_acc)`.
  - `/reports/` (`reports/section_registry.py:327-352`): Delivered sales (`delivered`, `invoiced`) filtered by **`order_date`**; returns (`delivered`, `settled` — **excludes `approved`**) filtered by **`order_date`**; `net_sales = gross_sales - returns_val` (unclamped).
  - `/performance/` (`reports/services.py:251, 298`): Sales orders `exclude(status__in=['cancelled', 'rejected'])` (includes `pending`, `manager_approval`, `preparing`, `approved`) filtered by `order_date`.
- **Why It Matters:** For the exact same date range and user scope, three executive screens display three different sales/returns/net-sales numbers.
- **Affected Modules / Workflows:** `master_data`, `reports`, `sales`.
- **Expected Impact:** Executive reporting discrepancies across modules.
- **Recommended Solution:** Centralize canonical `SalesAnalyticsService` `Q` definitions (following the exact pattern of `reports/visit_analytics.py`), standardize return status eligibility, and clearly label "Booked Orders" vs "Delivered Net Sales".
- **Production Access Needed:** No.
- **Verification:** Add cross-module regression test comparing `/home/` and `/reports/` for an order whose `order_date` and `delivery_date` span months and an `approved` return.

---

### [ARCH-04] Duplicate Unnamespaced `include()` Mounts in `config/urls.py` Cause 186 Duplicate URL Names, Broken `reverse()`, and 3 Shadowed Routes
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `config/urls.py:24-25, 36-39, 41-42, 46, 51, 54, 56`, `master_data/urls.py:12`
- **Actual Evidence:**
  - 5 app URLconfs are mounted twice without namespaces (`accounts.urls` at `auth/` and `settings/`; `master_data.urls` at `''` and `home/`; `activities.urls` at `activities/` and `''`; `catalog.urls` at `catalog/` and `products/`; `purchases.urls` at `purchases/` and `purchase-orders/`), creating **1,013** patterns with **186 duplicate URL names**.
  - Live `django.urls.reverse()` verification:
    - `reverse('login')` → `'/settings/login/'` (contradicting `settings.LOGIN_URL = '/auth/login/'`)
    - `reverse('branding_settings')` → `'/home/settings/branding/'`
    - `reverse('erp_attachment_view', args=[1])` → `'/home/attachments/1/view/'`
  - **3 shadowed/unreachable routes:** `settings/users/` (`master_data/urls.py:12` shadowed by `accounts.urls`), `agenda/` (`activities/urls.py:10` shadowed by `config/urls.py:37`), `approvals/` (`activities/urls.py:7` shadowed by `config/urls.py:36`).
- **Why It Matters:** Every `{% url %}` tag for `master_data` and `accounts` silently resolves to unintended alias paths (`/home/...`, `/settings/login/`), and unrelated endpoints are accidentally exposed under `/settings/login/`, `/auth/roles/`, and `/home/excel/import/...`.
- **Affected Modules / Workflows:** `config`, `accounts`, `master_data`, `activities`, `catalog`, `purchases`.
- **Expected Impact:** Confusing URLs, broken canonical redirects, and subtle routing collisions.
- **Recommended Solution:** Include each app's `urls.py` exactly **once** under its canonical prefix. Replace legacy reference-ERP aliases with explicit, uniquely named alias `path()` or `RedirectView` entries (e.g., `path('home/', views.home_view, name='home_alias')`), and remove the 3 shadowed routes.
- **Production Access Needed:** No.
- **Verification:** Add a URL test asserting zero duplicate route names and `reverse('login') == '/auth/login/'`, `reverse('erp_attachment_view', args=[1]) == '/attachments/1/view/'`, while preserving HTTP 200/302 compatibility on documented alias URLs.

---

### [ARCH-05] Fat Views & Multi-Step ORM Mutations Without `@transaction.atomic`
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:**
  - `activities/views.py` (**5,393 lines**, 70 direct ORM mutations): `visit_detail` (495 LOC), `agenda_view` (425 LOC), `visit_create` (413 LOC), `planned_visits_list` (368 LOC), `planned_visits_bulk_add` (355 LOC), `visit_action` (L4530-4824, 295 LOC, 6 ORM mutations, no `transaction.atomic`), `agreement_create`/`agreement_edit`/`agreement_action` (L580-801, no `transaction.atomic`).
  - `contacts/views.py` (**2,284 lines**, 43 direct ORM mutations): `contact_edit` (L953-1413, 461 LOC, 11 ORM mutations, no `transaction.atomic`), `contact_create` (L625-931, 307 LOC, 7 ORM mutations, no `transaction.atomic`), `contact_add_address`/`contact_delete_address` (L2039-2152, no `transaction.atomic`).
  - `catalog/views.py` (509 lines, no `services.py`): `product_create` (L106-231), `product_edit` (L235-355, deletes & recreates volume discounts without `transaction.atomic`).
  - `accounts/views.py` (1,461 lines): `user_edit` (L538-705, 7 ORM mutations, no `transaction.atomic`), `role_duplicate` (L1335-1401, creates `Role`, `RoleModuleScope`, `NotificationRule` without `transaction.atomic`).
- **Why It Matters:** Mid-request errors (validation failure, DB lock, R2 timeout) leave partially committed records (e.g., deleted volume discounts without replacements, partially cloned roles, updated user fields despite failed area validation). Monolithic 400–500-line views also impede maintainability and unit testing.
- **Affected Modules / Workflows:** `activities`, `contacts`, `catalog`, `accounts`.
- **Expected Impact:** Partial writes / inconsistent state on errors; high regression risk.
- **Recommended Solution:** Wrap multi-step mutations in `@transaction.atomic` inside service functions (`contacts/services.py`, `catalog/services.py`, `activities/services.py`, `accounts/services.py`) and split `activities/views.py` into focused view modules (`views_visits.py`, `views_plans.py`, `views_agreements.py`, `views_agenda.py`).
- **Production Access Needed:** No.
- **Verification:** Simulate mid-mutation exceptions in unit tests for `contact_edit`, `product_edit`, `role_duplicate`, and `user_edit`, asserting full rollback.

---

### [ARCH-06] Global Unfiltered `post_delete` Signal Double-Schedules Storage Deletions & Runs Excess Queries
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `master_data/signals.py:14-52`
- **Actual Evidence:**
  - `@receiver(post_delete)` (line 14) has no `sender=` filter, executing a `ContentType` + `ERPAttachment.objects.filter(...)` query on **every** model deletion across 9 apps (including line items and transactions).
  - Lines 47-52 iterate `ERPAttachment`s, call `att.delete()` (which recursively triggers the same signal at lines 21-25 and calls `schedule_storage_deletion`), and then call `schedule_storage_deletion(key, size_bytes=sz)` a **second time**.
- **Why It Matters:** Redundant DB queries on every delete/cascade and duplicate storage-deletion scheduling for every deleted parent attachment.
- **Affected Modules / Workflows:** `master_data`, all apps performing deletions.
- **Expected Impact:** Unnecessary DB load on cascade deletes and duplicate R2 delete queue entries/calls.
- **Recommended Solution:** Restrict the `ERPAttachment` lookup to the allowlist of attachment-capable models (`ATTACHMENT_MODEL_MAP`) and remove the duplicate `schedule_storage_deletion` call at lines 51-52 (letting `sender is ERPAttachment` handle it once).
- **Production Access Needed:** No.
- **Verification:** Delete a parent object with 1 `ERPAttachment` and assert `schedule_storage_deletion` is invoked exactly once; delete a `SalesOrderItem` and assert 0 `ERPAttachment` queries occur.

---

### [ARCH-07] Circular App Dependencies & `master_data` God-App Hub
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `master_data` ↔ all 10 other apps (`master_data/views.py`, `master_data/excel_importers.py`, `master_data/pdf_views.py`, `master_data/wea_data/`, `master_data/wea_integration_service.py`, `master_data/urls.py:7`); plus domain cycles `purchases <-> treasury`, `contacts <-> sales`, `contacts <-> treasury`, `catalog <-> inventory`, `activities <-> reports`.
- **Actual Evidence:** `master_data` simultaneously acts as the lowest-level foundation app (`Area`, `CompanyProfile`, `excel_utils`, `search_utils`, `storage`) AND the highest-level orchestrator (executive dashboard `/home/`, cross-app Excel importers, PDF service, WEA data migration), creating 10 mutual `TOP<->TOP` import cycles. Notice late top-level imports such as `contacts/views.py:2332`.
- **Why It Matters:** Fragile import ordering, tight coupling, and high blast radius when modifying shared utilities.
- **Affected Modules / Workflows:** All 11 apps.
- **Expected Impact:** Maintenance friction and risk of circular import errors during refactoring.
- **Recommended Solution:** Keep `master_data` as a pure low-level foundation app and gradually move high-level cross-app orchestrators (`home_view`, `excel_importers`, `wea_data`) into a dedicated top-level app/package that imports downward only. (Do NOT rewrite unless refactoring those modules.)
- **Production Access Needed:** No.
- **Verification:** Run an AST import-graph check confirming zero `TOP<->TOP` cycles.

---

### [ARCH-08] Three Parallel Attachment Systems (`ERPAttachment`, `ContactAttachment`, `PurchaseOrderAttachment`)
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `master_data/models.py:495` (`ERPAttachment`), `contacts/models.py:340` (`ContactAttachment`), `purchases/models.py:356` (`PurchaseOrderAttachment`).
- **Actual Evidence:** Every R2/storage/cleanup/audit workflow (`media_service.py:178-193`, `migrate_media_to_r2.py:35-85`, `master_data/signals.py:38-42`, `reset_service.py:588`, `audit_r2_media.py`) must special-case all three tables and three separate upload/download view stacks. Notably, `wea_local` currently has **0 rows** in `ContactAttachment` and **0 rows** in `PurchaseOrderAttachment`, while all 7 production attachments are in `ERPAttachment`.
- **Why It Matters:** Violates AGENTS.md Rule A.6 (no parallel implementations) and triples maintenance/security surface for private attachments.
- **Affected Modules / Workflows:** `master_data`, `contacts`, `purchases`.
- **Expected Impact:** Ongoing security/storage maintenance overhead.
- **Recommended Solution:** Verify production row counts for `ContactAttachment` and `PurchaseOrderAttachment` (read-only), migrate any rows into `ERPAttachment`, and retire the two legacy tables/views.
- **Production Access Needed:** Yes (read-only row count verification before any future deprecation).
- **Verification:** Confirm all contact and PO attachments upload/preview/download via `/attachments/<id>/view/`.

---

### [ARCH-09] Inconsistent JSON API Response Envelopes (25+ Distinct Schemas)
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** Across all apps (`{'success', 'message'}` × 120, `{'error'}` × 32, `{'status', 'message'}` × 9, `{'error', 'detail'}` × 8, `{'status', 'code', 'message'}` in `notifications/views.py`, `{'success', 'error'}` in `master_data/attachment_views.py`, and 4 different search-result shapes).
- **Why It Matters:** Frontend JS and Capacitor mobile clients must write ad-hoc parsing for each endpoint (`data.success` vs `data.status === 'ok'`, `data.error` vs `data.message` vs `data.detail`).
- **Affected Modules / Workflows:** All JSON/AJAX endpoints and `static/js/`.
- **Expected Impact:** Fragile frontend error handling and mobile integration friction.
- **Recommended Solution:** Introduce shared `api_ok()` / `api_error()` helpers for all new/updated endpoints while preserving backward-compatible keys for existing consumers.
- **Production Access Needed:** No.
- **Verification:** API contract tests asserting consistent error keys.

---

### [ARCH-10] Dead Code & Superseded Legacy Modules (`reports/urls.py`, `wea_integration_service.py`)
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:**
  - `reports/urls.py` (5 lines — completely unreferenced; `config/urls.py:47-48` includes `reports.urls_performance` and `reports.urls_reports` directly).
  - `master_data/wea_integration_service.py` (1,829 lines) + `master_data/management/commands/integrate_wea_data.py` (60 lines) — superseded by `master_data/wea_data/`, kept alive only because `master_data/wea_data/utils.py:23-30` imports 6 tiny parsing helpers from it.
  - `master_data/urls.py:12` (`settings_users_redirect` — dead/shadowed).
- **Why It Matters:** Inflates codebase size and pulls 8 apps' models into top-level imports via `wea_data/utils.py`.
- **Affected Modules / Workflows:** `reports`, `master_data`.
- **Expected Impact:** Reduced clarity and unnecessary import coupling.
- **Recommended Solution:** Move the 6 parsing helpers into `master_data/wea_data/utils.py`, remove `reports/urls.py`, and retire `wea_integration_service.py` once `reconstruct_wea_financials.py` and legacy tests no longer reference it.
- **Production Access Needed:** No.
- **Verification:** `python manage.py check` and full test suite pass.

---

### [ARCH-11] Global Builtin `erp_tags.py` Couples All Templates to 8 Apps for Admin-Only Dashboard Tag
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `master_data/templatetags/erp_tags.py:201-288`
- **Actual Evidence:** `erp_tags` is registered in `TEMPLATES[0]['OPTIONS']['builtins']` (`config/settings.py:123`), yet contains an admin-only dashboard tag that imports models and runs 22 queries across 8 apps.
- **Why It Matters:** Unnecessary coupling inside a globally auto-loaded template tag module.
- **Affected Modules / Workflows:** `master_data`, Django Admin.
- **Expected Impact:** Minor architectural coupling and admin load overhead.
- **Recommended Solution:** Move admin dashboard KPI calculation into a custom `AdminSite.index()` or a dedicated `admin_dashboard_tags` library loaded only in `templates/admin/index.html`.
- **Production Access Needed:** No.
- **Verification:** Render `/admin/` and verify identical KPIs.

---

## 4. Cross-Module End-to-End Workflow Audit

| End-to-End Workflow | Integrity Status | Verified Strengths | Identified Cross-Module Drifts / Gaps |
|---|---|---|---|
| **Contact → SalesOrder → Stock → Collection → CustomerAccount → Vault → Reports** | **PARTIAL DRIFT** | Atomic locking (`select_for_update`), `with_payment_totals()` per-order remaining, immutable reversed collections, order-aware stock availability | (1) Reversed `Collection`s included in `/home/`, `/performance/`, `/reports/`, `/sales/collections/` KPIs (`ARCH-01`); (2) `overdue_balance`/`due_this_month_balance` stale after normal collections/returns (`ARCH-02`); (3) Net Sales & return statuses diverge across `/home/`, `/reports/`, `/performance/` (`ARCH-03`); (4) Hard-delete of posted ledger rows in `delete_order` (`SEC-07`) |
| **Supplier → PurchaseOrder → Inventory → VendorPayment → VendorAccount → Vault** | **PARTIAL DRIFT** | Atomic stock/lot receive, FIFO installment settlement, explicit role-only overdraft guard (`treasury:payments/allow_vault_balance_exceeding`) | (1) Reversed `VendorPayment`s included in `/home/` & `/treasury/payments/` KPIs (`ARCH-01`); (2) `VendorAccount.overdue_balance` stale after payments (`ARCH-02`); (3) `undo_invoice` race/stale flag/double-deduct on delete (`SEC-01`); (4) `split_order` permits splitting already-stocked `picked` orders (`SEC-05`); (5) `reverse_vault_transaction` allows reversing `vendor_payment_reversal` (`SEC-02`) |
| **Warehouse → Stock Transfer → Inventory Balance** | **CONSISTENT** | Executes atomically via `InventoryMemoService._apply_memo_core`, canonical stock locking, destination-validated reversal | Minor: SQL annotations in `inventory/views.py:58,94,161` and `master_data/views.py:598` compute `qty_on_hand - qty_reserved` without `Greatest(0, ...)` clamp (unlike `InventoryStock.qty_available` property) |
| **Visit → Attachment → Contact → Analytics** | **MOSTLY CONSISTENT** | Centralized `COMPLETED_VISIT_Q` (`reports/visit_analytics.py`) and `activities/visit_outcome.py` reused consistently across `/home/`, `/performance/`, `/reports/` | `activities/views.py` is 5,393 lines; `visit_action` lacks `@transaction.atomic` (`ARCH-05`); `planned_visits_list` has severe N+1 (`PERF-01`) |
| **Agreement → Approval → Attachment → Timeline** | **FUNCTIONAL / FRAGILE** | Unified `ERPAttachment`, timeline builder, notification signals | `agreement_create`/`edit`/`action` mutate DB directly in views without `@transaction.atomic` (`ARCH-05`); deleting an agreement double-schedules attachment deletion (`ARCH-06`) |

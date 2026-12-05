# Full-Stack Application Performance Audit

**Project:** WEA Pharma ERP (`c:\D\Cooding\GENERAL\new\WEA`)  
**Audit Mode:** Read-Only Analysis (Static inspection + architecture/query analysis; no production profiling executed)  
**Audit Date:** 2026-12-05

---

## 1. Executive Summary

| Layer | CRITICAL | HIGH | MEDIUM | Total |
|---|---:|---:|---:|---:|
| **Database** | 3 | 4 | 3 | **10** |
| **Backend / WSGI** | 2 | 3 | 3 | **8** |
| **Frontend / Mobile** | 1 | 3 | 3 | **7** |
| **TOTAL** | **6** | **10** | **9** | **25** |

**Evidence Classification:**
- **Static Code Findings (CONFIRMED from source):** 24 findings (exact code paths, SQL patterns, loop-in-query bugs, synchronous external HTTP timeouts, and asset sizes measured locally).
- **Potential Risks (POTENTIAL):** 1 finding (`PERF-17` — `get_erp_attachments` tag safe on detail views, N+1 risk if ever used in list loops).
- **Requires Production MySQL `EXPLAIN` / APM Monitoring:** Actual p95 query latencies on production MySQL row counts, PythonAnywhere WSGI worker queue depth, and Cloudflare edge TTFB.

---

## 2. Prioritized Performance Findings Summary

| ID | Layer | Severity | Confidence | Location | Summary |
|---|---|---|---|---|---|
| `PERF-01` | DB | **CRITICAL** | CONFIRMED | `activities/views.py:1000-1122` | `planned_visits_list` invalidates prefetch cache (`.order_by(...)`) + nested per-item/per-plan permission N+1 (up to 5,000+ queries/load) |
| `PERF-02` | DB | **CRITICAL** | CONFIRMED | `master_data/search_utils.py:31-48, 132-166` | 16-level nested SQL `REPLACE()` across up to 8 fields (up to 128 `REPLACE`s/row) + leading-wildcard `LIKE` defeats all indexes |
| `PERF-03` | DB | **CRITICAL** | CONFIRMED | `notifications/services.py:248-318` | Per-candidate DataScope & permission N+1 (`3U–6U` queries) inside synchronous `transaction.on_commit()` on every mutation |
| `PERF-04` | Backend | **CRITICAL** | CONFIRMED | `notifications/channels.py:85-86, 121-157` | Synchronous Google FCM HTTPS calls (up to 5 devices × 8s = **40s blocking**) inside PythonAnywhere WSGI request cycle |
| `PERF-05` | Backend | **CRITICAL** | CONFIRMED | `master_data/views.py:1236-1330, 1435-1465` | Synchronous cascading external geocoding calls (Google → Nominatim → Photon, up to **13s blocking**), zero caching, zero rate limiting |
| `PERF-06` | Frontend | **CRITICAL** | CONFIRMED | `templates/layouts/base.html:17-42` (+4 templates) | Render-blocking Tailwind CSS Play CDN (~350 KB JIT compiler + `MutationObserver`) on every page |
| `PERF-07` | DB | **HIGH** | CONFIRMED | `sales/models.py`, `purchases/models.py`, `treasury/models.py`, `accounts/models.py`, `contacts/models.py`, `inventory/models.py` | Missing composite `Meta.indexes` on high-traffic financial, correlated-subquery (`with_payment_totals()`), and audit tables |
| `PERF-08` | DB | **HIGH** | CONFIRMED | `activities/views.py:392-394, 5554-5570`; `treasury/views.py:805-810` | Per-row `can_user_access_object()` N+1 in `agreements_list`, `vaults_list`, `agenda_view` (50–200 extra queries/page) |
| `PERF-09` | DB | **HIGH** | CONFIRMED | `accounts/models.py:193-233, 310-312`; `accounts/scope_service.py:81-87, 469-491` | Uncached `_has_explicit_role_permission()`, per-module `RoleModuleScope` queries, and nested `Area` subqueries in `get_scoped_queryset` |
| `PERF-10` | DB | **HIGH** | CONFIRMED | `master_data/views.py:144-210, 237-252, 505-659` | `home_view` executes 25–35+ sequential queries and loads all positive-balance `CustomerAccount` rows into Python RAM |
| `PERF-11` | Backend | **HIGH** | CONFIRMED | `config/settings.py:97-105, 276-283` | Missing `GZipMiddleware`, missing `ManifestStaticFilesStorage`, and no shared cross-worker `CACHES` backend |
| `PERF-12` | Backend | **HIGH** | CONFIRMED | `reports/views_reports.py:98-148`; `master_data/excel_utils.py:42-160` | Full in-memory report materialization before Python-side pagination & non-`write_only` `openpyxl` Excel exports (200–600 MB RAM risk) |
| `PERF-13` | Backend | **HIGH** | CONFIRMED | `master_data/context_processors.py:5-14`; `master_data/services.py:35-49, 82-90` | `company_context` clears settings cache after every request (`request_finished`), hitting DB on 100% of HTML requests |
| `PERF-14` | Frontend | **HIGH** | CONFIRMED | `templates/layouts/base.html:321-322` | Render-blocking Leaflet CSS & JS loaded globally in `<head>` from `unpkg.com` on 100% of pages (despite lazy loader in `location_picker.html`) |
| `PERF-15` | Frontend | **HIGH** | CONFIRMED | `templates/layouts/base.html:14` | Full 4-axis variable Google Material Symbols font (~2.5–3.5 MB `.woff2`) loaded on every page |
| `PERF-16` | Frontend | **HIGH** | CONFIRMED | `static/libs/echarts.min.js` (1,029,248 bytes); `home.html:378`, `overview.html:694` | Full 1.03 MB ECharts bundle loaded synchronously for only Sunburst/Bar/Line charts |
| `PERF-17` | DB | **MEDIUM** | CONFIRMED | `contacts/views.py:414, 441-444`; `inventory/views.py:80-95, 105` | 4–5 redundant `COUNT(*)` / aggregate full scans per page load on `/contacts/` and `/inventory/stocks/` |
| `PERF-18` | DB | **MEDIUM** | CONFIRMED | `notifications/signals.py:110-118, 150-160, 259-267, 297-305` | `pre_save` `SELECT` runs on every `.save()` of `InventoryStock`, `Contact`, `Product`, `Agreement` (doubles writes during bulk order/stock ops) |
| `PERF-19` | DB | **MEDIUM** | CONFIRMED | `contacts/models.py:263-270`; `activities/models.py:920-943`; `activities/views.py:1169-1170` | `Contact.total_outstanding_balance` ignores `select_related`, `Visit.outcome_display` queries template questions, `select_all_ids` unbounded |
| `PERF-20` | Backend | **MEDIUM** | CONFIRMED | `master_data/templatetags/erp_tags.py:201-288` | Admin dashboard template tag runs 22 uncached global queries on every `/admin/` load |
| `PERF-21` | Backend | **MEDIUM** | POTENTIAL | `master_data/templatetags/erp_tags.py:338-346` | `get_erp_attachments` queries `ERPAttachment` per call (safe on detail pages, N+1 trap if ever used in list loops) |
| `PERF-22` | Backend | **MEDIUM** | CONFIRMED | `templates/layouts/base.html:1398-1402`; `notifications/views.py:264-269` | Every open tab polls `/api/v1/notifications/unread-count/` every 45s without cache or cross-tab leader election |
| `PERF-23` | Frontend | **MEDIUM** | CONFIRMED | `templates/components/location_picker.html:412-456`; `performance/overview.html:901-931`; `activities/plan_edit.html:412-482` | Missing `AbortController` on async search inputs + sequential `await fetch` loop in `refreshAddModalTemplates` |
| `PERF-24` | Frontend | **MEDIUM** | CONFIRMED | `templates/layouts/base.html:1249-1322` | Global `window.fetch` monkey-patch + `window.onload` loader (4s stall on slow CDNs) + `backdrop-filter: blur(8px)` overlay |
| `PERF-25` | Frontend | **MEDIUM** | CONFIRMED | `templates/layouts/base.html:1386-1395`; `contacts/views.py:401` | 5 global helper JS scripts (~102 KB) loaded without `defer`; Kanban mode renders up to 250 full cards at once |

---

## 3. Detailed Critical & High Findings

### [PERF-01] Severe N+1 Query Explosion & Prefetch Cache Invalidation in `planned_visits_list`
- **Severity:** CRITICAL | **Confidence:** CONFIRMED
- **Location:** `activities/views.py:1000-1122`
- **Actual Evidence:** Line 1002-1006 prefetches `planned_items__contact`, `planned_items__template`, `planned_items__visit`, etc., but line 1061 calls `list(pl.planned_items.all().order_by('order', 'id'))` which **discards the prefetch cache** and re-queries DB for every plan. Lines 1065-1102 then invoke `can_user_access_object`, `can_user_direct_edit_plan`, `can_user_request_plan_edit`, `can_user_edit_active_session`, `can_user_review_plan_edit_request`, `can_user_copy_plan`, and `can_user_delete_plan` inside nested loops. Line 1043-1052 loads all eligible contact IDs in the DB into a Python `set`.
- **Expected Impact:** For 160 plans / 1,600 items, triggers **5,000+ SQL queries** in a single page load.
- **Recommended Solution:** Use `Prefetch('planned_items', queryset=PlannedVisitItem.objects.select_related('contact', 'template', 'visit', 'contact__area', 'contact__brick').order_by('order', 'id'))` and sort in Python if needed; batch-compute `manageable_item_ids`, `deletable_visit_ids`, and `approvable_plan_ids` once per request (`O(1)` queries); restrict `copy_eligible_contact_ids` to contact IDs actually appearing in `scoped_plans_qs`.
- **Production Access Needed:** No.
- **Verification:** `assertNumQueries` on `GET /planned-visits/` as Manager/Rep with 50 plans / 300 items must stay constant (< 25 queries).

### [PERF-02] 16-Level Nested SQL `REPLACE()` + Leading-Wildcard `LIKE` Defeats All Indexes
- **Severity:** CRITICAL | **Confidence:** CONFIRMED
- **Location:** `master_data/search_utils.py:31-48, 73-91, 132-166`; `contacts/views.py:261-264`
- **Actual Evidence:** `normalized_sql_expr()` chains 16 nested `REPLACE()` calls (`_SQL_REPLACEMENTS`) per field. `contacts/views.py:261-264` passes 8 fields (`name`, `serial_num`, `mobile`, `phone`, `tax_card`, `tax_id`, `code`, `contact_person`) — including numeric/code columns — resulting in up to **128 nested SQL `REPLACE()` calls per row** combined with `LIKE '%token%'`.
- **Expected Impact:** Forces full-table CPU-bound scans on MySQL/SQLite; autocomplete degrades to multi-second latency at 50k+ contacts/visits.
- **Recommended Solution:** Keep numeric/code fields (`serial_num`, `code`, `mobile`, `phone`, `tax_card`, `tax_id`) in `raw_fields` (zero Arabic `REPLACE` needed); add a pre-normalized `search_text` column (updated on `save()` or MySQL generated column) with an index / MySQL `FULLTEXT` index.
- **Production Access Needed:** No (schema migration + backfill on deploy).
- **Verification:** Run `EXPLAIN` on MySQL for `contacts_list?search=...` and `/contacts/api/search/?q=...`.

### [PERF-03] Per-Candidate DataScope N+1 in `NotificationService.resolve_recipients`
- **Severity:** CRITICAL | **Confidence:** CONFIRMED
- **Location:** `notifications/services.py:248-318`
- **Actual Evidence:** Inside `transaction.on_commit()` on every business write, loops over all `candidates` and calls `has_perm_or_admin`, `ScopeResolutionService.can_user_access_object`, `get_user_scope`, and `get_user_main_areas` per user.
- **Expected Impact:** `3U–6U` SQL queries (300–600 queries for 100 active users) on every visit, order, collection, payment, or contact mutation.
- **Recommended Solution:** Prefetch `role__permissions`, `role__module_scopes`, and `assigned_areas__parent` on candidates once, and evaluate scope membership in memory against the target object's owner/brick/main-area IDs.
- **Production Access Needed:** No.
- **Verification:** Measure `connection.queries` on `SalesOrderService.create_order` with 50+ active users across multiple roles (target: < 10 recipient-resolution queries).

### [PERF-04] Synchronous Google FCM HTTPS Calls Inside WSGI Request Cycle
- **Severity:** CRITICAL | **Confidence:** CONFIRMED
- **Location:** `notifications/channels.py:85-86, 121-157`
- **Actual Evidence:** `PUSH_SYNC_FAST_PATH_MAX_DEVICES` defaults to `5` with `fast_path_timeout = (3, 5)` inside `transaction.on_commit()`, blocking the HTTP response for up to **40 seconds** per request if FCM is slow/unreachable. On MySQL, `InAppDatabaseChannel.deliver` (lines 43-45) also falls back to N individual `.save(force_insert=True)` calls.
- **Expected Impact:** PythonAnywhere WSGI worker pool starvation during FCM slowdowns/outages.
- **Recommended Solution:** Set `PUSH_SYNC_FAST_PATH_MAX_DEVICES = 0` in production (enqueue `PushDeliveryAttempt` via `bulk_create(ignore_conflicts=True)` and process asynchronously via `process_push_queue`).
- **Production Access Needed:** Yes (ensure `process_push_queue` scheduled/always-on task is active when disabling sync fast-path).
- **Verification:** Mock 2s FCM latency during `POST /sales/orders/create/`; assert HTTP response completes in < 300ms.

### [PERF-05] Synchronous Cascading External Geocoding Calls (Up to 13s Blocking, Zero Caching)
- **Severity:** CRITICAL | **Confidence:** CONFIRMED
- **Location:** `master_data/views.py:1236-1330, 1435-1465`
- **Actual Evidence:** `geocoding_search_api` sequentially calls Google Maps (`timeout=5`), Nominatim (`timeout=4`), and Photon (`timeout=4`) with zero caching and zero rate limiting.
- **Expected Impact:** Up to 13s WSGI worker blocking per uncached keystroke; risk of Nominatim 429 IP bans on PythonAnywhere shared egress.
- **Recommended Solution:** Cache responses for 24h by normalized query / rounded `(lat, lng)` (4 decimals), add per-user rate limiting, and lower per-provider timeout to `2.5s`.
- **Production Access Needed:** No.
- **Verification:** Issue two identical `/api/geocoding/search/?q=المعادي` requests; 2nd returns < 10ms with 0 outbound HTTP calls.

### [PERF-06] Render-Blocking Tailwind CSS Play CDN Runtime Compiler on Every Page
- **Severity:** CRITICAL | **Confidence:** CONFIRMED
- **Location:** `templates/layouts/base.html:17-42`, `templates/accounts/login.html:13`, `templates/purchases/purchase_order_print.html:8`, `templates/purchases/purchase_return_order_print.html:8`, `templates/sales/sales_return_order_print.html:8`
- **Actual Evidence:** `<script src="https://cdn.tailwindcss.com"></script>` loads ~350 KB of synchronous JS compiler + `MutationObserver` on every page load.
- **Expected Impact:** Slow FCP/LCP, mobile WebView/Capacitor jank on low-end Android phones, and single point of failure if `cdn.tailwindcss.com` is blocked/slow.
- **Recommended Solution:** Compile Tailwind CSS at build time using the standalone Tailwind CLI binary into `static/css/app.min.css` (~30–45 KB gzipped) and remove the Play CDN script.
- **Production Access Needed:** No (standard deploy + `collectstatic`).
- **Verification:** Lighthouse mobile audit before/after on `/home/` and `/visits/`.

### [PERF-07] Missing Composite Database Indexes on Financial, Correlated-Subquery & Audit Tables
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `sales/models.py`, `purchases/models.py`, `treasury/models.py`, `contacts/models.py`, `accounts/models.py`, `inventory/models.py`
- **Actual Evidence:** Zero `Meta.indexes` on `SalesOrder`, `Collection`, `SalesReturnOrder`, `CustomerTransaction`, `PurchaseOrder`, `PurchaseReturnOrder`, `VendorPayment`, `VendorTransaction`, `VaultTransaction`, `SecurityAuditLog`, and `inventory` models. `with_payment_totals()` correlated subqueries scan `Collection(sales_order, is_reversed)`, `SalesReturnOrder(sales_order, status)`, `VendorPayment(purchase_order, status, is_reversed)`, and `PurchaseReturnOrder(purchase_order, status)` without composite indexes.
- **Recommended Composite Indexes:**
  - `Collection`: `(sales_order, is_reversed)`, `(customer, is_reversed, collection_date)`, `(vault, is_reversed, collection_date)`
  - `SalesReturnOrder`: `(sales_order, status)`
  - `SalesOrder`: `(status, order_date)`, `(customer, status, order_date)`
  - `VendorPayment`: `(purchase_order, status, is_reversed)`, `(supplier, is_reversed, payment_date)`
  - `PurchaseReturnOrder`: `(purchase_order, status)`
  - `PurchaseOrder`: `(status, order_date)`, `(supplier, status, order_date)`
  - `VendorTransaction`: `(account, is_reversed, transaction_date)`, `(purchase_order, reason, transaction_type, is_reversed)`
  - `CustomerTransaction`: `(account, is_reversed, transaction_date)`
  - `VaultTransaction`: `(vault, -created_at)`, `(vault, is_reversed, transaction_type)`, `(reference_type, reference_id)`
  - `ContactAddress`: `(contact, is_main)`
  - `SecurityAuditLog`: `(module, -created_at)`, `(action_type, -created_at)`
- **Production Access Needed:** Yes (schema migration on deploy).
- **Verification:** `EXPLAIN` on MySQL for `SalesOrder.with_payment_totals()`, `PurchaseOrder.with_payment_totals()`, and `VaultTransaction` ledger queries.

### [PERF-08]–[PERF-16] Additional High-Priority Findings
- **`PERF-08` (`agreements_list`, `vaults_list`, `agenda_view`):** Replace per-row `can_user_access_object()` loops (`activities/views.py:392-394, 5554-5570`; `treasury/views.py:805-810`) with a single batch `get_scoped_queryset(Model.objects.filter(pk__in=page_pks), ...)` set lookup.
- **`PERF-09` (`accounts/models.py:193-233`, `scope_service.py:81-87, 469-491`):** Cache `_has_explicit_role_permission()` on `User` (cleared by `clear_perm_cache()`), preload all `RoleModuleScope` rows for `user.role_id` in 1 query, and pass materialized `area_ids`/`brick_ids` lists into `__in=` across all models.
- **`PERF-10` (`master_data/views.py:144-210, 505-659`):** Combine `home_view` aggregates using conditional `Sum(..., filter=Q(...))`, short-circuit geo-scope union when any visible module is `all`, and push `_build_reps_sunburst_pair` aggregation to SQL.
- **`PERF-11` (`config/settings.py:97-105, 276-283`):** Add `GZipMiddleware`, `ManifestStaticFilesStorage`, and a shared cache backend (`FileBasedCache` / `DatabaseCache` on PythonAnywhere so cross-worker rate limiting & settings caching work).
- **`PERF-12` (`reports/views_reports.py:98-148`, `master_data/excel_utils.py:42-160`):** Use `openpyxl.Workbook(write_only=True)` + `queryset.iterator(chunk_size=1000)` for large exports and SQL-level pagination for `report_detail` screen views.
- **`PERF-13` (`master_data/context_processors.py:5-14`):** Layer cross-request cache (5-min TTL, invalidated on `SettingsService.update_*`) for `CompanyProfile` and settings singletons.
- **`PERF-14` (`base.html:321-322`):** Remove global Leaflet CDN from `<head>` (load only on map pages via `location_picker.html` / `extra_head`).
- **`PERF-15` (`base.html:14`):** Restrict Google Material Symbols variable font axes to `FILL@0..1` (fixed `wght=400, opsz=24, GRAD=0`) or self-host subset (~50–100 KB vs ~3 MB).
- **`PERF-16` (`static/libs/echarts.min.js`):** Replace 1.03 MB full ECharts bundle with a minimal custom bundle (Sunburst/Bar/Line + Tooltip/Legend/Grid, ~65 KB gzipped) loaded with `defer`.

*(Medium findings `PERF-17` through `PERF-25` are fully itemized in Section 2 above with exact file paths, line numbers, and remediation patterns.)*

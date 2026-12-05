# WEA Pharma ERP — Master Technical Audit Report

**Repository:** `c:\D\Cooding\GENERAL\new\WEA` (Branch: `main`, Commit: `5d9e437`)  
**Audit Type:** Full Application Maintenance, Performance, R2 Storage, Security & Codebase Audit  
**Audit Mode:** **100% Read-Only Analysis** (Zero code changes, zero DB modifications, zero R2 uploads/deletions, zero deployments)  
**Audit Date:** 2026-12-05

---

## 1. Overall Application Health Assessment

**Overall Rating: MODERATE — SOLID CORE ARCHITECTURE, BUT URGENT SECURITY, CREDENTIAL, FINANCIAL INTEGRITY & PERFORMANCE FIXES REQUIRED.**

WEA Pharma ERP is a mature, feature-rich 11-app Django `4.2.13` ERP system with genuinely strong engineering foundations:
- **Zero `@csrf_exempt` views, zero SQL injection vectors, zero `mark_safe` calls, and zero unauthenticated business endpoints.**
- **Strict Cloudflare R2 production architecture (`MEDIA_STORAGE_MODE=r2_strict`)** with verified 100% DB-to-R2 integrity (7/7 production attachments present in R2, 0 missing, 0 path anomalies) and strong private presigned URL enforcement.
- **In-memory Excel & PDF generation (`io.BytesIO`)** that leaves zero report/export temp files on disk.
- **Strong core RBAC/DataScope engine** (`ScopeResolutionService`) and canonical locking in `TreasuryService.transfer_funds` and `InventoryMemoService`.

However, this independent audit identified **83 distinct findings** (**9 CRITICAL**, **29 HIGH**, **31 MEDIUM**, **13 LOW**, **1 INFORMATIONAL**) — including **immediate security/data-integrity risks** that should be remediated before further feature development:

| Severity | Count | Key Themes |
|---|---:|---|
| **CRITICAL** | **9** | Live production secrets tracked in Git (`OPS-01`); 2 financial ledger integrity bugs (`SEC-01`, `SEC-02`); 6 severe performance/availability bottlenecks (`PERF-01`–`PERF-06`) |
| **HIGH** | **29** | Stored XSS in 8 templates (`SEC-03`, `SEC-04`); `split_order` double-stocking (`SEC-05`); missing row locks (`SEC-06`); hard-delete of posted ledger rows (`SEC-07`); reversed collections/payments inflating KPIs (`ARCH-01`); stale `overdue_balance` (`ARCH-02`); inconsistent Net Sales (`ARCH-03`); 186 duplicate URL names (`ARCH-04`); fat non-atomic views (`ARCH-05`); uncaught `R2StorageError` (`R2-01`); thumbnail R2 leak (`R2-02`); multi-worker `RotatingFileHandler` (`OPS-02`); `media/`+`staticfiles/` in Git (`OPS-03`); `_IS_TEST_RUN` prod crash (`OPS-04`); 10 DB/Backend/Frontend perf issues (`PERF-07`–`PERF-16`); 25 broken tests & FCM/concurrency test gaps (`TEST-01`–`TEST-03`); contradictory `DEPLOYMENT.md` (`DOC-02`) |
| **MEDIUM** | **31** | Audit log SuperAdmin gate (`SEC-08`); non-atomic `user_edit` (`SEC-09`); main-warehouse `operate` bypass (`SEC-10`); Admin upload validation bypass (`R2-03`); atomic rollback R2 orphans (`R2-04`); missing `CacheControl` (`R2-05`); `MEDIA_ROOT/tmp_imports/` pollution (`FS-01`); legacy `ExcelImportParser` OOM (`FS-02`); failed backup cleanup (`FS-03`); global `post_delete` double-scheduling (`ARCH-06`); circular imports (`ARCH-07`); 3 parallel attachment tables (`ARCH-08`); inconsistent API envelopes (`ARCH-09`); 9 medium perf issues (`PERF-17`–`PERF-25`); ops & test isolation gaps (`OPS-05`–`OPS-09`, `TEST-04`, `DOC-01`, `DOC-03`, `DOC-04`) |
| **LOW** | **13** | Password policy (`SEC-11`); minor error/audit hygiene (`SEC-12`); R2 metrics/avatar/local-mode minor gaps (`R2-06`–`R2-08`); SQLite backup/RAM minor tweaks (`FS-04`, `FS-05`); dead code (`ARCH-10`, `ARCH-11`); MySQL `sql_mode` (`OPS-10`); weak test assertions (`TEST-05`); dead templates/files (`CLEAN-03`–`CLEAN-07`) |
| **INFORMATIONAL** | **1** | Over-restrictive `approve` check on `purchase_order_update_status_ajax` (`SEC-13`) |
| **TOTAL** | **83** | Fully cataloged in [`audit_inventory.json`](audit_inventory.json) |

---

## 2. Top 5 Most Important Issues (Immediate Priority)

1. **`[OPS-01]` CRITICAL — Live Production Secrets Tracked in Git (`.env.production.example` & `.env.local.example`):** Real production `DJANGO_SECRET_KEY`, PythonAnywhere MySQL `DB_PASSWORD`, and Cloudflare R2 Access/Secret keys are committed in Git. **Action:** Rotate all three credentials immediately, replace with placeholders, and purge from Git history.
2. **`[SEC-01]` & `[SEC-02]` CRITICAL — Financial Ledger Integrity Bugs:**
   - `PurchaseOrderService.undo_invoice` (`purchases/services.py:1081-1134`) lacks `select_for_update()`, leaves original `credit` `VendorTransaction.is_reversed=False`, ignores order-linked `VendorPayment`s, and causes `delete_order` to **double-subtract `order.grand_total`** from `VendorAccount.current_balance`.
   - `TreasuryService.reverse_vault_transaction` (`treasury/services.py:797-803`) allows reversing `collection_reversal` and `vendor_payment_reversal` entries in isolation, breaking double-entry reconciliation between Treasury and Receivables/Payables.
3. **`[SEC-03]` & `[SEC-04]` HIGH — Stored XSS Across 8 Templates:** Unescaped `q.options|safe` inside `onclick` (`visit_template_form.html:421`), unescaped `*_json|safe` inside `<script>` tags across 7 templates (`agenda.html`, `visit_detail.html`, `plan_copy.html`, `home.html`, `overview.html`, `contact_classifications_settings.html`, `report_groups_settings.html`), and unescaped `innerHTML` in `agenda.html:529-549` allow Representative-to-SuperAdmin XSS privilege escalation.
4. **`[PERF-01]` / `[PERF-04]` / `[PERF-05]` CRITICAL — Production WSGI Starvation & Query Explosions:**
   - `notifications/channels.py:85-157` executes up to 5 synchronous Google FCM HTTPS calls (up to **40s blocking**) inside the user HTTP request cycle.
   - `master_data/views.py:1236-1330` executes uncached cascading external geocoding calls (up to **13s blocking**).
   - `activities/views.py:1000-1122` (`planned_visits_list`) invalidates its own prefetch cache and runs nested per-item/per-plan DB permission checks (**5,000+ SQL queries** per page load), while `master_data/search_utils.py` runs up to **128 nested SQL `REPLACE()` calls per row**.
5. **`[ARCH-01]` / `[ARCH-02]` / `[R2-01]` / `[R2-02]` HIGH — Cross-Module Financial KPI Drift & R2 Lifecycle Bugs:**
   - Reversed `Collection` and `VendorPayment` rows still inflate `/home/`, `/performance/`, `/reports/`, and list KPI totals; `overdue_balance` / `due_this_month_balance` stay stale after normal collections/payments.
   - Uncaught `R2StorageError` & post-commit attachment validation across 12 financial views cause HTTP 500s after commit or duplicate vendor payments on retry; `Product.thumbnail` replacement/clear permanently leaks old R2 objects due to autocommit `on_commit()`.

---

## 3. Domain Summaries

- **Architecture & Cross-Module Workflows ([`ARCHITECTURE_AND_CODE_QUALITY.md`](ARCHITECTURE_AND_CODE_QUALITY.md)):** 11 apps cleanly organized around services for core finance/inventory, but `activities/views.py` (5,393 LOC) and `contacts/views.py` (2,284 LOC) contain multi-step non-atomic writes, `config/urls.py` has 186 duplicate URL names (`reverse('login')` → `'/settings/login/'`), and `master_data` forms 10 mutual circular imports.
- **Cloudflare R2 & Media Storage ([`R2_AND_MEDIA_AUDIT.md`](R2_AND_MEDIA_AUDIT.md)):** Live R2 bucket verified read-only: **10 objects** (7 DB-referenced sales-order attachments matching `wea_local` 100%, 0 missing, 3 unreferenced test objects still present). **6 local unreferenced product thumbnails match real `Product.sku_code` records whose `thumbnail` field is empty** — do not delete blindly. Fix `R2-01` (error handling) and `R2-02` (`Product.thumbnail` leak).
- **Temporary Files & Report Generation ([`FILESYSTEM_AND_REPORT_GENERATION.md`](FILESYSTEM_AND_REPORT_GENERATION.md)):** Excel and PDF exports are 100% in-memory (`BytesIO`) with zero disk leaks. Fix `ImportBatchStore` writing inside `MEDIA_ROOT/tmp_imports/`, legacy `ExcelImportParser` write-mode OOM risk, and `db_backup` leaving corrupted files on verification failure.
- **Performance ([`PERFORMANCE_AUDIT.md`](PERFORMANCE_AUDIT.md)):** 6 CRITICAL, 10 HIGH, 9 MEDIUM findings across DB, WSGI backend, and frontend (including Tailwind Play CDN, global Leaflet CDN in `<head>`, 3 MB full variable Material Symbols font, 1.03 MB ECharts, missing composite `Meta.indexes`, and missing `GZipMiddleware`).
- **Security & Data Integrity ([`SECURITY_AND_DATA_INTEGRITY.md`](SECURITY_AND_DATA_INTEGRITY.md)):** Strong baseline (no CSRF bypass, no SQLi, no unauthenticated business routes), but fix `SEC-01` (`undo_invoice`), `SEC-02` (`reverse_vault_transaction`), `SEC-03`/`SEC-04` (XSS), `SEC-05` (`split_order` on `picked`), `SEC-06` (cancel/reject row locks), `SEC-07` (ledger hard-deletes), and `SEC-08`–`SEC-10` (audit log gate, `user_edit` atomicity, main-warehouse `operate` scope).
- **Testing & QA ([`TESTING_AND_QA.md`](TESTING_AND_QA.md)):** Ran all **804 tests** on isolated in-memory SQLite: **779 passed, 21 failed, 4 errors** (723s). Zero concurrency tests for stock/vaults, no `_IS_TEST_RUN` guard on FCM, and no global temp `MEDIA_ROOT` in test runner.
- **Git Cleanliness & Documentation ([`CLEANUP_CANDIDATES.md`](CLEANUP_CANDIDATES.md)):** `.git` is **606.95 MB**; 86 `media/` files and 135 `staticfiles/` files are tracked in Git (missing from `.gitignore`). 4 dead HTML templates and `reports/urls.py` confirmed unused. Consolidate 14 docs → 10 focused docs and fix `docs/DEPLOYMENT.md` contradictions & broken `docs/README.md` links.
- **Deployment & Operations ([`DEPLOYMENT_AND_OPERATIONS.md`](DEPLOYMENT_AND_OPERATIONS.md)):** Rotate leaked `.env.*.example` secrets (`OPS-01`), replace multi-worker-unsafe `RotatingFileHandler` (`OPS-02`), fix `_IS_TEST_RUN` arg check (`OPS-04`), add `/healthz/` (`OPS-06`), wire `check_connection()` into `db_deploy_check` (`OPS-05`), and add off-site backup redundancy (`OPS-07`).

---

## 4. Recommended Implementation Priorities (Phased Roadmap)

| Phase | Target Window | Findings to Remediate |
|---|---|---|
| **Phase 0 — Emergency Security & Integrity** | Immediate (Day 1) | `OPS-01` (rotate leaked secrets + scrub `.env.*.example`), `SEC-01` (`undo_invoice`), `SEC-02` (`reverse_vault_transaction`), `SEC-03`/`SEC-04` (Stored XSS in 8 templates), `SEC-05` (`split_order` on `picked`), `SEC-06` (cancel/reject `select_for_update`) |
| **Phase 1 — High-Impact Reliability & Financial Accuracy** | Week 1 | `ARCH-01` (exclude reversed collections/payments from KPIs), `ARCH-02` (clamp `overdue_balance`), `R2-01` (catch `R2StorageError` & pre-validate uploads), `R2-02` (`Product.thumbnail` atomic leak), `OPS-02` (production logging), `OPS-04` (`_IS_TEST_RUN`), `PERF-04` (async FCM), `PERF-05` (cache geocoding), `TEST-01` (fix 25 failing tests) |
| **Phase 2 — Performance & Scaling** | Weeks 2–3 | `PERF-01` (`planned_visits_list` N+1), `PERF-03` (`NotificationService` N+1), `PERF-07` (composite `Meta.indexes`), `PERF-08`/`PERF-09` (batch page perms + cache scope), `PERF-06`/`PERF-14`/`PERF-15`/`PERF-16` (compiled Tailwind CSS, lazy Leaflet, subsetted icons, custom ECharts), `PERF-11` (`GZipMiddleware` + `ManifestStaticFilesStorage` + shared cache), `PERF-02` (indexed normalized search) |
| **Phase 3 — Hygiene, Cleanup & Ops Hardening** | Week 4 | `OPS-03`/`CLEAN-01`/`CLEAN-02` (untrack `staticfiles/` & `media/` safely), `FS-01`–`FS-03` (`ImportBatchStore` outside `MEDIA_ROOT`, legacy parser `read_only`, backup failure cleanup), `ARCH-04` (deduplicate `config/urls.py`), `ARCH-05` (atomic service extraction), `SEC-07`–`SEC-10`, `OPS-05`–`OPS-09`, `TEST-02`–`TEST-04`, documentation consolidation |

---

## 5. Areas Requiring Production Verification (Unavailable Locally)

1. **Production MySQL DB-to-R2 Audit & Row Counts:** Run `python manage.py audit_r2_media` and `python manage.py db_status` on PythonAnywhere (read-only) to confirm production MySQL references match the 7 verified R2 objects (local audit verified against `wea_local` mirror + live R2 bucket).
2. **Production MySQL Query Plans (`EXPLAIN`) & Slow Query Log:** Validate actual production row counts and p95 latencies before/after `PERF-07` index migration.
3. **PythonAnywhere Scheduled Tasks & WSGI Worker Count:** Confirm `pa_daily_backup.sh` and `process_push_queue` cron/always-on schedules are active on PythonAnywhere before setting `PUSH_SYNC_FAST_PATH_MAX_DEVICES = 0`.
4. **Business Decision on 6 Unlinked Local Product Thumbnails:** Confirm whether `ge1`, `le1`, `pu1`, `so1`, `st1`, `ul1` thumbnails should be uploaded to R2 and linked to Products `#63–#68`.

---

## 6. Deliverable Index

1. [`audit_reports/MASTER_AUDIT_REPORT.md`](MASTER_AUDIT_REPORT.md)
2. [`audit_reports/ARCHITECTURE_AND_CODE_QUALITY.md`](ARCHITECTURE_AND_CODE_QUALITY.md)
3. [`audit_reports/R2_AND_MEDIA_AUDIT.md`](R2_AND_MEDIA_AUDIT.md)
4. [`audit_reports/FILESYSTEM_AND_REPORT_GENERATION.md`](FILESYSTEM_AND_REPORT_GENERATION.md)
5. [`audit_reports/PERFORMANCE_AUDIT.md`](PERFORMANCE_AUDIT.md)
6. [`audit_reports/SECURITY_AND_DATA_INTEGRITY.md`](SECURITY_AND_DATA_INTEGRITY.md)
7. [`audit_reports/TESTING_AND_QA.md`](TESTING_AND_QA.md)
8. [`audit_reports/CLEANUP_CANDIDATES.md`](CLEANUP_CANDIDATES.md)
9. [`audit_reports/DEPLOYMENT_AND_OPERATIONS.md`](DEPLOYMENT_AND_OPERATIONS.md)
10. [`audit_reports/audit_inventory.json`](audit_inventory.json)

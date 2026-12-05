# Testing & Quality Assurance Audit

**Project:** WEA Pharma ERP (`c:\D\Cooding\GENERAL\new\WEA`)  
**Audit Mode:** Read-Only Analysis + Isolated In-Memory SQLite Test Execution (Zero code modified, zero live R2/MySQL/FCM touched)  
**Audit Date:** 2026-12-05

---

## 1. Actual Isolated Test Suite Execution Results

**Command Executed:** `$env:DB_ENGINE='sqlite'; python manage.py test --verbosity=1`  
*(Verified isolation: `_IS_TEST_RUN=True` disabled R2 (`R2_ENABLED=False`, `MEDIA_STORAGE_MODE='local_dev'`), Django created an ephemeral in-memory SQLite DB, and `git status` afterward confirmed 0 files added/modified in `media/`.)*

| Metric | Measured Result |
|---|---:|
| **Total Tests Discovered & Executed** | **804** |
| **Passed** | **779** (96.9%) |
| **Failed** | **21** |
| **Errors** | **4** |
| **Skipped** | **0** |
| **Total Duration** | **723.15s** (~12m 3s) |

### Breakdown of All 25 Real Failures & Errors

| Group | Count | Failing Tests | Root Cause |
|---|---:|---|---|
| **1. Deleted Legacy Command Tests (`master_data/tests.py`)** | **3 Errors** | `WeaMigrationCommandTests`: `test_migration_command_phase_filtering`, `test_migration_dry_run_execution`, `test_parse_dec_helper` | Still imports/calls removed `execute_wea_migration` command (superseded by `wea_reset`/`wea_import`/`wea_reconcile`). |
| **2. Missing Admin Deletion Policy Registration (`master_data/tests_admin_deletion.py`)** | **1 Failure** | `DjangoAdminDeletionPolicyTests.test_every_registered_erp_model_has_deletion_category` | **Real regression:** `master_data.ClassificationMigrationBackup` and `reports.ReportDefinition` are registered in Django Admin without an explicit deletion policy category. |
| **3. Retired Settings Export Subtests (`master_data/tests_import_export.py`)** | **3 Failures** | `AllImportExportEndToEndTests.test_all_44_export_endpoints_return_valid_xlsx` (`expenses_export`, `tickets_export`, `requests_export`) | Retired endpoints return HTTP `302` instead of `200`, but the export test list still includes them. |
| **4. Admin Bulk Password Reset (`master_data/tests.py`)** | **1 Failure** | `AdminDashboardAndModulesTestCase.test_admin_bulk_reset_password_to_wea4444` | `user1.check_password('Wea@4444')` returned `False` — needs investigation (likely admin action/CSRF/policy drift). |
| **5. Stale `activities` Workflow & Bulk-Plan Tests (`activities/tests.py`, `activities/tests_phase2.py`)** | **16 Failures + 1 Error** | `test_agreement_approved_amount_commitment_and_creator_filter_scoping` (Error in `reports/services.py`), `test_03_mandatory_template_selection_enforcement`, `test_04_visit_date_validation_no_past_dates`, `test_05_visit_completion_enforces_required_questions`, `test_07_bulk_daily_planned_visit_scheduling_and_duplicate_prevention`, `test_04_bulk_planning_with_per_client_type_templates`, `test_req_b_bulk_planned_visit_assignee_locked_to_authenticated_user`, `test_req_c_planned_vs_unplanned_approval_lifecycle`, `test_planned_visits_workflow_and_conversion`, `test_visits_crud_and_approval`, `test_req_j_visits_and_agreements_stats_respect_filters`, `test_qa_display_mapping_and_visits_list_rendering`, `test_unplanned_visit_backend_rejects_incompatible_template`, `test_03_end_visit_distance_validation_rep_exception_vs_manager_bypass`, `test_template_create_and_edit`, `test_start_visit_with_checkin_questions_and_duplicate_prevention`, `test_02_contact_and_address_brick_relationships` | Tests were not updated after recent rule changes (e.g., mandatory plan comment `'يرجى إدخال ملاحظات عامة لخطة هذا اليوم (حقل إلزامي).'` causing HTTP `400` on bulk-add POSTs, mandatory `contact_address` / customer-only / GPS bypass rules, and `reports/services.py` signature change). |

---

## 2. Existing Test Suite Inventory (All 11 Apps)

Total: **36 test files**, **136 test classes**, **804 test methods** (only **2** `TransactionTestCase` classes across the entire suite, both in `notifications`).

| App | Test Files | Classes | Methods | `TransactionTestCase` |
|---|---|---:|---:|---:|
| `accounts` | `tests.py`, `tests_phase2_1_security.py` | 23 | 140 | 0 |
| `activities` | `tests.py`, `tests_erp_updates.py`, `tests_gps_permissions.py`, `tests_phase2.py`, `tests_phase2_3_question_products.py`, `tests_phase2_features.py`, `tests_plan_editing_and_copy.py`, `tests_visits_ordering.py` | 30 | 223 | 0 |
| `catalog` | `tests.py` | 1 | 18 | 0 |
| `contacts` | `tests.py`, `tests_gold_classification.py` | 11 | 51 | 0 |
| `inventory` | `tests.py` | 7 | 33 | 0 |
| `master_data` | `tests.py`, `tests_admin_deletion.py`, `tests_contact_classifications.py`, `tests_db_mysql_portability.py`, `tests_excel.py`, `tests_import_export.py`, `tests_phase2_2_settings.py`, `tests_r2_media_hardening.py`, `tests_user_filters.py`, `tests_wea_data.py` | 26 | 143 | 0 |
| `notifications` | `tests.py` | 4 | 18 | 2 |
| `purchases` | `tests.py` | 6 | 36 | 0 |
| `reports` | `tests/test_counted_visits.py`, `tests/test_new_reports_system.py`, `tests/test_pdf_builder.py`, `tests/test_visit_analytics_phase2.py` | 4 | 25 | 0 |
| `sales` | `tests.py`, `tests_customer_only.py`, `tests_financial_refactor.py`, `tests_phase4_erp.py` | 16 | 57 | 0 |
| `treasury` | `tests.py`, `tests_vault_settlement.py` | 8 | 60 | 0 |
| **TOTAL** | **36 files** | **136** | **804** | **2** |

---

## 3. Detailed Testing & QA Findings

### [TEST-01] 25 Existing Tests Are Currently Failing/Erroring (Suite Is Not Green)
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `activities/tests.py`, `activities/tests_phase2.py`, `master_data/tests.py`, `master_data/tests_admin_deletion.py`, `master_data/tests_import_export.py`
- **Actual Evidence:** Executed full 804-test suite on isolated in-memory SQLite: **21 failures + 4 errors** (779 passed). Includes both real regressions (`ClassificationMigrationBackup` and `ReportDefinition` missing from Admin deletion policy; `test_admin_bulk_reset_password_to_wea4444`) and stale tests referencing removed commands/retired exports/old bulk-plan payloads.
- **Why It Matters:** A chronically red test suite masks real regressions and undermines CI/pre-deploy confidence.
- **Affected Modules / Workflows:** `activities`, `master_data`, `reports`.
- **Recommended Solution:** Fix the real regressions (`ClassificationMigrationBackup`/`ReportDefinition` admin deletion policy, `test_admin_bulk_reset_password_to_wea4444`, `reports/services.py` error) and update or retire the stale tests so `python manage.py test` runs 100% green.
- **Production Access Needed:** No.
- **Verification:** `DB_ENGINE=sqlite python manage.py test` exits with code 0 (`OK`).

---

### [TEST-02] Firebase FCM Is Not Disabled During Test Runs (Live External Call Risk)
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `config/settings.py:380-391`, `notifications/fcm_provider.py:78-100`
- **Actual Evidence:** `settings.py:382-385` auto-loads `secrets/firebase-service-account.json` unconditionally (no `_IS_TEST_RUN` guard). While 4 tests in `notifications/tests.py` mock `requests.post`, any other test creating a `NotificationDevice` and triggering an event can attempt live Google OAuth2/FCM network calls if a local service account JSON exists.
- **Why It Matters:** Risk of accidental live push delivery or flaky network failures during local test runs.
- **Recommended Solution:** Clear `FIREBASE_SERVICE_ACCOUNT_JSON` and `FIREBASE_SERVICE_ACCOUNT_PATH` when `_IS_TEST_RUN` is True (unless explicitly overridden via `@override_settings`).
- **Production Access Needed:** No.
- **Verification:** Place a dummy file at `secrets/firebase-service-account.json` and run `python manage.py test notifications`; assert 0 outbound HTTP calls.

---

### [TEST-03] Zero Concurrency Tests for Stock/Vault Mutations & Missing DB-Ops Test Coverage
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `inventory/tests.py`, `treasury/tests.py`, `sales/tests.py`, `purchases/tests.py`, `master_data/tests_db_mysql_portability.py`
- **Actual Evidence:** Zero `TransactionTestCase` or multi-threaded contention tests exist for `InventoryStock`, `Vault`, `CustomerAccount`, or `VendorAccount`. Furthermore, `db_backup`, `db_verify_backup`, `db_restore`, `db_transfer`, and `db_deploy_check` have zero execution tests.
- **Why It Matters:** Race conditions (such as `SEC-01`, `SEC-06`) and broken backup/restore scripts go undetected until production.
- **Recommended Solution:** Add `TransactionTestCase` contention tests for concurrent stock/vault updates and SQLite unit tests for `create_backup`, `verify_backup` (corrupted/truncated/missing-sidecar), `restore_local_backup`, and `db_deploy_check`.
- **Production Access Needed:** No.
- **Verification:** `python manage.py test inventory treasury master_data.tests_db_mysql_portability`.

---

### [TEST-04] Missing Global `MEDIA_ROOT` Isolation in Test Runner
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `config/settings.py:225-255`
- **Actual Evidence:** Only 4 of 36 test files use `@override_settings(MEDIA_ROOT=...)`. Without a global temporary `MEDIA_ROOT` in a custom test runner, any test saving a `FileField`/`ImageField` writes directly into the repository's `media/` directory (which explains how 65+ tiny test PDFs/JPEGs accumulated in `media/` and got committed to Git!).
- **Recommended Solution:** Add a custom `DiscoverRunner` (or `config/test_settings.py`) that overrides `MEDIA_ROOT` to a `tempfile.TemporaryDirectory()` cleaned up automatically on teardown.
- **Production Access Needed:** No.
- **Verification:** Run full `python manage.py test` and verify `media/` is completely untouched.

---

### [TEST-05] Weak Assertions & Obsolete Test Names/Fixtures
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `contacts/tests.py:1301` (`assertIn(resp.status_code, (200, 403))`), `accounts/tests.py:642, 1092, 1434, 1842` (obsolete `test_anti_self_approval*` names + duplicate method names), `activities/tests.py:1239, 1568, 1705` (removed `location_photo` / `visit_outcome` POST fields).
- **Recommended Solution:** Tighten status assertions to exact expected HTTP status codes, rename obsolete test methods, and remove dead fixture fields.
- **Production Access Needed:** No.

---

## 4. Recommended High-Priority Regression Tests to Add

1. **Financial Integrity:** `undo_invoice` idempotency/locking + `invoice_order` → `undo_invoice` → `delete_order` balance test (`SEC-01`); `reverse_vault_transaction` rejecting `collection_reversal` and `vendor_payment_reversal` (`SEC-02`); `split_order` rejecting `picked` orders (`SEC-05`); reversed `Collection`/`VendorPayment` excluded from `/home/`, `/performance/`, `/reports/` KPIs (`ARCH-01`); `overdue_balance` clamping on normal collections/payments (`ARCH-02`).
2. **XSS Security:** `ContactAddress` and `VisitTemplateQuestion` containing `</script>` and `"` rendered safely across all 8 templates (`SEC-03`, `SEC-04`).
3. **R2 Storage:** `product_edit` thumbnail replace/clear deleting old R2 key (`R2-02`); `R2StorageError` during order/payment creation redirecting cleanly without 500 or duplicate payment (`R2-01`).
4. **Performance Guardrails:** `assertNumQueries` regression tests on `GET /planned-visits/` (`PERF-01`), `GET /agreements/`, `GET /treasury/vaults/`, and `SalesOrderService.create_order` notification resolution (`PERF-03`).

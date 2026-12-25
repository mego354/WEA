I have added the Stage 1D regression tests covering all nine findings (REV-001–REV-008, REV-010) in tests_stage_1b_security.py and tests_stage_1c.py, and refined accounting/services.py so ExpenseService.update_expense persists scope-defining fields atomically before evaluating can_user_access_object. Focused checks, migration verification, JS tests, and the Stage 1B/1C/1D suites are running now on isolated in-memory SQLite.

Focused verification passed with zero issues (python manage.py check, makemigrations --check --dry-run reporting no changes, 15/15 JS tests passing, and 43/43 tests passing across tests_stage_1b_security.py and tests_stage_1c.py). The full isolated in-memory SQLite Django suite (1,268 tests) is running now; once it completes I will compile the Stage 1D hardening report.

Stage 1D pre-Stage-2 hardening is complete. All nine confirmed independent review findings (REV-001–REV-008, REV-010) are resolved with dedicated regression tests, and the complete report has been written to PHASE_2_STAGE_1D_HARDENING_REPORT.md.

Summary of Fixes
REV-002 (High — Open-visit sentinel sync): accounts/services.py (delete_user_safely) now blocks deleting a user who owns an active open visit (status='started', ended_at__isnull=True) and explicitly sets active_open_owner_id=None when archiving closed visits.
REV-001 (High — InnoDB deadlock prevention): treasury/services.py (TreasuryService.reverse_vendor_payment) now locks Vault strictly before PurchaseOrder, unifying lock acquisition order across record_vendor_payment, update_vendor_payment, and reverse_vendor_payment.
REV-003 (Medium — EOS validation): hr/payroll_service.py (EndOfServiceService.create_and_pay_settlement) rejects actor=None / unauthenticated actors and negative values across all six monetary inputs.
REV-004 (Medium — Backdated ledger & GL date sync):
sales/services.py: SalesOrderService.update_order reverses/reposts active so:cogs: journals alongside so:fin: on order_date edits; SalesReturnOrderService.create_return_order replaces UTC timezone.now().date() with _coerce_local_date(order_date).
purchases/services.py: PurchaseOrderService.update_order syncs VendorTransaction.transaction_date, recalculates monotonic VendorAccount.last_transaction_date, and reverses/reposts active po:fin: GL journals on order_date changes.
REV-006 (Medium — GL line contact protection): contacts/services.py (delete_contact_safely) blocks deletion when a contact is referenced by accounting.JournalEntryLine.
REV-007 (Medium — Future-proof historical migrations): sync_permissions.py, setup_permissions.py, 0005_seed_erp_permissions.py, and 0011_seed_phase2_permissions.py now resolve Permission, ContentType, Role, and RoleModuleScope strictly through historical apps.get_model() with concrete-field filtering while preserving the CLI production SAFETY BLOCK.
REV-008 (Medium — Purchase AJAX invoice authorization): purchases/views.py (purchase_order_update_status_ajax) now requires purchases:orders/invoice + manage scope whenever pending -> picked or pending -> settled invokes approve_order() (while preserving stock-only approved -> picked).
REV-010 (Low — Post-update expense approval scope): accounting/services.py (ExpenseService.update_expense) updates and atomically persists area/brick/responsible_user (clearing stale cross-governorate brick on area change) before evaluating can_user_access_object(user, voucher, 'approve').
REV-005 (Pre-deploy check): db_deploy_check.py adds a read-only open-visit sentinel integrity audit (duplicate open owners and active_open_owner_id IS NULL).
Regression tests added: tests_stage_1b_security.py (+4 tests) and tests_stage_1c.py (+4 new tests, 2 extended tests).
Empirical Verification (Isolated In-Memory SQLite)

Executed strictly with DB_ENGINE=sqlite, SQLITE_DB_PATH=:memory:, ALLOW_LOCAL_MEDIA_DEV=1:

python manage.py check — 0 issues (0 silenced)
python manage.py makemigrations --check --dry-run — No changes detected
node --test static/js/tests/*.mjs — 15 / 15 passed
python manage.py test accounts.tests_stage_1b_security master_data.tests_stage_1c --verbosity=2 — 43 / 43 passed in 22.254s
python manage.py test --verbosity=1 — 1,268 / 1,268 passed in 741.921s (0 failures, 0 errors)
Frozen Boundaries Confirmed
Tax-After-Order-Discount and GRNI (2150) remain untouched pending Owner + CPA sign-off.
config/settings.py, wea_local, and production (Projecting$WEA) remain untouched.
No Git commits or history operations were executed automatically; the multi-threaded InnoDB concurrency paths (Stage1CConcurrencyTransactionTests) remain gated on connection.vendor != 'sqlite' for pre-deploy MySQL 8 validation.
Recommended Git Commands to Lock the Stage 1A–1D P0 Baseline
powershell
git status
git checkout -b feat/p0-hardening-baseline
git add -A
git diff --cached --stat
git commit -m "feat(p0): complete Stages 1A-1D baseline stabilization, security, financial & MySQL concurrency hardening"
git status
git log -n 2 --oneline


# Phase 2B — Stage 1D Pre-Stage-2 Hardening Micro-Patch Report

- **Date:** 2026-12-25
- **Repository:** `WEA` (Branch: `main`, Baseline HEAD: `6ee24d3`)
- **Predecessor Review:** `docs/productization-audit/P0_INDEPENDENT_REVIEW_REPORT.md` (Verdict: `PASS WITH CONDITIONS`)
- **Stage 1D Verdict:** **PASS — All 9 Confirmed Pre-Stage-2 Review Findings Closed (`REV-001`–`REV-008`, `REV-010`)**
- **Database Isolation:** Strictly isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`). Zero connections to `Projecting$WEA` (production) or `wea_local`.

---

## 1. Executive Summary

Stage 1D resolved all nine pre-Stage-2 defects surfaced by the independent technical review of Stages 1A, 1B, and 1C (`REV-001`, `REV-002`, `REV-003`, `REV-004`, `REV-005`, `REV-006`, `REV-007`, `REV-008`, `REV-010`), adding dedicated regression tests for each finding without introducing any unnecessary schema migrations or touching frozen accounting policies or `config/settings.py`.

All automated gates passed empirically after the final code edit:

| Gate | Command / Scope | Result |
|---|---|---|
| Django System Check | `python manage.py check` | **0 issues (0 silenced)** |
| Migration Drift Check | `python manage.py makemigrations --check --dry-run` | **`No changes detected`** |
| JavaScript Unit Tests | `node --test static/js/tests/*.mjs` | **15 / 15 passed (0 failed)** |
| Stage 1B + 1C + 1D Focused Suite | `accounts.tests_stage_1b_security` + `master_data.tests_stage_1c` | **43 / 43 passed in 22.254s** |
| Full Isolated Django Test Suite | `python manage.py test --verbosity=1` (`:memory:` SQLite) | **1,268 / 1,268 passed in 741.921s (0 failures, 0 errors)** |

---

## 2. Resolution Matrix by Review ID

| ID | Severity | Area | Exact Changes Implemented | Regression Test Added |
|---|---|---|---|---|
| **REV-002** | High (Stage 2 Blocker) | `accounts/services.py` (`delete_user_safely`) | Added atomic guard blocking user deletion with a clear Arabic `ValidationError` whenever `Visit.objects.filter(owner=target_user, status='started', ended_at__isnull=True).exists()`. When archiving closed visits via `QuerySet.update()`, explicitly sets `active_open_owner_id=None` alongside `owner=archive_user` so the MySQL unique sentinel can never drift out of sync. | `accounts.tests_stage_1b_security.Stage1BApplicationSecurityP06Tests.test_delete_user_safely_blocks_active_open_visit_and_keeps_sentinel_synced` |
| **REV-001** | High (InnoDB Deadlock Risk) | `treasury/services.py` (`TreasuryService.reverse_vendor_payment`) | Swapped row-lock acquisition order in `reverse_vendor_payment()` so `Vault.objects.select_for_update().get(pk=payment.vault_id)` is acquired strictly **before** `PurchaseOrder.objects.select_for_update().filter(pk=payment.purchase_order_id).first()`, unifying the canonical lock hierarchy (`Vault` → `PurchaseOrder` → `VendorAccount` → `VendorInstallment`) across `record_vendor_payment`, `update_vendor_payment`, and `reverse_vendor_payment`. | `master_data.tests_stage_1c.Stage1CConcurrencyTransactionTests.test_concurrent_vendor_payment_and_reversal_same_vault_and_po_no_deadlock` |
| **REV-003** | Medium | `hr/payroll_service.py` (`EndOfServiceService.create_and_pay_settlement`) | Enforced `actor is not None` and authenticated actor check (raising Arabic `ValidationError`), and validated all six monetary inputs (`prorated_salary`, `leave_encashment`, `other_entitlements`, `advance_recovery`, `custody_recovery`, `other_deductions`) are `>= Decimal('0.00')` before any mutation. | `master_data.tests_stage_1c.Stage1CP007FinancialIntegrityTests.test_eos_rejects_none_actor_and_negative_monetary_inputs` |
| **REV-004** | Medium | `sales/services.py` (`SalesOrderService.update_order`, `SalesReturnOrderService.create_return_order`); `purchases/services.py` (`PurchaseOrderService.update_order`) | 1) On `SalesOrder` `order_date` change for stock-posted orders, reverses active `so:cogs:` journals via `ERPAccountingBridge.reverse_journals_by_event_prefix` and reposts via `on_sales_order_stock_posted` onto the new date alongside `so:fin:`. 2) Replaced UTC `timezone.now().date()` fallback in `SalesReturnOrderService.create_return_order` with `_coerce_local_date(order_date)`. 3) On `PurchaseOrder` `order_date` change for financially posted orders, syncs `VendorTransaction.transaction_date`, recalculates ledger & monotonic `VendorAccount.last_transaction_date`, and reverses/reposts active `po:fin:` GL journals onto the new `order_date`. | `master_data.tests_stage_1c.Stage1CP007FinancialIntegrityTests.test_backdated_sales_order_and_return_and_edit_sync_ledger_dates` (extended for `so:cogs:` + return default Cairo date) & `test_backdated_purchase_order_invoice_and_edit_sync_ledger_and_gl_dates` |
| **REV-005** | Pre-Deploy Audit | `master_data/management/commands/db_deploy_check.py` | Added read-only section `# E. Open Visit MySQL Sentinel Integrity` to `_check_host_configuration_integrity()`, reporting any owners with `> 1` open visits (`status='started', ended_at__isnull=True`) or any open visits with `active_open_owner_id IS NULL` without mutating database state. | `master_data.tests_stage_1c.Stage1CP009SentinelsAndSequencesTests.test_db_deploy_check_detects_open_visit_sentinel_anomalies_read_only` |
| **REV-006** | Medium | `contacts/services.py` (`delete_contact_safely`) | Added `JournalEntryLine.objects.filter(contact=locked).exists()` check (Arabic label: `قيود يومية محاسبية`) to `delete_contact_safely()`, preventing contact deletion from silently nullifying `JournalEntryLine.contact_id` on immutable GL lines. | `accounts.tests_stage_1b_security.Stage1BContactDeletionProtectionTests.test_contact_referenced_in_journal_entry_line_cannot_be_deleted` |
| **REV-007** | Medium | `accounts/management/commands/sync_permissions.py`, `accounts/management/commands/setup_permissions.py`, `accounts/migrations/0005_seed_erp_permissions.py`, `accounts/migrations/0011_seed_phase2_permissions.py` | Refactored `sync_registered_permissions(apps=None, db_alias='default')` and `bootstrap_permissions_for_migration(apps=None, schema_editor=None)` + `_provision_canonical_roles(...)` to resolve `Permission`, `ContentType`, `Role`, and `RoleModuleScope` strictly through historical `apps.get_model()` with concrete-field filtering (`_filter_fields_for_model`), passing `(apps, schema_editor)` from `0005` and `0011`. Preserves empty-DB canonical role creation, non-destructive permission sync on populated DBs, and CLI production `SAFETY BLOCK`. | `accounts.tests_stage_1b_security.Stage1BMigrationSafetyTests.test_bootstrap_permissions_for_migration_uses_historical_apps_models_exclusively` |
| **REV-008** | Medium | `purchases/views.py` (`purchase_order_update_status_ajax`) | Enforced `has_perm_or_admin(request.user, 'purchases:orders/invoice')` and `can_user_access_object(request.user, order, 'manage')` whenever `pending -> picked` or `pending -> settled` invokes `approve_order()` (which atomically posts financials and settles the order), returning HTTP `403` otherwise while preserving stock-only `approved -> picked` transitions. | `master_data.tests_stage_1c.Stage1CP007FinancialIntegrityTests.test_purchase_ajax_pending_to_picked_or_settled_requires_invoice_permission` |
| **REV-010** | Low | `accounting/services.py` (`ExpenseService.update_expense`) | Reordered `voucher.brick`, `voucher.area`, and `voucher.responsible_user` updates ahead of the approval-threshold gate, cleared stale cross-governorate `voucher.brick` when relocating `area`, and persisted scope-defining fields inside `@transaction.atomic` before invoking `can_user_access_object(user, voucher, 'approve')` (which queries the database row), ensuring atomic rollback if approval scope fails. | `accounts.tests_stage_1b_security.Stage1BExpenseApprovalSecurityTests.test_expense_edit_evaluates_approve_scope_against_updated_area` |

---

## 3. Exact Files Modified in Stage 1D

### Production Code (13 files)
1. `accounts/services.py` (`REV-002`)
2. `accounts/management/commands/sync_permissions.py` (`REV-007`)
3. `accounts/management/commands/setup_permissions.py` (`REV-007`)
4. `accounts/migrations/0005_seed_erp_permissions.py` (`REV-007`)
5. `accounts/migrations/0011_seed_phase2_permissions.py` (`REV-007`)
6. `treasury/services.py` (`REV-001`)
7. `hr/payroll_service.py` (`REV-003`)
8. `sales/services.py` (`REV-004`)
9. `purchases/services.py` (`REV-004`)
10. `purchases/views.py` (`REV-008`)
11. `contacts/services.py` (`REV-006`)
12. `accounting/services.py` (`REV-010`)
13. `master_data/management/commands/db_deploy_check.py` (`REV-005`)

### Test Files (2 files — 8 new test methods + 2 extended test methods)
1. `accounts/tests_stage_1b_security.py` (+4 new tests: `REV-002`, `REV-006`, `REV-007`, `REV-010`)
2. `master_data/tests_stage_1c.py` (+4 new tests + 1 extended SO/Return test + 1 extended PO test: `REV-001`, `REV-003`, `REV-004`, `REV-005`, `REV-008`)

### Documentation (1 new file)
1. `docs/productization-audit/PHASE_2_STAGE_1D_HARDENING_REPORT.md` (this report)

---

## 4. Empirical Verification Output

All commands were executed with explicit environment isolation:
```powershell
$env:DB_ENGINE='sqlite'; $env:SQLITE_DB_PATH=':memory:'; $env:ALLOW_LOCAL_MEDIA_DEV='1'
```

### 4.1 System Checks, Migration Drift & JavaScript Unit Tests
```text
=== CHECK ===
System check identified no issues (0 silenced).

=== MAKEMIGRATIONS ===
No changes detected

=== JS TESTS ===
1..15
# tests 15
# pass 15
# fail 0
# duration_ms 135.917
```

### 4.2 Focused Stage 1B + Stage 1C + Stage 1D Security & Financial Suite
```text
python manage.py test accounts.tests_stage_1b_security master_data.tests_stage_1c --verbosity=2
Found 43 test(s).
...
Ran 43 tests in 22.254s

OK
```

### 4.3 Full Isolated Django Test Suite
```text
python manage.py test --verbosity=1
Found 1268 test(s).
Creating test database for alias 'default'...
System check identified no issues (0 silenced).
...
Ran 1268 tests in 741.921s

OK
Destroying test database for alias 'default'...
```

---

## 5. Frozen Boundaries & Residual Verification Notes

- **Review Findings Closure:** `REV-001`, `REV-002`, `REV-003`, `REV-004`, `REV-005`, `REV-006`, `REV-007`, `REV-008`, and `REV-010` are **all closed and regression-tested**.
- **Unapproved Accounting Policies Untouched:** Tax-After-Order-Discount and Goods Received Not Invoiced (GRNI / account `2150`) remain **100% unchanged** pending explicit Owner + CPA sign-off.
- **Configuration & Database Safety:** `config/settings.py` is **untouched**; zero migrations were added in Stage 1D; `Projecting$WEA` (production) and local `wea_local` were **never connected to or modified**.
- **MySQL 8 / InnoDB Pre-Deployment Note:** Multi-threaded row-locking concurrency paths in `Stage1CConcurrencyTransactionTests` (including the new `REV-001` concurrent `record_vendor_payment` + `reverse_vendor_payment` deadlock test) automatically skip multi-threading on `:memory:` SQLite (`connection.vendor == 'sqlite'`). Before deploying `activities.0034` and `master_data.0021` to live MySQL, run `Stage1CConcurrencyTransactionTests` once against an isolated disposable MySQL 8 instance and run `python manage.py db_deploy_check` to confirm `Open Visits : OK`.

---

## 6. Recommended Git Commands to Lock the Verified Stage 1A–1D P0 Baseline

All Stage 1A–1D changes remain cleanly uncommitted on working branch `main` (HEAD `6ee24d3`) for your review. Run the following commands in PowerShell when ready to lock this verified baseline onto a dedicated branch before starting **Stage 2 (`P0-01`)**:

```powershell
# 1. Inspect working tree before committing
git status

# 2. Create a dedicated feature/release branch from the current verified working tree
git checkout -b feat/p0-hardening-baseline

# 3. Stage all Stage 1A–1D code, migrations, tests, and audit/stage reports
git add -A

# 4. Review staged diff summary
git diff --cached --stat

# 5. Commit the verified P0 hardening baseline (Stages 1A–1D)
git commit -m "feat(p0): complete Stages 1A-1D baseline stabilization, security, financial & MySQL concurrency hardening"

# 6. Verify clean working tree before Stage 2 (P0-01)
git status
git log -n 2 --oneline
```

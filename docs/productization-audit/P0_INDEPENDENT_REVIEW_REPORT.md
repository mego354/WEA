# Independent Technical Review — ERP/CRM Productization Stages 1A, 1B & 1C

- **Review Mode:** Strictly Read-Only Independent Verification (zero code, migration, setting, Git, or database modifications).
- **Repository:** WEA Pharma ERP (`c:\D\Cooding\GENERAL\new\WEA`)
- **Branch / Baseline Commit:** `main` @ `6ee24d3` (`49` tracked files modified `+1,114 / -426` lines + `10` untracked files/directories including `docs/productization-audit/`).
- **Safety Compliance:** Production database and local `wea_local` database were **never** accessed, queried, or migrated. All automated checks ran strictly against isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`).

---

## 1. Executive Verdict

### **VERDICT: PASS WITH CONDITIONS**

The P0 remediation across Stages 1A, 1B, and 1C is **fundamentally sound, well-structured, and free of Critical defects** (zero privilege escalations, zero silent data-loss cascades, zero remaining open redirects, zero manual vault-reversal bypasses, zero unapproved tax/GRNI policy mutations, and clean isolated SQLite/JS regression runs).

However, **independent source-level adversarial auditing uncovered 2 High findings, 6 Medium findings, 3 Low findings, and 2 Informational release gates** that were missed by the previous implementation reports and automated unit tests:
1. **`REV-002` (High — Sentinel Bypass):** `accounts/services.py:416` executes `Visit.objects.filter(owner=target_user).update(owner=archive_user)`, bypassing `Visit.save()` and leaving `Visit.active_open_owner_id` desynchronized from `owner_id` if an archived user had an open visit.
2. **`REV-001` (High — InnoDB Deadlock Risk):** `treasury/services.py` locks `PurchaseOrder` before `Vault` in `reverse_vendor_payment()` (`L1281` -> `L1283`), inverting the `Vault` -> `PurchaseOrder` lock order used by `record_vendor_payment()` (`L580` -> `L601`) and `update_vendor_payment()` (`L922` -> `L932`).
3. **`REV-012` (Informational — Empirical MySQL Gate):** Neither MySQL 8.0 nor MariaDB 10.6+ live multi-threaded concurrency tests have executed yet (Docker Desktop engine is stopped and the local `wea_local` DB user properly lacks `CREATE DATABASE` privileges on isolated test schemas).

**Bottom Line:** The architecture is ready to proceed to Stage 2 **after a small, targeted pre-Stage-2 hardening patch** fixing `REV-001`, `REV-002`, `REV-003`, `REV-004`, and `REV-006`, with `REV-007` addressed before any Stage 2+ schema change to `accounts.Role`, and live MySQL 8.0 concurrency verification (`REV-012` + `REV-005`) mandatory before any commercial production cutover.

---

## 2. Repository and Git Status

- **Active Branch / HEAD:** `main` @ `6ee24d3` (all Stage 1A, 1B, and 1C changes currently sit uncommitted in the working tree; no commits were pushed or altered).
- **Working Tree Summary:**
  - `49` modified tracked files (`+1,114` insertions / `-426` deletions).
  - `9` untracked implementation/test/migration files (`accounts/tests_stage_1b_security.py`, `activities/migrations/0033_protect_contact_history_fks.py`, `activities/migrations/0034_stage1c_mysql_concurrency_and_sequences.py`, `master_data/migrations/0021_stage1c_mysql_concurrency_and_sequences.py`, `master_data/sequence_service.py`, `master_data/tests_stage_1c.py`, `master_data/url_utils.py`, `sales/migrations/0016_protect_contact_history_fks.py`, `treasury/migrations/0014_protect_contact_history_fks.py`) plus `docs/productization-audit/`.
- **Recommendation:** Commit Stage 1A–1C (plus the small pre-Stage-2 hardening patch) cleanly onto a dedicated feature/release branch before beginning Stage 2 (`P0-01` WEA data removal).

---

## 3. Stage 1A Review — Permission & Baseline Integrity

| Check | Result | Independent Evidence |
|---|---|---|
| `accounts/migrations/0025`–`0027` lookup-first seeding | **Verified Safe** | Uses `Permission.objects.filter(codename=...).order_by('id').first()` before `create()`. Because all ERP permissions use globally unique namespaced codenames (`<module>:<resource>/<action>`), `.first()` cannot collide with Django's built-in `add_*/change_*/delete_*/view_*` permissions. Existing applied installations are unaffected (historical migrations do not re-run); fresh installs avoid duplicate `(codename)` rows across mismatched ContentTypes. |
| `treasury/tests.py` fixture fix | **Verified Safe** | `VaultBalanceExceedingPaymentTestCase.setUp` now calls `sync_registered_permissions()` rather than forcing all 269 codenames onto `Vault` ContentType; all 13 vault-overdraft authorization assertions remain intact and unweakened. |
| `templates/settings/report_groups_settings.html` | **Verified Safe** | All 4 split template tags (`L49`, `L71`, `L108`, `L165–166`) joined onto single lines without altering form actions, input names, permissions, or JS hooks. |
| `hr/views.py` `?status=all` fix | **Verified Safe** | Scoped strictly to `employees_list` via `parse_multi_str(request.GET, 'status', exclude_values=('',))`, preserving global `parse_multi_str()` default behavior across all other views. |
| 3 Stale test updates (`activities/tests.py`, `master_data/tests_contact_classifications.py`, `activities/tests_plan_editing_and_copy.py`) | **Verified Safe** | Updated retired category `'A'` -> valid `'HH'` and retired asset `account_type_multiselect.js` -> `choice_multiselect.js` + `data-alias-account-type="1"`, preserving every original validation assertion. |

---

## 4. Stage 1B Review — Security & Historical Data

- **P0-02 (Clean-Slate Production Migrations):** Works on empty databases today (`1,260` tests migrate cleanly from zero) and preserves `setup_permissions` production safety guard (`--force-reset-roles --confirm-reset`). **Flagged `REV-007` (Medium):** runtime `accounts.models.Role` import inside historical migrations `0005` & `0011` will break fresh installs if Stage 2+ adds a field to `accounts.Role`.
- **P0-03 (Expense Approval Security):** Strong service-layer threshold enforcement on both `create_expense()` and `update_expense()`; posted expenses cannot be enlarged above threshold without `accounting:expenses/approve` + object-level `approve` DataScope; `expense_edit` (`accounting:expenses/edit`) and `expense_delete` (`accounting:expenses/delete`) decoupled from create/reverse; desktop/mobile actions aligned; `ExpenseVoucherAdmin` inherits `ImmutableAdminMixin`. **Flagged `REV-010` (Low):** `can_approve` is checked before `voucher.area`/`brick` reassignment in `update_expense()`.
- **P0-04 (Contact Historical-Data Protection):** All major operational & financial FKs (`Visit`, `Agreement`, `PlannedVisitItem`, `CustomerAccount`, `SalesOrder`, `Collection`, `SalesReturnOrder`, `PurchaseOrder`, `PurchaseReturnOrder`, `VendorAccount`, `VendorPayment`, `VendorBill`) now enforce `on_delete=PROTECT` at DB level (`activities.0033`, `sales.0016`, `treasury.0014`). `delete_contact_safely()` atomically checks operational/financial history, safely removes only empty zero-balance account shells, and is wired into both `ContactAdmin.delete_model()` and `ContactAdmin.delete_queryset()` (bulk delete). **Flagged `REV-006` (Medium):** `accounting.JournalEntryLine.contact` (`SET_NULL`) is not yet checked in `delete_contact_safely()`.
- **P0-05 (Vault Reversal Protection):** Complete repository scan of all 30+ `VaultTransaction.reference_type` values confirms `MANUALLY_REVERSIBLE_VAULT_TX_TYPES = frozenset({'deposit', 'withdrawal', 'manual_entry', 'vault_zero_balance'})` strictly blocks all parent-managed transactions (collections, vendor payments, adjustments, transfers, expenses, revenues, payroll, advances, EOS, opening balances, and reversals). `VaultTransactionAdmin` uses `ImmutableAdminMixin`. UI matches service allowlist. **Verified Clean.**
- **P0-06 (Security Defect Bundle):** Independently scanned all `views*.py` files for `HTTP_REFERER`, `get('next')`, `HttpResponseRedirect`, and `set_password`. Verified `safe_redirect_url()` blocks external hosts, `//evil.com`, `\`, `\r\n`, and unsafe schemes; all checked `activities`, `hr`, `sales`, `treasury`, `inventory`, and `accounts` redirects are protected; `logout_view` and `user_reset_password` require `POST`; `revoke_user_sessions(target_user.pk)` runs on password reset; `role_create`/`role_edit` validate scopes against `RoleModuleScope.SCOPE_CHOICES`; `user_create` parses `is_active` safely; `customers_search_api` caps `limit` to `[1, 200]`; `visit_edit` blocks swapping `template` or `contact` on started visits. **Verified Clean.**

---

## 5. Stage 1C Review — Financial, Notifications & Concurrency

- **P0-07 (Deterministic Financial Fixes):**
  - EOS GL balance fix is mathematically exact for non-negative inputs (`DR 6100 = gross_ent - payroll_only_adv_recovered`), **but `REV-003` (Medium)** identifies missing negative-value validation and `if actor is not None:` bypass on direct service calls.
  - Opening balance advance filter (`payout_mode='vault_disbursement'`) matches `FinancialReportingService.get_subledger_reconciliation()` identically (**Verified Clean**).
  - Vendor installment concurrency locking added `.select_for_update()` to `record_vendor_payment` and deterministic PK batch locking to `reverse_vendor_payment`, **but `REV-001` (High)** reveals an inverted lock order (`PurchaseOrder` before `Vault`) in `reverse_vendor_payment` vs `record_vendor_payment`/`update_vendor_payment`.
  - Backdated sales/return/purchase dates now use `_coerce_local_date()`, **but `REV-004` (Medium)** identifies missing `so:cogs:` date sync when `SalesOrder.order_date` changes, UTC `timezone.now().date()` in `SalesReturnOrderService.create_return_order`, and missing date sync in `PurchaseOrderService.update_order`.
  - Purchase AJAX transitions are atomic and idempotent on retries, **with `REV-008` (Medium)** noting `pending -> picked` delegates to `approve_order()` (auto-settling to `settled` without checking `purchases:orders/invoice`).
  - Tax-after-order-discount and GRNI (`2150`) verified via `git diff` to have **ZERO** code/schema/settings modifications.
- **P0-08 (Notification Reliability):** Per-log `dedupe_key` (`:log{log_entry.pk}`), `transaction.on_commit()` isolation, safe terminal `PushDeliveryAttempt` pruning (`locked_at__isnull=True`, terminal statuses only), and read-only `get_push_queue_health()` wired into `db_deploy_check` (zero secrets/tokens leaked, silent when FCM disabled) are **all verified clean**.
- **P0-09 (MySQL Sentinels & `DocumentSequence`):**
  - Zero remaining `UniqueConstraint(condition=...)` definitions across all `*/models.py`.
  - **Flagged `REV-002` (High):** `accounts/services.py:416` runs `Visit.objects.filter(owner=target_user).update(owner=archive_user)`, bypassing `Visit.save()` and corrupting `active_open_owner_id`.
  - **Flagged `REV-005` (Medium):** `activities.0034` backfill silently leaves older duplicate open visits on legacy MySQL DBs with `status='started'` and `active_open_owner_id=None`.
  - All 19 `DocumentSequenceService` integrations preserve legacy prefixes, start values, and yearly scopes; **flagged `REV-009` (Low)** for per-save `MAX()` query and `-id` ordering inside `extract_max_suffix_int`.

---

## 6. Permission Architecture Review

- RBAC + 4-tier DataScope (`OWN`, `BRICK`, `AREA`, `ALL`) remain enforced via `ScopeResolutionService`, `@require_permission`, `has_perm_or_admin`, `can_user_access_object`, and `EXPLICIT_ROLE_ONLY_PERMISSIONS`.
- Explicit-role-only permissions (`treasury:payments/allow_vault_balance_exceeding`, `treasury:vaults/settle`) retain strict no-SuperAdmin-bypass enforcement.
- Stage 1A–1C introduced no hardcoded role-name authorization checks and preserved all custom role/permission/DataScope configurations on existing installations.

---

## 7. Migration Safety Review

| Migration | Type | Reversibility | Safety Assessment |
|---|---|---|---|
| `accounts.0005` / `0011` (edited) | Data | Reversible noop | Safe today; **future risk `REV-007`** if `accounts.Role` gains columns later. |
| `accounts.0025`–`0027` (edited) | Data | Reversible noop | Safe on fresh installs; no-op on already-migrated DBs. |
| `activities.0033`, `sales.0016`, `treasury.0014` | Schema (`CASCADE` -> `PROTECT`) | Reversible | Safe on existing DBs; zero data mutation. |
| `activities.0034` | Schema + 3-step backfill | Reversible | Safe on clean DBs; **requires pre-deploy duplicate check (`REV-005`)** on existing MySQL DBs. |
| `master_data.0021` | Schema (`CreateModel DocumentSequence`) | Reversible | Purely additive, zero cross-app dependency cycles. |

---

## 8. Expense Security Review (`P0-03`)

- **Creation (`ExpenseService.create_expense`):** Enforces `threshold` against `amount` using `has_perm_or_admin(user, 'accounting:expenses/approve')` and `can_user_access_object(user, voucher, 'approve')`.
- **Editing (`ExpenseService.update_expense` + `expense_edit`):** View requires `accounting:expenses/edit` + `manage` DataScope; service rejects enlarging a posted voucher above threshold without `can_approve`, and forces non-posted vouchers above threshold into `pending_approval`.
- **Approval / Reversal / Deletion / Cancel:** `expense_approve` (`accounting:expenses/approve`), `expense_reverse` (`accounting:expenses/reverse`), `expense_delete` (`accounting:expenses/delete`, reversed-only), `expense_cancel` (`create` or `approve`, draft/pending only).
- **Admin:** `ExpenseVoucherAdmin` inherits `ImmutableAdminMixin` — cannot bypass service-level approval thresholds.
- **Minor Finding:** `REV-010` (Low) — check `can_approve` after resolving updated `area`/`brick`.

---

## 9. Contact & Historical Data Review (`P0-04`)

- Audited all 25 `ForeignKey`/`OneToOneField` relationships referencing `Contact`, `CustomerAccount`, and `VendorAccount` across every app.
- Every operational/financial model (`Visit`, `Agreement`, `PlannedVisitItem`, `CustomerAccount`, `CustomerTransaction`, `SalesOrder`, `Collection`, `SalesReturnOrder`, `PurchaseOrder`, `PurchaseReturnOrder`, `VendorAccount`, `VendorTransaction`, `VendorPayment`, `VendorBill`) enforces `on_delete=PROTECT`.
- Metadata child tables (`ContactAddress`, `ContactComment`, `ContactAttachment`, `ContactTodo`, `ContactActivity`, `ContactCommunicationMethod`) appropriately keep `CASCADE`; `Contact.parent_org` uses `SET_NULL`.
- `ContactAdmin.delete_model()` and `ContactAdmin.delete_queryset()` both delegate to `delete_contact_safely()`.
- **Confirmed Gap (`REV-006`, Medium):** `accounting.JournalEntryLine.contact` (`SET_NULL`) is not checked in `delete_contact_safely()`.

---

## 10. Vault Reversal Review (`P0-05`)

- Inventoried all 30+ `VaultTransaction.reference_type` values across `accounting`, `hr`, `sales`, `treasury`, and `master_data`.
- `MANUALLY_REVERSIBLE_VAULT_TX_TYPES = frozenset({'deposit', 'withdrawal', 'manual_entry', 'vault_zero_balance'})` allows ONLY standalone manual vault entries and vault zero-balance settlements (the latter additionally gated by `treasury:vaults/settle`).
- Transfers (`vault_transfer_out`/`vault_transfer_in`), collections, vendor payments, adjustments, expenses, revenues, payroll, advances, EOS, opening balances, and reversal rows are strictly blocked at both service (`reverse_vault_transaction`) and template (`vault_transactions_list.html`) levels, while parent services retain dedicated audited reversal methods (`reverse_collection`, `reverse_vendor_payment`, `reverse_expense`, etc.).

---

## 11. Security Audit Findings (`P0-06`)

- **Open Redirects:** `safe_redirect_url()` in `master_data/url_utils.py` + `url_has_allowed_host_and_scheme()` across `accounts`, `activities`, `hr`, `inventory`, `sales`, and `treasury` leave **zero** unvalidated dynamic redirects across all `views*.py` files.
- **Session & Auth Hardening:** `@require_POST` on `logout_view` and `user_reset_password`; `revoke_user_sessions(target_user.pk)` invalidates target user sessions on admin password reset without logging out the admin.
- **Authorization & Input Validation:** Invalid `view_scope`/`manage_scope` inputs rejected atomically before role creation/mutation; `user_create` boolean parsing fixed; `audit_logs` search guarded; `customers_search_api` capped at `200`; duplicate-visit check owner-scoped; `user_edit` area choices scoped to `hierarchical_areas`.

---

## 12. Financial Reconciliation Review (`P0-07`)

- **EOS GL Equation:** For all valid non-negative inputs, `DR 6100 (gross - payroll_only_adv) == CR 1400 (vault_adv) + CR 1130 (custody) + CR Vault/2200 (net)` — exact cent-level balance verified. **Requires `REV-003` fix** for negative inputs and `actor=None`.
- **Opening Balance `1400`:** `accounting_init_opening_balances` and `FinancialReportingService.get_subledger_reconciliation()` now use the identical filter (`payout_mode='vault_disbursement', status__in=('disbursed', 'partially_repaid')`).
- **Vendor Installments:** Overpayment caps and installment allocations are locked, **but `REV-001` (High)** must unify `Vault` -> `PurchaseOrder` lock order in `reverse_vendor_payment`.
- **Ledger & GL Date Alignment:** Backdated sales, sales returns, and purchase invoices now post on `order.order_date`; **requires `REV-004` fix** to also align `so:cogs:` on date edit, `SalesReturnOrderService.create_return_order` default date, and `PurchaseOrderService.update_order`.

---

## 13. Notification Reliability Review (`P0-08`)

- **Signal & Transaction Safety:** `SecurityAuditLog` `post_save` -> `dispatch_from_audit_log()` -> `NotificationService.emit()` schedules `_dispatch_now()` inside `transaction.on_commit()`, preventing phantom notifications on rolled-back transactions.
- **Deduplication:** `audit:{action_type}:{record_id or log_entry.pk}:log{log_entry.pk}` cleanly allows repeat edits/approvals while deduplicating exact replays of the same log entry.
- **Worker & Pruning Safety:** `process_push_queue` claims rows atomically with `select_for_update(skip_locked=True)` and `locked_at=now`; `prune_old_push_attempts` strictly requires `locked_at__isnull=True` and terminal status (`sent`, `failed_permanent`, `invalid_token`, `dead_letter`, `skipped`), eliminating worker-pruning races. Note: if a `Notification` is pruned while an old `PushDeliveryAttempt` is still `pending`, `PushDeliveryAttempt.notification` becomes `NULL` (`SET_NULL`), and `FCMProvider.dispatch_queued_attempt()` uses `payload_snapshot` safely.
- **Monitoring:** `get_push_queue_health()` exposes only aggregate integer counts and warning strings — zero tokens, credentials, or user payload text; silent when FCM is unconfigured.

---

## 14. MySQL Sentinel Review (`P0-09` Part A)

- **Write-Path Exhaustive Audit (`QuerySet.update`, `bulk_create`, `bulk_update`):**
  - `VisitTemplateQuestion`: only `.update(order=...)` in `activities/views.py:5645` (does not touch `system_key`) — **SAFE**.
  - `VisitPlanEditRequest`: `.update(status='completed'/'cancelled', ..., pending_plan_id=None)` in `activities/plan_service.py:1115, 1171` — **SAFE**.
  - `Visit`: **`accounts/services.py:416` executes `Visit.objects.filter(owner=target_user).update(owner=archive_user)` WITHOUT updating `active_open_owner_id`** — **CONFIRMED HIGH DEFECT (`REV-002`)**!
- **Migration Backfill (`activities.0034`):** **CONFIRMED MEDIUM DEFECT (`REV-005`)** — skips older duplicate open visits on legacy MySQL DBs instead of resolving them.
- **Template Question Locking:** `template_question_add` and `template_question_edit` acquire `VisitTemplate.objects.select_for_update()` inside `transaction.atomic()` before checking/saving `system_key`, and clearing `system_key` to `''` sets `active_system_key = None`, releasing the reservation.

---

## 15. DocumentSequence Review (`P0-09` Part B)

- Independently verified all **19** integrated models/services (`Contact`, `Visit`, `Agreement`, `CustomerTransaction`, `SalesOrder`, `Collection`, `SalesReturnOrder`, `PurchaseOrder`, `PurchaseReturnOrder`, `Vault`, `VendorTransaction`, `VendorPayment`, `ProductTransferRequest`, `JournalEntry`, `ExpenseVoucher`, `RevenueVoucher`, `VendorBill`, `EmployeeAdvance`, `EndOfServiceSettlement`).
- All legacy starting values (`1001`, `223`, `20001`, `501`, `3001`, `101`, `1`, `50001`, `10001`, etc.), legacy prefixes (`SO-`, `SRET-`, `#`, `#RO-`, `TR-REQ-`, `JE-{year}-`, `EXP-{year}-`, `REV-{year}-`, `VB-{year}-`, `ADV-{year}-`, `EOS-{year}-`), and zero-padding (`5` for `JE`, `4` for vouchers/advances/EOS/transfers) match the pre-Stage-1C implementation 100%.
- First-row creation race recovery via nested `transaction.atomic()` savepoint + `IntegrityError` catch + re-`select_for_update()` is correctly implemented.
- **Low Finding (`REV-009`):** `extract_max_suffix_int()` orders by `-id` and receives hardcoded default prefix; per-save `existing_max_fn` adds 1 extra query per insert.

---

## 16. SQLite Test Results (Independently Executed During This Review)

| Check / Suite | Environment | Result |
|---|---|---|
| `python manage.py check` | Isolated SQLite (`:memory:`) | **PASS** — `0` issues (`0` silenced) |
| `python manage.py makemigrations --check --dry-run` | Isolated SQLite (`:memory:`) | **PASS** — `No changes detected` |
| `node --test static/js/tests/*.mjs` | Node.js | **PASS** — **`15/15 OK`** (`151ms`) |
| `python manage.py test --verbosity=1` | Isolated SQLite (`:memory:`) | **PASS** — **`1,260/1,260 OK`** (`755.837s`, `0` failures, `0` errors) |

---

## 17. MySQL / MariaDB Test Results (Honest Environment Status)

- **Docker Engine Check (`docker info`):** Client `27.1.1` present, but Docker Desktop daemon is **not running** (`exit code 1`). Per review rules, no system services were started or installed.
- **Local MySQL 8.0 / MariaDB:** `wea_local` was **never** accessed or used. No isolated MySQL 8.0 or MariaDB 10.6+ test execution occurred in this review.
- **Status:** **UNVERIFIED EMPIRICALLY ON LIVE MYSQL / MARIADB (`REV-012`).** Code-level InnoDB semantics are sound except for `REV-001` (deadlock lock-order inversion) and `REV-002` (sentinel bypass in user archive).
- **Reproducible Verification Commands (once Docker Desktop is started or CI MySQL/MariaDB service is attached):**
  ```powershell
  # Isolated MySQL 8.0
  docker run --rm --name wea-mysql8-rev -e MYSQL_ROOT_PASSWORD=testpass -p 3307:3306 -d mysql:8.0 --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci
  $env:DB_ENGINE='mysql'; $env:DB_HOST='127.0.0.1'; $env:DB_PORT='3307'; $env:DB_NAME='wea_review_isolated'; $env:DB_USER='root'; $env:DB_PASSWORD='testpass'; $env:ALLOW_LOCAL_MEDIA_DEV='1'
  python manage.py test master_data.tests_stage_1c accounts.tests_stage_1b_security --verbosity=2 --noinput
  docker stop wea-mysql8-rev

  # Isolated MariaDB 10.11
  docker run --rm --name wea-mariadb-rev -e MARIADB_ROOT_PASSWORD=testpass -p 3308:3306 -d mariadb:10.11 --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci
  $env:DB_ENGINE='mysql'; $env:DB_HOST='127.0.0.1'; $env:DB_PORT='3308'; $env:DB_NAME='wea_review_isolated'; $env:DB_USER='root'; $env:DB_PASSWORD='testpass'; $env:ALLOW_LOCAL_MEDIA_DEV='1'
  python manage.py test master_data.tests_stage_1c accounts.tests_stage_1b_security --verbosity=2 --noinput
  docker stop wea-mariadb-rev
  ```

---

## 18. Cross-Module Workflow Assessment

| Workflow | End-to-End Integration Status | Notes / Gaps |
|---|---|---|
| 1. Contact deletion & customer history | **Strong (1 minor gap)** | Protected across CRM, Activities, Sales, Purchases, Treasury, Admin bulk delete; add `JournalEntryLine` check (`REV-006`). |
| 2. Expense editing & financial approval | **Strong** | Service-enforced threshold + vault/GL integrity + Admin immutable (`REV-010` low). |
| 3. Customer collections & reversal | **Strong** | Immutable reversal + vault allowlist protection intact. |
| 4. Vendor payments & installment allocation | **Needs Lock-Order Alignment** | Functional logic solid; align `Vault -> PurchaseOrder` lock order in `reverse_vendor_payment` (`REV-001`). |
| 5. EOS & payroll-only advances | **Needs Input Guard** | GL equation exact for positive inputs; add non-negative & non-None actor checks (`REV-003`). |
| 6. Sales order editing & backdated posting | **Partial Date Sync** | Subledger + `so:fin:` aligned; sync `so:cogs:` on date edit & fix `create_return_order` UTC default (`REV-004`). |
| 7. Purchase receipt & invoicing | **Strong (1 policy note)** | Atomic/idempotent AJAX transitions; clarify `pending -> picked` permission (`REV-008`) & `PurchaseOrderService.update_order` date sync (`REV-004`). |
| 8. Inventory & transfer history | **Strong** | `ProductTransferRequest` migrated to `DocumentSequenceService`; manual memos isolated. |
| 9. Visit state transitions & duplicate prevention | **Needs User-Archive Fix** | Sentinel enforced at DB level except `accounts/services.py:416` user-archive `.update()` (`REV-002`). |
| 10. Notification delivery & retries | **Strong** | Per-log dedupe + `on_commit()` + safe terminal pruning + queue health monitoring all aligned. |
| 11. Document numbering | **Strong** | All 19 document types unified without breaking prefixes or legacy serials (`REV-009` low). |
| 12. Role permissions & DataScope | **Strong (1 migration note)** | Runtime authorization solid; refactor `bootstrap_permissions_for_migration` before altering `Role` schema (`REV-007`). |

---

## 19. Confirmed Defects (Detailed Registry)

### `REV-001` — High — Inverted Lock Order in `TreasuryService.reverse_vendor_payment` (InnoDB Deadlock Risk)
- **Affected Stage / P0:** Stage 1C / `P0-07` Task 3
- **File & Function:** `treasury/services.py` — `TreasuryService.reverse_vendor_payment` (`L1280–1284`) vs `record_vendor_payment` (`L580, L601`) and `update_vendor_payment` (`L922, L932`)
- **Evidence:** `record_vendor_payment` and `update_vendor_payment` lock `Vault` before `PurchaseOrder`; `reverse_vendor_payment` locks `PurchaseOrder` (`L1281`) before `Vault` (`L1283`).
- **Reproduction:** Concurrent MySQL transactions: T1 calls `record_vendor_payment(po=P, vault=V)` (locks `V`, waits for `P`); T2 calls `reverse_vendor_payment(payment_on_P_and_V)` (locks `P`, waits for `V`) -> MySQL error `1213` deadlock.
- **Business Impact:** Failed vendor payment postings/reversals under concurrent treasury load.
- **Recommended Correction:** Swap lines `1280–1284` in `reverse_vendor_payment` so `Vault.objects.select_for_update().get(pk=payment.vault_id)` runs BEFORE `PurchaseOrder.objects.select_for_update().filter(pk=payment.purchase_order_id).first()`.
- **Regression Test:** Add concurrent `record_vendor_payment` + `reverse_vendor_payment` multi-threaded `TransactionTestCase` test executed on MySQL 8.0.
- **Blocks Stage 2?** No (fix in pre-Stage-2 micro-patch; mandatory before MySQL production cutover).

### `REV-002` — High — `Visit.objects.filter(owner=target_user).update(owner=archive_user)` Corrupts `active_open_owner_id` Sentinel
- **Affected Stage / P0:** Stage 1C / `P0-09` Part A
- **File & Function:** `accounts/services.py:416` (`delete_user_safely`)
- **Evidence:** `Visit.objects.filter(owner=target_user).update(owner=archive_user)` uses `QuerySet.update()`, bypassing `Visit.save()`.
- **Reproduction:** User `U1` has an open visit (`status='started', ended_at=None, active_open_owner_id=U1.pk`). Admin deletes `U1` -> `Visit.owner_id` becomes `archive_user.pk` while `Visit.active_open_owner_id` remains `U1.pk` (contradictory sentinel).
- **Business Impact:** Corrupts single-open-visit uniqueness invariant and can leave stale sentinel values blocking future PK reuse or open-visit queries.
- **Recommended Correction:** In `delete_user_safely()`, either block deletion while `Visit.objects.filter(owner=target_user, status='started', ended_at__isnull=True).exists()`, or explicitly close/cancel open visits (clearing `active_open_owner_id=None`) before reassigning `owner=archive_user`.
- **Regression Test:** Test deleting a user with an active open visit and assert either `ValidationError` or `active_open_owner_id is None`.
- **Blocks Stage 2?** **YES (quick fix before Stage 2).**

### `REV-003` — Medium — Missing Negative-Input & `actor=None` Validation in `EndOfServiceService.create_and_pay_settlement`
- **Affected Stage / P0:** Stage 1C / `P0-07` Task 1
- **File & Function:** `hr/payroll_service.py:3006–3048` (`EndOfServiceService.create_and_pay_settlement`)
- **Evidence:** No `>= Decimal('0.00')` validation on the 6 monetary fields; `if actor is not None:` skips auth if `actor=None`.
- **Reproduction:** Calling `EndOfServiceService.create_and_pay_settlement(..., prorated_salary=Decimal('5000.00'), advance_recovery=Decimal('-500.00'), actor=admin)` sets `net_settlement=5500.00` while debiting `6100` for `5000.00` -> unbalanced journal (or `5500.00` cash payout if GL auto-post is OFF).
- **Business Impact:** Financial imbalance or inflated EOS cash disbursement via malformed service inputs.
- **Recommended Correction:** Validate `actor is not None` and require all 6 monetary inputs `>= Decimal('0.00')`.
- **Regression Test:** Add negative-input and `actor=None` tests in `master_data/tests_stage_1c.py`.
- **Blocks Stage 2?** No (fix in pre-Stage-2 micro-patch).

### `REV-004` — Medium — Incomplete Date Synchronization (`so:cogs:` on Sales Date Edit, `SalesReturnOrder` UTC Default, `PurchaseOrderService.update_order`)
- **Affected Stage / P0:** Stage 1C / `P0-07` Task 4
- **File & Function:** `sales/services.py:1215–1225, 2631`; `purchases/services.py:690–705`
- **Evidence:** Changing `SalesOrder.order_date` updates `CustomerTransaction` and `so:fin:` JE, leaving `so:cogs:` on `old_order_date`; `SalesReturnOrderService.create_return_order` still defaults to `timezone.now().date()`; `PurchaseOrderService.update_order` does not sync `VendorTransaction.transaction_date` or `po:fin:` JE date.
- **Reproduction:** Create stocked+invoiced SO on `2026-02-10`, edit `order_date` to `2026-03-05` -> Revenue is in March while COGS remains in February.
- **Business Impact:** Cross-period revenue/COGS mismatch in monthly P&L statements.
- **Recommended Correction:** Reverse/repost `so:cogs:` alongside `so:fin:` on `order_date` change; use `_coerce_local_date(order_date)` in `create_return_order`; sync `VendorTransaction.transaction_date` and `po:fin:` in `PurchaseOrderService.update_order`.
- **Regression Test:** Assert both `so:fin:` and `so:cogs:` active JEs move to `new_date`, and verify PO date edit syncs `VendorTransaction.transaction_date`.
- **Blocks Stage 2?** No (fix in pre-Stage-2 micro-patch).

### `REV-005` — Medium — `activities.0034` Backfill Leaves Legacy Duplicate Open Visits Unindexed (`active_open_owner_id=None`)
- **Affected Stage / P0:** Stage 1C / `P0-09` Part A
- **File & Function:** `activities/migrations/0034_stage1c_mysql_concurrency_and_sequences.py:19–54`
- **Evidence:** When 2 open visits exist for one owner on a legacy MySQL DB, `backfill_mysql_safe_sentinels` populates only the newest row and skips the older row (`continue`), leaving it `status='started', ended_at=None, active_open_owner_id=None`.
- **Reproduction:** Insert 2 open visits for the same owner before running `0034` -> migration succeeds, leaving 1 unindexed open visit.
- **Business Impact:** Contradictory active state on existing MySQL databases that previously accumulated duplicates.
- **Recommended Correction:** Run a pre-deploy read-only check on existing MySQL databases before applying `0034` and cleanly close/resolve any legacy duplicate open visits first.
- **Regression Test:** Add migration-state check in pre-deploy checklist (`db_deploy_check`).
- **Blocks Stage 2?** No for fresh installs; **mandatory pre-deploy check for existing WEA MySQL**.

### `REV-006` — Medium — `delete_contact_safely()` Misses `accounting.JournalEntryLine.contact` (`SET_NULL`)
- **Affected Stage / P0:** Stage 1B / `P0-04`
- **File & Function:** `contacts/services.py:555–605`, `accounting/models.py:260`
- **Evidence:** `delete_contact_safely` checks 12 operational/subledger tables + accounts, but omits `JournalEntryLine.objects.filter(contact=locked).exists()`.
- **Reproduction:** Post a manual GL journal entry referencing a contact with no orders/accounts, then call `delete_contact_safely(contact)` -> contact is deleted and `JournalEntryLine.contact_id` becomes `NULL`.
- **Business Impact:** Silent loss of partner attribution on immutable GL journal lines.
- **Recommended Correction:** Add `JournalEntryLine.objects.filter(contact=locked).exists()` check to `delete_contact_safely()`.
- **Regression Test:** Assert `delete_contact_safely()` raises `ValidationError` when a contact is referenced by a `JournalEntryLine`.
- **Blocks Stage 2?** No (fix in pre-Stage-2 micro-patch).

### `REV-007` — Medium — Historical Migrations `accounts.0005` & `0011` Import Runtime `accounts.models.Role`
- **Affected Stage / P0:** Stage 1B / `P0-02`
- **File & Function:** `accounts/management/commands/setup_permissions.py:22–38`
- **Evidence:** `bootstrap_permissions_for_migration()` calls `Command().setup_standard_roles()`, which uses the live runtime `accounts.models.Role` class rather than historical `apps.get_model('accounts', 'Role')`.
- **Reproduction:** Adding any new field to `accounts.Role` in a future migration (`0029+`) and running `migrate` on an empty database will fail at `accounts.0005` with `OperationalError: no such column`.
- **Business Impact:** Breaks clean-slate commercial customer installations as soon as `accounts.Role` schema evolves in Stage 2+.
- **Recommended Correction:** Refactor `bootstrap_permissions_for_migration(apps)` to use historical `apps.get_model()` or defer canonical role provisioning to a dedicated idempotent post-migrate bootstrap command.
- **Regression Test:** Verify fresh-DB migration after adding a field to `accounts.Role`.
- **Blocks Stage 2?** **Conditional — blocks any Stage 2+ migration touching `accounts.Role`.**

### `REV-008` — Medium — `purchase_order_update_status_ajax` `pending -> picked` Auto-Settles Without Checking `purchases:orders/invoice`
- **Affected Stage / P0:** Stage 1C / `P0-07` Task 5
- **File & Function:** `purchases/views.py:833–845`
- **Evidence:** Requesting `status=picked` on a `pending` PO calls `PurchaseOrderService.approve_order()`, which posts both stock & financials and sets `status='settled'` without checking `purchases:orders/invoice`.
- **Reproduction:** User with `purchases:orders/approve` + `purchases:orders/stock` (no `purchases:orders/invoice`) posts `status=picked` on a pending PO -> PO becomes `settled`.
- **Business Impact:** Minor permission-boundary mismatch between `picked` (stock) and `settled` (invoice) AJAX requests.
- **Recommended Correction:** Require `purchases:orders/invoice` whenever `approve_order()` will post financials, or document explicitly that `purchases:orders/approve` authorizes immediate auto-settlement.
- **Blocks Stage 2?** No.

### `REV-009` — Low — `DocumentSequenceService` Extra Per-Save `MAX()` Query & `-id` Suffix Extraction
- **Affected Stage / P0:** Stage 1C / `P0-09` Part B
- **File & Function:** `master_data/sequence_service.py:72–75, 162–174`
- **Evidence:** Runs `existing_max_fn()` on every insert even after initialization; `extract_max_suffix_int()` orders by `-id` using the hardcoded default prefix rather than `seq_obj.prefix`.
- **Recommended Correction:** Pass `seq_obj.prefix` dynamically and add `exists_fn` to `ProductTransferRequest`; optionally skip `existing_max_fn` once seeded (except when explicit manual serial overrides are expected).
- **Blocks Stage 2?** No.

### `REV-010` — Low — `ExpenseService.update_expense` Checks `can_approve` Before Area/Brick Update
- **Affected Stage / P0:** Stage 1B / `P0-03`
- **File & Function:** `accounting/services.py:432–484`
- **Recommended Correction:** Apply `area`/`brick` updates (or check `can_user_access_object` against the updated target area) before evaluating `can_approve`.
- **Blocks Stage 2?** No.

### `REV-011` — Low — Obsolete `'models.W036'` Entry in `SILENCED_SYSTEM_CHECKS`
- **Affected Stage / P0:** Stage 1C / `P0-09`
- **File & Function:** `config/settings.py:190`
- **Recommended Correction:** Remove `'models.W036'` from `SILENCED_SYSTEM_CHECKS` during Stage 2 settings cleanup (`0` partial unique constraints remain).
- **Blocks Stage 2?** No.

---

## 20. Additional Risks & Limitations

- **Uncommitted Accumulated Working Tree:** Stages 1A, 1B, and 1C span 49 modified files + 9 untracked code files on `main` without commits. Commit/tag cleanly before starting Stage 2 (`P0-01`) so any WEA-removal refactor can be diffed cleanly against the verified P0 baseline.
- **MySQL 8.0 / MariaDB 10.6+ Concurrency Gap (`REV-012`):** SQLite passing tests prove business logic and schema validity, **not** InnoDB locking behavior, deadlock freedom, or MySQL `NULL`-unique semantics.

---

## 21. Unresolved Accounting Policies (Verified Unchanged)

1. **Tax After Order-Level Discount:** Verified **0** changes in `sales/models.py`, `purchases/models.py`, `master_data/models.py`, or migrations. Paper analysis in `PHASE_2_STAGE_1C_IMPLEMENTATION_REPORT.md` Section 8 is complete and awaits Owner + CPA sign-off.
2. **GRNI / Account `2150`:** Verified **0** changes in `accounting/models.py`, `accounting/posting_service.py`, `accounting/erp_integration.py`, or migrations. Paper analysis in `PHASE_2_STAGE_1C_IMPLEMENTATION_REPORT.md` Section 9 is complete and awaits Owner + CPA decision (Option A `2150` clearing vs Option B coupled receipt/invoice policy).

---

## 22. P0 Status Matrix (Independent Verification)

| P0 Item | Implementation Reported | Independently Verified | Remaining Issues | Stage 2 Blocker |
|---|---|---|---|---|
| **Stage 1A (Baseline)** | Done | **Verified PASS** | None | No |
| **P0-02 (Clean-Slate Migrations)** | Done | **Verified PASS (Conditional)** | `REV-007` (runtime `Role` import in `0005`/`0011`) | Conditional (blocks adding columns to `Role`) |
| **P0-03 (Expense Approval Security)** | Done | **Verified PASS** | `REV-010` (Low — area check order in service) | No |
| **P0-04 (Contact Historical Data)** | Done | **Verified PASS (Minor Gap)** | `REV-006` (Medium — `JournalEntryLine.contact` check) | No |
| **P0-05 (Vault Reversal Protection)** | Done | **Verified PASS** | None | No |
| **P0-06 (Security Defect Bundle)** | Done | **Verified PASS** | None | No |
| **P0-07 (Financial Integrity)** | 5/5 Tech Done; 2 Policies Paper | **Verified PASS WITH CONDITIONS** | `REV-001` (High deadlock lock order), `REV-003` (Medium EOS negative inputs/`actor=None`), `REV-004` (Medium COGS/PO date sync), `REV-008` (Medium AJAX `picked`), `REV-013` (2 policies pending CPA) | Fix `REV-001`, `REV-003`, `REV-004` before Stage 2 |
| **P0-08 (Notification Reliability)** | Done | **Verified PASS** | None | No |
| **P0-09 (MySQL Sentinels & Sequences)** | Code + SQLite Done; MySQL Pending | **Verified PASS WITH CONDITIONS** | `REV-002` (**High** `accounts/services.py:416` `.update()` sentinel bypass), `REV-005` (Medium legacy duplicate check), `REV-009` (Low), `REV-011` (Low), `REV-012` (Live MySQL/MariaDB CI run) | **YES (`REV-002`)** before Stage 2; `REV-012` before prod |

---

## 23. Prioritized Corrective Backlog (Pre-Stage-2 Micro-Patch)

1. **[P0 / High — Pre-Stage-2]** Fix `REV-002` in `accounts/services.py:416` (guard/close open `Visit` records before reassigning `owner=archive_user` so `active_open_owner_id` never drifts).
2. **[P0 / High — Pre-Stage-2]** Fix `REV-001` in `treasury/services.py:1280–1284` (lock `Vault` before `PurchaseOrder` in `reverse_vendor_payment`).
3. **[P0 / Medium — Pre-Stage-2]** Fix `REV-003` (`hr/payroll_service.py` EOS non-negative & non-None actor checks), `REV-004` (`sales/services.py` `so:cogs:` date sync & `create_return_order` localdate + `purchases/services.py` PO date edit sync), and `REV-006` (`contacts/services.py` `JournalEntryLine` check).
4. **[P0 / Gate — Before Commercial MySQL Release]** Execute isolated MySQL 8.0 & MariaDB 10.11 concurrency tests (`REV-012`) and run pre-deploy duplicate-open-visit audit (`REV-005`).
5. **[P1 / Stage 2 Pre-Schema-Change]** Refactor `bootstrap_permissions_for_migration()` to use historical `apps.get_model()` (`REV-007`) before any migration modifies `accounts.Role`, and clean up `REV-008`, `REV-009`, `REV-010`, `REV-011`.

---

## 24. Final Recommendation

**Can we trust the completed P0 implementation sufficiently to proceed with Stage 2 (`P0-01` WEA data removal and commercial repository preparation)?**

**YES — WITH CONDITIONS (`PASS WITH CONDITIONS`).**

The core P0 security, historical-data, vault-reversal, notification, sentinel, and document-numbering foundations are solid and verified clean on isolated SQLite (`15/15` JS + full Django suite). Before starting Stage 2:
1. Execute one focused **30-minute P0 Hardening Micro-Patch** resolving `REV-001`, `REV-002`, `REV-003`, `REV-004`, and `REV-006` with regression tests.
2. Commit the verified P0 baseline to Git before touching any WEA-specific files in Stage 2.
3. Schedule an isolated **MySQL 8.0 / MariaDB 10.11 CI concurrency run** (`REV-012`) as a mandatory release gate before deploying the commercial product to any live MySQL customer environment.

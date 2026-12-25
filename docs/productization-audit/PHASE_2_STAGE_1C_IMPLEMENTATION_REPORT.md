# Phase 2B — Stage 1C Implementation Report
## Financial Integrity (`P0-07`), Notification Reliability (`P0-08`), MySQL-Safe Concurrency & Centralized Document Numbering (`P0-09`)

- **Repository:** WEA Pharma ERP (`c:\D\Cooding\GENERAL\new\WEA`)
- **Branch / HEAD:** `main` @ `6ee24d3` (uncommitted working tree accumulating Stage 1A + Stage 1B + Stage 1C cleanly)
- **Stage Scope:** Stage 1C ONLY — `P0-07` deterministic technical fixes (5 items), `P0-08` notification reliability & queue monitoring, `P0-09` MySQL-safe unique sentinels & centralized `DocumentSequence` architecture, plus **paper-only analyses** for two unapproved accounting policies (**Tax After Order-Level Discount** and **GRNI / Account `2150`**).
- **Safety Compliance:** Production database and local `wea_local` database were **never** connected to, modified, or migrated. No production settings, `.env`, deployment configs, or Git history were modified. Zero historical financial records were deleted or recalculated.

---

## 1. Stage 1B Baseline Verification (Mandatory Pre-Implementation Gate)

Before making any Stage 1C code edits, the complete Stage 1B baseline was independently re-executed on isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`):

| Check | Command | Result |
|---|---|---|
| Django System Check | `python manage.py check` | **PASS** — `0` issues (`0` silenced) |
| Migration Drift Check | `python manage.py makemigrations --check --dry-run` | **PASS** — `No changes detected` |
| Full Django Test Suite (Stage 1B Baseline) | `python manage.py test --verbosity=1` | **PASS** — `1,243/1,243 OK` (`750.283s`, `0` failures, `0` errors) |
| Full JavaScript Test Suite | `node --test static/js/tests/*.mjs` | **PASS** — `15/15 OK` (`0` failures) |

---

## 2. Executive Summary of Stage 1C Changes

Stage 1C resolved all deterministic critical technical defects across `P0-07`, `P0-08`, and `P0-09`:

1. **`P0-07` Financial & Accounting Integrity (5 Deterministic Fixes; 2 Policy Items Analyzed on Paper Only):**
   - **EOS Settlement GL Imbalance & Authorization (`hr/payroll_service.py`):** Fixed `EndOfServiceService.create_and_pay_settlement()` so GL account `6100` is debited for `gross_ent - payroll_only_adv_recovered`, eliminating the unbalanced journal crash whenever `payout_mode='payroll_only'` advances are recovered; added `Employee.objects.select_for_update()` lock and `hr:payroll/approve` (+ `hr:payroll/pay` when vault-paid) + object-level `manage` DataScope enforcement.
   - **Opening Balance Advance Filter (`accounting/management/commands/accounting_init_opening_balances.py`):** Filtered `EmployeeAdvance` to `payout_mode='vault_disbursement'` only, matching `FinancialReportingService.get_subledger_reconciliation()`.
   - **Vendor Installment Concurrency (`treasury/services.py`):** Added `.select_for_update()` with deterministic lock ordering across `record_vendor_payment()`, `update_vendor_payment()`, and `reverse_vendor_payment()`, guarding against concurrent double-allocation or negative `open_amount`.
   - **Backdated Sales / Return / Purchase Ledger Dates (`sales/services.py`, `purchases/services.py`):** Replaced UTC `now_dt.date()` / `timezone.now().date()` with `order.order_date or timezone.localdate()` in `SalesOrderService._post_financials`, `SalesReturnOrderService._post_financials`, `PurchaseOrderService._post_financials`, and `PurchaseOrderService.invoice_order`; preserved chronological `last_transaction_date` and triggered `recalculate_account_ledger()` on backdated inserts; updated `SalesOrderService.update_order()` to synchronize `CustomerTransaction.transaction_date` and reverse/repost `so:fin:` GL journals when `order_date` changes.
   - **Purchase AJAX Status Transition (`purchases/views.py`, `purchases/services.py`):** Wrapped `purchase_order_update_status_ajax()` in `transaction.atomic()` with `PurchaseOrder.objects.select_for_update()`, eliminated blind chaining after `approve_order()` (which already posts stock + financials and moves to `settled`), added idempotent same-status no-op handling, and added `select_for_update()` + idempotency guard to `PurchaseOrderService.stock_order()`.
2. **`P0-08` Notification Reliability & Push Queue Health:**
   - **Event-Specific Audit Deduplication (`notifications/hooks.py`):** Appended `:log{log_entry.pk}` to `dedupe_key` for all audit-log-derived notifications (and secondary `so_pending`/`po_pending` events) so legitimate repeat edits/approvals generate distinct notifications while exact replays of the same `SecurityAuditLog` remain strictly idempotent.
   - **Safe Terminal `PushDeliveryAttempt` Pruning (`notifications/services.py`, `notifications/management/commands/prune_old_notifications.py`):** Added `prune_old_push_attempts()`, `prune_retention_data()`, `--dry-run`, and `--push-days` pruning only unlocked rows in terminal statuses (`sent`, `failed_permanent`, `invalid_token`, `dead_letter`, `skipped`) while preserving `pending`, `retrying`, transient `failed`, and locked rows.
   - **Read-Only Push Queue Health Monitoring (`notifications/services.py`, `master_data/management/commands/db_deploy_check.py`):** Added `NotificationService.get_push_queue_health(stale_minutes=15)` wired into `db_deploy_check` — emits zero false warnings when FCM is disabled and never exposes tokens, credentials, or payload contents.
3. **`P0-09` MySQL-Safe Concurrency & Centralized `DocumentSequence` Architecture:**
   - **Eliminated All 3 MySQL-Ignored Partial `UniqueConstraint(condition=...)` Constraints (`activities/models.py`, `activities/views.py`, `activities/plan_service.py`, `activities.0034`):** Replaced with unconditional MySQL/MariaDB/SQLite-enforced nullable unique sentinel columns (`Visit.active_open_owner_id`, `VisitTemplateQuestion.active_system_key` + `uniq_tpl_active_sys_key`, `VisitPlanEditRequest.pending_plan_id`), auto-maintained in `save()` (including partial `update_fields`), backed by a safe 3-step backfill migration (`activities.0034`), and protected by `VisitTemplate.objects.select_for_update()` inside `template_question_add`/`edit`.
   - **Centralized `master_data.DocumentSequence` + `DocumentSequenceService` (`master_data/models.py`, `master_data/sequence_service.py`, `master_data/admin.py`, `master_data.0021`):** Replaced legacy `MAX()+1` serial/document generators across all 19 numbered ERP models/services with row-locked `select_for_update()` allocation, savepoint `IntegrityError` creation race recovery, existing-max floor protection, and company-configurable prefixes/padding while preserving 100% of existing WEA numbering formats.

---

## 3. P0-07 Task 1 — End-of-Service (EOS) Settlement GL Imbalance & Authorization

### Root Cause Verified in Code
In `hr/payroll_service.py::EndOfServiceService.create_and_pay_settlement`:
- `gross_ent = prorated_salary + leave_encashment + other_entitlements - other_deductions` was debited to GL `6100` (`salaries_expense_account`) **before** iterating recovered advances.
- GL `1400` (`employee_advances_account`) was credited ONLY for `vault_adv_recovered` (`payout_mode == 'vault_disbursement'`).
- `eos.net_settlement` deducted full `eos.advance_recovery` (both `vault_disbursement` and `payroll_only`).
- Consequently, whenever `payroll_only_adv_recovered = eos.advance_recovery - vault_adv_recovered > 0`, `Total Debits - Total Credits == payroll_only_adv_recovered != 0`, crashing `AccountingPostingService.post_journal_entry()` with an unbalanced journal error.
- Additionally, `EndOfServiceService.create_and_pay_settlement` previously lacked explicit `hr:payroll/approve` / `hr:payroll/pay` permission and `can_user_access_object(actor, employee, 'manage')` checks, and did not lock the `Employee` row to serialize concurrent EOS recoveries.

### Accounting Equation & Fix Implemented
Matching `PayrollService.approve_payroll_run` (`hr/payroll_service.py:2279-2280`), `payroll_only` advances are never capitalized into GL `1400` on creation; they reduce salary expense upon payroll/EOS recovery:
- `net_salary_expense = _q2(gross_ent - payroll_only_adv_recovered)`
- **Debits:** `DR 6100 Salaries Expense = gross_ent - payroll_only_adv_recovered` (omitted if `0.00`)
- **Credits:**
  - `CR 1400 Employee Advances = vault_adv_recovered` (only if `> 0`)
  - `CR 1130 Rep Custody = eos.custody_recovery` (only if `> 0`)
  - `CR Vault GL (or 2200 Salaries Payable) = eos.net_settlement` (only if `> 0`)
- **Mathematical Proof of Exact Balance:**
  Since `eos.net_settlement = gross_ent - (vault_adv_recovered + payroll_only_adv_recovered) - eos.custody_recovery >= 0`:
  $$\sum \text{Credits} = \text{vault\_adv\_recovered} + \text{custody\_recovery} + \text{net\_settlement} = \text{gross\_ent} - \text{payroll\_only\_adv\_recovered} = \sum \text{Debits}$$
- Added `Employee.objects.select_for_update().get(pk=employee.pk)` lock at transaction start, enforced `hr:payroll/approve` (+ `hr:payroll/pay` when `vault` is provided) and `can_user_access_object(actor, employee, 'manage')`, and logged `vault_adv_recovered` & `payroll_only_adv_recovered` in `AuditLogService`.

---

## 4. P0-07 Task 2 — Opening Balance Advance Filter

### Root Cause Verified in Code
`accounting/management/commands/accounting_init_opening_balances.py:234` previously aggregated `EmployeeAdvance.objects.filter(status__in=('disbursed', 'partially_repaid'))` without filtering `payout_mode='vault_disbursement'`, whereas `FinancialReportingService.get_subledger_reconciliation()` (`accounting/reporting_service.py:642-647`) strictly filters `payout_mode='vault_disbursement', status__in=('disbursed', 'partially_repaid')`. Any partially repaid `payroll_only` advance inflated Opening Balance GL `1400`, creating a permanent reconciliation variance from day one.

### Fix Implemented
Updated `accounting_init_opening_balances.py:234` to filter `payout_mode='vault_disbursement', status__in=('disbursed', 'partially_repaid')`. Existing finalized opening-balance journals remain untouched; command remains idempotent.

---

## 5. P0-07 Task 3 — Vendor Installment Concurrency

### Root Cause Verified in Code
In `treasury/services.py::TreasuryService.record_vendor_payment`:
- While `Vault`, optional `PurchaseOrder`, and `VendorAccount` were locked with `select_for_update()`, both `order_installments` (`L679`) and `open_installments` (`L702`) were fetched **without** `.select_for_update()`.
- In `reverse_vendor_payment` (`L1334-1343`), `VendorInstallment` rows were locked inside an unordered loop rather than batch-locked in ascending PK order, creating deadlock risk against `update_vendor_payment` (`L1086-1091`).

### Deterministic Lock Order & Fix Implemented
Across `record_vendor_payment`, `update_vendor_payment`, and `reverse_vendor_payment`:
1. `Vault` (ascending PK if two vaults)
2. `PurchaseOrder` (if linked)
3. `VendorAccount`
4. `VendorInstallment` via `.select_for_update()` in deterministic order (`order_by('due_date', 'id')`, `order_by('due_date', 'transaction__serial', 'id')`, or ascending `pk` on rollback/reversal).
5. Defensive allocation bounds (`if allocated <= Decimal('0.00'): continue`, `open_amount = max(Decimal('0.00'), total_amount - closed_amount)`, `is_settled = (open_amount <= Decimal('0.00'))`).

---

## 6. P0-07 Task 4 — Backdated Sales, Sales Return & Purchase Ledger Dates

### Root Cause Verified in Code
- `SalesOrderService._post_financials` (`sales/services.py:1387`) and `SalesReturnOrderService._post_financials` (`sales/services.py:3200`) used `now_dt.date()` (UTC!) instead of `order.order_date or timezone.localdate()`, causing customer statements to diverge from GL `JournalEntry.entry_date` (which already used `order.order_date or timezone.localdate()`).
- `SalesOrderService.create_order` (`sales/services.py:756`) defaulted `order_date` to UTC `timezone.now().date()` instead of `timezone.localdate()` (`Africa/Cairo`).
- `SalesOrderService.update_order` (`sales/services.py:1150-1215`) allowed updating `order.order_date` without syncing `CustomerTransaction.transaction_date` or the active GL journal entry date, and overwrote `account.last_transaction_date` with today's date.
- `PurchaseOrderService.invoice_order` (`purchases/services.py:1458`) also used `timezone.now().date()` instead of `order.order_date or timezone.localdate()`.

### Fix Implemented
- `SalesOrderService._post_financials` & `SalesReturnOrderService._post_financials`: Post `tx_date = order.order_date or timezone.localdate()`, advance `account.last_transaction_date` monotonically (never regressing on backdated entries), and call `CustomerAccountService.recalculate_account_ledger(account)` when a backdated entry precedes `prev_last_date` so chronological running balances remain accurate.
- `SalesOrderService.update_order`: Tracks `old_order_date`; syncs `tx.transaction_date = order.order_date` when changed, recalculates ledger and derives exact `max(transaction_date)` for `account.last_transaction_date`, and when `old_order_date != order.order_date` (with GL auto-post enabled) reverses existing `so:fin:` journals and reposts cleanly on the new `order_date` without mutating immutable posted journals.
- `PurchaseOrderService._post_financials` & `invoice_order`: Use `tx_date = order.order_date or timezone.localdate()` and compute fallback `due_date` from `tx_date`.

---

## 7. P0-07 Task 5 — Purchase AJAX Status Transitions

### Root Cause Verified in Code
`PurchaseOrderService.approve_order()` (`purchases/services.py:1189`) atomically posts stock + financials and moves the order directly to `status='settled'`. However, `purchases/views.py::purchase_order_update_status_ajax` (`L826-845`):
- Ran without a wrapping `transaction.atomic()` or `select_for_update()` lock.
- Blindly called `stock_order()` (which strictly required `status == 'approved'`) immediately after `approve_order()`, causing `ValidationError` on both `pending -> picked` and `pending -> settled`.
- Did not handle repeated/duplicate AJAX requests idempotently.

### Fix Implemented
- Wrapped transition execution in `with transaction.atomic():` with `PurchaseOrder.objects.select_for_update().get(pk=order.pk)`.
- Added idempotent no-op when `order.status == new_status` (duplicate AJAX retries return `200 OK` without double-posting stock or vendor transactions).
- Fixed `pending -> picked` and `pending -> settled` to delegate cleanly to `approve_order()` (which sets `stock_posted=True`, `financial_posted=True`, `status='settled'`) without redundant chaining; kept step-by-step `approved -> picked -> settled` transitions gated on `stock_posted` and `financial_posted`.
- Added `select_for_update()`, idempotency guard, and `_next_unique_memo_number()` to `PurchaseOrderService.stock_order()`.

---

## 8. Accounting Policy Analysis #1 (PAPER ONLY — NOT IMPLEMENTED): Tax After Order-Level Discount

> **POLICY STATUS: UNIMPLEMENTED BY MANDATE.** Zero code, settings, migrations, or historical records were modified. Requires formal sign-off from the company owner and a qualified CPA/tax accountant before implementation.

### 8.1 Verified Current Implementation
- **Line-level tax (`sales/models.py:513-532`, `purchases/models.py` `PurchaseOrderItem.save`):**
  1. `line_subtotal = round(qty * unit_price, 2)`
  2. `line_discount = round(line_subtotal * (discount_percentage / 100), 2)`
  3. `after_line_discount = max(0, line_subtotal - line_discount)`
  4. `line_tax = round(after_line_discount * (tax_percentage / 100), 2)`
- **Order-level totals (`sales/models.py:438-482`, `purchases/models.py:99-145`):**
  1. `raw_subtotal = sum(item.subtotal)`
  2. `items_disc = sum(item.discount_amount)`
  3. `items_tax = sum(item.tax_amount)` **(summed BEFORE order-level custom discount!)**
  4. `after_items_disc = max(0, raw_subtotal - items_disc)`
  5. `custom_disc_amt` computed from `custom_discount_percentage` or exact `custom_discount_amount` on `after_items_disc`
  6. `after_all_disc = max(0, after_items_disc - custom_disc_amt)`
  7. `self.tax_amount = items_tax` **(unchanged by `custom_disc_amt`!)**
  8. `self.grand_total = after_all_disc + self.tax_amount + shipping`
- **GL Posting (`accounting/erp_integration.py:32-55`, `389-415`):**
  - Sales: `DR 1200 AR = grand_total`, `CR 4100 Sales Revenue = grand_total - tax_amount`, `CR 2220 Tax Payable = tax_amount`.
  - Purchases: `DR 1300 Inventory = grand_total - tax_amount`, `DR 2220 Input VAT = tax_amount`, `CR 2100 AP = grand_total`.
- **Returns (`sales/models.py:640-675`, `purchases/models.py:590-625`):**
  - Returns prorate the parent order's `custom_discount_amount` against `after_items_disc`, while summing `item.tax_amount` directly from the returned lines (consistent with current order behavior, NOT reduced by prorated order discount).

### 8.2 Verified Discrepancy with Concrete `Decimal` Example
Suppose an invoice has **2 lines** with **mixed VAT rates** (Egyptian VAT 14% on taxable goods + 0% on VAT-exempt pharmaceuticals) and a **10% order-level custom discount**:
- Line 1 (Taxable cosmetics, 14% VAT): `qty=10 × 100.00 = 1,000.00`, line discount `0%` -> `after_line_disc = 1,000.00`
- Line 2 (Exempt pharma, 0% VAT): `qty=5 × 200.00 = 1,000.00`, line discount `0%` -> `after_line_disc = 1,000.00`
- `after_items_disc = 2,000.00`; `custom_discount = 10% = 200.00`; `after_all_disc = 1,800.00`.

| Calculation Method | Line 1 Taxable Base | Line 1 Tax (14%) | Line 2 Tax (0%) | Total Tax (`2220`) | `grand_total` |
|---|---|---|---|---|---|
| **Current System (Tax BEFORE order discount)** | `1,000.00` | `140.00` | `0.00` | **`140.00`** | **`1,940.00`** |
| **Tax AFTER order discount (Proportional allocation across lines)** | `1,000.00 - 100.00 = 900.00` | `126.00` | `0.00` | **`126.00`** | **`1,926.00`** |
| **Difference** | `-100.00` | `-14.00` | `0.00` | **`-14.00`** | **`-14.00`** |

Under Egyptian VAT Law No. 67/2016 (Article 10) and standard commercial VAT rules, unconditional commercial discounts granted on the face of the invoice normally reduce the VAT taxable base, whereas post-invoice cash/settlement discounts or promotional rebates may not.

### 8.3 Alternative Implementation Options
- **Option A — Configurable Setting with Immutable Per-Order Policy Snapshot (Recommended if approved):**
  - Add `SalesSettings.apply_tax_after_order_discount = BooleanField(default=False)` and `PurchaseSettings.apply_tax_after_order_discount = BooleanField(default=False)`.
  - Store immutable `tax_after_order_discount` boolean snapshot inside `SalesOrder.posting_policy_snapshot` / `PurchaseOrder.posting_policy_snapshot` (or a dedicated `BooleanField(default=False)`) at creation time so **historical orders NEVER change totals on save/edit**.
  - For mixed-rate orders with `custom_discount_amount`, allocate `custom_discount_amount` proportionally across lines by `line.subtotal_after_discount / after_items_disc` using largest-remainder cent allocation so `sum(allocated_line_order_disc) == custom_discount_amount` to the exact `0.01`, then compute `effective_line_tax = round((line_after_disc - allocated_line_order_disc) * (tax_pct / 100), 2)`.
  - Apply the identical snapshot flag to linked `SalesReturnOrder` / `PurchaseReturnOrder` so full returns reverse 100.00% of original tax (`2220`).
- **Option B — Retain Current Behavior (Documented as "Pre-Discount Tax Base"):**
  - Zero code changes; document explicitly in user invoices/UI that order-level discount is applied post-tax (or instruct users to enter commercial discounts at line level when tax reduction is required).

### 8.4 Historical Data Risks & Required Accounting Approval
- **Never recalculate historical invoices:** Existing posted invoices, VAT filings, customer statements, and GL `2220` entries must remain frozen.
- **Required Approval:** Written sign-off from the company owner + CPA confirming: (1) whether `apply_tax_after_order_discount` should be offered as an opt-in setting (`default=False`), (2) whether proportional allocation across mixed VAT rates matches local e-invoicing (ETA) XML rules, and (3) how rounding residuals (`0.01`) should be allocated on ETA submissions.

---

## 9. Accounting Policy Analysis #2 (PAPER ONLY — NOT IMPLEMENTED): Goods Received Not Invoiced (GRNI / Account `2150`)

> **POLICY STATUS: UNIMPLEMENTED BY MANDATE.** Zero code, COA seeds, settings, or migrations were modified. Requires formal accounting sign-off before implementation.

### 9.1 Verified Current Implementation
Inspecting `purchases/services.py` and `accounting/erp_integration.py`:
- **Stock receipt (`PurchaseOrderService._post_stock` / `stock_order`):** Posts inward `InventoryMemo`, increments `InventoryStock.qty_on_hand` and recalculates WAC (`product_cost`), setting `stock_posted=True`, `status='picked'`. **Posts ZERO GL journal entry!**
- **Invoice posting (`PurchaseOrderService._post_financials` / `invoice_order`):** Posts `VendorTransaction(reason='purchase')`, sets `financial_posted=True`, `status='settled'`, and calls `ERPAccountingBridge.on_purchase_order_financial_posted(po, user)` which posts:
  - `DR 1300 Inventory = grand_total - tax_amount`
  - `DR 2220 Input VAT = tax_amount`
  - `CR 2100 Accounts Payable = grand_total`
- **Undo Invoice (`PurchaseOrderService.undo_invoice`):** Reverses the `VendorTransaction` and reverses the `purchaseorder` GL journal (`CR 1300`, `CR 2220`, `DR 2100`), returning `status='picked'` while **leaving `InventoryStock` on hand**!
- **Observed Gap:** Whenever a PO is in `status='picked'` (`stock_posted=True, financial_posted=False`) — either via `apply_stock_on_submission=True` + `apply_financial_on_submission=False`, via `approved -> picked` without immediate invoicing, or after `undo_invoice()` — `InventoryStock` subledger (`sum(qty_on_hand * product_cost)`) exceeds GL `1300` by the received PO value, producing a non-zero variance in `FinancialReportingService.get_subledger_reconciliation()` until invoiced.

### 9.2 Comparison of Architectural Options

| Criterion | Option A: GRNI Clearing Account (`2150 — Goods Received Not Invoiced`) | Option B: Coupled Receipt & Invoice Policy (Disallow Split `picked` Without GL) |
|---|---|---|
| **On Stock Receipt (`stock_posted=True`)** | `DR 1300 Inventory (est. cost)` / `CR 2150 GRNI` | Stock & Financial always post together atomically (current default `approve_order` behavior) |
| **On Invoice Posting (`financial_posted=True`)** | `DR 2150 GRNI (received cost)` + `DR 2220 Tax` + `DR/CR 5300 Price Variance` / `CR 2100 AP` | Single entry: `DR 1300` + `DR 2220` / `CR 2100 AP` (no `2150` needed) |
| **Inventory ↔ GL `1300` Reconciliation** | Always `0.00` variance even while `status='picked'` | Always `0.00` variance, provided `undo_invoice` and `apply_stock_on_submission` cannot leave `stock_posted=True, financial_posted=False` |
| **PO Edit / Price Variance Handling** | Requires explicit price-variance posting to `5300` when invoice price differs from receipt cost, plus GRNI reversal on cancellation | Simpler net-delta (`on_purchase_order_financial_delta`) already implemented |
| **Complexity & Commercial Fit** | Higher (requires new liability account `2150`, GRNI aging report, partial-receipt matching, reversal rules); ideal for enterprises with 3-way matching | Lower complexity; fits SME distribution companies where supplier invoice arrives with physical delivery |

### 9.3 Historical Data Risks & Required Accounting Approval
- Enabling GRNI on an existing deployment with open `picked` orders requires a clean cutover check (`PurchaseOrder.objects.filter(stock_posted=True, financial_posted=False)`) so pre-cutover uninvoiced receipts are handled explicitly without double-debiting `1300`.
- **Required Approval:** Written sign-off from the company owner + CPA choosing between **Option A** (opt-in configurable `AccountingSettings.enable_grni_accounting` with account `2150`) vs **Option B** (enforcing coupled receipt+invoice posting in `PurchaseSettings` and disabling standalone `picked` state when GL auto-posting is active).

---

## 10. P0-08 — Notification Reliability, Retention & Push Queue Health

1. **Event-Specific Audit Deduplication (`notifications/hooks.py:162-227`):**
   - Replaced the two-event allowlist (`VISIT_PLAN_APPROVED`, `VISIT_PLAN_DISAPPROVED`) with universal `:log{log_entry.pk}` scoping:
     `dedupe_key = f"audit:{action_type}:{log_entry.record_id or log_entry.pk}:log{log_entry.pk}"`
   - Updated secondary `so_pending:{target_obj.pk}:log{log_entry.pk}` and `po_pending:{target_obj.pk}:log{log_entry.pk}` keys similarly.
   - Result: Repeat edits/approvals/updates on the same record create distinct notifications, while duplicate replays of the exact same `SecurityAuditLog` remain idempotent.
2. **Safe Terminal `PushDeliveryAttempt` Pruning (`notifications/services.py`, `notifications/management/commands/prune_old_notifications.py`):**
   - Added `NotificationService.TERMINAL_PUSH_ATTEMPT_STATUSES = ('sent', 'failed_permanent', 'invalid_token', 'dead_letter', 'skipped')`.
   - Added `prune_old_push_attempts(days=90, dry_run=False)` strictly filtering `status__in=TERMINAL_PUSH_ATTEMPT_STATUSES, locked_at__isnull=True, created_at__lt=cutoff` — guaranteed never to delete `pending`, `retrying`, transient `failed`, or locked rows.
   - Kept `prune_old_notifications(days=90)` returning `int` for 100% backward compatibility and added `prune_retention_data(days=90, push_days=None, dry_run=False)` used by `python manage.py prune_old_notifications [--days N] [--push-days M] [--dry-run]`.
3. **Lightweight Push Queue Health Monitoring (`notifications/services.py`, `master_data/management/commands/db_deploy_check.py`):**
   - Added `NotificationService.get_push_queue_health(stale_minutes=15)` returning aggregate counts only (`fcm_configured`, `pending_count`, `retrying_count`, `stale_pending_count`, `stale_locked_count`, `dead_letter_24h`, `oldest_pending_age_minutes`, `is_healthy`, `warnings`) — zero device tokens, zero credentials, zero payload snippets.
   - Wired read-only into `db_deploy_check`: skips silently (`SKIPPED (FCM unconfigured)`) with zero false warnings when FCM is disabled; surfaces clear warnings when FCM is configured and pending/locked items stall past 15 minutes.

---

## 11. P0-09 Part A — MySQL-Safe Partial Unique Constraint Replacements

MySQL 8.0 ignores Django's `UniqueConstraint(..., condition=...)` (previously silenced via `models.W036`). All 3 partial unique constraints in the repository were replaced with **unconditional nullable unique sentinel columns** enforced natively by MySQL 8.0, MariaDB 10.6+, SQLite, and PostgreSQL (multiple `NULL`s permitted; duplicate non-NULL values strictly rejected by DB `IntegrityError`):

| Model | Removed Partial Constraint | New MySQL-Safe Sentinel & Constraint | Maintenance & Locking |
|---|---|---|---|
| `activities.Visit` | `unique_open_visit_per_owner` (`condition=Q(status='started', ended_at__isnull=True)`) | `active_open_owner_id` (`BigIntegerField(null=True, unique=True, db_index=True)`) | Auto-computed in `Visit.save()` (including partial `update_fields` touching `status`/`ended_at`/`owner`) + `User.select_for_update()` |
| `activities.VisitTemplateQuestion` | `unique_template_question_system_key` (`condition=~Q(system_key='')`) | `active_system_key` (`CharField(max_length=50, null=True)`) + `UniqueConstraint(fields=['template', 'active_system_key'], name='uniq_tpl_active_sys_key')` | Auto-computed in `save()` (including partial `update_fields` touching `system_key`) + `VisitTemplate.select_for_update()` inside `template_question_add`/`edit` |
| `activities.VisitPlanEditRequest` | `unique_pending_edit_req_per_plan` (`condition=Q(status='pending')`) | `pending_plan_id` (`BigIntegerField(null=True, unique=True, db_index=True)`) | Auto-computed in `save()` (including partial `update_fields` touching `status`/`plan`) + `pending_plan_id=None` in `plan_service.py` `.update()` calls |

- Verified via repository-wide grep (`Select-String -Path *\models.py -Pattern "condition="`): **0 remaining partial `UniqueConstraint(condition=...)` definitions** anywhere in the codebase.
- Backfill migration `activities/migrations/0034_stage1c_mysql_concurrency_and_sequences.py` safely runs 3 steps: (1) add nullable non-unique columns, (2) backfill active rows cleanly (keeping newest row if any legacy MySQL duplicates ever existed — zero historical data deleted), (3) apply `unique=True` / `UniqueConstraint` and drop the 3 legacy partial constraints.

---

## 12. P0-09 Part B — Centralized `DocumentSequence` Architecture

### Design (`master_data/models.py`, `master_data/sequence_service.py`, `master_data/admin.py`, `master_data.0021`)
- **Model:** `master_data.DocumentSequence(doc_type, scope_key, prefix, padding, next_number, description, updated_at)` with unconditional `UniqueConstraint(fields=['doc_type', 'scope_key'], name='uniq_doc_seq_type_scope')`.
- **Concurrency Protocol (`DocumentSequenceService._allocate`):**
  1. Acquires row lock via `DocumentSequence.objects.select_for_update().filter(doc_type=..., scope_key=...).first()` inside `transaction.atomic()`.
  2. On first creation, seeds `next_number = max(default_start, existing_max + 1)` inside a nested savepoint (`with transaction.atomic():`) catching `IntegrityError` if two concurrent workers race to insert the initial counter row, then re-acquires `select_for_update()`.
  3. While holding the row lock, checks `existing_max_fn` (so manual/fixture records inserted with explicit higher serials like `serial_num=6489` never collide), increments `next_number`, saves, and returns `(allocated_int, formatted_code)`.
  4. Avoided cross-app migration dependencies (zero circular dependency risk with `master_data.0021`).

### Complete Integrated Models & Preserved Legacy WEA Formats (19 Document Types)

| Model / Service | `doc_type` | `scope_key` | Default Start | Default Prefix / Format |
|---|---|---|---|---|
| `contacts.Contact` | `contact` | `''` | `1001` | integer `serial_num` |
| `activities.Visit` | `visit` | `''` | `1001` | integer `serial_num` |
| `activities.Agreement` | `agreement` | `''` | `223` | integer `serial_num` |
| `sales.CustomerTransaction` | `customer_transaction` | `''` | `20001` | integer `serial` |
| `sales.SalesOrder` | `sales_order` | `''` | `501` | `SO-<serial>` |
| `sales.Collection` | `collection` | `''` | `3001` | integer `serial_num` |
| `sales.SalesReturnOrder` | `sales_return` | `''` | `101` | `SRET-<serial>` |
| `purchases.PurchaseOrder` | `purchase_order` | `''` | `1` | `#<serial>` |
| `purchases.PurchaseReturnOrder` | `purchase_return` | `''` | `1` | `#RO-<serial>` |
| `treasury.Vault` | `vault` | `''` | `1001` | integer `serial_num` |
| `treasury.VendorTransaction` | `vendor_transaction` | `''` | `50001` | integer `serial` |
| `treasury.VendorPayment` | `vendor_payment` | `''` | `10001` | integer `serial_num` |
| `inventory.ProductTransferRequest` | `transfer_request` | `''` | `1` | `TR-REQ-<04d>` |
| `accounting.JournalEntry` | `journal_entry` | `'<year>'` | `1` | `JE-<year>-<05d>` |
| `accounting.ExpenseVoucher` | `accounting_expensevoucher` | `'<year>'` | `1` | `EXP-<year>-<04d>` |
| `accounting.RevenueVoucher` | `accounting_revenuevoucher` | `'<year>'` | `1` | `REV-<year>-<04d>` |
| `accounting.VendorBill` | `accounting_vendorbill` | `'<year>'` | `1` | `VB-<year>-<04d>` |
| `hr.EmployeeAdvance` | `hr_employeeadvance` | `'<year>'` | `1` | `ADV-<year>-<04d>` |
| `hr.EndOfServiceSettlement` | `hr_endofservicesettlement` | `'<year>'` | `1` | `EOS-<year>-<04d>` |

---

## 13. Complete File Change Inventory (Stage 1C Only)

### Modified Files (16)
- `AGENTS.md`
- `accounting/management/commands/accounting_init_opening_balances.py`
- `accounting/posting_service.py`
- `accounting/services.py`
- `activities/models.py`
- `activities/plan_service.py`
- `activities/views.py`
- `contacts/models.py`
- `hr/payroll_service.py`
- `inventory/models.py`
- `master_data/admin.py`
- `master_data/management/commands/db_deploy_check.py`
- `master_data/models.py`
- `notifications/hooks.py`
- `notifications/management/commands/prune_old_notifications.py`
- `notifications/services.py`
- `purchases/models.py`
- `purchases/services.py`
- `purchases/views.py`
- `sales/models.py`
- `sales/services.py`
- `treasury/models.py`
- `treasury/services.py`

### New Files (5)
- `master_data/sequence_service.py`
- `master_data/migrations/0021_stage1c_mysql_concurrency_and_sequences.py`
- `activities/migrations/0034_stage1c_mysql_concurrency_and_sequences.py`
- `master_data/tests_stage_1c.py` (`17` new regression & concurrency tests)
- `docs/productization-audit/PHASE_2_STAGE_1C_IMPLEMENTATION_REPORT.md`

---

## 14. Migrations & Deployment Upgrade Compatibility

- **`master_data.0021_stage1c_mysql_concurrency_and_sequences`:** Purely additive (`CreateModel DocumentSequence` + `UniqueConstraint`). Zero destructive DDL; reversible via standard `migrate master_data 0020`.
- **`activities.0034_stage1c_mysql_concurrency_and_sequences`:** Additive nullable columns -> idempotent Python backfill (`backfill_mysql_safe_sentinels`) -> unconditional `UNIQUE` indexes -> removes 3 MySQL-ignored partial constraints. Preserves 100% of existing visits, templates, and plan edit requests; reversible via `migrate activities 0033`.
- **Zero Impact on Existing WEA Records:** Existing serial numbers, prefixes, posted journals, customer/vendor balances, and open visits remain 100% intact.

---

## 15. Verification Results (SQLite vs MySQL 8.0 vs MariaDB 10.6+)

### 15.1 Isolated SQLite & System Checks (Executed & Verified)
- `python manage.py check` (SQLite): **PASS** (`0` issues).
- `python manage.py makemigrations --check --dry-run`: **PASS** (`No changes detected`).
- Focused Stage 1C suite (`master_data.tests_stage_1c`): **PASS** (`17/17 OK`, `7.407s`).
- Targeted date-coercion regression check (`7` tests across `activities`, `purchases`, `sales`): **PASS** (`7/7 OK`, `4.301s`).
- Full JavaScript suite (`node --test static/js/tests/*.mjs`): **PASS** (`15/15 OK`).
- Full Django test suite (`python manage.py test --verbosity=1`, isolated in-memory SQLite): **PASS** — **`1,260/1,260 OK`** (`761.721s`, `0` failures, `0` errors).

### 15.2 Isolated MySQL 8.0 & MariaDB 10.6+ Concurrency Verification (Honest Environment Status)
- **MySQL 8.0 Local Check:** Local MySQL 8.0 is running on `127.0.0.1:3306`, while Docker Desktop is not running (`//./pipe/dockerDesktopLinuxEngine` unavailable). Attempting Django's isolated test runner against a separate dummy DB name (`DB_ENGINE=mysql`, `DB_NAME=stage1c_isolated_test_only`, which never touches `wea_local`) failed cleanly with:
  `MySQL (1044): Access denied for user 'wea_local'@'127.0.0.1' to database 'test_stage1c_isolated_test_only'`
  because the local `wea_local` DB user is properly least-privilege restricted to `wea_local` only. In strict compliance with safety rules, `wea_local` was **never** touched or used for testing.
- **MariaDB 10.6+:** Not installed in this workstation environment; not executed.
- **Reproducible Commands for Isolated MySQL 8.0 / MariaDB 10.6+ CI Verification:**
  ```powershell
  # Option 1: Docker MySQL 8.0 ephemeral container (once Docker Desktop is started)
  docker run --rm --name wea-mysql8-test -e MYSQL_ROOT_PASSWORD=testpass -p 3307:3306 -d mysql:8.0 --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci
  $env:DB_ENGINE='mysql'; $env:DB_HOST='127.0.0.1'; $env:DB_PORT='3307'; $env:DB_NAME='wea_stage1c_test'; $env:DB_USER='root'; $env:DB_PASSWORD='testpass'; $env:ALLOW_LOCAL_MEDIA_DEV='1'
  python manage.py test master_data.tests_stage_1c --verbosity=2 --noinput
  docker stop wea-mysql8-test

  # Option 2: Docker MariaDB 10.11 ephemeral container
  docker run --rm --name wea-mariadb-test -e MARIADB_ROOT_PASSWORD=testpass -p 3308:3306 -d mariadb:10.11 --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci
  $env:DB_ENGINE='mysql'; $env:DB_HOST='127.0.0.1'; $env:DB_PORT='3308'; $env:DB_NAME='wea_stage1c_test'; $env:DB_USER='root'; $env:DB_PASSWORD='testpass'; $env:ALLOW_LOCAL_MEDIA_DEV='1'
  python manage.py test master_data.tests_stage_1c --verbosity=2 --noinput
  docker stop wea-mariadb-test
  ```
  Note: `Stage1CConcurrencyTransactionTests` in `master_data/tests_stage_1c.py` automatically detects `connection.vendor != 'sqlite'` and runs true multi-threaded `threading.Barrier` races against MySQL/MariaDB InnoDB row locks (`test_concurrent_vendor_payments_cannot_overallocate_installment` and `test_document_sequence_concurrent_allocation_uniqueness`).

---

## 16. Updated P0 Productization Backlog Status

| Backlog ID | Title | Stage | Status | Notes |
|---|---|---|---|---|
| `P0-01` | Remove WEA-Specific Data & Privacy Risks | Stage 2+ | **PENDING** | Strictly out of scope for Stage 1A–1C |
| `P0-02` | Clean-Slate Production Migration Safety | Stage 1B | **DONE** | Verified on empty DB & populated safety guard |
| `P0-03` | Expense Approval Threshold Security | Stage 1B | **DONE** | Service-layer enforcement + desktop/mobile/admin parity |
| `P0-04` | Contact Deletion & Historical Data Integrity | Stage 1B | **DONE** | `PROTECT` FKs + `delete_contact_safely` + Admin guards |
| `P0-05` | Vault Transaction Reversal Protection | Stage 1B | **DONE** | Explicit manual allowlist |
| `P0-06` | Security Defect Bundle (9 fixes) | Stage 1B | **DONE** | Safe redirects, POST logout, session revocation, scope validation, etc. |
| `P0-07` | Financial & Accounting Integrity | Stage 1C | **DONE (5/5 Technical) / PENDING APPROVAL (2 Policies)** | EOS GL, opening-balance filter, installment locking, backdated ledger dates, PO AJAX transitions complete; Tax-After-Discount & GRNI (`2150`) documented on paper only awaiting owner+CPA sign-off |
| `P0-08` | Notification Reliability & Queue Health | Stage 1C | **DONE** | Per-log audit dedupe, safe terminal push pruning (`--dry-run`), `db_deploy_check` push health |
| `P0-09` | MySQL-Safe Concurrency & Document Sequences | Stage 1C | **DONE (Code + SQLite Verified; MySQL/MariaDB CI Pending)** | All 3 partial unique constraints replaced with sentinel columns; 19 document types on `DocumentSequenceService` |

---

## 17. Known Limitations, Risks & Items Requiring Owner Approval

1. **MySQL 8.0 / MariaDB 10.6+ Live Concurrency Execution Pending:** Code and `TransactionTestCase` multi-threaded stress tests are ready, but live MySQL/MariaDB execution requires either Docker Desktop running or a MySQL user with `CREATE DATABASE` rights on an isolated test schema (not granted to `wea_local`).
2. **Accounting Policy Approval Required Before Any Future Implementation:**
   - **Decision 1 (Tax After Order-Level Discount):** Owner + CPA sign-off required before adding `apply_tax_after_order_discount` settings/snapshots.
   - **Decision 2 (GRNI / Account `2150`):** Owner + CPA sign-off required between Option A (opt-in `2150` GRNI clearing account) vs Option B (coupled receipt + invoice policy).
3. **`config/settings.py` `SILENCED_SYSTEM_CHECKS`:** `'models.W036'` is no longer triggered anywhere in the project (all 3 partial unique constraints removed), though left untouched in `config/settings.py` to avoid modifying deployment settings during Stage 1C; it can be removed in Stage 2 settings cleanup.
4. **Pending Stage 2+ Work (Not Started):** `P0-01` (WEA data separation) and all `P1`–`P3` commercial productization items remain untouched per stage boundaries.

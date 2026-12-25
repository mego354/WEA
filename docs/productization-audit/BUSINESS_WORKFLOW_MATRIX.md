# Business Workflow Matrix — End-to-End Cross-Module Lifecycle Map

> **Companion to:** [`PRODUCTIZATION_AUDIT_REPORT.md`](PRODUCTIZATION_AUDIT_REPORT.md)
> **Purpose:** Evidence-based map of every real business workflow in the application — tracing entry points, permissions, DB writes, stock/balance/vault/GL effects, notifications, cancellation/reversal behavior, failure scenarios, and verified inconsistencies.

---

## 1. Master Cross-Module Synchronization Matrix

| Workflow | Entry Route / Service | Stock (`InventoryStock` / `InventoryLot`) | Customer / Vendor Subledger | Treasury (`Vault` / `VaultTransaction`) | General Ledger (`JournalEntry`, if `auto_post=True` & `>= cutover`) | Audit & Notifications | Reversal / Cancel Integrity |
|---|---|---|---|---|---|---|---|
| **1. Contact Create / Edit / Delete** | `contacts/views.py` | None | Auto-creates empty `CustomerAccount` / `VendorAccount` on `save()` | None | None | `SecurityAuditLog`, `ContactActivity`, `contacts.*` | **BROKEN ON DELETE:** `Visit`/`Agreement`/`PlannedVisitItem` CASCADE-deleted silently! |
| **2. Unplanned Visit (Create + Start)** | `POST /visits/create/` -> `create_and_start_unplanned_visit` | None | None | None | None | `SecurityAuditLog`, `ApprovalAuditLog`, `activities.visit_*` | Delete allowed at any stage (`activities:visits/delete`); cleans unshared media. **MySQL drops partial open-visit unique constraint.** |
| **3. Bulk Visit Plan -> Edit -> Copy -> Execute** | `/planned-visits/*` -> `plan_service.py` | None | None | None | None | 1 `plan_submitted` notif (per-visit suppressed); `SecurityAuditLog` | `delete_visit_plan` atomic all-or-nothing (blocks if any started/finished). Open redirects on 8 plan views. |
| **4. Visit End (Checkout + GPS + Outcome)** | `POST /visits/<pk>/end/` -> `end_visit` | None | None | None | None | `ApprovalAuditLog` (bug: double log + invalid `'bypass'`), `visit_gps_bypass_end` | Re-editing approved visit by rep resets `approval_status='pending'` (`waiting_for_reapproval=True`). |
| **5. Sales Order Create / Approve / Deliver / Invoice** | `/sales/create/` -> `SalesOrderService` | Reserves on `preparing`; deducts `qty_on_hand` via outward `InventoryMemo`. **NEVER deducts `InventoryLot`!** | Posts debit `CustomerTransaction(reason='sales')`, updates `current_balance` & overdue metrics. *(Bug: uses `today`, not `order_date`)* | None | `DR 5100 COGS / CR 1300 Inv` + `DR 1200 AR / CR 4100 Rev + CR 2220 Tax` | `SecurityAuditLog`, `ApprovalAuditLog`, `sales.order_*` | All-status net-delta edit works! Cancel/Delete reverses stock, subledger (physical delete on order delete!), and GL. |
| **6. Sales Return (Linked / Standalone)** | `/sales/returns/create/` -> `SalesReturnOrderService` | `resalable` -> inward `InventoryMemo` + `InventoryLot`; `damaged` -> no restock | Credit `CustomerTransaction(reason='sales_return')`, syncs overdue | None | `DR 4110 Ret + DR 2220 Tax / CR 1200 AR`; `DR 1300 (resalable) + DR 5300 (damaged) / CR 5100 COGS` | `SecurityAuditLog`, `sales.return_*` | Net-delta edit & delete supported; `SALES_RETURN_UPDATED` missing from `AUDIT_ACTION_MAP`. |
| **7. Customer Collection (Create / Edit / Delete)** | `/sales/collections/*` -> `CollectionService` | None | Credit `CustomerTransaction(reason='collection')`, updates balance & overdue | Inflow `VaultTransaction`, increments `Vault.current_balance` | `DR Vault GL (1110/1120/1130) / CR 1200 AR` | `SecurityAuditLog`, `sales.collection_*` | **Immutable reversal on delete** (`is_reversed=True`); edit posts delta/cross-vault JE. *(Gap: `collection_adjustment` not blocked in manual vault tx reversal!)* |
| **8. Customer / Vendor Non-Cash Settlement** | `CustomerAccountService.record_settlement` / `TreasuryService.record_vendor_settlement` | None | `CustomerTransaction`/`VendorTransaction(reason='settlement')`, syncs overdue | **Zero vault impact** | `DR/CR 6800 Settlement Exp` vs `1200 AR` / `2100 AP` | `SecurityAuditLog` (missing from `AUDIT_ACTION_MAP`) | Atomic audited reversal (`reverse_*_settlement`) + GL reversal. |
| **9. Purchase Order Create / Stock / Invoice** | `/purchases/create/` -> `PurchaseOrderService` | Inward `InventoryMemo`, IAS 2 landed-cost WAC blend, `InventoryLot` upsert | Credit `VendorTransaction(reason='purchase')` + `VendorInstallment` | None | On **invoice only**: `DR 1300 Inv + DR 2220 Tax / CR 2100 AP` *(Gap: NO GRNI JE on `picked` before invoice!)* | `SecurityAuditLog`, `ApprovalAuditLog`, `purchases.order_*` | All-status net-delta edit works; `undo_invoice`, `cancel_order`, `delete_order` reverse stock/AP/GL. *(Bug: AJAX status endpoint broken!)* |
| **10. Purchase Return (Linked / Standalone)** | `/purchases/returns/create/` -> `PurchaseReturnOrderService` | Outward `InventoryMemo` (+ lot deduct if batch given) | Debit `VendorTransaction(reason='purchase_returns')`, syncs overdue | None | `DR 2100 AP / CR 1300 Inv (WAC) + CR 2220 Tax ± 5300 variance` | `SecurityAuditLog`, `purchases.return_*` | Net-delta edit & delete supported; `resubmit_return_order` unwired in view. |
| **11. Vendor Payment (Create / Edit / Reverse)** | `/treasury/payments/*` -> `TreasuryService` | None | Debit `VendorTransaction(reason='purchase_payments')` + `Settlement` -> `VendorInstallment` | Outflow `VaultTransaction` (overdraft requires explicit-role-only perm) | `DR 2100 AP / CR Vault GL` | `SecurityAuditLog`, `treasury.vendor_payment_*` | Immutable reversal; full edit reallocates installments & posts GL delta. *(Gap: `record_vendor_payment` omits `select_for_update()` on installments; edit vault tx unblocked from manual reversal!)* |
| **12. Manual Inventory Memo (Inward / Outward)** | `/inventory/memos/*` -> `InventoryMemoService` | Adjusts `qty_on_hand`, WAC (inward>0), `InventoryLot` | None | None | Inward `DR 1300 / CR 5300`; Outward `DR 5300 / CR 1300` | `SecurityAuditLog` (dead `notify_memo_*` calls swallowed; fires via audit hook) | Net-delta edit, reverse, delete strictly restricted to standalone manual memos (6 parent links blocked). |
| **13. Inter-Warehouse Stock Transfer** | `/inventory/transfers/create/` -> `ProductTransferService` | Atomic immediate execution: paired Outward + Inward memos carrying source WAC | None | None | None (single `1300` control account) | `SecurityAuditLog` (`UPDATED`/`CANCELLED` missing from `AUDIT_ACTION_MAP`) | Net-delta edit & destination-stock-validated reversal (`cancel_request`). |
| **14. Vault Deposit / Withdrawal / Transfer / Zero-Settle** | `/treasury/*` -> `TreasuryService` | None | None | `VaultTransaction` + `Vault.current_balance` | Manual: `Vault GL <-> 3400 Drawings`; Opening: `3300`; Transfer: `Dst <-> Src`; Zero-settle: `Vault <-> 6800` | `SecurityAuditLog`, `treasury.*` | Deposit/withdraw/zero-settle reversible; **transfers cannot be reversed**; backdated deposit/withdraw has no `VaultTransaction.transaction_date`. |
| **15. Operating Expense (`ExpenseVoucher`)** | `/finance/expenses/*` -> `ExpenseService` | None | Optional `supplier`/`customer` tag only (no subledger posting since `'accrued'` disabled) | Outflow `VaultTransaction` (overdraft gated by explicit-role-only perm) | **ALWAYS posts** `DR expense_type.gl_account / CR Vault GL` (even when `auto_post=False`!) | `SecurityAuditLog`, `accounting.expense_*` | **CRITICAL BUG:** `expense_edit` bypasses `require_expense_approval_above`! Reversal + delete-reversed work; `expense_voucher_edit` vault tx unblocked from manual treasury reversal! |
| **16. HR Attendance, Auto-Absence & Auto-Penalties** | `/hr/attendance/*`, `hr_detect_absences`, `PenaltyEvaluationService` | None | None | None | None (until payroll approval) | `SecurityAuditLog`, `hr.attendance_*`, `hr.auto_penalty_generated` | Manual correction/deletion voids unapplied auto-penalties and auto-syncs draft `PayrollRun`. *(Bug: `detect_absences` checks wrong field `leaving_date`.)* |
| **17. HR Leave Request -> Approval -> Payroll** | `/hr/leaves/*` -> `LeaveService` | None | None | None | None (unpaid leave deducts in payroll) | `LeaveApprovalLog`, `LeaveBalanceLedger`, `hr.leave_*` | Blocks overlap with finalized `PayrollRun`; syncs `AttendanceRecord(status='on_leave')` & draft payroll; reversible via cancel. |
| **18. HR Employee Advance (Disburse / Repay / Edit / Delete)** | `/hr/advances/*` -> `EmployeeAdvanceService` | None | None (`EmployeeAdvance` + `EmployeeAdvanceInstallment`) | `vault_disbursement`: Outflow on disburse, Inflow on cash repayment (`payroll_only`: none) | `DR 1400 Advances / CR Vault GL` (inverse on cash repayment) | `SecurityAuditLog`, `hr.advance_*` | Full guarded edit/reverse/delete (blocks if linked to finalized payroll or EOS). *(Bug: opening-balance CLI includes `payroll_only` advances -> variance!)* |
| **19. HR Payroll Run (Generate -> Approve -> Disburse -> Delete)** | `/hr/payroll/*` -> `PayrollService` | None | None | On **Approve**: offsets Rep Custody Vault (`Col L`). On **Disburse**: Outflow `VaultTransaction` | **Approve**: `DR 6100 / CR 6200, 2210, 1130, 1400, 2200`. **Disburse**: `DR 2200 / CR Vault GL` | `SecurityAuditLog`, `hr.payroll_*` | Atomic reversal & full guarded deletion across all 6 statuses. *(Gap: zero automated income tax/statutory social insurance; `'submitted'` unwired.)* |
| **20. HR End-of-Service Settlement** | `EndOfServiceService` (Backend-Only!) | None | None | Optional Outflow `VaultTransaction` | `DR 6100 / CR 1400, 1130, Vault or 2200` | `SecurityAuditLog` | **CRITICAL BUG:** Unbalanced GL JE crashes when `payroll_only` advance is recovered! Zero UI & no reversal method. |

---

## 2. Detailed Lifecycle Narratives & Failure Scenarios (Top 6 Core Workflows)

### Workflow A — Order-to-Cash (CRM -> Visit -> Sales Order -> Delivery/Invoice -> Collection -> Accounting -> Reports)
1. **Starting Point**: Customer created in `/contacts/create/` (`status='customer'` required for unplanned visits & new Sales Orders; `lead` allowed for Planned Visits).
2. **Responsible User & Permissions**: Field Rep (`contacts:contacts/view`, `activities:visits/create`, `sales:orders/create`, `sales:collections/create`); Manager (`*:approve` within `AREA` scope); Accountant (`sales:customers/accounting`, `accounting:dashboard/view`).
3. **Database & Balance Flow**:
   - Visit recorded (`activities.Visit`) with immutable `ContactAddress` GPS snapshot and Q&A outcome (`outcome_eligibility='counted'`).
   - `SalesOrderService.create_order` validates `status='customer'`, locks `(warehouse, product)` stock, calculates line/order totals. If creator holds `sales:orders/approve` or `require_manager_approval=False`, auto-approves directly to `invoiced` -> posts outward `InventoryMemo` (`qty_on_hand -= qty`, records WAC on `InventoryMemoItem.unit_cost`) + debit `CustomerTransaction` + GL `so:cogs` (`DR 5100 / CR 1300`) + GL `so:fin` (`DR 1200 / CR 4100, 2220`).
   - `CollectionService.record_collection` validates order remaining cap under `select_for_update()`, credits `CustomerAccount` & `CustomerTransaction`, adds inflow `VaultTransaction`, posts GL (`DR Vault GL / CR 1200`).
4. **Failure Scenarios & Gaps**:
   - **No Credit Limit Check**: Orders exceed `CustomerAccount.credit_limit` silently.
   - **No Batch/Expiry Deduction**: Pharma/FMCG lot quantities go stale because `SalesOrderItem` has no lot field.
   - **Tax Base Mismatch**: Order-level `custom_discount_amount` does not reduce line `tax_amount`.
   - **Date Drift**: Backdated Sales Orders stamp `CustomerTransaction.transaction_date = today` while GL posts on `order.order_date`.
   - **Report Total Mismatch**: Performance Overview & `financial_per_rep_statistics` include `pending` Sales Orders while `sales_and_returns` counts only `delivered`/`invoiced`.

### Workflow B — Procure-to-Pay (Supplier -> Purchase Order -> Receive -> Invoice -> Vendor Payment -> Accounting)
1. **Starting Point**: Supplier (`is_supplier=True, status='customer'`) selected in `/purchases/create/`.
2. **Database & Balance Flow**:
   - `PurchaseOrderService.create_order` checks `VendorAccount.credit_limit`, auto-approves to `settled` if authorized -> inward `InventoryMemo` + IAS 2 landed-cost WAC blend + `InventoryLot` upsert + credit `VendorTransaction` + `VendorInstallment` + GL (`DR 1300, DR 2220 / CR 2100`).
   - `TreasuryService.record_vendor_payment` caps order-linked amount at remaining PO balance, checks vault balance (overdraft requires `has_explicit_role_permission('treasury:payments/allow_vault_balance_exceeding')`), allocates `Settlement` -> `VendorInstallment`, posts `VaultTransaction` outflow + GL (`DR 2100 / CR Vault GL`).
3. **Failure Scenarios & Gaps**:
   - **GRNI Gap**: If PO stops at `picked` (received before invoiced), `InventoryStock` increases but GL `1300` is NOT posted -> immediate subledger vs GL variance.
   - **Broken AJAX Status Transition**: `purchase_order_update_status_ajax` (`purchases/views.py:828`) crashes on `pending -> picked`/`settled`.
   - **Installment Concurrency Race**: `record_vendor_payment` does not lock `VendorInstallment` rows with `select_for_update()`.
   - **Cheque Clearing**: `payment_method='cheque'` deducts bank vault immediately without PDC/clearing workflow.

### Workflow C — Field Force Planning & Visit Execution (Plan -> Approval -> Controlled Edit / Copy -> GPS Start/End -> Analytics)
1. **Starting Point**: Rep builds daily plan in `/planned-visits/` (optionally filtered by `unvisited_period`), submits `VisitPlan` (emits 1 `plan_submitted` notification).
2. **State Machine**: `VisitPlan` (`pending` -> `approved`/`disapproved`); post-creation edits for non-approvers require `VisitPlanEditRequest` (`edit_requested` -> `editing`, blocking visit start) -> `Finish Editing` -> re-approval.
3. **Visit Execution**: Start checks `LocationSettings` radius against immutable `ContactAddress` snapshot; 3 independent bypass permissions (`bypass_gps_start_unplanned`, `bypass_gps_start_planned`, `bypass_gps_end`) + leadership alerts; duplicate check against finished non-disapproved visits in backward `[D-(N-1), D]` window; outcome evaluated into `counted`/`unsuccessful`/`unknown`.
4. **Failure Scenarios & Gaps**:
   - **MySQL Partial Index Gap**: `unique_open_visit_per_owner` is ignored by MySQL; bulk/update paths can violate single-open-visit invariant.
   - **Started Visit Mutation**: `visit_edit` POST (`activities/views.py:3578`) allows editing `'started'` visits.
   - **Open Redirects**: 8 plan endpoints redirect to unvalidated `next`/`HTTP_REFERER`.
   - **Cairo Midnight Shift**: `timezone.now().date()` in `agenda_view`, `visit_create`, `visit_edit` shifts "today" by 1 day between 00:00 and 02:00/03:00 Cairo time.

### Workflow D — Hire-to-Pay (Employee -> Schedule/Branch -> GPS Attendance/Leaves/Advances/Targets -> Payroll -> Disbursement -> GL)
1. **Starting Point**: Employee created in `/hr/employees/create/` (optionally linked 1:1 to `accounts.User`), assigned `CompanyBranch`, `WorkSchedule`, and `RoleSalaryDefault`.
2. **Monthly Operational Feed**:
   - Daily GPS check-in/out (supports overnight shifts) + GPS exception requests + external cron `hr_detect_absences` & `finalize_meeting_attendance` -> `PenaltyEvaluationService` auto-generates `EmployeeAdjustment(penalty)` with `source_event_key` idempotency.
   - Leaves (`LeaveService`) enforce 17 configurable rules, deduct `LeaveBalance`, sync `AttendanceRecord(status='on_leave')`, lock against finalized payroll.
   - Sales Targets (`TargetIncentiveService`) aggregate `sales.SalesOrder` minus returns -> `EmployeeIncentiveAward`.
   - Advances (`EmployeeAdvanceService`) disburse from Vault (`DR 1400 / CR Vault`) or mark `payroll_only`.
3. **Payroll Run (`PayrollService`)**:
   - `generate_payroll_run` resolves custom `WorkingPeriodService` bounds, computes historical salary, fixed + adjustment allowances (Column E), rewards (G), incentives (H), penalties (K), rep custody vault offset (L), advances (M), insurance (N), mobile recovery (O), net pay (Q).
   - `approve_payroll_run` validates open `FiscalPeriod`, offsets rep custody vaults, marks installments/adjustments/awards applied, posts GL `DR 6100 / CR 6200, 2210, 1130, 1400, 2200`.
   - `disburse_entry` / `bulk_disburse` posts Vault outflow + GL `DR 2200 / CR Vault GL`.
4. **Failure Scenarios & Gaps**:
   - **No Statutory Tax / Social Insurance**: Companies must compute Egyptian payroll tax & social insurance externally and type manually.
   - **External Cron Fragility**: Meetings never auto-close/penalize and absences never auto-detect unless OS cron jobs are configured and monitored.
   - **N+1 Payroll Generation**: ~9–12 queries per employee inside `select_for_update()` lock.
   - **Broken EOS Settlement**: Unexposed in UI + crashes GL when `payroll_only` advance exists.

### Workflow E — Operating Expenses & Financial Reporting (`ExpenseVoucher` -> Vault -> GL -> Dashboard)
1. **Starting Point**: User creates `ExpenseVoucher(payment_mode='paid_vault')` in `/finance/expenses/create/`.
2. **Balance & GL Flow**: If `amount > require_expense_approval_above` and user lacks `accounting:expenses/approve`, saves `pending_approval`; otherwise auto-posts Vault outflow + GL `DR expense_type.gl_account / CR Vault GL` (always posts GL regardless of `auto_post_operational_entries`).
3. **Failure Scenarios & Gaps**:
   - **CRITICAL Approval Bypass**: User with `expenses/create` only creates a 1 EGP auto-posted voucher, then edits it to 50,000 EGP via `/finance/expenses/<pk>/edit/` without triggering approval!
   - **Retired Financial Statements**: Accountants cannot view Trial Balance, P&L, Balance Sheet, Cash Flow, Account Ledger, or Subledger Reconciliation in the web UI (`/finance/statements/` 302-redirects to `/finance/dashboard/`).
   - **Inaccessible Manual JEs**: Zero UI + immutable Django Admin means no adjustments, depreciation, opening equity, or audit reclassifications can be posted without Python shell.

### Workflow F — Multi-Module Audit & Notification Delivery (`SecurityAuditLog` -> `signals.py` -> `NotificationService` -> `InApp` + `FCM Push`)
1. **Flow**: Services write `SecurityAuditLog` -> `post_save` signal invokes `notifications/hooks.py::dispatch_from_audit_log` -> `NotificationService.emit` defers via `transaction.on_commit()` -> 4-layer DataScope recipient resolution -> `InAppDatabaseChannel` + `ExternalPushChannelAdapter` (`PushDeliveryAttempt`).
2. **Failure Scenarios & Gaps**:
   - **90-Day Repeat-Action Silence**: `dedupe_key = f"audit:{action_type}:{record_id}"` silently drops the 2nd+ edit/approval/toggle on any record for 90 days!
   - **Silent Push Queue Stall**: In production `PUSH_SYNC_FAST_PATH_MAX_DEVICES=0`; if external `process_push_queue` cron stops, zero push notifications are delivered with no alert.
   - **Unbounded Queue Table**: `PushDeliveryAttempt` is never pruned by `prune_old_notifications`.


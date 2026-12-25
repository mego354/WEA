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

# Demo Environment Preparation & Data Privacy Specification (Phase 3 Blueprint)

> **Companion to:** [`PRODUCTIZATION_AUDIT_REPORT.md`](PRODUCTIZATION_AUDIT_REPORT.md) (§22 & §23)
> **Phase Rule:** This document is a **Phase 1 planning specification only**. No production/local database records, files, or media were modified during Phase 1. Phase 3 implementation agents must follow this blueprint strictly on a **completely isolated database, media bucket, and environment**.

---

## 1. Golden Privacy Principle: Build Fresh, NEVER "Rename-in-Place"

> [!CAUTION]
> **Do NOT clone WEA's production or local `db.sqlite3` database and attempt to find-and-replace names!**
> Real company, customer, employee, and financial data is deeply embedded across **35+ tables** including JSON snapshots (`SecurityAuditLog.previous_values/new_values`, `ApprovalAuditLog.changes`, `Notification.title/body/metadata`, `PushDeliveryAttempt.payload_snapshot`, `Visit.questionnaire_answers`, `Visit.contact_address_text`), historical GPS tracks, uploaded PDFs/JPGs (`ERPAttachment`, `EmployeeDocument`, `Visit.photo`, `PurchaseOrderAttachment`, `ContactAttachment`), Django `LogEntry`, and logs. Renaming primary records leaves massive residual PII leakage in audit logs, notifications, timelines, and file attachments.

**Mandatory Phase 3 Strategy:** Provision a **100% clean, empty database + empty local/R2 media folder** and run a deterministic, idempotent **`seed_demo_company`** management command that creates a rich, realistic, 100% fictional company dataset from scratch!

---

## 2. Complete Sensitive Data Surface Classification (Zero Real Values Listed)

Every table, media prefix, and filesystem artifact below MUST be excluded from any demo environment, screenshot, video, or source export:

### 2.1 High-Sensitivity Database Surfaces (Must Be 100% Fictional in Demo)

| Category | Models / Tables | Sensitive Fields / Residual Leakage Vectors |
|---|---|---|
| **Company Identity & Infra** | `master_data.CompanyProfile`, `DataSyncConfig`, `R2StorageConfig` | Legal name, logo (`branding/`), commercial registry, tax ID, phones, address, email, Google Sheets/service-account URLs, R2 bucket config. *(Also scrub hardcoded model defaults in `master_data/models.py:48-54` & print template fallbacks before taking screenshots!)* |
| **Authentication & Devices** | `accounts.User`, `django_session`, `notifications.NotificationDevice`, `PushDeliveryAttempt` | Usernames, emails, phones, password hashes, avatars, active sessions, **live FCM device tokens** (CRITICAL: demo must NEVER contain real FCM tokens or real Firebase credentials so zero push notifications can ever reach real staff phones!). |
| **HR & Employee PII** | `hr.Employee`, `EmployeeDocument`, `EmployeeSalaryHistory`, `RoleSalaryDefault`, `PayrollRun`, `PayrollEntry`, `PayrollDisbursement`, `EndOfServiceSettlement`, `EmployeeAdvance`, `EmployeeAdvanceInstallment`, `EmployeeAdjustment`, `EmployeeIncentiveAward`, `AttendanceRecord`, `AttendanceCorrectionLog`, `AttendanceExceptionRequest`, `LeaveRequest`, `LeaveApprovalLog`, `Meeting`, `MeetingAttendance`, `CompanyBranch` | Full names, 14-digit national IDs, mobiles, birthdates, addresses, photos, scanned IDs/contracts, bank/InstaPay references, actual salaries/advances/payslips, real employee GPS check-in coordinates, real branch coordinates, leave medical attachments. |
| **CRM Customers & Suppliers** | `contacts.Contact`, `ContactAddress`, `ContactComment`, `ContactAttachment`, `ContactTodo`, `ContactActivity`, `ContactCommunicationMethod` | Real customer/doctor/pharmacy/supplier names, mobiles, emails, tax cards, commercial registries, street addresses, GPS pins, comments, uploaded PDFs/invoices, credit limits, free-text notes. |
| **Commercial & Financial Ledgers** | `sales.*`, `purchases.*`, `treasury.*`, `accounting.*`, `catalog.Product`, `inventory.*` | Real customer AR balances/overdue debts, vendor AP payables, invoice amounts/discounts, vault bank names/account numbers/IBANs/cash balances, GL journal entries, operating expense descriptions, real product costs/retail prices/stock valuations/lot numbers, uploaded order attachments. |
| **Field Operations & Reports** | `activities.Visit`, `VisitPlan`, `VisitPlanEditRequest`, `PlannedVisitItem`, `VisitSampleItem`, `VisitExpense`, `Agreement`, `AgendaTodo`, `reports.{SalesTarget,CustomerCall,CoachingEvaluation}` | Real GPS tracks, address snapshots, Q&A answers, agreement values/notes, coaching notes, visit evidence photos (`visits/evidence/`). |
| **Hidden Leakage Tables (Audit & Comms)** | `accounts.SecurityAuditLog`, `activities.ApprovalAuditLog`, `notifications.Notification`, `master_data.ERPAttachment`, `PendingStorageDeletion`, `ClassificationMigrationBackup`, `django_admin_log` | JSON snapshots (`previous_values`, `new_values`, `changes`, `metadata`), IP addresses, notification titles/bodies mentioning customer/employee names & EGP amounts, generic attachments across all 9 models. |

### 2.2 Filesystem & Git Artifacts Strictly Excluded from Demo Builds
- `db.sqlite3` (local DB), `backups/db/*`, `logs/django.log`, `.env`, `secrets/*.json`
- `__حسابات WEA 2027_.xlsx` and all 86 currently Git-tracked files under `media/`
- `media/` folders: `avatars/`, `branding/`, `attachments/`, `contacts/attachments/`, `products/thumbnails/`, `purchase_orders/attachments/`, `visits/evidence/`, `hr/photos/`, `hr/documents/`, `hr/documents/leaves/`, `media/tmp_imports/`.

---

## 3. Demo Environment Architecture & Fictional Persona Specification

### 3.1 Technical Isolation Requirements
1. **Separate Database:** Dedicated `erp_demo` MySQL database (or isolated SQLite for local demo recording) initialized via `migrate` on the productized codebase (after P0-01 & P1-01 white-labeling).
2. **Separate Media Storage:** Dedicated local/R2 demo folder (`demo_media/`) with vector/generated placeholder logo, synthetic product illustrations, and clean PDF/image sample attachments.
3. **External Integrations Disabled:**
   - `FIREBASE_SERVICE_ACCOUNT_PATH=""` and `FIREBASE_SERVICE_ACCOUNT_JSON=""` (zero outbound FCM push risk).
   - `EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'` (zero outbound email risk).
   - `DJANGO_ENV=demo` / dedicated demo domain (e.g., `demo.example-erp.com`) with optional nightly auto-reset cron so prospective buyers testing live demos always see fresh data.
4. **Demo Credentials:** Use non-production, clearly labeled demo accounts (e.g., `admin@demo.local`, `manager@demo.local`, `accountant@demo.local`, `rep1@demo.local`) with demo-only passwords shown on a demo helper banner (never reused from production).

### 3.2 Recommended Fictional Company Identity (Two-Mode Option)
Depending on the primary marketing pitch, Phase 3 should support seeding a **General Distribution / Trading & Medical Supplies Demo Company** (broadest appeal in Egypt while showcasing all field-ops capabilities):

- **Company Name (Arabic):** `شركة النخبة للتجارة والتوزيع` *(or Pharma/Medical edition: `ميديكال بلس للتوزيع والمستلزمات الطبية`)*
- **Short Name / Brand Mark:** Clean modern geometric SVG logo (no `W` / `WEA`), primary color configurable (e.g., default Teal `#0d9488` or Royal Navy `#1d4ed8` to demonstrate white-labeling!).
- **Legal Placeholders:** Commercial Registry `سجل تجاري 000000`, Tax ID `000-000-000`, Fictional Phone `01000000000`, Fictional Address `القاهرة الجديدة — التجمع الخامس (بيانات تجريبية)`, Email `info@nokhba-demo.example`.
- **Branches (3):**
  1. `HQ-DEMO`: المقر الرئيسي — القاهرة الجديدة (synthetic public-landmark coordinates, 250m geofence)
  2. `ALEX-01`: فرع الإسكندرية — سموحة
  3. `DELTA-01`: فرع الدلتا — المنصورة
- **Geographic Areas (3 Governorates -> 9 Bricks):** القاهرة (مدينة نصر، المعادي، التجمع الخامس)، الجيزة (الدقي، المهندسين، الشيخ زايد)، الإسكندرية (سموحة، سيدي جابر، محطة الرمل).
- **Org Structure:** 3 Administrations (الإدارة التجارية، الإدارة المالية والمخازن، الموارد البشرية والعمليات), 6 Departments, 8 Job Titles.
- **Demo Users & Employees (12 Fictional Accounts — 4 Roles):**
  - 1 SuperAdmin (المدير العام — أحمد المنصور)
  - 2 Area Managers (مدير مبيعات القاهرة — سارة عبد الرحمن؛ مدير مبيعات الجيزة والدلتا — كريم حسن)
  - 2 Accountants (رئيس الحسابات — طارق محمود؛ محاسب خزينة وموردين — ندى سمير)
  - 5 Field Representatives (each with auto-provisioned Rep Warehouse + Rep Custody Vault)
  - 2 Warehouse / Operations Staff (أمين مخزن رئيسي، أخصائي موارد بشرية)

### 3.3 Realistic Transactional Dataset Volume (Spans Last 90 Days for Rich Charts!)

| Module | Fictional Records to Seed | Purpose in Demo |
|---|---|---|
| **Catalog** | 4 Categories, 20 Products (clean synthetic thumbnails, SKUs `SKU-101..120`, realistic prices & costs) | Demonstrates clean product cards, categories, margins, and order pickers. |
| **Contacts** | 45 Customers (`customer`: 32 incl. 8 Gold VIP, `lead`: 10, `inactive`: 3) + 8 Suppliers, each with 1–2 addresses + synthetic Cairo/Alex GPS coordinates, todos, comments | Populates Contacts table, Kanban, Gold filter, Map pins, Contact 360° Detail & Timeline. |
| **Inventory** | 1 Main Warehouse + 2 Branch Warehouses + 5 Rep Warehouses; realistic stock quantities, WAC costs, 8 manual memos, 6 inter-warehouse transfers, 2 low-stock alerts (`<=5`) | Demonstrates multi-warehouse stock valuation, transfers, and low-stock notifications. |
| **Purchases** | 14 Purchase Orders across 90 days (settled, picked, pending), 2 Purchase Returns, 10 Vendor Payments (including 1 controlled vault overdraft example if desired, and 1 partial payment showing remaining balance) | Demonstrates Procure-to-Pay, per-order remaining balance, supplier statements, and AP aging. |
| **Sales** | 65 Sales Orders across 90 days (`invoiced`, `delivered`, `pending` approval, `rejected`), 5 Sales Returns (resalable & damaged), 42 Collections (order-linked & free, across cash/bank/rep vaults), 2 non-cash settlements | Populates Executive Dashboard KPIs, Sunburst charts, Revenue/Cashflow trends, Customer Accounts & Overdue metrics, PDF invoices. |
| **Treasury** | 1 Central Cash Vault, 2 Bank Vaults, 5 Rep Custody Vaults, 2 Vault Transfers, 4 Deposits/Withdrawals, 1 Zero-Balance Settlement | Demonstrates cash liquidity, rep custody tracking, vault ledger, and deficit `عجز` badge if showcased. |
| **Field Activities** | 2 Visit Templates (General Sales Visit & Medical/Key-Account Visit with 6 rich Q&A questions + outcome question), 18 Visit Plans (approved, pending, editing), 120 Visits over 90 days (95 counted successful, 12 unsuccessful finished, 8 planned today, 3 started/active, 2 GPS-bypassed for audit demo), 8 Agreements | Populates Agenda, Planned Visits Bulk Planner + Unvisited filter, GPS Visit execution, Performance Overview, and Composable Reports! |
| **Accounting** | Clean seeded COA, current fiscal year + open periods, `auto_post_operational_entries=True` with clean opening balance entry, 28 Operating Expenses across 6 active `ExpenseType` categories (2 pending approval, 26 posted) | Populates 8-source Financial Dashboard ECharts (Cashflow bar/line + Expense Category Donut), Monthly Operational Breakdown, GL Statements (once restored in P1-03). |
| **HR & Payroll** | 12 Employees linked to users, 2 Work Schedules (Standard & Shift), 60 days of Attendance Records (present, late, absent, 2 pending GPS exceptions, 1 auto-penalty), 14 Leave Requests (annual/casual/sick/half-day), 4 Advances (3 vault disbursed, 1 payroll-only), 8 Adjustments (`reward`, `allowance`/`بدل`, `penalty`), 2 Meetings (1 completed, 1 today), 2 finalized Payroll Runs + 1 Draft Payroll Run, 2 Sales Target Rules + confirmed Incentive Awards, 3 Company Policies | Populates HR Dashboard, GPS Attendance + Map Preview modal, Leaves calendar/balances, Advances, Payroll Columns D–Q + Payslip print, Targets & Incentives. |
| **Reports & Notifications** | 4 Built-in Reports + 1 Custom Report; 25 realistic in-app Notifications across modules (unread & read) | Demonstrates Reports Hub, PDF/Excel export parity, and Notification Bell + deep links. |

---

## 4. Recommended Product Demonstration Sequence (Screenshots & Videos)

### 4.1 High-Conversion Screenshot Shot List (12 Core Screens)

| # | Screen / Route | Role Logged In | What Viewer Must See | Commercial Value Highlighted | Hide / Verify Before Capture |
|---|---|---|---|---|---|
| 1 | **Executive Home Dashboard** (`/home/`) | General Manager | KPI cards (Sales, Collections, Receivables/Overdue, Visits, Stock), Governorate->Brick & Rep->Area ECharts Sunbursts, clean Arabic RTL chrome with fictional logo | Instant executive visibility across sales, cash, and territory performance | Verify fictional company name/logo, zero `WEA`, zero real balances |
| 2 | **Contact 360° Profile & Unified Timeline** (`/contacts/<pk>/`) | Manager | Gold VIP badge, multi-address GPS card, tabs (Visits, Sales, Purchases, Agreements, Unified Timeline, Todos), live AR balance | Full customer history in one screen — not just a phonebook | Fictional customer name, address, phone, tax card |
| 3 | **Sales Orders List & Create/PDF Invoice** (`/sales/`, `/sales/<pk>/`, PDF) | Sales Manager | Clean order table with per-order remaining balance badges, approval status pills, smart product picker showing warehouse stock, crisp RTL Arabic PDF invoice | Fast error-free invoicing, live stock visibility, professional printable invoices | Verify print template has zero hardcoded WEA legal footer! |
| 4 | **Customer Accounts & Collections** (`/sales/customers/accounts/`, `/sales/collections/`) | Accountant | Live `المديونية الكلية`, `المديونية المتأخرة`, `مستحق هذا الشهر`, order-linked collection cap, vault selection | Eliminates lost receivables and manual Excel debt tracking | Fictional balances only |
| 5 | **Multi-Warehouse Stock & Transfers** (`/inventory/stock/`, `/inventory/transfers/`) | Warehouse Manager | Central + Branch + Rep warehouses, WAC stock valuation, atomic transfer detail with paired outward/inward memos | Real-time inventory control across branches and field vans/reps | Fictional SKUs & costs |
| 6 | **Purchases, Suppliers & Treasury Vaults** (`/purchases/`, `/treasury/vaults/`) | Accountant | Central cash, bank vaults, and rep custody vaults with real-time balances & ledger; PO remaining balance & vendor payment allocation | Complete Procure-to-Pay and cash custody accountability | Fictional bank names / zero real IBANs |
| 7 | **Unified Financial Dashboard** (`/finance/dashboard/`) | General Manager / Accountant | 8-source KPI cards, ECharts Cashflow Bar+Net Line chart, clickable Expense Category Donut, Monthly Operational Breakdown, Operating Expenses list | One financial command center replacing 10 scattered spreadsheets | Verify clean numbers & positive margin |
| 8 | **Field Operations: Agenda & GPS Visit Execution** (`/agenda/`, `/visits/<pk>/`) | Field Rep (Mobile 390px + Desktop!) | Today's visits vs Actual visits, Leaflet map geofence radius check, dynamic Q&A questionnaire, product detailing tags | Proven field-force accountability with anti-spoofing GPS verification | Use synthetic public landmark GPS (no real clinic/home addresses!) |
| 9 | **Bulk Visit Planning & Unvisited Filter** (`/planned-visits/`) | Sales Manager / Rep | Smart filter drawer (`لم يُزر هذا الشهر`), multi-select customer selection, plan approval & controlled edit/copy icons | Eliminates forgotten customers and doubles rep territory coverage | Fictional customer & rep names |
| 10 | **HR: GPS Attendance, Leaves & Org Profile** (`/hr/attendance/`, `/hr/employees/<pk>/`) | HR Manager | Daily attendance KPIs, GPS Location Details Leaflet modal, half-day/annual leave balances, employee document camera uploader | Modern branch & remote-team attendance without expensive biometric hardware | Fictional NID, phone, branch coords |
| 11 | **HR: Automated Payroll Run & Payslip** (`/hr/payroll/<pk>/`, Payslip) | HR / Accountant | Structured payroll sheet combining basic salary, allowances (`بدل`), rewards, sales incentives, auto-penalties, advances, rep custody offset, and bulk vault disbursement | Cuts monthly payroll prep from days to minutes with zero double-entry | Fictional employee names & salaries |
| 12 | **Performance Analytics, Reports Hub & Role Permissions** (`/performance/overview/`, `/reports/`, `/settings/roles/<pk>/edit/`) | General Manager | Per-representative comparison table, PDF/Excel export parity buttons, 4-tier DataScope (`OWN`/`BRICK`/`AREA`/`ALL`) & 269-permission matrix | Enterprise-grade governance, territory isolation, and one-click board reports | Verify no `WEA_*` filenames in downloads |

### 4.2 Recommended Demo Videos (4 Focused 60–120 Second Scenarios)
1. **Video 1 — "نظرة شاملة على النظام" (90s Hero Overview):** Login (white-labeled) -> Executive Dashboard Sunbursts -> Switch to Mobile View -> Notification Bell deep link -> Role & Territory DataScope screen.
2. **Video 2 — "دورة المبيعات والتحصيل والمخازن في دقيقتين" (120s Commercial ERP Flow):** Create Sales Order (auto stock check + discount) -> Auto-approve & inspect Inventory deduction -> Record Collection into Rep Vault -> View Customer Account live balance -> Export Arabic PDF Invoice.
3. **Video 3 — "إدارة المناديب الميدانيين بالـ GPS" (90s Field CRM Differentiator — Mobile-First!):** Bulk Plan using `Unvisited this month` filter -> Open Agenda on mobile -> Start Visit with GPS check -> Fill dynamic Q&A -> End Visit -> View updated Performance Overview & Excel/PDF report.
4. **Video 4 — "الموارد البشرية والمرتبات واللوحة المالية" (120s HR + Finance Flow):** Mobile GPS Attendance check-in -> Approve Leave & Advance -> Generate Monthly Payroll Run (auto-pulling attendance penalties, advances & sales incentives) -> Disburse from Vault -> See live impact on Unified Financial Dashboard ECharts!

### 4.3 Pre-Recording Privacy Verification Checklist (Mandatory Sign-Off in Phase 3)
- [ ] Run automated scan on demo DB verifying 0 matches for WEA company name, real phone patterns, real tax/CR numbers, real emails, and `#6489`.
- [ ] Verify `NotificationDevice.objects.count() == 0` and `FIREBASE_SERVICE_ACCOUNT_PATH == ""`.
- [ ] Verify `SecurityAuditLog`, `ApprovalAuditLog`, and `Notification` contain ONLY synthetic demo descriptions generated during seeding.
- [ ] Download 1 PDF invoice and 1 Excel report from demo environment and visually inspect header, footer, filename, and metadata for zero WEA leakage.
- [ ] Record browser in clean Guest/Incognito profile (no bookmarks bar, no real tabs, no local `localhost:8000` dev warnings — use clean demo hostname).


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


# Arabic Landing Page Product Brief (Phase 4 Stitch AI Input)

> **Companion to:** [`PRODUCTIZATION_AUDIT_REPORT.md`](PRODUCTIZATION_AUDIT_REPORT.md) (§24, §25, §26)
> **Target Audience:** Egyptian SMEs and mid-market companies (10 to 300+ employees) looking for a **one-time purchase, self-owned Arabic ERP/CRM system** — NOT a recurring per-user SaaS subscription.
> **Strictly Verified Truthfulness Rule:** Every capability listed below is verified against the actual codebase (noting clearly where a P1 productization milestone is required prior to commercial launch). **Zero unsupported claims** are included (see §1.4 Do-Not-Claim List).

---

## 1. Product Positioning & Market Strategy (Egyptian Market)

### 1.1 Core Value Proposition
- **Arabic Positioning Statement:**
  > **«نظام ERP و CRM عربي متكامل تمتلكه شركتك بالكامل — دفعة واحدة بدون اشتراكات شهرية متكررة، بقاعدة بيانات مستقلة 100%، ووحدات مرنة تُفصَّل على مقاس نشاطك.»**
- **Key Differentiators vs. Ordinary Egyptian Management Systems:**
  1. **True One-Time Ownership (لا اشتراكات شهرية ولا تسعير لكل مستخدم):** Companies in Egypt are fatigued by USD-pegged monthly per-seat SaaS subscriptions (Odoo Enterprise, Zoho, Salesforce). Independent installation with isolated DB + optional full source code is a massive commercial edge.
  2. **Field-Force GPS & Territory Governance Built In (ميزة تنافسية نادرة):** Most local accounting/inventory programs lack GPS visit tracking, anti-spoofing checks, visit planning, dynamic Q&A templates, and Governorate->Area/Brick 4-tier DataScope isolation (`OWN` / `BRICK` / `AREA` / `ALL`).
  3. **Rep Custody Vaults & Warehouses (عهدة المناديب — مخزن وخزنة لكل مندوب):** Mirrors how Egyptian distribution companies actually operate — field reps carry van stock, collect cash into personal custody vaults, and settle balances directly inside monthly payroll!
  4. **Mobile-First Arabic RTL Experience + Native Push Ready:** Built ground-up in Arabic RTL with responsive mobile screens, camera document capture, and Capacitor Android/iOS FCM push notification readiness.
  5. **Unified 8-Source Financial Dashboard + HR Payroll Connected to Real Operations:** Sales incentives pull automatically from actual invoiced sales minus returns; attendance penalties, advances, and rep custody offsets flow straight into monthly payroll and vaults.

### 1.2 Strongest Target Industries (Ranked by Current Readiness)
1. **Pharmaceutical & Medical Supplies Distributors (شركات توزيع الأدوية والمستلزمات الطبية)** — Highest native fit (medical detailing, specialties, clinics/pharmacies/hospitals, territories/bricks, rep vans/custody). *(Note: Batch/Expiry FEFO on sales must be completed in P1-08 before promising full pharma lot compliance.)*
2. **Wholesale & FMCG Distribution Companies (شركات التجارة بالجملة وتوزيع السلع الاستهلاكية)** — Strongest immediate B2B fit (multi-warehouse, rep vans, credit sales, collections, overdue tracking, visit planning, sales targets).
3. **General Trading & Commercial Distribution (الشركات التجارية والتوزيع — مستحضرات تجميل، قطع غيار، أجهزة ومعدات، مواد بناء بالجملة)** — Full Order-to-Cash, Procure-to-Pay, multi-warehouse transfers, treasury vaults, expenses, and HR.
4. **Field-Sales & B2B Service Companies (شركات الخدمات الميدانية والمبيعات المباشرة للشركات)** — CRM + Visit Planning + Agreements + Invoicing + Collections + HR Attendance & Payroll (without needing Inventory/Purchases).

### 1.3 Core Business Problems Solved
- **ضبط المديونيات المتأخرة:** حساب تلقائي فوري لمديونية كل عميل ومورد، والمتأخرات والمستحق هذا الشهر، ومنع تجاوز تحصيل الفاتورة لقيمتها المتبقية.
- **رقابة المناديب في الميدان:** التأكد من تنفيذ الزيارات فعلياً في موقع العميل (GPS) مع رصد المحاولات المشبوهة، ومعرفة العملاء غير المُزارين هذا الشهر بضغطة زر.
- **منع تلاعب وتضارب العهد والمخازن:** فصل تام للبيانات حسب المحافظة والمنطقة (DataScope)، وسجل تدقيق كامل (Audit Log) لكل تعديل أو عكس قيد مالي، بدون حذف فيزيائي للتحصيلات أو المدفوعات.
- **توحيد الرواتب والعمولات والخصومات:** ربط الحضور بالـ GPS والاجتماعات والإجازات والسلف والجزاءات وأهداف المبيعات تلقائياً بكشف المرتبات الشهري.
- **رؤية مالية واضحة لصاحب الشركة:** لوحة مالية تفاعلية تجمع التحصيلات ومدفوعات الموردين والمصروفات والمرتبات والسلف والمديونيات في شاشة واحدة مع تصدير PDF و Excel بضغطة زر.

### 1.4 STRICT DO-NOT-CLAIM LIST (Unsupported Features — NEVER Put on Landing Page!)
The Stitch AI agent MUST NOT claim or imply any of the following as existing features:
- ❌ التصنيع وخطوط الإنتاج (Manufacturing / BOM / Work Orders) — **does not exist**.
- ❌ نقاط البيع والكاشير السريع للسوبر ماركت (POS / Thermal Receipt / Barcode Scanner Cashier) — **does not exist**.
- ❌ الربط المباشر مع الفاتورة الإلكترونية المصرية (ETA E-Invoicing / E-Receipt) — **not implemented**.
- ❌ تعدد العملات وفروق العملة (Multi-Currency / FX) — **single currency only**.
- ❌ واجهة إنجليزية كاملة (Full English UI / Bilingual Switcher) — **Arabic RTL only today**.
- ❌ حساب ضريبة كسب العمل والتأمينات الاجتماعية تلقائياً حسب الشرائح — **manual deduction column only today**.
- ❌ دورة أوراق القبض والشيكات تحت التحصيل / الشيكات المرتدة (PDC / Cheque Clearing) — **cheques post immediately**.
- ❌ تطبيق متجر إلكتروني للعملاء (E-Commerce Storefront / Customer Self-Service Portal) — **internal ERP/CRM only**.
- ❌ *(Until P1-03 is completed)* Do not showcase standalone Balance Sheet / Trial Balance UI screenshots — highlight the **Unified Financial Dashboard, Operating Expenses, Customer/Vendor Ledgers & Statements** (or wait until P1-03 restores GL Statements UI).
- ❌ *(Until P1-08 is completed)* Do not claim **FEFO automatic expiry blocking on sales invoices** — describe batch/expiry tracking conservatively until wired to sales lines.

---

## 2. Recommended Landing Page Architecture & Section Flow (Arabic RTL)

Design direction: **Clean, modern, minimal Arabic SaaS-grade aesthetic** (high trust, generous whitespace, crisp Arabic typography `Cairo` / `IBM Plex Sans Arabic`, interactive cards, subtle teal/slate enterprise palette — **zero cluttered walls of text**).

| # | Section | Arabic Title Suggestion | Core Content & Goal |
|---|---|---|---|
| 1 | **Sticky Header / Navbar** | `[شعار المنتج]` • المميزات • القطاعات • صمّم باقتك • الباقات • خيارات التملك • الأسئلة الشائعة • `[اطلب عرض سعر]` | Clean navigation + primary WhatsApp/Quote CTA. |
| 2 | **Hero Section** | **نظام ERP و CRM متكامل لشركتك — تملّك دائم بدون اشتراكات شهرية** | Crisp value prop, 3 trust pills (`تثبيت مستقل بالكامل` • `قاعدة بيانات خاصة بك` • `دفع مرة واحدة` • `متاح بالكود المصدري أو بدونه`), Dual CTA (`صمّم باقتك الآن` + `شاهد العرض التوضيحي`), Hero interactive dashboard mockup (from Phase 3 demo screenshots). |
| 3 | **Problem -> Solution Strip** | **تخلص من فوضى الإكسيل والأنظمة المتفرقة** | 4 crisp visual before/after cards (المديونيات، المخازن والعهد، متابعة المناديب بالـ GPS، المرتبات والمصروفات). |
| 4 | **Core Modules Overview** | **كل أقسام شركتك في منصة واحدة مترابطة** | Interactive tabbed showcase of the 8 sellable product sections (CRM، المبيعات والتحصيل، المشتريات والموردين، المخازن والتحويلات، الخزائن والعهد، المصروفات واللوحة المالية، الموارد البشرية والمرتبات، الزيارات الميدانية والـ GPS، الأداء والتقارير). |
| 5 | **Industries Served** | **مصمم خصيصاً لشركات التوزيع والتجارة والفرق الميدانية** | 4 verified industry cards (توزيع الأدوية والمستلزمات الطبية، تجارة الجملة وتوزيع FMCG، الشركات التجارية ومتعددة المخازن، شركات المبيعات الميدانية والخدمات B2B) showing which modules fit each. |
| 6 | **Interactive Company & Module Selector** *(Star Feature!)* | **اكتشف الباقة المناسبة لشركتك في 30 ثانية** | 5-step lightweight interactive configurator (detailed in §3 below) that outputs a tailored package, included modules, recommended add-ons, and a pre-filled Quote/WhatsApp summary! |
| 7 | **Live Screenshots & Video Walkthroughs** | **شاهد النظام من الداخل** | Clean tabbed screenshot gallery (Desktop + Mobile frame toggle) + 4 short embedded demo videos from Phase 3. |
| 8 | **Ready-Made Commercial Packages** | **اختر الباقة الجاهزة أو خصّص وحداتك** | 4 clear package cards (باقة CRM والزيارات الميدانية، باقة التجارة والمبيعات والمخازن، باقة التوزيع المتكاملة، باقة ERP + HR الكاملة) with clear "تُشترى مرة واحدة" badge. |
| 9 | **Source Code Ownership Comparison** | **تملك البرنامج بالطريقة التي تناسب شركتك** | Clear side-by-side comparison card: **الخيار الأول: نسخة جاهزة للتشغيل (بدون كود مصدري)** vs **الخيار الثاني: التملك الكامل مع الكود المصدري (Full Source Code)**. |
| 10 | **Optional Turnkey Services** | **خدمات اختيارية لإطلاق سريع وبدون مجهود** | Clearly separated from one-time license: الاستضافة السحابية (سنوي اختياري)، حجز الدومين (سنوي اختياري)، التثبيت والتهيئة، نقل بيانات الإكسيل، تدريب الفريق، الدعم الفني والتحديثات. |
| 11 | **Installation & Onboarding Timeline** | **من التعاقد إلى التشغيل الفعلي في 4 خطوات** | Visual 4-step timeline: (1) تحديد الوحدات والهوية -> (2) التثبيت على السيرفر والدومين -> (3) استيراد بيانات العملاء والمنتجات والأرصدة -> (4) تدريب الفريق والانطلاق. |
| 12 | **Security, Governance & Mobile Trust Bar** | **أمان مؤسسي وصلاحيات دقيقة لكل موظف** | Highlight verified specs: 269 صلاحية دقيقة، عزل بيانات بالمحافظة والمنطقة (DataScope)، سجل تدقيق غير قابل للتلاعب، تخزين سحابي آمن للمرفقات، نسخ احتياطي آلي، إشعارات فورية. |
| 13 | **FAQ Accordion** | **الأسئلة الشائعة** | 8 sharp buyer-objection answers (one-time vs SaaS, hosting/domain costs, source code ownership, adding modules later, Arabic/mobile support, Excel data import, backups, training). |
| 14 | **Conversion / Quote Request Form + Footer** | **اطلب عرض سعر مخصص أو احجز جلسة عرض مباشر** | Form pre-populated automatically from the Interactive Selector (Company Name, Industry, Selected Package/Modules, Source Code Choice, Hosting/Domain Choice, Phone/WhatsApp) + Direct WhatsApp CTA. |

---

## 3. Interactive Company & Module Selector Logic (Exact Rules for Stitch AI)

Keep the interactive selector **fast (5 short questions — 30 seconds max)** so visitors complete it instead of bouncing. Every question maps directly to real available modules!

### Questions to Include (and Questions Intentionally Skipped)
- **Skipped intentionally:** Manufacturing (unsupported), POS/Cashier (unsupported), Multi-Currency (unsupported), Exact employee headcount tiers for per-seat billing (since this is NOT per-seat SaaS — we only ask company size for server sizing & onboarding estimate!).

| Step | Question (Arabic) | Options | Logic / Effect on Recommendation |
|---|---|---|---|
| **Q1** | **ما نوع نشاط شركتك؟** | 1. توزيع أدوية / مستلزمات طبية<br>2. تجارة جملة وتوزيع (FMCG / أغذية / مستحضرات)<br>3. تجارة عامة ومخازن متعددة (قطع غيار / إلكترونيات / مواد بناء)<br>4. خدمات ومبيعات ميدانية للشركات (B2B)<br>5. نشاط آخر (مخصص) | Pre-selects the ideal starter module bundle & industry preset (`pharma_distribution` vs `general_wholesale` vs `b2b_field_services`). |
| **Q2** | **ما الوحدات التي تحتاجها شركتك؟** *(Multi-select cards with smart defaults from Q1)* | • إدارة العملاء (CRM) *(مشمول أساسياً)*<br>• الزيارات الميدانية والمناديب بالـ GPS<br>• المبيعات والتحصيلات وحسابات العملاء<br>• المشتريات وحسابات الموردين<br>• المخازن والتحويلات المخزنية<br>• الخزائن والمصروفات واللوحة المالية<br>• الموارد البشرية والحضور والمرتبات<br>• التقارير وتحليل الأداء | **Auto-enforces real dependencies silently with friendly tooltips:**<br>- Selecting **Sales** or **Purchases** auto-includes **Catalog + Inventory + Treasury**.<br>- Selecting **HR Payroll** auto-includes **Treasury** (for vault disbursements).<br>- Selecting **Field Visits** auto-includes **CRM Contacts + Performance Reports**. |
| **Q3** | **ما حجم فريق العمل والفروع؟** | • صغير (حتى 15 مستخدم / فرع واحد)<br>• متوسط (16–50 مستخدم / 2–5 فروع)<br>• كبير (أكثر من 50 مستخدم / فروع ومحافظات متعددة) | Does **NOT** restrict seats — recommends appropriate **hosting/server tier** and **onboarding/training hours**. |
| **Q4** | **كيف تفضل تملك النظام؟** | • **النسخة التشغيلية (بدون كود مصدري)** — استثمار أقل، تثبيت وتشغيل كامل لشركتك<br>• **التملك الكامل مع الكود المصدري** — حرية كاملة للتطوير الداخلي مستقبلاً | Switches the commercial tier multiplier & deliverable list. |
| **Q5** | **هل تحتاج خدمات التجهيز والاستضافة؟** *(Checkboxes)* | • استضافة سحابية + دومين خاص *(تكلفة سنوية اختيارية)*<br>• نقل واستيراد بياناتك من ملفات الإكسيل<br>• تدريب الفريق + دعم فني سنوي | Appends transparent optional service lines (clearly separating **شراء مرة واحدة** vs **خدمات سنوية اختيارية**). |

### Selector Output Card (What Visitor Sees Immediately)
1. **Recommended Package Name** (e.g., *«باقة التوزيع المتكاملة + الموارد البشرية»*).
2. **Visual Checklist of Included Modules** + **2-line explanation of why each fits their business**.
3. **Deployment & Ownership Summary:** Independent installation + isolated DB + chosen Source Code option + chosen Optional Services.
4. **Transparent Commercial Structure Badge:** *"شراء لمرة واحدة بدون اشتراك شهري"* (with optional dynamic estimate once the seller fills in pricing variables in §4).
5. **Two Instant Action Buttons:**
   - Primary: **«اطلب عرض سعر بهذه المواصفات»** (scrolls to quote form pre-filled with the JSON summary!)
   - Secondary: **«أرسل المواصفات عبر واتساب»** (generates clean formatted Arabic WhatsApp message).

---

## 4. Commercial Pricing & Configuration Calculator Architecture (No Invented Prices)

The system is sold via a **One-Time Software License** + **Clearly Separated Optional Services**. To build a future interactive pricing calculator without hardcoding arbitrary numbers today, structure pricing around **5 configurable variables** maintained by the business owner:

$$\text{One-Time Total} = \text{BaseCore} + \sum(\text{SelectedModules}) \times (1 - \text{BundleDiscount}) \times \text{SourceCodeMultiplier} + \text{OneTimeServices}$$

$$\text{Optional Annual Services (Separate)} = \text{HostingTier} + \text{DomainRenewal} + \text{OptionalAnnualSupport}$$

### Pricing Calculator Inputs Required From the Business Owner (Decision Table)
| Variable | Description | Recommended Structure |
|---|---|---|
| `P_CORE` | Core Platform (Auth, Users, 269 RBAC/DataScope, Audit, Branding, Notifications, CRM Contacts) | Fixed base one-time fee |
| `P_MOD[k]` | Per-module add-on price (`Activities/GPS`, `Sales+Catalog`, `Purchases`, `Inventory`, `Treasury+Finance`, `HR+Payroll`, `Reports`) | Individual module price; 15%–25% bundle discount on 4 ready-made packages |
| `M_SOURCE` | Source Code Multiplier (`1.0x` Deployed-Only vs `1.8x–2.5x` Full Source Code) | Higher multiplier reflects IP transfer & unrestricted internal modification rights |
| `S_SETUP` | One-time services: Installation & Branding Setup, Excel Data Migration (per entity count), On-site/Online Team Training | Fixed tier per company size (Small / Medium / Large) |
| `R_ANNUAL` | Optional recurring third-party/managed costs: Managed Cloud Hosting + Backups, `.com`/`.eg` Domain Renewal, Annual SLA Support & Core Upgrades | Clearly labeled **"اختياري — يُدفع للجهة المستضيفة أو كباقة صيانة سنوية منفصلة"** so buyers never confuse it with SaaS! |

### Commercial Purchase Options Summary Table (For Landing Page Display)

| Dimension | النسخة التشغيلية (بدون كود مصدري) | التملك الكامل (مع الكود المصدري) |
|---|---|---|
| **نوع الشراء** | دفعة واحدة (One-Time License) | دفعة واحدة (One-Time License + Source Code) |
| **استقلالية التثبيت وقاعدة البيانات** | تثبيت مستقل وقاعدة بيانات خاصة 100% | تثبيت مستقل وقاعدة بيانات خاصة 100% |
| **ملكية البيانات** | ملكية كاملة للشركة مع نسخ احتياطي متاح | ملكية كاملة للشركة |
| **الحصول على الكود المصدري** | غير مشمول (نسخة تشغيلية مُهيَّأة) | مشمول بالكامل مع التوثيق الفني |
| **التخصيص المستقبلي** | يتم عبر فريقنا حسب الطلب | متاح لفريقك التقني أو عبر فريقنا |
| **الأنسب لـ** | الشركات التي تريد نظاماً جاهزاً ومستقراً بأفضل تكلفة | الشركات التي تملك فريق IT أو تخطط لتكاملات برمجية خاصة |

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


# Phase 2 Implementation Plan — Commercial ERP/CRM Productization Blueprint

> **Document Type:** Engineering Implementation Blueprint (Phase 2A — Analysis & Planning Only)
> **Target Audience:** Independent AI Coding Agents & Senior Engineers executing Phase 2 implementation without prior repository familiarity.
> **Commercial Model:** One-time purchase, independently deployed single-company installations with isolated databases (NOT multi-tenant SaaS). Configurable modular monolith with optional source code ownership (Option A: deployed-only; Option B: with source code) and optional third-party hosting/domain/onboarding services.
> **Safety Status:** Read-only analysis. Zero application files, migrations, settings, database records, or Git history were modified.

---

# Part A — Verification of the Previous Audit

## A.1 Current Repository & Git State (Verified)
- **Active Git Branch:** `main` (HEAD `6ee24d3`: *feat(hr,reports): whole-duration shift/meeting attendance with grace/penalty settings & per-responsible visit counts*).
- **Working Tree Status (`git status -s`):** Clean except untracked `docs/productization-audit/` containing the 6 Phase 1 audit files (`PRODUCTIZATION_AUDIT_REPORT.md`, `FEATURE_MODULE_MATRIX.md`, `BUSINESS_WORKFLOW_MATRIX.md`, `PRODUCTIZATION_BACKLOG.md`, `DEMO_PREPARATION_SPEC.md`, `LANDING_PAGE_PRODUCT_BRIEF.md`).
- **Database & Runtime:** Python `3.13.3`, Django `4.2.13`, `mysqlclient==2.3.2`. Local `.env` targets MySQL (`wea_local`); isolated tests run against in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`). `python manage.py check` passes with 0 issues; `makemigrations --check --dry-run` confirms `No changes detected` across all 183 migrations and 132 models.

## A.2 Agent Instructions & Documentation Verification
- **Instruction Files Present:** Only `AGENTS.md` (93 KB, 206 lines) exists at repo root (no `CLAUDE.md`, `GEMINI.md`, or `agent.md`).
- **Documentation Set:** 14 files in `docs/` + `FINAL_RELEASE_READINESS_REPORT.md`. Independently confirmed Phase 1's documentation findings:
  - Contradictory eras in `docs/ARCHITECTURE.md`, `docs/BUSINESS_LOGIC.md`, `docs/AUTHORIZATION.md`, `docs/API_REFERENCE.md`, `docs/DEPLOYMENT.md`, `docs/TESTING.md`, and `docs/notifications-deep-linking.md`.
  - Five internal WEA/PythonAnywhere files (`DATABASE_HANDLING.md`, `DEPLOYMENT_CHECKLIST.md`, `PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md`, `WEA_DATA_RESET_AND_REIMPORT_GUIDE.md`, `FINAL_RELEASE_READINESS_REPORT.md`) MUST be excluded from any commercial customer delivery.

## A.3 Verified Architecture
Independently confirmed via Python AST + Django ORM introspection:
- **13 Django apps, 132 models, 183 migrations, 708 non-admin routes (1,462 total), 269 registered permissions across 14 modules, 117 notification events across 12 modules, 174 templates, 16 JS modules, 41 management commands.**
- **Circular Coupling Confirmed:** `master_data` imports all 12 other apps; `accounts` imports 11; `sales` imports 11; `hr` imports 7 (including top-level `sales.models` in `hr/target_service.py:33` and `inventory.models` in `hr/services.py:29`).
- **Architecture Verdict Confirmed:** Maintaining a **single configurable modular monolith** with server-side **Module Entitlements (`EnabledModules`)** is unequivocally the safest, lowest-risk architecture. Splitting into independently installable Django apps would require dismantling circular FKs and migrations with zero commercial benefit.

## A.4 Verified P0 & P1 Findings — Corrections, Nuances & Additional Discoveries

Independent code inspection confirmed all 9 P0 and 9 P1 findings, **caught 4 inaccuracies/nuances in Phase 1**, and uncovered **5 critical additional issues** that must be included in Phase 2:

| Area | Phase 1 Claim | Independent Phase 2A Verification (Correction / New Discovery) |
|---|---|---|
| **Dead Settings Count (`P1-08`)** | Claimed *"18 of 20 settings flags in `SalesSettings`, `PurchaseSettings`, `LocationSettings`, `CompanyProfile` are unread."* | **INACCURATE COUNT:** Those 4 models define **75 fields total**: **39 actively used** and **36 truly dead/no-op at runtime** (`CompanyProfile`: 5 dead; `LocationSettings`: 12 dead; `SalesSettings`: 11 dead; `PurchaseSettings`: 8 dead). Full verified list in Part C (`P1-08`). |
| **Contact CASCADE Destruction (`P0-04`)** | Flagged `Visit.contact`, `Agreement.customer`, `PlannedVisitItem.contact`. | **CRITICAL NEW DISCOVERY:** `sales.CustomerAccount.customer` (`sales/models.py:12`) -> `CustomerTransaction` (`:55`) AND `treasury.VendorAccount.supplier` (`treasury/models.py:51`) -> `VendorTransaction` (`:95`) -> `VendorInstallment` (`:131`) **ALSO use `on_delete=CASCADE`!** Deleting a contact with opening balances/settlements (no orders/payments) silently wipes its entire financial subledger! |
| **Open Redirects & `user_reset_password` (`P0-06`)** | Flagged 8 raw redirects in `activities/views.py` and said `user_reset_password` lacked `@require_POST`. | **NEW DISCOVERY + NUANCE:** Found **5 additional protocol-relative open redirects** (`next_url.startswith('/')` allowing `//evil.com`) in `contacts/views.py:1909`, `inventory/views.py:1025`, `sales/views.py:2133`, `treasury/views.py:838`, `treasury/views.py:1642`. Nuance: `user_reset_password` (`accounts/views.py:768`) DOES guard with `if request.method == 'POST':` at `L781` (so it's not a GET mutation — the true vulnerability is missing `revoke_user_sessions` + `@require_POST` defense-in-depth). `logout_view` (`accounts/views.py:159`) IS a true GET-CSRF logout bug. |
| **Database Portability (`P1-04`)** | Suggested supporting PostgreSQL alongside MySQL/MariaDB in v1.0. | **REFINED RECOMMENDATION:** ORM/migrations have **0 MySQL-only SQL** (`0 .raw()`, `0 RunSQL`), **BUT** `config/settings.py:137`, `requirements.txt`, and `master_data/db_ops/{backup,safety,transfer}.py` are 100% hardcoded to MySQL + SQLite. **Scope v1.0 officially to MySQL 8.0+ & MariaDB 10.6+** (fixing `backup.py:109` `--set-gtid-purged=OFF` for MariaDB) and **defer PostgreSQL to v1.1**. |
| **Accounting Retired UI (`P1-03`)** | Noted `/finance/statements/` 302-redirects. | **VERIFIED SCOPE:** `templates/accounting/statements.html` was deleted (does NOT exist), while all 5 `FinancialReportingService` methods (`get_trial_balance`, `get_monthly_pnl`, `get_balance_sheet`, `get_cash_flow`, `get_subledger_reconciliation`) are 100% intact in `accounting/reporting_service.py`. |
| **FEFO Sales Mutation Sites (`P1-08`)** | Focused on `SalesOrderService._post_stock`. | **NEW DISCOVERY:** `SalesOrder` mutates `qty_on_hand` in **4** places (`_post_stock`, `_reverse_stock`, net-delta edit `sales/services.py:1118-1145`, and legacy dispatch/cancel `L1824, 1989`). Furthermore, `InventoryMemoItem` ALREADY has `batch_number` & `expiry_date` columns, enabling **zero-schema-change** exact lot slicing without affecting WAC! |
| **Sidebar Module Gate Bypass (`P1-02`)** | Proposed gating `can_user_access_module()`. | **NEW DISCOVERY:** `templates/layouts/base.html` has 5 nav links (`L452, 575, 687, 798, 808`) using `or request.user|has_permission:...` that bypass `can_access_module()`. `is_module_enabled()` MUST be enforced at the top of **BOTH** `can_user_access_module()` AND `has_perm_or_admin()` **before** the `is_superuser` short-circuit! |
| **Partial Unique Constraints (`P0-09`)** | Flagged 3 constraints in `activities/models.py`. | **CONFIRMED COMPLETE:** Full 13-app sweep verified ONLY those 3 partial `UniqueConstraint`s exist. `unique_open_visit_per_owner` IS locked on `User` in `activities/services.py:716,1173`, whereas `unique_template_question_system_key` (`activities/models.py:384`) has **NO `select_for_update()`** in `activities/views.py:5433-5443`! |

## A.5 Verified Baseline: Exact Root Causes of All 18 Existing Test Regressions

Full isolated SQLite suite baseline: **1,225 Django tests (1,207 passed, 4 failed, 14 errors)** + **15 Node.js JS tests (15 passed)**. Independent root-cause analysis classified all 18 regressions into **3 Real Production Defects** and **3 Stale Tests**:

| # | Test(s) | Count | Classification | Exact Verified Root Cause & Required Fix |
|---|---|---:|---|---|
| 1 | `treasury.tests.VaultBalanceExceedingPaymentTestCase.*` (`treasury/tests.py:1038`) | **13 Errors** | **REAL APP BUG** (Migration Duplication) | `accounts/migrations/0005` & `0011` seed all 269 permissions under each module's `ContentType` (`hr.employee`, `contacts.contact`, `accounting.account`). Then `accounts/migrations/0025`, `0026`, `0027` call `Permission.objects.update_or_create(codename=..., content_type=role_ct)` creating **8 duplicate `auth_permission` rows** (`hr:employees/delete`, `contacts:contacts/add_address`, `accounting:expenses/edit`, `accounting:expenses/delete`, `hr:attendance/view_gps_details`, `hr:attendance/delete`, `hr:attendance/run_absence_detection`, `hr:leaves/export`). **Fix:** Update `0025`–`0027` to look up `Permission.objects.filter(codename=...).order_by('id').first()` (matching `0028`) AND add `accounts/migrations/0029_deduplicate_erp_permissions.py` to merge M2M links and remove duplicates on existing DBs! |
| 2 | `reports.tests.test_visit_analytics_phase2.Phase2VisitAnalyticsAndSettingsTests.test_security_tampered_and_malformed_query_params` (`L404`) | **1 Error** | **REAL APP BUG** (Production HTTP 500!) | `templates/settings/report_groups_settings.html:49-50, 71-72, 112-113, 167-170` has Django template tags split across lines (`{%\n endif %}`), causing `TemplateSyntaxError` on `GET /home/settings/report-groups/`! **Fix:** Join the split `{{ ... }}` and `{% ... %}` tags onto single lines. |
| 3 | `hr.tests_improvements.HRImprovementsTests.test_employees_list_defaults_to_active_and_respects_all_and_specific_status` (`hr/tests_improvements.py:92`) | **1 Failure** | **REAL APP BUG** (Filter Regression) | `hr/views.py:107` calls `parse_multi_str(request.GET, 'status')` whose default `exclude_values=('all', '')` (`master_data/filter_utils.py:9`) strips `'all'`, causing `/hr/employees/?status=all` to silently fall back to `['active']`! **Fix:** Call `parse_multi_str(request.GET, 'status', exclude_values=('',))`. |
| 4 | `activities.tests.VisitsScopeGbsTests.test_02_contact_and_address_brick_relationships` (`activities/tests.py:5128`) | **1 Failure** | **Stale Test** | Still posts legacy `'customer_category': 'A'` (replaced by `HH..LL` in `contacts/constants.py:10-14` & `contacts.0016`). **Fix:** Update test payload to `'HL'`. |
| 5 | `master_data.tests_contact_classifications.ContactClassificationsStandardizationTests.test_contact_create_edit_and_admin_enforce_validation` (`L224,238,262`) | **1 Failure** | **Stale Test** | Same root cause: posts legacy `'customer_category': 'A'`. **Fix:** Update test payloads to `'HL'`. |
| 6 | `activities.tests_plan_editing_and_copy.PlanEditingAndCopyTests.test_multiselect_and_smart_search_filters_on_edit_and_copy_pages` (`L795`) | **1 Failure** | **Stale Test** | Asserts retired `'account_type_multiselect.js'` (replaced by `choice_multiselect.js` in `base.html:1581`). **Fix:** Assert `'choice_multiselect.js'` (and `data-alias-account-type="1"`). |

---

# Part B — Target Product Architecture

## B.1 Recommended Reusable Architecture: Configurable Modular Monolith
- **One Core Codebase -> Independent Single-Company Installations.**
- Every installation runs all 13 Django apps in `INSTALLED_APPS` (preserving unified migrations and zero circular-import surgery), while **commercial packaging** is enforced cleanly through a server-side **Module Entitlement Layer** (`EnabledModules`) + **DB-backed Company Configuration** + **Data-Driven Industry Presets**.
- **Repository Separation Strategy (Answer to P0-01 Critical Question):**
  - *Option A (Single repo with WEA legacy layer):* Keeps 7,668L of WEA scripts and Git history containing `__حسابات WEA 2027_.xlsx` and 86 media files inside the product repo -> **REJECTED** (unacceptable Option B privacy leak risk).
  - *Option B (Separate clean Commercial Product repo + retain existing WEA repo independently):* **RECOMMENDED.** Create a clean, squashed-history commercial product repository (e.g., `erp-core-product`) after Stage 1–2 cleanup, completely free of WEA history, spreadsheets, media, and `wea_data/`. Keep the existing `WEA` repo intact for WEA's current production operations; once the clean product reaches v1.0, WEA can optionally migrate onto it as a standard customer instance (preserving its live MySQL DB via additive migrations).

## B.2 Company Configuration & White-Labeling Design
Extend `master_data.CompanyProfile` (singleton `pk=1`, cached per-request via `SettingsService.get_company_profile()`) as the **single source of truth** for company identity:
- **Identity:** `company_name`, `short_name`, `tagline`, `logo`, `favicon`, `commercial_registry`, `tax_id`, `phone`, `address`, `email`, `export_prefix`, `login_domain_suffix` (optional).
- **Theme Tokens:** `primary_color` (hex validated, default `#0d9488` / `#27bebe` preserved for existing DBs), injected as CSS custom properties (`--brand-50` .. `--brand-900`, `--brand-primary`) in `base.html`, `login.html`, `admin/base_site.html`, and print templates.
- **Locale & Currency:** `currency` (`EGP`), `currency_symbol` (`ج.م`), `country_code` (`EG`), `phone_country_code` (`+20`), `week_start_day` (`5` = Saturday default), `default_timezone` (`Africa/Cairo` fallback to `settings.TIME_ZONE`).
- **Centralized Formatting:** Add `master_data/formatting.py::format_money(amount, include_symbol=True)` + template filter `{{ amount|money }}` and `{{ company.currency_symbol }}` — strictly presentation-only; all DB columns and math stay pure `Decimal(0.01)`.

## B.3 Server-Side Module Entitlement Design (`EnabledModules`)
Create `master_data/module_registry.py` + `master_data.ModuleEntitlement` (singleton or env/signed-manifest-backed) defining **12 canonical module keys**:

| Module Key | Status | Auto-Required Dependencies | Optional Integrations (Guarded via `is_module_enabled()`) |
|---|---|---|---|
| `core` (`accounts`, `master_data`, `notifications` in-app) | **Mandatory** | None | — |
| `contacts` | Optional (Required by Commercial/Field) | `core` | Tabs for `activities`, `sales`, `purchases`, `treasury` |
| `activities` | Optional | `core`, `contacts` | `catalog` (detailing), `reports` (field) |
| `catalog` | Optional | `core` | `inventory` (stock widget on product detail) |
| `inventory` | Optional | `core`, `catalog` | `accounting` (manual memo GL) |
| `treasury` | Optional | `core` | `contacts`/`purchases` (vendor payments), `accounting` (GL) |
| `sales` | Optional | `core`, `contacts`, `catalog`, `inventory`, `treasury` | `accounting` (GL), `activities` (approvals) |
| `purchases` | Optional | `core`, `contacts`, `catalog`, `inventory`, `treasury` | `accounting` (GL), `activities` (approvals) |
| `accounting` | Optional | `core`, `treasury` | 8 dashboard sources auto-filter by enabled modules; GL bridge checks `is_module_enabled('accounting')` |
| `hr` | Optional | `core` (+ `treasury` for vault payouts) | `sales` (`target_service.py`), `inventory` (`services.py` offboarding), `accounting` (payroll/advance GL) |
| `reports` | Optional | `core` + ≥1 of (`activities`, `sales`, `inventory`, `purchases`, `hr`) | Dynamically filters `ReportDefinition` & `section_registry` |
| `push_notifications` | Optional | `core` | Firebase FCM HTTP v1 + `process_push_queue` |

**6 Enforcement Choke Points (Defense-in-Depth):**
1. **Middleware (`master_data/middleware.py::ModuleEntitlementMiddleware`):** Maps URL prefixes (`/sales/`, `/purchases/`, `/inventory/`, `/treasury/`, `/finance/`, `/hr/`, `/visits/`, `/planned-visits/`, `/agreements/`, `/agenda/`, `/reports/`, `/performance/`, `/catalog/`, `/contacts/`) -> returns HTTP 404 (or clean "Module Not Activated" 403/404 page) when disabled.
2. **Permission Core (`accounts/permissions.py`):** Enforce `is_module_enabled(module)` at the top of **BOTH** `can_user_access_module()` AND `has_perm_or_admin()` **before** `is_superuser` short-circuiting. This automatically gates sidebar links (including the 5 `or has_permission` links), Contact 360° tabs, and `@require_permission` views.
3. **Home Dashboard (`master_data/views.py::home_view`):** Skip KPI queries & sunbursts for disabled modules.
4. **Role Settings & Notifications (`accounts/views.py`, `notifications/services.py`):** Hide permissions and notification rules belonging to disabled modules; `NotificationService.emit()` no-ops for disabled modules.
5. **Cross-App Service Hooks:** Guard `hr/target_service.py:187` (`is_module_enabled('sales')`), `hr/services.py:327-337` (`is_module_enabled('treasury')`/`('inventory')`), `contacts/timeline_service.py:154` (`ContactActivity.activity_type`), `reports/engine.py:135` (`enabled_sections`), and `accounting/erp_integration.py` (`is_module_enabled('accounting')`).
6. **Django Admin:** Conditionally unregister or hide disabled-module models from non-developer admin views (or display a read-only disabled notice).

## B.4 Data-Driven Industry Presets
Implemented strictly as JSON/Python seed profiles consumed by `python manage.py bootstrap_company --preset=<key>` (zero hardcoded vertical `if` statements in operational views!):
- **`general_wholesale` (Default):** Generic B2B account types (`تاجر جملة`, `موزع`, `تاجر تجزئة`, `شركة`, `عميل مباشر`), generic business sectors, `مندوب مبيعات` role label, `enable_pharma_fields=False`, `is_batch_mandatory=False`, generic Sales Visit template.
- **`pharma_distribution`:** Medical specialties (21), healthcare account types (8: `Clinic`, `Pharmacy`, `Polyclinic`, `Hospital`, `Drug Store`, etc.), `مندوب دعاية طبية` role label, `enable_pharma_fields=True`, `is_batch_mandatory=True`, `is_expiry_mandatory=True`, Medical Detailing Visit template, `duplicate_visit_account_types=['Clinic', 'Polyclinic']`.
- **`b2b_services`:** Corporate client types (`شركة`, `مؤسسة`, `هيئة`, `فرع`), service-visit template, `enable_pharma_fields=False`.
- **`retail_trading`:** Retail/showroom account types, multi-branch warehouse defaults, `enable_pharma_fields=False`.

## B.5 Storage, Financial, Deployment & Source Delivery Architecture
- **Storage Architecture (`P1-04`):** Pluggable `MEDIA_STORAGE_MODE` supporting:
  1. `r2` / `s3` (Cloudflare R2, AWS S3, MinIO via `boto3` S3v4 + presigned URLs).
  2. `local_protected` (production-safe mounted disk/Docker volume outside `STATIC_ROOT`; public `branding/` & `products/thumbnails/` served via Nginx/WhiteNoise, ALL private files served exclusively via authenticated Django RBAC/DataScope views using `FileResponse` / Nginx `X-Accel-Redirect`!).
  3. `local_dev` (local development).
- **Financial Configuration Architecture:** `AccountingSettings` exposes all 20 GL account FKs + new `owner_drawings_account` (`3400`) + optional `grni_clearing_account` (`2150`) + nullable `cutover_date` in `/settings/accounting/`. `DocumentSequence` table provides locked, configurable numbering prefixes (`SO-`, `PO-`, `JE-`, etc.) per company.
- **Deployment Architecture:** Official v1.0 target = **Docker Compose** (`app` Gunicorn + `db` MySQL 8.0 / MariaDB 10.6+ + `redis` Cache + `nginx` TLS/static + `cron` sidecar running `process_push_queue`, `finalize_meeting_attendance`, `hr_detect_absences`, `db_backup`) OR standard **Ubuntu 22.04/24.04 VPS (systemd + Gunicorn + Nginx)**. PythonAnywhere remains supported as an optional legacy host.
- **Source Delivery Architecture:**
  - **Option A (Deployed-Only):** Vendor-hosted VPS (preferred for strongest IP protection + customer DB backup access) OR private container image with offline Ed25519-signed `license.json` binding `company_id`, `allowed_domain`, `enabled_modules` (no SaaS phone-home). *Explicitly note:* Compiled Python (Nuitka/Cython) only deters casual inspection on customer-root servers; contractual IP protection is mandatory.
  - **Option B (With Source Code):** Exported exclusively via automated `scripts/build_customer_release.py` from the clean product repo (squashed archive, zero WEA history/media/spreadsheets/internal docs, passing automated leak scanner + full test suite + legal review required for license terms).

---

# Part C — Detailed Implementation Plan (All 9 P0 + All 9 P1 Items)

> **Execution Prerequisite (Stage 1A — Before P0 Feature Edits):** Fix the **3 real production defects + 3 stale tests** causing the 18 baseline test failures (`accounts/migrations/0025`–`0027` + new `0029_deduplicate_erp_permissions.py`, `templates/settings/report_groups_settings.html:49-170`, `hr/views.py:107`, and the 3 stale test assertions) so the isolated suite starts at **1,225 / 1,225 PASSING (100% green)**!

---

## P0 Items (Critical — Mandatory Before Any Commercial Sale)

### `P0-01` — Remove WEA-Specific Data & Company Privacy Risks
- **Exact Problem & Verified Root Cause:** Tracked `__حسابات WEA 2027_.xlsx` (387 KB) + 86 `media/*` files in Git; WEA legal PII hardcoded in `master_data/models.py:48-54`, `migrations/0001_initial.py:21-26`, and 3 print templates (`templates/{purchases,sales}/*_print.html:32-35`); 7,668L of WEA migration code in `master_data/wea_data/` & `wea_integration_service.py`; `FROZEN_CONTACT_SERIALS=(6489,)` (`contacts/services.py:17`); auto-`'WEA'` category (`catalog/views.py:130`); `@wea.com` login suffix (`accounts/views.py:106`); `historical_archive@wea.com` (`accounts/services.py:269`); real branch address/GPS in `hr_bootstrap_employees.py:200-233,349`; legacy `@mandoby-app.iam.gserviceaccount.com` (`master_data/models.py:544`).
- **Recommended Architecture:** Separate clean Commercial Product repo (`Option B`) exported via `scripts/build_customer_release.py` (never rewrite WEA's working repo history directly!).
- **Exact Affected Files:** `master_data/models.py`, `templates/purchases/purchase_order_print.html`, `templates/purchases/purchase_return_order_print.html`, `templates/sales/sales_return_order_print.html`, `contacts/services.py`, `catalog/views.py:130`, `accounts/views.py:106`, `accounts/services.py:269`, `hr/management/commands/hr_bootstrap_employees.py`, `master_data/wea_data/*`, `master_data/wea_integration_service.py`, `master_data/management/commands/{wea_*,integrate_wea_data,reconstruct_wea_financials}.py`.
- **Required Code Changes & Migrations:**
  1. Change `CompanyProfile` field defaults to neutral blanks (`default=""`, `company_name` default `"اسم الشركة"`). Create standard `AlterField` migration (does NOT modify existing DB rows in WEA!).
  2. Remove hardcoded WEA `|default:` fallbacks from the 3 print templates; read strictly from `company.*`.
  3. Remove `FROZEN_CONTACT_SERIALS = (6489,)` from `contacts/services.py`; replace `'WEA'` auto-category in `catalog/views.py:130` with `'عام'` / `'GENERAL'`; replace `@wea.com` in `accounts/views.py:106` with optional `CompanyProfile.login_domain_suffix`; replace `historical_archive@wea.com` with `archive@system.local`; strip real branch address/coords from `hr_bootstrap_employees.py`.
  4. In the new clean commercial product repo, exclude `master_data/wea_data/`, `wea_integration_service.py`, the 5 WEA commands, `__حسابات WEA 2027_.xlsx`, all `media/*`, and internal release docs.
- **Migration Safety & WEA Compatibility:** `AlterField(default=...)` changes schema defaults only and preserves 100% of existing WEA DB rows. Do NOT edit `master_data/migrations/0001_initial.py` in the live WEA repo; only neutralize defaults in a clean product squash or new migration (and scrub in the clean product repo).
- **Tests & Acceptance Criteria:** Automated leak-scanner test (`tests_clean_release.py`) asserts 0 matches for WEA legal identifiers, `.xlsx`, or `media/` in Git index; fresh DB `CompanyProfile.get_settings()` contains neutral placeholders.
- **Risks & Rollback:** Risk of breaking WEA internal scripts if deleted in WEA's repo -> mitigated by keeping WEA repo untouched and extracting clean product repo. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-02` — Clean-Slate Production Migrations (`accounts.0005` & `0011`)
- **Exact Problem & Verified Root Cause:** `accounts/migrations/0005_seed_erp_permissions.py:6` and `0011_seed_phase2_permissions.py:6` call `call_command('setup_permissions', no_audit=True)`, which raises `CommandError("SAFETY BLOCK")` in `setup_permissions.py:55-63` whenever `DJANGO_ENV == 'production'`. Full 13-app sweep confirmed no other migration calls `call_command`.
- **Recommended Architecture:** Replace direct `setup_permissions` invocation inside historical migrations `0005` and `0011` with safe, non-destructive `sync_registered_permissions()` + initial-only role seeding **only when `Role.objects.count() == 0`**, while keeping CLI `manage.py setup_permissions` strictly blocked on populated production databases!
- **Exact Affected Files:** `accounts/migrations/0005_seed_erp_permissions.py`, `accounts/migrations/0011_seed_phase2_permissions.py`, `accounts/management/commands/setup_permissions.py`.
- **Required Code Changes:**
  1. In `setup_permissions.py`, add an internal non-CLI flag or helper `seed_initial_roles_if_empty()` that runs ONLY when `Role.objects.count() == 0` (empty DB), and never touches existing roles/scopes. Keep the `DJANGO_ENV == 'production'` hard block intact for CLI `setup_permissions` whenever `Role.objects.exists()`.
  2. Update `0005` and `0011` `RunPython` functions to call `sync_registered_permissions()` + `seed_initial_roles_if_empty()`.
- **Migration Safety & WEA Compatibility:** Already-applied migrations `0005` and `0011` are skipped by Django on existing WEA DBs (100% backward compatible); new empty production DBs migrate cleanly without crashing.
- **Tests & Acceptance Criteria:** Automated test (`override_settings(IS_PRODUCTION=True, DJANGO_ENV='production')`) runs `migrate` from zero on an isolated DB and succeeds with 269 permissions + 5 roles; calling `setup_permissions` on a populated production DB still raises `CommandError`.
- **Risks & Rollback:** Minimal; revert 3 files if needed. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-03` — Expense Approval Security & Permission Tightening
- **Exact Problem & Verified Root Cause:** `accounting/views.py:457` (`expense_edit`) allows `accounting:expenses/create`; `accounting/views.py:609` (`expense_delete`) allows `accounting:expenses/reverse`; `ExpenseService.update_expense()` (`accounting/services.py:345-708`) never checks `AccountingSettings.require_expense_approval_above`; mobile cards in `templates/accounting/expenses_list.html:246-256` omit `manageable_ids` and use wrong perm flags.
- **Exact Affected Files:** `accounting/views.py`, `accounting/services.py`, `templates/accounting/expenses_list.html`, `accounting/tests_*.py`.
- **Required Code Changes (Zero Migrations):**
  1. `accounting/views.py:457`: Enforce `@require_permission('accounting:expenses/edit')` (or allow `expenses/create` ONLY if `voucher.status in ('draft', 'pending_approval') and voucher.created_by_id == request.user.id`).
  2. `accounting/views.py:609`: Enforce strictly `@require_permission('accounting:expenses/delete')`.
  3. `accounting/services.py` (`ExpenseService.update_expense`): After validating `voucher.amount`, fetch `threshold = AccountingPostingService.get_settings().require_expense_approval_above or Decimal('0.00')` and `can_approve = has_perm_or_admin(user, 'accounting:expenses/approve') and can_user_access_object(user, voucher, 'approve')`. If `threshold > 0 and voucher.amount > threshold and not can_approve`: raise `ValidationError` if `was_posted` (cannot escalate a posted voucher past threshold without approval permission), or set `voucher.status = 'pending_approval'` if `draft`.
  4. Align mobile cards in `templates/accounting/expenses_list.html:246-256` with desktop `manageable_ids`, `can_edit`, `can_delete`, and Cancel button.
- **Tests & Acceptance Criteria:** Regression tests verify: `create`-only user gets 403 editing posted voucher; `edit`-only user cannot raise a posted voucher above `require_expense_approval_above`; `reverse`-only user gets 403 on `expense_delete`; approver can edit above threshold cleanly.
- **Risks & Rollback:** Zero schema risk; fully reversible via Git revert. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-04` — Contact Deletion & Historical/Financial Data Integrity
- **Exact Problem & Verified Root Cause:** `activities.Visit.contact` (`activities/models.py:678`), `activities.Agreement.customer` (`:33`), `activities.PlannedVisitItem.contact` (`:1188`), **`sales.CustomerAccount.customer` (`sales/models.py:12`)**, and **`treasury.VendorAccount.supplier` (`treasury/models.py:51`)** all use `on_delete=models.CASCADE`. `contact_delete` (`contacts/views.py:1758-1790`) assumes `ProtectedError` protects them, silently wiping visits, agreements, and financial ledgers!
- **Exact Affected Files:** `activities/models.py`, `sales/models.py`, `treasury/models.py`, new migrations in `activities`, `sales`, `treasury`, `contacts/views.py`, `templates/contacts/contact_detail.html` / `contacts_list.html`.
- **Required Code Changes & Migrations:**
  1. Change `on_delete=models.PROTECT` on `Visit.contact`, `Agreement.customer`, `PlannedVisitItem.contact`, `CustomerAccount.customer` (and `CustomerTransaction.account`), `VendorAccount.supplier` (and `VendorTransaction.account`, `VendorInstallment.transaction`).
  2. In `contacts/views.py::contact_delete`: Before calling `contact.delete()`, explicitly check for any related `Visit`, `Agreement`, `PlannedVisitItem`, `SalesOrder`, `SalesReturnOrder`, `Collection`, `PurchaseOrder`, `PurchaseReturnOrder`, `VendorPayment`, `ExpenseVoucher`, `VendorBill`, or non-empty `CustomerTransaction`/`VendorTransaction`. If any exist, block deletion with a clear Arabic message listing blocking modules and guiding the user to **تعطيل جهة الاتصال (`status='inactive'`)** instead! If the contact only has an empty zero-balance `CustomerAccount`/`VendorAccount` with 0 transactions (auto-created by `Contact.save()`), delete the empty shell account inside `@transaction.atomic` before deleting the contact so brand-new mistaken contacts remain deletable!
- **Migration Safety & WEA Compatibility:** `on_delete` is a Django ORM-level behavior (no destructive SQL DDL on MySQL); 100% safe on existing WEA DBs.
- **Tests & Acceptance Criteria:** Deleting a contact with any Visit, Agreement, PlannedVisitItem, or opening-balance CustomerTransaction/VendorTransaction fails cleanly with HTTP 302/400 error message and preserves all records; deleting a freshly created contact with zero history/transactions still succeeds.
- **Risks & Rollback:** Ensure empty auto-created `CustomerAccount`/`VendorAccount` rows don't accidentally block deleting unused contacts -> handled explicitly in step 2. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-05` — Vault Reversal Explicit Allowlist
- **Exact Problem & Verified Root Cause:** `TreasuryService.reverse_vault_transaction` (`treasury/services.py:1484-1522`) uses an incomplete blocklist that misses `expense_voucher_edit`, `vendor_payment_adjustment`, `vendor_payment_transfer_out`, `vendor_payment_transfer_in`, `collection_adjustment`, and `opening_balance`.
- **Exact Affected Files:** `treasury/services.py`, `treasury/views.py`, `templates/treasury/vault_transactions_list.html`, `treasury/tests*.py`.
- **Required Code Changes (Zero Migrations):**
  1. Define `MANUALLY_REVERSIBLE_VAULT_TX_TYPES = frozenset({'deposit', 'withdrawal', 'manual_entry', 'vault_zero_balance'})` in `treasury/services.py`.
  2. In `reverse_vault_transaction()`, reject ANY `tx.reference_type not in MANUALLY_REVERSIBLE_VAULT_TX_TYPES` with a clear Arabic `ValidationError` instructing the user to reverse/edit from the parent module (Collection, Vendor Payment, Expense, Payroll, Advance).
  3. Use the same constant in `vault_transactions_list` template context to hide the manual Reverse button on non-allowlisted rows.
- **Tests & Acceptance Criteria:** Parametrized test verifies all 26 non-allowlisted `reference_type`s raise `ValidationError`, while `deposit`, `withdrawal`, `manual_entry`, and `vault_zero_balance` reverse cleanly with GL parity. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-06` — Security Defect Bundle
- **Exact Affected Files & Required Fixes (Zero Migrations):**
  1. **Shared Safe Redirect Helper:** Add `master_data/url_utils.py::safe_redirect_url(request, candidate, fallback_url_name)` using `django.utils.http.url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()}, require_https=request.is_secure())` AND rejecting `//`-prefixed protocol-relative URLs. Apply to all 8+ plan views in `activities/views.py` (`L1646-2187, 4071, 4107, 4196, 4398, 4429, 4687`) AND the 5 protocol-relative `startswith('/')` views (`contacts/views.py:1909`, `inventory/views.py:1025`, `sales/views.py:2133`, `treasury/views.py:838, 1642`).
  2. **Block Editing `'started'` Visits:** `activities/views.py:3578` -> change POST guard to `if visit.status in ('started', 'finished', 'cancelled'):` matching GET (`L3737`).
  3. **POST-Only Logout:** Add `@require_POST` on `accounts/views.py:159` (`logout_view`) and update logout buttons in `templates/layouts/base.html` to `<form method="post">{% csrf_token %}`.
  4. **Password Reset Session Revocation:** Add `@require_POST` to `accounts/views.py:768` (`user_reset_password`) and call `revoke_user_sessions(target_user)` inside the reset handler so compromised sessions terminate immediately.
  5. **Allowlist Role Scope Values & Fix `is_active` Boolean:** Validate `view_scope_{m}` / `manage_scope_{m}` against `{'own', 'brick', 'area', 'all'}` inside `@transaction.atomic` in `accounts/views.py:1148, 1333`; fix `accounts/views.py:424` to `request.POST.get('is_active') in ('on', 'true', '1', 'True')`.
  6. **Gate Audit Log Search & Clamp Contact API Limit:** In `master_data/list_search_api.py:298`, require `is_super_admin(request.user)` for `module == 'audit_logs'`; in `contacts/views.py:3062-3071`, safely parse `limit` with `try/except ValueError` clamped to `1..200`.
  7. **Scope `owner_id` in Duplicate Check:** In `activities/views.py:3120-3124`, verify `owner_id` belongs to `get_visible_assignees_queryset(request.user)` before running `check_duplicate_visit`.
  8. **Scope `areas` in `user_edit`:** Replace `Area.objects.all()` (`accounts/views.py:604`) with `ScopeResolutionService.get_scoped_choices(request.user, 'areas', 'accounts', 'manage')`.
- **Tests & Acceptance Criteria:** Dedicated `accounts/tests_security_p0.py` tests every single item (external/protocol-relative redirect rejected, GET `/logout/` -> 405, password reset invalidates active session cookie, POST `/visits/<started>/edit/` rejected, `?limit=abc`/`?limit=99999` safe, non-superadmin `audit_logs` search -> 403). | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-07` — Financial & Accounting Integrity Fixes (7 Sub-Items)
- **Exact Affected Files & Required Code Changes:**
  1. **EOS GL Imbalance (`hr/payroll_service.py:3025-3160`):** Compute `payroll_only_adv_recovered = _q2(eos.advance_recovery - vault_adv_recovered)` after iterating advances; debit `6100` (`salaries_expense_account`) for `_q2(gross_ent - payroll_only_adv_recovered)` (matching `PayrollService` at `L2279-2280`). Add `can_user_access_object` guard.
  2. **Opening Balance Advance Filter (`accounting/management/commands/accounting_init_opening_balances.py:234`):** Add `payout_mode='vault_disbursement'` to `EmployeeAdvance.objects.filter(...)` so GL `1400` matches `FinancialReportingService.get_subledger_reconciliation()`.
  3. **Vendor Installment Concurrency (`treasury/services.py:679, 702`):** Add `.select_for_update()` to both `order_installments` and `open_installments` queries inside `record_vendor_payment` (matching `update_vendor_payment` at `L1152`).
  4. **Backdated Sales Ledger Dates (`sales/services.py:1387, 3201`):** Stamp `CustomerTransaction.transaction_date = order.order_date` (fallback `timezone.localdate()`) instead of UTC `now_dt.date()` so subledger dates match GL `JournalEntry.entry_date`.
  5. **Purchase AJAX Multi-Step Atomicity & Transition Bug (`purchases/views.py:826-845`):** Wrap `purchase_order_update_status` in `@transaction.atomic` and skip `stock_order` if `approve_order` already transitioned the PO to `'settled'` (checking `order.stock_posted` / `order.financial_posted` flags instead of blindly chaining legacy steps!).
  6. **Order-Level Discount vs. Tax (`sales/models.py:445-512`, `purchases/models.py:125-150, 470-498`):** Add opt-in boolean `SalesSettings.apply_tax_after_order_discount` & `PurchaseSettings.apply_tax_after_order_discount` (default `True` on new installs via `bootstrap_company`, `False` on existing WEA DB so historical orders are NEVER silently recalculated!). When `True`, prorate `custom_discount_amount` across taxable lines before calculating `tax_amount` on new/edited orders only.
  7. **GRNI (Goods Received Not Invoiced) Policy (`purchases/services.py:926-1055`, `accounting/erp_integration.py`):** Compare 2 clean options:
     - *Option 1 (Recommended for v1.0):* Add optional `AccountingSettings.grni_clearing_account` (`2150 بضاعة مستلمة غير مفوترة`, Liability). When `auto_post_operational_entries=True` and PO posts stock (`_post_stock`) before invoice (`_post_financials`), post `DR 1300 Inventory / CR 2150 GRNI`; then on `_post_financials`, post `DR 2150 GRNI + DR 2220 Tax / CR 2100 AP` (clearing variance to `5300`). When both stock & financial post simultaneously (auto-approved PO), post direct `DR 1300 + DR 2220 / CR 2100` as today.
     - *Option 2 (Simpler Fallback):* When `auto_post_operational_entries=True`, require simultaneous stock+invoice posting unless GRNI is configured.
     - *Note:* Document tax-after-discount and GRNI accounting treatment for final sign-off by the company's external CPA/accountant.
- **Migrations:** Additive nullable FK `AccountingSettings.grni_clearing_account` + 2 boolean fields on `SalesSettings`/`PurchaseSettings` (default `False` for zero historical mutation).
- **Tests & Acceptance Criteria:** Full GL reconciliation test proves 0.00 variance across all 6 subledgers (AR, AP, Inventory, Vaults, Advances, Salaries Payable) including `payroll_only` EOS, concurrent vendor payments, backdated SOs, picked-then-invoiced POs, and discounted taxed invoices. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-08` — Notification Deduplication & Push Queue Retention
- **Exact Problem & Verified Root Cause:** `notifications/hooks.py:165-171` omits `:log{log_entry.pk}` on all repeatable audit actions except `VISIT_PLAN_APPROVED/DISAPPROVED`, dropping 2nd+ edits/approvals for 90 days; `prune_old_notifications` (`notifications/services.py:751-754`) never prunes `PushDeliveryAttempt`.
- **Exact Affected Files:** `notifications/hooks.py`, `notifications/services.py`, `notifications/management/commands/prune_old_notifications.py`, `notifications/tests.py`.
- **Required Code Changes (Zero Migrations):**
  1. In `notifications/hooks.py:165-171`, include `:log{log_entry.pk}` in `dedupe_key` for every `SecurityAuditLog`-driven event (each committed mutation has a unique `log_entry.pk`, so retries of the SAME `log_entry` still deduplicate cleanly while legitimate 2nd/3rd edits emit distinct notifications!).
  2. In `prune_old_notifications`, delete `PushDeliveryAttempt` rows in terminal statuses (`sent`, `failed_permanent`, `invalid_token`, `dead_letter`, `skipped`) older than `--days` (default 90).
  3. Add a lightweight `NotificationQueueHealth` check in `db_deploy_check` & Settings Dashboard warning if `PushDeliveryAttempt(status='pending')` is older than 15 minutes when `ENABLE_PUSH_NOTIFICATIONS=True`.
- **Tests & Acceptance Criteria:** Editing a `SalesOrder` twice produces 2 `Notification` rows; re-running `dispatch_from_audit_log` on the same `log_entry` produces 0 duplicates; `prune_old_notifications` cleans aged `PushDeliveryAttempt` rows. | **Priority:** P0 | **Deps:** Stage 1A.

### `P0-09` — MySQL-Safe Concurrency & Configurable `DocumentSequence`
- **Exact Problem & Verified Root Cause:** MySQL silently drops all 3 partial `UniqueConstraint`s in `activities/models.py:384,624,823`; `VisitTemplateQuestion` lacks `select_for_update()` at `activities/views.py:5433-5443`; `Contact.save`, `Visit.save`, `Agreement.save`, `VisitPlan.save` use unlocked `Max('serial_num') + 1`; `_next_entry_number`/`_next_doc_number` lock only the last row (gap-lock race).
- **Recommended Architecture:**
  1. **MySQL-Compatible Open-Visit Invariant:** Add nullable integer column `Visit.active_open_owner_id = models.BigIntegerField(null=True, blank=True, unique=True, db_index=True)` (standard MySQL `UNIQUE` index allows unlimited `NULL`s and enforces at most ONE non-NULL `owner_id`!). Set `active_open_owner_id = owner_id` when `status == 'started' and ended_at is None`, else `None` inside `Visit.save()`. Apply the same nullable unique sentinel pattern to `VisitTemplateQuestion` (`unique_together` on `(template, active_system_key)` where `active_system_key` is `NULL` when blank) and `VisitPlanEditRequest` (`pending_plan_id` unique nullable)! Backfill via reversible `RunPython` migration.
  2. **Centralized `master_data.DocumentSequence` Model:** Columns: `doc_type` (unique, e.g., `'sales_order'`, `'purchase_order'`, `'journal_entry'`, `'contact'`, `'visit'`, `'agreement'`), `prefix` (configurable per company, e.g. `'SO-'`, `'JE-'`), `include_year` (bool), `padding` (int, default 5), `next_number` (BigInteger), `last_reset_year` (int, nullable). Service `DocumentSequenceService.next_number(doc_type, for_date=None)` locks the single `DocumentSequence` row with `select_for_update()` inside `@transaction.atomic` (or short sub-transaction), increments atomically, and returns `(serial_int, formatted_code)` — zero gap-lock races, 100% MySQL-safe, and gives customers configurable document prefixes!
- **Exact Affected Files:** `master_data/models.py`, `master_data/sequence_service.py` (new), `activities/models.py`, `activities/views.py:5433`, `contacts/models.py`, `accounting/posting_service.py`, `accounting/services.py`, `sales/models.py`, `purchases/models.py`, `treasury/models.py`, additive migrations.
- **Migration Safety & WEA Compatibility:** Data migration initializes every `DocumentSequence.next_number = Max(existing_serial) + 1` so existing WEA numbering continues seamlessly without collisions.
- **Tests & Acceptance Criteria:** MySQL/SQLite `IntegrityError` raised if two open visits are inserted for the same owner even via raw `.update()`; concurrent `DocumentSequenceService.next_number()` calls return strictly unique monotonic numbers; `VisitTemplateQuestion` creation locks `template` via `select_for_update()`. | **Priority:** P0 | **Deps:** Stage 1A.

---

## P1 Items (Required for Commercial Release v1.0)

### `P1-01` — Complete White-Labeling, Branding, Dynamic Currency & CSS Theme Tokens
- **Problem & Root Cause:** `base.html`, `login.html`, `admin/base_site.html`, and `config/urls.py:27-29` ignore `CompanyProfile` and hardcode `WEA Pharma`; `company.currency` is used in 0/170 templates while `ج.م` appears 904 times (154 files) and `#27bebe` appears 1,150 times (106 files).
- **Exact Affected Files:** `master_data/models.py` (`CompanyProfile`), `master_data/context_processors.py`, `master_data/formatting.py` (new), `master_data/templatetags/erp_tags.py`, `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `templates/settings/branding_settings.html`, `config/urls.py`, `master_data/pdf_core.py`, `master_data/excel_utils.py`, `notifications/formatters.py`, `static/js/notifications_client.js` (rename `wea_erp_*` storage keys with migration fallback), ~100 templates & service messages.
- **Required Migrations:** Additive fields on `CompanyProfile` (`short_name`, `tagline`, `currency_symbol`, `primary_color`, `export_prefix`, `country_code`, `phone_country_code`, `login_domain_suffix`, `week_start_day`, `default_timezone`), defaulting safely so existing WEA rows keep `WEA Pharma`, `EGP`, `ج.م`, `#27bebe`, `EG`, `+20`.
- **Tests & Acceptance Criteria:** Changing `CompanyProfile` to fictional name + `ر.س` + `#1d4ed8` renders new branding/currency/color across login, sidebar, admin, PDF invoice, Excel export, and notifications with zero hardcoded `WEA`/`ج.م`/`#27bebe`. | **Priority:** P1 | **Deps:** `P0-01`.

### `P1-02` — Configurable Module Entitlements (`EnabledModules`)
- **Problem & Root Cause:** Zero module-gating layer exists; 5 sidebar links bypass `can_access_module()`; `hr` directly queries `sales` and `inventory` without guards; `reports` does not filter sections by active modules.
- **Exact Affected Files:** `master_data/models.py` (`ModuleEntitlement` singleton), `master_data/module_registry.py` (new), `master_data/middleware.py` (new), `config/settings.py` (register middleware), `accounts/permissions.py:51-133`, `master_data/context_processors.py`, `master_data/views.py` (`home_view`), `accounts/views.py` (`role_create`/`role_edit`), `contacts/timeline_service.py:154`, `hr/services.py:327-337`, `hr/target_service.py:187`, `reports/engine.py:135`, `notifications/services.py`.
- **Required Migrations:** Additive `ModuleEntitlement` table (defaults all 12 modules to `True` on existing WEA DB for 100% backward compatibility; `bootstrap_company --package=...` sets exact purchased modules on fresh installs).
- **Tests & Acceptance Criteria:** Package test matrix tests all 5 commercial packages — direct URL access to disabled modules returns 404 even for SuperAdmin; sidebar, `/home/`, Contact 360°, Role Settings, and Reports cleanly omit disabled modules with 0 errors. | **Priority:** P1 | **Deps:** `P0-02`.

### `P1-03` — Restore Accounting Web UI (COA, Manual JE, Fiscal Periods, Financial Statements)
- **Problem & Root Cause:** `/finance/statements/` 302-redirects to `/finance/dashboard/` (`accounting/views.py:729-749`); `templates/accounting/statements.html` was deleted; COA, Manual JEs (also immutable in Admin), Fiscal Period/Year Closing, and `AccountingSettings` GL mappings have zero web UI.
- **Recommended Scope (Split Clearly: v1.0 Accounting Essentials vs. Deferred):**
  - **Mandatory for v1.0 Accounting Package:**
    1. Restore `/finance/statements/` & `/finance/statements/export/` with 6 tabs backed by existing `FinancialReportingService` (`Trial Balance`, `Monthly GL P&L`, `Balance Sheet`, `Cash Flow`, `Subledger Reconciliation`, plus new **`Account Ledger / كشف حساب أستاذ`** method) with HTML/PDF/Excel parity.
    2. Build ERP web UI for **Chart of Accounts** (`/finance/accounts/` list/tree + create/edit/toggle, protecting `is_system` accounts).
    3. Build ERP web UI for **Manual Journal Entries** (`/finance/journals/` list, detail, create balanced draft/post, reverse) reusing `AccountingPostingService`.
    4. Build ERP web UI for **Fiscal Years & Periods** (`/finance/periods/` list, create year, close/reopen period via `FiscalPeriodService`, plus **Year-End Closing Wizard** posting P&L net income to `3200 Retained Earnings` and setting `FiscalYear.is_closed=True`).
    5. Expose `AccountingSettings` GL account mappings (including `owner_drawings_account` `3400` and `grni_clearing_account` `2150`) and `cutover_date` inside `/settings/accounting/`.
    6. Remove dead `accounting:cashflow/view` permission and dead `payroll_expense_presentation` field (or wire explicitly).
  - **Explicitly Deferred (Decision #5 in Part E):** `RevenueVoucher`, `VendorBill`, and `accrued` expense settlement UI — keep backend-only/hidden until requested.
- **Exact Affected Files:** `accounting/urls.py`, `accounting/views.py`, `accounting/views_dashboard.py`, `accounting/reporting_service.py`, `accounting/posting_service.py`, `templates/accounting/{statements,accounts_list,journals_list,journal_form,journal_detail,periods_list}.html` (new), `templates/layouts/base.html`.
- **Tests & Acceptance Criteria:** End-to-end accounting test creates manual JE, views Trial Balance/P&L/BS/CF/Account Ledger/Subledger Recon in HTML/PDF/Excel, closes a period (blocking backdated posting), and runs Year-End Closing. | **Priority:** P1 | **Deps:** `P0-03`, `P0-07`.

### `P1-04` — Independent Installation, Deployment Portability & `bootstrap_company`
- **Problem & Root Cause:** `config/settings.py` hardcodes WEA/PythonAnywhere defaults, crashes in prod without R2, has no `CACHES`, rejects non-PA paths; `db_deploy_check` fails without Firebase FCM; `pdf_core.py` breaks without OS Arabic TTFs; `backup.py:109` crashes on MariaDB; no Docker/VPS/onboarding tooling.
- **Official v1.0 DB Support Scope:** **MySQL 8.0+ and MariaDB 10.6+** (SQLite for dev/tests only; PostgreSQL deferred to v1.1 due to `db_ops/` MySQL coupling).
- **Exact Affected Files:** `config/settings.py`, `master_data/pdf_core.py`, `master_data/db_ops/{backup,safety}.py`, `master_data/management/commands/db_deploy_check.py`, `master_data/management/commands/bootstrap_company.py` (new), `master_data/attachment_views.py` (`local_protected` serving), `Dockerfile` (new), `docker-compose.yml` (new), `.env.example` (new), `scripts/{deploy,backup,upgrade_instance}.sh` (new), `static/fonts/` (bundled Cairo/DejaVu Arabic TTF).
- **Key Implementation Details:**
  1. Support `MEDIA_STORAGE_MODE` in `('r2', 's3', 'local_protected', 'local_dev')`; make `ENABLE_PUSH_NOTIFICATIONS=False` default so `db_deploy_check` only requires Firebase when enabled.
  2. Configure env-driven `CACHES` (`REDIS_URL` -> RedisCache, fallback `DatabaseCache` in production so multi-worker rate limiting works reliably!).
  3. Detect MariaDB vs. MySQL in `backup.py:109` before passing `--set-gtid-purged=OFF`.
  4. Build idempotent `python manage.py bootstrap_company --name ... --currency ... --preset ... --package ... --admin-email ... --admin-password-env ...` initializing `CompanyProfile`, `ModuleEntitlement`, `DocumentSequence`, SuperAdmin user, canonical roles, industry classifications/templates, COA, and current `FiscalYear`.
  5. Ship Docker Compose stack (`app`, `db`, `redis`, `nginx`, `cron` sidecar running `process_push_queue`, `finalize_meeting_attendance`, `hr_detect_absences`, `db_backup`) while keeping `scripts/pa_safe_deploy.sh` untouched for WEA until WEA migrates.
- **Tests & Acceptance Criteria:** Clean Docker/isolated DB boot test runs `DJANGO_ENV=production migrate` -> `bootstrap_company` -> `db_deploy_check` -> renders Arabic PDF -> passes `/healthz/` without R2 or Firebase credentials. | **Priority:** P1 | **Deps:** `P0-01`, `P0-02`, `P1-01`, `P1-02`.

### `P1-05` — Local Compiled Frontend Assets (Zero Runtime CDN Dependencies)
- **Problem & Root Cause:** Runtime Tailwind Play CDN (`cdn.tailwindcss.com`), Google Fonts CDN (`Cairo` + `Material Symbols`), and global Leaflet 1.9.4 CDN break offline and add browser compilation overhead on every page load.
- **Exact Affected Files:** `package.json` & `tailwind.config.js` (new, dev build only), `static/css/app.min.css` (generated), `static/fonts/{cairo,material-symbols}/*.woff2`, `static/libs/leaflet/*`, `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `templates/{sales,purchases}/*_print.html`, `config/settings.py` (WhiteNoise `CompressedManifestStaticFilesStorage` option).
- **Key Details:** Load Leaflet locally ONLY on map-enabled pages via `{% block extra_head %}` instead of globally on every page; keep live OpenStreetMap tiles as optional external map tiles. Verify open-source licenses (SIL OFL for Cairo, Apache 2.0 for Material Symbols, BSD-2-Clause for Leaflet, MIT for Tailwind).
- **Tests & Acceptance Criteria:** App renders identically with zero external CDN requests (verified by template audit asserting 0 `cdn.tailwindcss.com` / `fonts.googleapis.com` / `unpkg.com` links). | **Priority:** P1 | **Deps:** `P1-01`.

### `P1-06` — Decouple Pharma Hardcoding & Implement Industry Presets
- **Problem & Root Cause:** `VisitTemplate.is_product_detailing_supported()` (`activities/models.py:293-329`) overrides the DB boolean with hardcoded pharma strings (`dr`/`pharmacy`/`طبيب`/`صيدلية`); `is_contact_eligible()` (`:249-260`) matches Arabic medical prefixes; `accounts` hardcodes `medical_rep` role name; `hr/models.py:12` hardcodes Egypt 14-digit NID regex; `master_data/views.py:1311-1474` locks geocoding to Egypt.
- **Exact Affected Files:** `activities/models.py`, `accounts/models.py`, `accounts/permissions.py`, `accounts/management/commands/setup_permissions.py`, `master_data/classification_service.py`, `master_data/industry_presets.py` (new), `master_data/views.py`, `hr/models.py`, `templates/catalog/products_list.html`, `templates/accounts/login.html`.
- **Required Code Changes:**
  1. `VisitTemplate.is_product_detailing_supported()` strictly returns `bool(self.enable_product_detailing)`.
  2. Replace hardcoded `medical_rep` string checks in `accounts/permissions.py` with `role.is_rep` / permissions; allow `bootstrap_company` to set role display names per preset (`مندوب مبيعات` vs `مندوب دعاية طبية`).
  3. Add `HRSettings.national_id_regex` (default Egypt 14-digit pattern for backward compatibility, configurable/blank for international staff) and `CompanyProfile.country_code` driving geocoding bounds in `master_data/views.py:1311-1474`.
  4. Gate pharma-only contact fields (`specialty`, `is_kol`, `customer_category` `HH..LL`) in UI behind `CompanyProfile.enable_pharma_fields` (default `True` on existing WEA DB, `False` on `general_wholesale` preset).
- **Tests & Acceptance Criteria:** Bootstrapping with `general_wholesale` preset shows zero medical terminology/specialties, honors `VisitTemplate.enable_product_detailing` strictly, and allows non-Egyptian IDs when configured. | **Priority:** P1 | **Deps:** `P1-02`, `P1-04`.

### `P1-07` — Commercial ERP Reports & Sales Report Reconciliation
- **Problem & Root Cause:** `reports/` has 0 Inventory, Purchase, Profitability/Margin, AR/AP Aging, or HR reports; Performance Overview & `financial_per_rep_statistics` count pending Sales Orders while `sales_and_returns` counts only `delivered`/`invoiced`; `reports/services.py:72` hardcodes Fri/Sat weekend.
- **Exact Affected Files:** `reports/services.py`, `reports/section_registry.py`, `reports/filter_registry.py`, `reports/engine.py`, `reports/migrations/0008_seed_commercial_reports.py` (new).
- **Required Code Changes:**
  1. Reconcile Sales Order status filter consistently across Performance Overview (`reports/services.py:278`), `build_financial_per_rep_breakdown` (`section_registry.py:113`), and `_handle_sales_and_returns` (`:677`) — report **Invoiced/Delivered Net Sales** as authoritative total and show **Pending Orders** as a separate non-additive metric!
  2. Read weekend days from `HRSettings.weekend_days` instead of hardcoded `(4, 5)`.
  3. Add 5 new allowlisted commercial report sections + built-in `ReportDefinition`s (gated by `EnabledModules`):
     - `inventory_valuation_and_lots` (Stock on hand, WAC valuation, low-stock, lot/expiry aging)
     - `sales_margin_breakdown` (Sales, COGS, Gross Profit & Margin % by Product, Category, Customer)
     - `ar_ap_aging_buckets` (0–30 / 31–60 / 61–90 / 90+ days for Customers & Suppliers)
     - `purchases_vendor_summary` (POs, Returns, Net Spend & Payments by Supplier)
     - `hr_attendance_payroll_summary` (Attendance rate, late/absent counts, Payroll cost by Department/Branch)
- **Tests & Acceptance Criteria:** HTML/PDF/Excel parity tests pass for all 5 new reports; sales totals reconcile 100% between Performance Overview, `financial_per_rep_statistics`, and `sales_and_returns`. | **Priority:** P1 | **Deps:** `P1-02`.

### `P1-08` — High-Impact Business Workflow Defects & Dead Settings Cleanup
- **Exact Scope & Verified Fixes:**
  1. **FEFO `InventoryLot` Deduction on Sales Orders (Zero Schema Change!):**
     - Reuse existing `InventoryMemoItem.batch_number` & `expiry_date` columns (`inventory/models.py:193-206`).
     - Add `InventoryLotService.allocate_fefo_lots(stock, qty, enforce_mandatory)` locking `InventoryLot.objects.select_for_update().filter(stock=stock, quantity__gt=0).order_by(F('expiry_date').asc(nulls_last=True), 'id')`. Deduct valid non-expired lots first (`expiry_date >= today` or `NULL`), creating one `InventoryMemoItem` per consumed lot slice. If `is_batch_mandatory=False` and lots < qty, unbatched stock covers remainder cleanly.
     - Wire into all **4** `SalesOrder` stock mutation paths (`_post_stock`, `_reverse_stock`, net-delta edit `sales/services.py:1118-1145`, and legacy dispatch/cancel `L1824, 1989`) while keeping WAC (`InventoryStock.product_cost`) 100% untouched!
     - Add a **Lots & Expiry** tab/drawer to `templates/inventory/stock_list.html`.
  2. **Customer Credit Limit Enforcement:** Add `SalesSettings.enforce_customer_credit_limit` (`'off'` / `'warn'` / `'block'`, default `'off'` for WEA compatibility) checked in `SalesOrderService.create_order` & `update_order` when `credit_limit > 0` and `current_balance + new_order_delta > credit_limit`.
  3. **Fix Contact UDF Save Path:** Import `ContactFieldSetting` in `contacts/views.py`, wire `extract_custom_values_from_post()` into `contact_create` (`L1003`) and `contact_edit` (`L1400`), and render active UDF inputs on create/edit forms.
  4. **Fix Contact Timeline Visit Rejection Filter:** Update `contacts/timeline_service.py:249` to `action__in=['approved', 'rejected', 'edited_reapproval_required']`.
  5. **Fix `detect_absences_for_date`:** Change `hr/attendance_service.py:1968` from `employment_end_date`/`termination_date` to `emp.leaving_date`, and filter `employment_status='active'` (`L1919`).
  6. **Fix Excel Importers (`master_data/excel_importers.py`):** Map Arabic `'شيك'` -> `'cheque'` (`L958`), validate required `category`/`sku_code`/`code` cleanly before save (returning row errors instead of 500 `IntegrityError`), and make `ImportBatchStore` directory configurable via `EXCEL_IMPORT_TMP_DIR` (or DB cache).
  7. **Fix Breadcrumbs (`master_data/breadcrumbs.py`):** Fix all 4 unregistered permission codenames (`L172-182, 237`) and 5 mismatched URL names (`notifications_inbox`, `report_detail`, `reports_settings_list`, `agreements_settings`, `r2_storage_settings`).
  8. **Fix Wallet Vaults & Vault Form Fields:** Complete `'wallet'` support across `treasury/views.py`, `treasury/admin.py`, and `templates/treasury/vault_form.html`, and expose `bank_name`, `account_number`, `iban`, and `gl_account` in `VaultService` & `vault_form.html`.
  9. **Prune/Hide All 36 Verified Dead Settings Fields:** Remove from Settings UI templates (and deprecate/drop in clean migration or hide behind comments with deprecation note) the **36 verified no-op fields** across `CompanyProfile` (5: `use_batch_number` [or wire to FEFO toggle!], `use_expiry_date`, `roles_can_stock_in/out/transfer`), `LocationSettings` (12), `SalesSettings` (11), and `PurchaseSettings` (8), plus `HRSettings.allow_visit_attendance_sync`. *(Keep `CompanyProfile.use_batch_number` & `use_expiry_date` ONLY if explicitly wired as the master FEFO toggle in item 1 above!)*
- **Tests & Acceptance Criteria:** Comprehensive FEFO test (multi-batch sale -> partial return -> net-delta edit -> cancel restores exact lots while WAC stays exact); credit limit block test; UDF round-trip test; timeline rejection visibility test; absence detection respects `leaving_date`; zero unwired toggles visible in Settings UI. | **Priority:** P1 | **Deps:** `P0-07`.

### `P1-09` — Commercial Documentation & Clean Release Packager
- **Exact Affected Files:** Rewrite `docs/{README,ARCHITECTURE,AUTHORIZATION,BUSINESS_LOGIC,API_REFERENCE,DEPLOYMENT,TESTING,UI_UX_GUIDE}.md`; create `docs/{USER_GUIDE_AR,ADMIN_GUIDE_AR,UPGRADE_RUNBOOK,SOURCE_DELIVERY_GUIDE}.md`; create `scripts/build_customer_release.py` (automated leak verification + clean tarball/Docker manifest builder) and optional `master_data/license_service.py` (offline Ed25519 manifest verifier for Option A).
- **Acceptance Criteria:** `scripts/build_customer_release.py` fails automatically if any WEA string, `.xlsx`, `media/`, `.env`, `db.sqlite3`, or internal report is present; a fresh engineer can deploy from `docs/DEPLOYMENT.md` alone. | **Priority:** P1 | **Deps:** `P0-01`, `P1-01`..`P1-08`.

---
# Part D — Stage-by-Stage Roadmap, Package Strategy & Testing Plan

## D.1 Dependency-Aware Implementation Sequence (Stages 1–7)

> **Sequence Adjustment vs. Phase 1:** We split Stage 1 into **Stage 1A (Fix 18 Baseline Test Regressions first)** and **Stage 1B (P0-02..P0-09 Security & Financial Integrity)** so every P0 edit is guarded by a 100% passing 1,225-test baseline! We also place **Stage 6A (Commercial Reports + Operational Fixes + FEFO)** before or in parallel with **Stage 6B (Accounting GL Web UI)** so Packages 1 & 2 can launch commercially without waiting on full GL UI if approved (Decision #3).

| Stage | Tasks Included | Affected Modules | Prerequisites | Complexity | Required Testing & Completion Criteria | Approval Gate |
|---|---|---|---|---|---|---|
| **Stage 1A: Baseline Green** | Fix 3 real bugs (`accounts.0025–0027` + `0029_deduplicate_erp_permissions`, `report_groups_settings.html` split tags, `hr/views.py:107` `?status=all`) + 3 stale tests | `accounts`, `hr`, `master_data`, `activities`, `treasury`, `reports` | None | Small | **1,225/1,225 Django tests + 15/15 JS tests PASS (0 failures, 0 errors)** | None (Safe to start immediately) |
| **Stage 1B: P0 Security & Integrity** | `P0-02` (clean-slate `migrate`), `P0-03` (expense approval bypass), `P0-04` (Contact/Account `CASCADE`->`PROTECT`), `P0-05` (vault reversal allowlist), `P0-06` (13 open redirects, started-visit edit, POST logout, password-reset session revocation, scope/limit/audit-search guards), `P0-07` (EOS GL, opening balance filter, vendor installment lock, backdated SO date, PO AJAX, tax-after-discount, GRNI), `P0-08` (notification dedupe + queue prune), `P0-09` (MySQL unique sentinels + `DocumentSequence`) | `accounts`, `accounting`, `activities`, `contacts`, `hr`, `master_data`, `notifications`, `purchases`, `sales`, `treasury` | Stage 1A | Large | Full 1,225+ suite + new `tests_security_p0.py` + 6-subledger GL reconciliation = 0.00 variance + `DJANGO_ENV=production migrate` clean-install test | **Gate 1:** CPA sign-off on GRNI (`2150`) & tax-after-discount default |
| **Stage 2: WEA Isolation & Clean Product Repo** | `P0-01` — Neutralize `CompanyProfile` defaults & print templates, remove `#6489`/auto-`'WEA'`/`@wea.com`/branch GPS; create clean squashed commercial repo excluding `wea_data/`, WEA commands, `__حسابات WEA 2027_.xlsx`, 86 `media/*`, and internal docs | `master_data`, `contacts`, `catalog`, `accounts`, `hr`, `templates/*`, Git repo | Stage 1B | Medium | Automated leak-scanner asserts **0** WEA PII/media/`.xlsx` hits in clean product repo; WEA repo stays intact & untouched | **Gate 2:** Approval of Decision #2 (separate clean product repo) |
| **Stage 3: White-Labeling & Local Assets** | `P1-01` (branding chrome, CSS `--brand-*` tokens, `{% money %}` / `currency_symbol` replacing 904 `ج.م` & 1,150 `#27bebe`, `export_prefix`) + `P1-05` (local Tailwind CLI build, self-hosted Cairo/Material Symbols/Leaflet, bundled Arabic PDF TTF fonts) | `master_data`, `templates/*`, `static/*`, `config/urls.py`, `notifications` | Stage 2 | Large | Multi-brand test swaps name/logo/currency/color; 0 external CDN tags; Arabic PDF renders cleanly without OS fonts | **Gate 3:** Approval of Decision #1 (product brand name, logo & default color) |
| **Stage 4: Module Entitlements & Industry Presets** | `P1-02` (`ModuleEntitlement`, middleware, `has_perm_or_admin` + `can_user_access_module` gate before superuser, `/home/`, Contact 360°, HR `sales`/`inventory` guards, Role Settings, Reports) + `P1-06` (remove pharma template-name overrides, configurable NID regex & geocoding country, 4 data-driven presets) | `master_data`, `accounts`, `activities`, `contacts`, `hr`, `reports`, `notifications`, `config/settings.py` | Stage 3 | Large | All 5 commercial package configs pass end-to-end; direct URL to disabled module returns 404 even for SuperAdmin | None |
| **Stage 5: Independent Deployment & Onboarding** | `P1-04` (clean `config/settings.py`, `local_protected` + R2/S3 storage, optional FCM, Redis/DB `CACHES`, MariaDB `backup.py` fix, `bootstrap_company` CLI, `Dockerfile`, `docker-compose.yml` + cron sidecar, generic `deploy.sh`/`upgrade_instance.sh`) | `config`, `master_data`, `scripts/*`, `Dockerfile`, `docker-compose.yml` | Stage 4 | Large | Fresh `docker compose up` + `bootstrap_company` boots in <5 min on MySQL 8 & MariaDB 10.6 without R2/FCM; passes `/healthz/` & `db_deploy_check` | **Gate 4:** Approval of Decision #4 (Option A hosting/licensing policy) |
| **Stage 6A: Commercial Workflows & Reports** | `P1-07` (reconcile Sales report status + 5 commercial ERP reports) + `P1-08` (Sales FEFO lot deduction + Lots UI, credit limit enforcement, UDF save fix, timeline actions, absence `leaving_date`, Excel importers, breadcrumbs, wallet vaults, prune 36 dead settings) | `reports`, `inventory`, `sales`, `contacts`, `hr`, `treasury`, `master_data` | Stage 4 | Very Large | FEFO sale/edit/return/cancel preserves exact lots & WAC; all 5 new reports pass HTML/PDF/Excel parity; 0 dead settings in UI | None *(Packages 1 & 2 ready for early commercial launch after 6A!)* |
| **Stage 6B: Accounting Web UI Restoration** | `P1-03` (restore `/finance/statements/` 6 tabs + Account Ledger, COA CRUD UI, Manual JE create/post/reverse UI, Fiscal Period/Year Closing UI, `AccountingSettings` GL mapping UI, remove dead `accounting:cashflow/view` & `payroll_expense_presentation`) | `accounting`, `templates/accounting/*`, `templates/layouts/base.html` | Stage 1B, Stage 4 | Very Large | Full accounting lifecycle test (COA -> Manual JE -> TB/P&L/BS/CF/Ledger/Subledger Recon HTML/PDF/Excel -> Period Close -> Year-End Close) | **Gate 5:** Approval of Decision #3 & #5 (Accounting UI launch scope + backend-only models) |
| **Stage 7: Multi-Package QA, MySQL CI & Clean Release** | `P1-09` (rewrite technical docs, author Arabic User/Admin/Deploy guides, `scripts/build_customer_release.py`, optional Ed25519 manifest) + MySQL 8.0 CI workflow + cross-package regression matrix | `docs/*`, `scripts/*`, `.github/workflows/*`, test suites | Stages 5, 6A, 6B | Medium | 100% pass on **real MySQL 8.0** + MariaDB 10.6 + Node JS tests; release builder passes zero-leak check across Option A & B | **Final v1.0 Release Gate** |

### Deferred Backlogs (Do NOT Delay v1.0)
- **P2 (v1.1 Commercial Amplifiers):** Wire catalog `ProductPriceList`/`ProductVolumeDiscountTier`/multi-UOM (`P2-01`), Quotations & partial deliveries (`P2-02`), 10 N+1/in-memory scaling bottlenecks (`P2-03`), financial double-submit idempotency tokens (`P2-04`), Egypt payroll income tax/statutory social insurance & EOS UI (`P2-05`), PDC cheques & bank reconciliation (`P2-06`), giant view refactoring & Django Forms (`P2-07`), UI token/terminology consolidation (`P2-08`), remaining 12 JS module unit tests (`P2-09`), dead-model removal (`P2-10`), PostgreSQL `db_ops` support.
- **P3 (v2.0+ Verticals):** Egyptian ETA E-Invoicing (`P3-01`), Full English LTR i18n (`P3-02`), Multi-Currency/FX (`P3-03`), Retail POS (`P3-04`), Fixed Assets/Budgets (`P3-05`), Manufacturing/BOM (`P3-06`), JWT/Offline Mobile API (`P3-07`), WhatsApp/Customer Portal (`P3-08`).

## D.2 Commercial Package Engineering & Testing Matrix

| Package | Required `EnabledModules` | Optional Add-Ons | Launch Ready After | Mandatory Package Test Scenario |
|---|---|---|---|---|
| **1. CRM & Field Force** | `core`, `contacts`, `activities`, `reports` | `catalog`, `push_notifications` | **Stage 5** | Create customer -> Bulk plan -> GPS start/end -> Performance Overview & PDF/Excel; verify `/sales/`, `/purchases/`, `/inventory/`, `/finance/`, `/hr/` all return 404. |
| **2. Commercial Trading ERP** | `core`, `contacts`, `catalog`, `inventory`, `sales`, `purchases`, `treasury`, `reports` | `push_notifications` | **Stage 6A** | PO -> Stock -> Vendor Payment -> Sales Order (credit limit + FEFO optional) -> Collection -> Commercial Reports (Inventory/Margin/Aging); verify `/visits/`, `/finance/`, `/hr/` return 404. |
| **3. Complete Distribution ERP** | Package 2 + `activities` + `accounting` | `push_notifications` | **Stage 6B** | Full Order-to-Cash + Procure-to-Pay + Field GPS Visits + Operating Expenses + Financial Dashboard + GL Statements (0.00 reconciliation variance); verify `/hr/` returns 404. |
| **4. HR & Financial Management** | `core`, `hr`, `treasury`, `accounting` | `push_notifications` | **Stage 6A/6B** | Employee -> GPS Attendance -> Auto-Penalty -> Leave -> Advance -> Payroll Run -> Vault Disbursement -> Expense Voucher -> Financial Dashboard; verify HR offboarding & targets work cleanly with `sales`/`inventory` disabled! |
| **5. Complete ERP + CRM** | **All 12 modules** | — | **Stage 7** | Full cross-module integration across all 13 apps on MySQL 8.0 with 0.00 GL variance. |

## D.3 Comprehensive Verification & Testing Strategy
1. **Financial Integrity Suite:** Double-entry `DR == CR`, 6-account subledger reconciliation (`1110/1120/1130`, `1200`, `1300`, `1400`, `2100`, `2200`), GRNI clearing, EOS `payroll_only` advance balance, backdated SO/PO dates, concurrent vendor installment allocation (`TransactionTestCase`), tax-after-order-discount on new orders (preserving historical orders untouched), immutable reversals.
2. **Security Suite:** Direct URL access to disabled modules (including SuperAdmin), expense edit approval-threshold bypass, vault manual reversal allowlist, 13 open redirect vectors (external + `//evil.com`), GET `/logout/` -> 405, password-reset session invalidation, `visit_edit` POST on `'started'`, `audit_logs` search non-superadmin -> 403, `customers_search_api?limit=` bounds, DataScope cross-area IDOR checks.
3. **Productization & Clean-Install Suite:** Empty DB -> `DJANGO_ENV=production migrate` -> `bootstrap_company` across all 4 industry presets and all 5 commercial packages; white-label swap (branding/currency/theme); `local_protected` storage without R2; boot without Firebase FCM; zero-CDN HTML check; Arabic PDF rendering check.
4. **Database Matrix:** Minimum viable CI matrix = **MySQL 8.0** (primary production target — runs full suite including partial-constraint replacement & `select_for_update`), **MariaDB 10.6** (backup/restore + smoke suite), **SQLite** (fast local dev feedback).
5. **Frontend & Regression Suite:** Expand `node --test` to cover `smart_select.js`, `notifications_client.js`, `order_form_calc.js`, `area_brick_multiselect.js`; verify RTL mobile views, drawers, modals, camera uploads, and PDF/Excel exports across all 16 core workflows.

---

# Part E — Unresolved Decisions Register

| # | Decision | Available Options | Recommended Option | Reason & Technical Consequence | Approval Required? | Can Proceed Without Decision? |
|---|---|---|---|---|---|---|
| **1** | **Commercial Product Brand Name, Logo & Default Primary Color** | A. Generic Arabic/English brand (e.g., `Nizam ERP` / custom chosen name) + Teal `#0d9488`<br>B. Neutral placeholder `"ERP System"` until finalized | **Option A** (owner supplies final brand before Stage 3/Phase 4) | Affects default logo, `<title>`, Docker image name, package repo name, and Phase 4 landing page. Neutral placeholders work cleanly through Stages 1–2. | **Yes** | **Yes** for Stages 1–2; needed before Stage 3 & Phase 4 |
| **2** | **Repository Strategy (Single Repo vs. Separate Clean Product Repo)** | A. Keep one repo with WEA legacy layer<br>B. **Separate clean squashed Commercial Product repo** while retaining existing `WEA` repo independently | **Option B** | Eliminates 100% of Git history PII leakage (`__حسابات WEA 2027_.xlsx`, 86 `media/*` files) for Option B source deliveries and keeps live WEA deployment completely unrisked. | **Yes** | **Yes** for Stage 1; **required before Stage 2** |
| **3** | **First Commercial Launch Scope (Staged vs. All-in-One v1.0)** | A. Launch **Packages 1 & 2** (Field CRM & Commercial Trading ERP) after Stage 6A, then ship Accounting GL UI (`Stage 6B`) in v1.0.1<br>B. Wait for **Stage 6B** (Full Accounting GL UI) to launch all 5 packages together | **Option A** | Gets commercial revenue flowing ~3–4 weeks sooner using the strongest verified modules while Stage 6B completes COA/JE/Statements UI cleanly without rushing financial code. | **Yes** | **Yes** (Stages 1–5 are identical for both!) |
| **4** | **Option A (No-Source-Code) Hosting & IP Protection Policy** | A. Exclusively vendor-managed VPS/cloud (customer gets domain + full DB backups, no SSH root)<br>B. Also allow customer on-prem Linux servers (requires Docker + offline Ed25519 license + contractual IP protection; optional Nuitka) | **Option A** (with Option B by enterprise contract only) | Pure Python on customer-root servers cannot be 100% technically protected; vendor-managed isolated VPS gives 100% source privacy + zero-friction upgrades while preserving customer data ownership. | **Yes** | **Yes** through Stage 4; needed before Stage 5 packaging |
| **5** | **Disposition of 6 Backend-Only Models (`RevenueVoucher`, `VendorBill`, `accrued` expenses, `EndOfServiceSettlement`, `VisitSampleItem`, `VisitExpense`)** | A. Keep backend-only/hidden in v1.0 and build UI in v1.1 (`P2`)<br>B. Build full web UI for all 6 in v1.0 | **Option A** (except fix the EOS GL imbalance bug in `P0-07` now!) | Prevents massive v1.0 scope creep; keeps the financial & field core focused on proven production workflows. | **Yes** | **Yes** (Stages 1–6A unaffected) |
| **6** | **Accounting Policy Sign-Off (GRNI `2150` & Tax-After-Order-Discount)** | A. Implement configurable GRNI clearing account `2150` + opt-in `apply_tax_after_order_discount=True` for new installs (`False` on WEA)<br>B. Require simultaneous PO stock+invoice when `auto_post=True` | **Option A** (reviewed by external CPA) | Keeps `1300 Inventory` GL reconciled at 0.00 variance even when POs are received before invoicing, and complies with Egyptian VAT on discounted invoices without altering historical WEA records. | **Yes (CPA)** | **Yes** for Stage 1A; confirm before Stage 1B `P0-07` |
| **7** | **Commercial Pricing Variables (for Phase 4 Calculator)** | Supply `P_CORE`, `P_MOD[k]`, `M_SOURCE` (1.8x–2.5x), `S_SETUP`, `R_ANNUAL` | Owner commercial input | Required only for Phase 4 landing page calculator; zero impact on Phase 2 engineering. | **Yes** | **Yes** (Phase 2 completely unblocked) |

---

# Part F — Explicit Instructions for the Phase 2 Implementation Agent

Every AI coding agent executing Phase 2 MUST obey these engineering guardrails without exception:

1. **Read First:** Read `AGENTS.md`, `docs/productization-audit/PHASE_2_IMPLEMENTATION_PLAN.md`, and the target app's models/services/views/tests before editing a single line.
2. **Stage-by-Stage Discipline:** Implement **one stage at a time** (starting with Stage 1A -> Stage 1B). Do NOT mix P1 refactoring into P0 bugfix commits. Verify 100% passing tests at the end of every stage before advancing.
3. **Database & WEA Safety Rules:**
   - **NEVER** connect to or migrate the live production MySQL database (`Projecting$WEA`).
   - **NEVER** alter existing WEA database rows during schema migrations (new settings/defaults must be strictly additive and backward-compatible).
   - **NEVER** run destructive Git history rewrites on the existing `WEA` repository.
   - All automated tests MUST run against isolated test databases (`DB_ENGINE=sqlite` locally; MySQL 8.0 test container in CI).
4. **Migration Rules:**
   - Every schema or data migration must be reversible (`reverse_code` provided) and safe on **both** an empty database (`DJANGO_ENV=production migrate`) AND a populated database.
   - Never call `setup_permissions` unconditionally inside migrations; use `sync_registered_permissions()` + empty-DB-only initial role seeding.
   - Run `python manage.py makemigrations --check --dry-run` after every change.
5. **Authorization, Security & Service-Layer Rules:**
   - Enforce permissions, DataScope (`ScopeResolutionService`), approval thresholds, and `is_module_enabled()` **in the service layer and view decorators/middleware** — never rely solely on hiding buttons in templates.
   - Wrap all multi-table financial, stock, payroll, and sequence mutations in `@transaction.atomic` with canonical-order `select_for_update()` locking.
   - Preserve `EXPLICIT_ROLE_ONLY_PERMISSIONS` (zero SuperAdmin auto-bypass) on vault overdraft and vault zero-settlement.
   - Use `master_data/url_utils.py::safe_redirect_url()` for ALL dynamic `next`/`HTTP_REFERER` redirects (rejecting external hosts and `//` protocol-relative URLs).
   - Never use `timezone.now().date()` for Cairo business dates — always use `timezone.localdate()`.
   - Log all mutations to `SecurityAuditLog` via `AuditLogService`.
6. **Financial & Inventory Integrity Rules:**
   - Maintain strict `Decimal` precision (`ROUND_HALF_UP`, `0.01`), `|unlocalize` on numeric HTML inputs, and `parse_decimal_input()` on backend decimal parsing.
   - Never physically delete `Collection`, `VendorPayment`, `VaultTransaction`, or `JournalEntry` rows — always use audited immutable reversals.
   - Keep `InventoryLot` FEFO allocation strictly decoupled from WAC (`InventoryStock.product_cost`) so COGS and `GL 1300` remain 100% consistent.
7. **Admin Panel & Code Quality Rules:**
   - Keep Django Admin aligned with domain services (`ImmutableAdminMixin`, `ProtectedMasterAdminMixin`, `ControlledServiceDeleteAdminMixin`) so Admin can never bypass business invariants.
   - Do not introduce Django REST Framework, Celery, or a heavy JS SPA framework; keep the existing Django MTV + vanilla JS + compiled Tailwind architecture clean and maintainable.
   - Keep Arabic RTL compact UI conventions (`docs/UI_UX_GUIDE.md`) and avoid native browser `alert()`/`confirm()`.
8. **Testing & Documentation Rules:**
   - Never claim a test passed unless you actually executed it and observed green output.
   - Run `python manage.py test` (relevant apps + full suite at stage completion) AND `node --test static/js/tests/*.mjs`.
   - Update `docs/` and `AGENTS.md` whenever behavior, permissions, settings, or APIs change.
   - **Never** start Phase 3 (Demo DB/screenshots) or Phase 4 (Stitch landing page) during Phase 2.


# Phase 2 — Stage 1A Implementation Report: Baseline Stabilization & Test Regression Fixes

> **Stage:** Stage 1A — Baseline Green
> **Date:** 2026-12-25
> **Status:** **COMPLETE** (1,225 / 1,225 Django tests PASS, 15 / 15 Node.js JS tests PASS, 0 failures, 0 errors)
> **Database Safety:** All checks and tests ran strictly on isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`). Zero production or `wea_local` records were accessed or modified.

---

## 1. Implementation Summary

Stage 1A resolved all **18 baseline test regressions** (14 errors + 4 failures) through **3 real application fixes** and **3 stale test corrections**, with **zero new migrations** and zero unintended changes to business logic, financial posting, permissions enforcement, DataScope, or production configuration.

| # | Area | Baseline State | Classification | Fix Applied |
|---|---|---|---|---|
| 1 | 13 `treasury.tests.VaultBalanceExceedingPaymentTestCase.*` errors (`MultipleObjectsReturned`) | 13 Errors | **Real Migration Seeding Bug + Non-Specific Test Lookup** | Updated `accounts/migrations/0025`, `0026`, `0027` to use lookup-first (`Permission.objects.filter(codename=...).order_by('id').first()`, matching `0028`) so fresh DBs/test runs never duplicate the 8 ERP namespaced codenames across `ContentType`s; updated `treasury/tests.py:1027` to call canonical `sync_registered_permissions()`. |
| 2 | `reports.tests.test_visit_analytics_phase2...test_security_tampered_and_malformed_query_params` (`TemplateSyntaxError` on `GET /home/settings/report-groups/`) | 1 Error | **Real Production Template Bug (HTTP 500)** | Joined 5 split multi-line Django template tags (`{{ g.display_order }}`, `{{ at }}`, `{% else %}`, `{% endif %}`) onto single lines in `templates/settings/report_groups_settings.html:49-50, 71-72, 112-113, 167-170`. |
| 3 | `hr.tests_improvements...test_employees_list_defaults_to_active_and_respects_all_and_specific_status` (`/hr/employees/?status=all` returning `'active'`) | 1 Failure | **Real Application Filter Bug** | Updated `hr/views.py:107` (`_resolve_employee_status_filter`) to call `parse_multi_str(request.GET, 'status', exclude_values=('',))` so explicit `?status=all` is preserved while omitting `status` still defaults to `['active']`. |
| 4 | `activities.tests.VisitsScopeGbsTests.test_02_contact_and_address_brick_relationships` | 1 Failure | **Stale Test** | Replaced retired `'customer_category': 'A'` with valid current `'HL'` (`contacts/constants.py:10-14`, `contacts.0016`) at `activities/tests.py:5128`. |
| 5 | `master_data.tests_contact_classifications...test_contact_create_edit_and_admin_enforce_validation` | 1 Failure | **Stale Test** | Replaced retired `'customer_category': 'A'` with `'HL'` at `master_data/tests_contact_classifications.py:224, 238, 262`. |
| 6 | `activities.tests_plan_editing_and_copy...test_multiselect_and_smart_search_filters_on_edit_and_copy_pages` | 1 Failure | **Stale Test** | Updated `activities/tests_plan_editing_and_copy.py:795` to assert `'choice_multiselect.js'` and `'data-alias-account-type="1"'` instead of retired `'account_type_multiselect.js'`. |

---

## 2. Permission Safety Analysis (Task 1)

- **Root Cause Verified:** All 269 ERP permissions in `accounts/permission_registry.py` use globally unique namespaced codenames (`<module>:<resource>/<action>` or `module:<module>`), distinct from Django's built-in `add_*/change_*/delete_*/view_*` per-model permissions.
- **Why Duplicates Occurred on Fresh DBs / Tests:**
  - `accounts/migrations/0005` & `0011` invoke `sync_registered_permissions()` (`accounts/management/commands/sync_permissions.py:22-63`), which creates all 269 catalog permissions under their respective module `ContentType` (`hr.employee`, `contacts.contact`, `accounting.account`, etc.).
  - Subsequently, `accounts/migrations/0025`, `0026`, and `0027` called `Permission.objects.update_or_create(codename=..., content_type=role_ct, ...)`, inserting a second unintended row under `ContentType(accounts, role)` for **8 namespaced ERP codenames** (`hr:employees/delete`, `contacts:contacts/add_address`, `accounting:expenses/edit`, `accounting:expenses/delete`, `hr:attendance/view_gps_details`, `hr:attendance/delete`, `hr:attendance/run_absence_detection`, `hr:leaves/export`).
  - `accounts/migrations/0028` had already adopted the safe lookup-first pattern (`Permission.objects.filter(codename=codename).order_by('id').first()`).
  - Simultaneously, `treasury/tests.py:1037-1042` looped over all 269 registered permissions calling an unqualified `Permission.objects.get_or_create(codename=p['codename'], defaults={'content_type': vault_ct})`, triggering `MultipleObjectsReturned`.
- **Why No New Migration (`0029`) Was Added:** On existing live WEA installations, `0005` and `0011` ran historically before those 8 codenames existed in the catalog, so `0025`–`0027` inserted them once without creating duplicates. Fixing `0025`–`0027` to match `0028` prevents duplicates on all fresh DBs/test runs, and updating `treasury/tests.py` to use `sync_registered_permissions()` guarantees canonical `ContentType` lookups while preserving 100% of existing production permissions, role assignments, user assignments, and DataScope behavior.

---

## 3. Files Modified & Added

### Modified Files (9)
1. `accounts/migrations/0025_seed_hr_employee_delete_permission.py` — lookup-first permission resolution matching `0028`.
2. `accounts/migrations/0026_add_address_and_expense_crud_permissions.py` — lookup-first permission resolution matching `0028`.
3. `accounts/migrations/0027_seed_hr_attendance_leave_granular_permissions.py` — lookup-first permission resolution matching `0028`.
4. `treasury/tests.py` — replaced unqualified `Permission.objects.get_or_create(codename=...)` loop with `sync_registered_permissions()`.
5. `templates/settings/report_groups_settings.html` — joined 5 split Django template tags onto single lines (zero functional/UI changes).
6. `hr/views.py` — passed `exclude_values=('',)` to `parse_multi_str(request.GET, 'status', ...)` inside `_resolve_employee_status_filter`.
7. `activities/tests.py` — updated stale `'customer_category': 'A'` -> `'HL'`.
8. `master_data/tests_contact_classifications.py` — updated 3 stale `'customer_category': 'A'` -> `'HL'`.
9. `activities/tests_plan_editing_and_copy.py` — updated stale `'account_type_multiselect.js'` assertion -> `'choice_multiselect.js'` + `'data-alias-account-type="1"'`.

### Added Files (1)
- `docs/productization-audit/PHASE_2_STAGE_1A_IMPLEMENTATION_REPORT.md` (this report).

### Migrations Added
- **None (0 new migrations).** `python manage.py makemigrations --check --dry-run` reports `No changes detected`.

---

## 4. Empirical Verification Results

| Check / Suite | Environment | Result | Details |
|---|---|---|---|
| **Baseline Focused Capture (Pre-Fix)** | In-memory SQLite | `FAILED (failures=4, errors=14)` | 18/18 regressions reproduced in 5.067s |
| **Focused Regression Suite (Post-Fix)** | In-memory SQLite | **PASS (`OK`)** | `Ran 18 tests in 20.325s` (0 failures, 0 errors) |
| **Django System Check** | In-memory SQLite | **PASS** | `System check identified no issues (0 silenced).` |
| **Migration Consistency Check** | In-memory SQLite | **PASS** | `No changes detected` |
| **Full Node.js JS Test Suite** | Node `node:test` | **PASS** | `15 / 15 passed` (0 failed, 142.7ms) |
| **Full Django Automated Suite** | In-memory SQLite | **PASS (`OK`)** | **`Ran 1225 tests in 715.463s` (0 failures, 0 errors)** |

---

## 5. Compatibility & Regression Assessment
- **Existing WEA Installations:** 100% compatible. Migrations `0025`–`0027` are already recorded as applied on existing DBs; `templates/settings/report_groups_settings.html` fixes a real HTTP 500 bug on `/home/settings/report-groups/`; `hr/views.py:107` restores `/hr/employees/?status=all` without altering the shared `parse_multi_str` default for any other app.
- **Unaffected Domains:** Zero edits to `sales`, `purchases`, `inventory`, `treasury/services.py`, `accounting`, `notifications`, `accounts/permissions.py`, `accounts/scope_service.py`, `hr/payroll_service.py`, or `config/settings.py`.
- **Documentation / `AGENTS.md`:** No behavioral contract in `AGENTS.md` changed (all fixes restored already-documented behavior), so `AGENTS.md` required no edits in Stage 1A.


# Phase 2 — Stage 1B Implementation Report: Critical Security, Migration Safety & Business Data Integrity

> **Stage:** Stage 1B (`P0-02`, `P0-03`, `P0-04`, `P0-05`, `P0-06`)
> **Date:** 2026-12-25
> **Status:** **COMPLETE**
> **Database Safety:** All migrations, checks, and tests ran strictly against isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`). Zero production (`Projecting$WEA`) or `wea_local` records were touched.

---

## 1. Executive Summary

Stage 1B eliminated all critical migration-safety, financial-authorization, historical-data-integrity, vault-reversal, and web-security vulnerabilities identified in Phase 1 & Phase 2A (`P0-02` through `P0-06`), adding **18 dedicated Stage 1B regression tests** (total suite: **1,243 Django tests + 15 Node.js JS tests**) and **3 additive, reversible `on_delete=PROTECT` migrations** (`activities.0033`, `sales.0016`, `treasury.0014`).

---

## 2. P0-02 — Clean-Slate Production Migration Safety & Stage 1A Verification

- **Implementation:**
  - Added `bootstrap_permissions_for_migration()` in `accounts/management/commands/setup_permissions.py`.
  - Updated `accounts/migrations/0005_seed_erp_permissions.py` and `accounts/migrations/0011_seed_phase2_permissions.py` to call `bootstrap_permissions_for_migration()` instead of `call_command('setup_permissions', no_audit=True)`.
  - Behavior: Always registers missing ERP catalog permissions non-destructively via `sync_registered_permissions()`; provisions the 5 canonical roles ONLY when `Role.objects.count() == 0` (empty DB — including clean-slate `DJANGO_ENV=production migrate`); preserves all existing roles, custom roles, permissions, and DataScopes on populated DBs.
  - Preserved the CLI `SAFETY BLOCK` in `Command.handle()` so manually running `python manage.py setup_permissions` under `DJANGO_ENV=production` without `--force-reset-roles --confirm-reset` still raises `CommandError`.
- **Stage 1A Permission Migration Safety Verification:** Confirmed `accounts/migrations/0025`–`0027` (lookup-first matching `0028`) run idempotently on fresh DBs without creating duplicate `auth_permission` rows for the 8 ERP namespaced codenames, while leaving already-applied production DBs untouched. No unnecessary `0029` cleanup migration was introduced.

---

## 3. P0-03 — Expense Approval Security

- **Authorization Tightening (`accounting/views.py`):**
  - `expense_edit` (`L457`) tightened from `['accounting:expenses/edit', 'accounting:expenses/create']` -> strictly `'accounting:expenses/edit'`.
  - `expense_delete` (`L609`) tightened from `['accounting:expenses/delete', 'accounting:expenses/reverse']` -> strictly `'accounting:expenses/delete'`.
- **Service-Layer Enforcement (`accounting/services.py`):**
  - `ExpenseService.update_expense()` now checks `AccountingSettings.require_expense_approval_above` against the final `voucher.amount` and `has_perm_or_admin(user, 'accounting:expenses/approve') + can_user_access_object(user, voucher, 'approve')`.
  - Raising an already-`posted` voucher above threshold without approval permission raises `ValidationError` (atomic rollback; zero vault/GL corruption). Raising a `draft` voucher above threshold transitions it cleanly to `pending_approval`.
  - `ExpenseService.approve_expense()` now enforces `accounting:expenses/approve` + `can_user_access_object(..., 'approve')` inside the service itself (blocking unauthorized direct service calls).
- **UI Consistency (`templates/accounting/expenses_list.html`):** Aligned mobile card actions (`L243-260`) with desktop: wrapped in `{% if v.pk in manageable_ids %}`, gated Edit on `can_edit` (not `can_create`), Delete on `can_delete` (not `can_reverse`), and added Cancel for `draft`/`pending_approval`.

---

## 4. P0-04 — Contact Deletion & Historical/Financial Data Integrity

- **Protected Foreign Keys (3 Additive Migrations):**
  - `activities/models.py` (`activities.0033_protect_contact_history_fks`): `Agreement.customer`, `Visit.contact`, `PlannedVisitItem.contact` changed from `CASCADE` -> `PROTECT`.
  - `sales/models.py` (`sales.0016_protect_contact_history_fks`): `CustomerAccount.customer`, `CustomerTransaction.account` changed from `CASCADE` -> `PROTECT`.
  - `treasury/models.py` (`treasury.0014_protect_contact_history_fks`): `VendorAccount.supplier`, `VendorTransaction.account`, `VendorInstallment.transaction` changed from `CASCADE` -> `PROTECT`.
- **Centralized Safe Deletion Service (`contacts/services.py::delete_contact_safely`):**
  - Inside `@transaction.atomic` with `select_for_update()`, checks all blocking relations (`Visit`, `PlannedVisitItem`, `Agreement`, `SalesOrder`, `SalesReturnOrder`, `Collection`, `PurchaseOrder`, `PurchaseReturnOrder`, `VendorPayment`, `ExpenseVoucher`, `VendorBill`, and non-empty `CustomerAccount`/`VendorAccount` with any transaction or non-zero balance).
  - Blocks deletion with an explicit Arabic `ValidationError` listing the blocking record types and guiding the user to deactivate (`status='inactive'`) instead.
  - Safely deletes empty zero-balance auto-created `CustomerAccount`/`VendorAccount` shells so unused newly created contacts remain deletable, and logs `SecurityAuditLog`.
- **Unified Entry Points:** Wired `contacts/views.py::contact_delete` AND `contacts/admin.py::ContactAdmin` (`delete_model` & `delete_queryset`) to `delete_contact_safely()`.

---

## 5. P0-05 — Vault Transaction Reversal Protection (Explicit Allowlist)

- **Centralized Allowlist (`treasury/services.py::TreasuryService.MANUALLY_REVERSIBLE_VAULT_TX_TYPES`):**
  - `frozenset({'deposit', 'withdrawal', 'manual_entry', 'vault_zero_balance'})`.
  - All 26+ other `reference_type`s (parent-managed `customer_collection`, `collection_adjustment`, `vendor_payment`, `vendor_payment_adjustment`, `vendor_payment_transfer_out/in`, `expense_voucher`, `expense_voucher_edit`, `revenue_voucher`, `employee_advance*`, `payroll_*`, `eos_*`, `vault_transfer_*`, `opening_balance`, all `*_reversal`, and any unknown future type) are strictly rejected by `TreasuryService.reverse_vault_transaction()`.
- **UI Parity (`treasury/views.py`, `templates/treasury/vault_transactions_list.html`):** Exposed `manually_reversible_ref_types` in view context and gated manual Reverse buttons on `tx.reference_type in manually_reversible_ref_types`. Parent-service reversals remain unaffected.

---

## 6. P0-06 — Application Security Fixes

1. **Reusable Safe Redirect Helper (`master_data/url_utils.py::safe_redirect_url`):** Uses `url_has_allowed_host_and_scheme` + rejects `//`, `\`, control chars, and unsafe schemes. Applied across all 34 dynamic redirect sites in `activities/views.py` plus the 5 protocol-relative `startswith('/')` sites (`contacts/views.py:1909`, `inventory/views.py:1025`, `sales/views.py:2133`, `treasury/views.py:838, 1642`).
2. **Started Visit Mid-Visit Tampering Lock (`activities/views.py:3586`):** Blocks swapping `template` or `contact` on `status='started'` / `started_at is not None` visits via POST while preserving existing `date`/`doubled` editing + `AGENTS.md` Rule C.12 smart re-approval behavior.
3. **POST-Only Logout (`accounts/views.py:159`):** Added `@require_POST` to `logout_view` (templates in `base.html:882, 905` already used `<form method="post">`; updated 2 legacy GET-logout tests in `accounts/tests.py:3422, 3458` to POST + CSRF).
4. **Password Reset Session Revocation (`accounts/views.py:768, 804`):** Added `@require_POST` and invoked `revoke_user_sessions(target_user.pk)` (guarded by `target_user.pk != request.user.pk` so admin's own session is never revoked).
5. **Role Scope Allowlist & Atomic `role_create` (`accounts/views.py:1120, 1300`):** Pre-validates all `view_scope_*`/`manage_scope_*` against `RoleModuleScope.SCOPE_CHOICES` (`own`, `brick`, `area`, `all`) before DB writes, and wraps `role_create` in `transaction.atomic()`.
6. **Boolean `is_active` Parsing (`accounts/views.py:408`):** Changed `user_create` from `'is_active' in request.POST` to `request.POST.get('is_active') in ('on', 'true', '1', 'True')`.
7. **Audit Log Search SuperAdmin Gate (`master_data/list_search_api.py:342`):** Requires `is_super_admin`/`is_superuser` + `settings:auditLogs/view`.
8. **Contact Search API Limit Clamp (`contacts/views.py:3055`):** Safe integer parse defaulting to `100`, clamped to `1..200` (eliminates HTTP 500 on `?limit=abc` and DoS on `?limit=999999`).
9. **Cross-Scope Duplicate Visit Check Guard (`activities/views.py:3120`):** Validates submitted `owner_id` against `get_visible_assignees_queryset(request.user)` (returning HTTP 403 if unauthorized/out-of-scope).
10. **Scoped Areas on `user_edit` (`accounts/views.py:602`):** Replaced unscoped `Area.objects.all()` with IDs derived from `get_hierarchical_areas(request.user)`.

---

## 7. Exact Files Added & Modified (Stage 1B)

- **Added (5):** `master_data/url_utils.py`, `accounts/tests_stage_1b_security.py`, `activities/migrations/0033_protect_contact_history_fks.py`, `sales/migrations/0016_protect_contact_history_fks.py`, `treasury/migrations/0014_protect_contact_history_fks.py`, plus this report.
- **Modified (16):** `accounts/management/commands/setup_permissions.py`, `accounts/migrations/0005_seed_erp_permissions.py`, `accounts/migrations/0011_seed_phase2_permissions.py`, `accounts/views.py`, `accounts/tests.py`, `accounting/views.py`, `accounting/services.py`, `accounting/tests_expense_vault_overdraft.py`, `templates/accounting/expenses_list.html`, `activities/models.py`, `activities/views.py`, `contacts/services.py`, `contacts/views.py`, `contacts/admin.py`, `inventory/views.py`, `master_data/list_search_api.py`, `master_data/tests_remediation_phase2_4.py`, `sales/models.py`, `sales/views.py`, `treasury/models.py`, `treasury/services.py`, `treasury/views.py`, `templates/treasury/vault_transactions_list.html`.

---

## 8. Empirical Verification & Database Compatibility

- **Django System Check (`manage.py check`):** `0 issues (0 silenced)`.
- **Migration Sync (`makemigrations --check --dry-run`):** `No changes detected`.
- **Node.js JS Test Suite (`node --test static/js/tests/*.mjs`):** **15 / 15 passed** (`163.2ms`).
- **Stage 1B Dedicated Security Suite (`accounts.tests_stage_1b_security`):** **18 / 18 passed** (`10.574s`).
- **Full Django Suite (1,243 tests on isolated in-memory SQLite):**
  - Run 1 (`task-328`): **1,242 / 1,243 passed**; 1 error (`master_data.tests_remediation_phase2_4...test_arch06_parent_delete_schedules_erp_attachment_deletion_once`) caused by raw `contact.delete()` hitting the new `CustomerAccount.customer` `PROTECT` guard.
  - Updated `test_arch06` to use `delete_contact_safely(contact, user=self.super_user)` and verified passing.
- **Database Engine Verification Disclosure:** All Stage 1B tests and migrations were verified against **isolated in-memory SQLite** (`DB_ENGINE=sqlite`). **MySQL 8.0 / MariaDB 10.6 live runtime execution has NOT been run yet** (planned for Stage 7 MySQL CI). The 3 new `PROTECT` migrations alter only Django ORM `on_delete` behavior (no destructive MySQL DDL) and are fully compatible with both fresh and existing MySQL installations.

---

## 9. Deployment & Rollback Considerations
- **Deployment:** Run standard `python manage.py migrate` (applies `activities.0033`, `sales.0016`, `treasury.0014` — zero table locks/rewrites on MySQL).
- **Rollback:** Revert the Stage 1B commit and migrate back (`activities 0032`, `sales 0015`, `treasury 0013`) if needed; zero business data is mutated by any Stage 1B migration.
- **Stage Completion:** **Stage 1B is COMPLETE.** Ready for review before proceeding to Stage 1C (`P0-07`, `P0-08`, `P0-09`) or Stage 2 (`P0-01`).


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


# Comprehensive CRM/ERP Productization Audit & Business Analysis Report (Phase 1)

**Audit Scope:** Complete read-only technical, architectural, security, QA, business workflow, and commercial productization investigation of `WEA Pharma ERP` (`c:\D\Cooding\GENERAL\new\WEA`).
**Audit Date:** 2026-12-25
**Business Model Context:** One-time software purchase (NOT SaaS). Independent single-company deployments with isolated databases, optional modular packages, optional source code ownership (excluded vs. included), and optional hosting/domain/onboarding services.
**Verification Integrity:** Every architectural, security, workflow, and productization claim below was independently verified against actual source code, migrations, templates, JavaScript modules, management commands, scripts, and isolated automated test execution. **No application code, models, migrations, database records, settings, or existing documentation files were modified.**

**Supporting Handoff Documents (in `docs/productization-audit/`):**
- [`FEATURE_MODULE_MATRIX.md`](FEATURE_MODULE_MATRIX.md) — Granular per-feature maturity matrix across all 13 apps.
- [`BUSINESS_WORKFLOW_MATRIX.md`](BUSINESS_WORKFLOW_MATRIX.md) — End-to-end cross-module synchronization & failure map.
- [`PRODUCTIZATION_BACKLOG.md`](PRODUCTIZATION_BACKLOG.md) — Prioritized P0–P3 implementation backlog with acceptance criteria.
- [`DEMO_PREPARATION_SPEC.md`](DEMO_PREPARATION_SPEC.md) — Phase 3 isolated demo seeding, privacy scrubbing & shot list blueprint.
- [`LANDING_PAGE_PRODUCT_BRIEF.md`](LANDING_PAGE_PRODUCT_BRIEF.md) — Phase 4 Stitch AI Arabic landing page & interactive selector specification.

---

## 1. Executive Summary

### 1.1 Honest Overall Verdict
**The application is a deep, feature-rich, production-hardened internal ERP/CRM built specifically for an Egyptian pharmaceutical distributor (`WEA Pharma`), but it is NOT yet commercially ready to sell or deploy as-is for independent companies.**

- **What You Actually Have (Genuine Strengths):**
  - A substantial **154,205-line Python / Django 4.2.13** modular monolith spanning **13 Django apps, 132 database models, 183 clean migrations, 708 non-admin URL routes, 269 granular RBAC permissions across 14 modules, 117 notification events across 12 modules, 174 HTML templates, 16 vanilla JS modules, 41 management commands, and 1,240 automated tests (1,225 Django + 15 Node.js)**.
  - **Standout competitive capabilities rarely found in local Egyptian SME software:** 4-tier configurable territory DataScope (`OWN`/`BRICK`/`AREA`/`ALL`), multi-stage GPS field visit verification + anti-spoofing + bulk planning + controlled plan editing/copying, representative custody vaults & van warehouses, all-status net-delta order editing with immutable payment reversals, an 8-source interactive Financial Dashboard (ECharts), a remarkably thorough Egyptian HR/Attendance/Leaves/Auto-Penalties/Payroll engine, Cloudflare R2 SHA-256 deduplicated private media lifecycle, and unified HTML/PDF/Excel export parity.
- **Why It Cannot Be Sold As-Is Today (Top P0 Commercial & Technical Blockers):**
  1. **Severe Git/Source PII & Company Data Leak (`P0-01`):** `git ls-files` currently tracks a real accounting/payroll Excel workbook (`__حسابات WEA 2027_.xlsx`, 387 KB) and **86 real files under `media/`** (customer invoice PDFs, sales order photos, 51 visit evidence photos, WEA product thumbnails). WEA's real company legal name, commercial registry, tax ID, phones, street address, and email are hardcoded as `CompanyProfile` model defaults (`master_data/models.py:48-54`), initial migration (`0001_initial.py`), and 3 print templates. Over **7,668 lines** of WEA-only migration scripts live inside `master_data/`.
  2. **Clean-Slate Production `migrate` Crashes (`P0-02`):** Migrations `accounts.0005` and `accounts.0011` invoke `call_command('setup_permissions')`, which raises `CommandError("SAFETY BLOCK")` whenever `DJANGO_ENV=production`. A new customer cannot bootstrap a fresh production MySQL database without workarounds.
  3. **Hard White-Labeling & Packaging Blockers (`P1-01`, `P1-02`):** `base.html`, `login.html`, and `admin/base_site.html` ignore `CompanyProfile` and hardcode `WEA Pharma ERP`; `company.currency` is used in **0/170 templates** while `ج.م` is hardcoded **904 times across 154 files**; `#27bebe` is hardcoded **1,150 times across 106 files**; **zero module-enablement/feature-flag gating** exists; and all 13 apps have circular cross-app imports.
  4. **Critical Security & Financial Integrity Defects (`P0-03`..`P0-09`):**
     - `expense_edit` accepts `accounting:expenses/create` only and `ExpenseService.update_expense()` never re-checks `require_expense_approval_above` -> **complete bypass of expense approval limits**.
     - `Visit.contact`, `Agreement.customer`, and `PlannedVisitItem.contact` use `on_delete=CASCADE` -> **`contact_delete` silently destroys all visit & agreement history**.
     - `TreasuryService.reverse_vault_transaction` omits 6 service-managed `reference_type`s (including `expense_voucher_edit`, `vendor_payment_adjustment`, `collection_adjustment`) -> **standalone vault reversals can break subledger & GL parity**.
     - **8 open redirects** in `activities/views.py`, **`visit_edit` POST mutates `'started'` visits**, **GET logout CSRF**, password reset does not revoke sessions, and MySQL silently drops all 3 partial `UniqueConstraint`s (`unique_open_visit_per_owner`, etc.).
     - **EOS Settlement GL imbalance bug** (`payroll_only` advances crash `DR==CR`), **opening-balance CLI advance filter mismatch** vs. subledger reconciliation, **repeatable notification drop bug** (90-day dedupe key), and **tax calculated before order-level custom discount**.
  5. **Major Missing Commercial UIs (`P1-03`, `P1-07`, `P1-08`):**
     - **Accounting Statements UI (`/finance/statements/`) was retired via 302 redirect** — Trial Balance, P&L, Balance Sheet, Cash Flow, and Subledger Reconciliation exist in backend code (`1,234L`) but are completely inaccessible to users! Chart of Accounts, Manual Journal Entries (also blocked in Admin!), Fiscal Period Closing, `RevenueVoucher`, `VendorBill`, and `EndOfServiceSettlement` have **zero web UI**.
     - **`InventoryLot` (Batch/Expiry) is NEVER deducted on Sales Orders** (`SalesOrderItem` lacks batch/expiry; zero FEFO/expiry blocking; zero UI view).
     - **`reports/` has ZERO Inventory, Purchase, Profitability/Margin, AR/AP Aging, or HR reports** (62% of sections are pharma visit detailing).
     - **18 of 20 settings flags** in `SalesSettings`/`PurchaseSettings`/`LocationSettings`/`CompanyProfile` and catalog `ProductVolumeDiscountTier`/`ProductPriceList` are **UI/DB-only (completely unwired)**.
     - **Frontend relies on runtime Tailwind Play CDN, Google Fonts CDN, and Leaflet CDN** (breaks offline/air-gapped).

### 1.2 Commercial Readiness Summary
- **Overall Commercial Readiness Score:** **58 / 100** (Strong operational core: **82/100**; Productization, white-labeling, deployment portability & packaging: **30/100**).
- **Strongest Target Markets (Post-P0/P1):**
  1. **Wholesale & FMCG Distribution Companies** (Immediate #1 market)
  2. **Pharmaceutical & Medical Supplies Distributors** (Natural flagship vertical once Lot/FEFO on Sales is completed)
  3. **General Multi-Warehouse Trading & Commercial Distributors**
  4. **B2B Field-Sales & Direct-Sales Service Companies**
- **Estimated Effort to Reach Commercial Release v1.0:** Fixing all **9 P0 items** + **9 P1 items** (see [`PRODUCTIZATION_BACKLOG.md`](PRODUCTIZATION_BACKLOG.md)) turns this into a genuinely competitive, reusable Egyptian/MENA ERP+CRM product.

---

## 2. Repository and Project Architecture

### 2.1 Technology Stack & Verified Versions

| Layer | Technology / Package | Exact Version / Configuration | Notes & Risks |
|---|---|---|---|
| **Language & Runtime** | Python | `3.13.3` verified locally (targets 3.12 / 3.13) | Clean modern Python; no virtualenv committed. |
| **Web Framework** | Django | `4.2.13` (`requirements.txt:5`) | Classic server-rendered Django (MTV + function views + service layer). **No DRF, no Celery, no pytest.** |
| **Databases** | MySQL (`mysqlclient==2.3.2`) / SQLite | Switchable via `DB_ENGINE` (`mysql` / `sqlite`) | Production hard-blocks SQLite (`config/settings.py:135`). PostgreSQL unsupported. `STRICT_TRANS_TABLES` + `utf8mb4`. |
| **Frontend CSS/UI** | Tailwind CSS + Cairo + Material Symbols | **Play CDN** (`cdn.tailwindcss.com`) + Google Fonts CDN | **Risk:** Runtime browser CSS compilation; breaks offline. No `package.json` or compiled stylesheet. |
| **Frontend JS & Charts** | Vanilla JS (16 modules) + Apache ECharts + Leaflet | Vendored `echarts.min.js` (~1.03 MB); Leaflet `1.9.4` via `unpkg.com` CDN | Leaflet loaded globally on every page even without maps. |
| **Exports & Documents** | `openpyxl==3.1.5`, `pandas==2.2.3`, `reportlab==4.4.4`, `arabic-reshaper==3.0.0`, `python-bidi==0.6.6`, `Pillow==10.4.0` | Unified RTL PDF + structured multi-sheet Excel builders | ReportLab relies on OS TTF fonts (`C:\Windows\Fonts\arial.ttf` / `/usr/share/fonts/...`) — breaks on minimal Docker. |
| **Media & Storage** | Cloudflare R2 (`boto3==1.44.5`) / Local `FileSystemStorage` | Custom `master_data.storage.CloudflareR2Storage` | Production forces `r2_strict` (crashes without R2 creds). Local dev requires `ALLOW_LOCAL_MEDIA_DEV=1`. |
| **Push Notifications** | Firebase Cloud Messaging (FCM HTTP v1) | `google-auth>=2.35.0` + Capacitor JS bridge | Sync fast-path disabled in prod (`MAX_DEVICES=0`); requires external `process_push_queue` cron/worker. |
| **WSGI / Deployment** | `gunicorn==21.2.0` / PythonAnywhere uWSGI | `config/wsgi.py`; 4 scripts in `scripts/` | Deployment scripts hardcoded to `/home/Projecting/WEA` on PythonAnywhere. No Dockerfile/Nginx/systemd. |

### 2.2 Repository Layout & Codebase Metrics

| App / Package | Python Files (excl. migs) | Lines of Code | Models | Migrations | Non-Admin URLs | Test Files | Mgmt Commands |
|---|---:|---:|---:|---:|---:|---:|---:|
| `accounts` | 23 | 11,014 | 6 | 28 | 61 | 6 | 4 |
| `master_data` | 91 | 30,027 | 18 | 20 | 131 | 24 | 21 |
| `contacts` | 21 | 8,824 | 7 | 16 | 32 | 6 | 2 |
| `catalog` | 7 | 998 | 4 | 3 | 25 | 1 | 0 |
| `inventory` | 8 | 4,415 | 7 | 5 | 21 | 1 | 0 |
| `purchases` | 13 | 7,306 | 6 | 12 | 63 | 3 | 1 |
| `treasury` | 10 | 6,122 | 7 | 13 | 31 | 3 | 0 |
| `sales` | 20 | 11,971 | 7 | 15 | 50 | 11 | 2 |
| `activities` | 25 | 22,632 | 13 | 32 | 114 | 11 | 2 |
| `reports` | 23 | 7,014 | 4 | 7 | 20 | 9 | 0 |
| `notifications` | 20 | 5,942 | 4 | 13 | 22 | 1 | 3 |
| `accounting` | 27 | 11,047 | 9 | 7 | 22 | 14 | 1 |
| `hr` | 44 | 26,401 | 40 | 12 | 114 | 17 | 5 |
| `config` | 5 | 492 | 0 | 0 | 2 | 0 | 0 |
| **TOTAL** | **337** | **155,305** | **132** | **183** | **708** (+754 admin = 1,462) | **107 Py + 3 JS** | **41** |

### 2.3 Actual Architectural Style
Despite the documentation describing "13 modular apps," static AST analysis proves the codebase is a **tightly coupled modular monolith with pervasive circular cross-app imports**:
- **Layered execution inside each domain:** HTTP View (`views.py`) -> RBAC Decorator (`@require_permission`) + DataScope (`ScopeResolutionService`) -> Domain Service (`services.py` inside `@transaction.atomic` + `select_for_update()`) -> ORM Model -> `AuditLogService` -> Signal-driven `NotificationService` (`transaction.on_commit()`).
- **Hub/God-App concentration:** `master_data` acts as both base configuration AND top-level aggregator (importing all 12 other apps via `home_view`, `breadcrumbs.py`, `media_service.py`, `invoice_context.py`, `excel_importers.py`, `urls.py` `__import__()` hacks, and `wea_data/`). `accounts` imports 11 other apps via `scope_service.py` and `user_detail`.
- **URL Routing Duplication:** `config/urls.py` double-mounts `accounts.urls` (`/auth/` and `/settings/`), `master_data.urls` (`''` and `/home/`), `activities.urls` (`/activities/` and `''`), plus 30+ legacy Reference-ERP parity aliases (`/purchase-orders/`, `/sales-return-orders/`, `/vendor-payments/`, `/accounting/customers/`, `/api/v1/visits/contacts/list`).
- **Background Processing:** **None installed** (no Celery, Dramatiq, Huey, or APScheduler). Three operational commands strictly depend on external OS cron: `process_push_queue`, `finalize_meeting_attendance`, and `hr_detect_absences` (plus `pa_daily_backup.sh` and `prune_old_notifications`).

---

## 3. Documentation and Agent Instructions Audit

All 14 files in `docs/`, root `AGENTS.md` (93 KB), and `FINAL_RELEASE_READINESS_REPORT.md` (47 KB) were inspected and cross-checked against actual code.

### 3.1 Key Contradictions Found Between Documentation and Code

| Document | Verified Contradictions / Stale Claims vs. Actual Code | Disposition |
|---|---|---|
| `AGENTS.md` | Rule C.30 cites `258 perms / 106 notifications` while C.37 cites `269 / 117` (actual: **269 / 117**). Rule C.11 mentions removed "vendor payment requests". Rule C.26 cites `apply_safe_freeze_panes` (replaced by `configure_excel_sheet_view` in `master_data/excel_utils.py:22`). Rule C.11 states anti-self-approval was removed everywhere, yet code still enforces it in 5 places (`activities/views.py:125,505,555,744,5728`, `accounts/scope_service.py:419`, `notifications/services.py:303`). Contains WEA-specific record IDs (`#6489`, `W0047`). | **Internal dev only** — refactor for product repo; exclude from customer deliveries. |
| `docs/ARCHITECTURE.md` | Mermaid graph (`L33-53`) omits `hr`, `accounting`, `reports`, `notifications`. §6 (`L195-225`) documents 8 removed standalone reports & `performance/{analysis,daily,detailed}` tabs, then immediately contradicts itself (`L232-248`). Duplicate numbering (`6. Agreement` & `6. SalesOrder`). | **Rewrite & deduplicate** for generic product. |
| `docs/AUTHORIZATION.md` | §3 default scope table (`L62-74`) disagrees with `setup_permissions.py:395-434` (Manager `accounts`/`accounting` seeded `AREA/AREA`, not `AREA/OWN`/`OWN/OWN`; Accountant `contacts` seeded `ALL/OWN`, not `ALL/ALL`). §6 (`L128`) says Audit Log UI for Manager/Accountant is "If granted", but `accounts/views.py:1653` enforces `@require_super_admin()`. §6 (`L160`) says `r2_storage_settings` is SuperAdmin-only, but `attachment_views.py:66` uses `@require_permission('settings:storage/manage')`. Still cites removed `activities:visits/bypass_gps` & WEA role `rep_bypass_gps`. | **Reconcile & update** against actual `setup_permissions.py` & views. |
| `docs/BUSINESS_LOGIC.md` | Multiple appended eras contradict each other: §1.2/1.4 cite removed `bypass_gps`; §2.1 (`L137`) claims "Orders with collections cannot be edited" (contradicts net-delta editing); §14 (`L395`) claims `ImportBatchStore` writes to `MEDIA_ROOT/tmp_imports/` (code uses `tempfile.gettempdir()/wea_tmp_imports`) and claims "61 events across 11 apps" (actual: 117 across 12); §17 documents 8 removed reports; §13 embeds WEA migration details (`WH-REP-0095`, `W0047`, `خزنة WEA`). | **Consolidate & strip** obsolete/WEA sections. |
| `docs/API_REFERENCE.md` | Lists removed `/purchases/orders/payment-requests/create/`, `treasury:payment_requests/*`, 11 removed report export routes, and retired settings exports. §3.4 claims wrong permission for `planned_visit_item_delete`. §3.7 claims anti-self-approval on agreements. §5.1 cites wrong URL `/settings/api/geofence/` (actual: `/api/v1/geofence/settings`) and wrong decorator (`@require_super_admin` vs `@require_permission`). | **Major update** to match live URLs & auth. |
| `docs/DEPLOYMENT.md` | §4–6 (`L137-190`) document local `/media/` serving and production SQLite backups, directly contradicted by `config/settings.py:135,217` (both hard-blocked in production!). R2 table (`L255`) lists wrong HR storage paths (`hr/employees/photos/` vs actual `hr/photos/`). Hardcodes `/home/Projecting/WEA`, `Contact #6489`, and WEA's Jan 1, 2027 GL cutover. | **Rewrite** for generic Docker/Linux/VPS + optional PA. |
| `docs/notifications-deep-linking.md` | Internal contradiction: §1 says 117 events while §6 & §10 say 111. Cites removed `treasury.payment_request_detail` (`L258`) and anti-self-approval (`L275`). Hardcodes `projecting.pythonanywhere.com` & `com.weapharma.erp` (while `settings.py:397` defaults to `com.acme.WEA`). | **Update & parameterize**. |
| `docs/TESTING.md` & `docs/UI_UX_GUIDE.md` | `TESTING.md` cites removed `bypass_gps`, 8 removed reports, and `test_phase2_4_overhaul.py`. `UI_UX_GUIDE.md` duplicates removed Performance tabs and hardcodes WEA branding/`#27bebe`/`ج.م`/PA URL. | **Update** both docs. |
| `docs/DATABASE_HANDLING.md`, `DEPLOYMENT_CHECKLIST.md`, `PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md`, `WEA_DATA_RESET_AND_REIMPORT_GUIDE.md`, `FINAL_RELEASE_READINESS_REPORT.md` | 100% WEA / PythonAnywhere / developer-workstation operational runbooks. `FINAL_RELEASE_READINESS_REPORT.md:446` also contains a **broken emergency restore command** (`db_restore --file`, which fails both argument syntax and `DJANGO_ENV=production` safety block) and exposes live WEA row counts, balances, workstation paths, and historical R2 key-leak incident notes. | **MUST EXCLUDE** all 5 from any customer delivery! Replace with generic Operations & Admin Guides. |

### 3.2 Missing Documentation Required for Commercial Sales
- Customer **Installation & First-Time Setup Guide** (Linux/VPS/Docker/MySQL/Nginx).
- Arabic **End-User Manual** (per module/role).
- Arabic **System Administrator & Configuration Guide** (branding, roles, DataScope, backups, upgrades).
- **Release Notes & Upgrade Runbook** (safe schema upgrades without clobbering tenant configs).
- **Commercial License & Source Delivery Checklist** (scrub verification).

---

## 4. Complete Application Inventory

Detailed per-app inventories are summarized below and broken down feature-by-feature in [`FEATURE_MODULE_MATRIX.md`](FEATURE_MODULE_MATRIX.md):

1. **`accounts` (Core Identity, RBAC/ABAC & Audit — 6 models, 11,014L):** Custom `User(AbstractUser)`, `Role`, `RoleTag` (legacy), `RoleModuleScope` (`own`/`brick`/`area`/`all` across 10 modules), `SecurityAuditLog`, `UserSettings`. Hosts 269-permission registry (`permission_registry.py`), `ScopeResolutionService` (86 mapped models, fail-closed), rep warehouse/vault auto-provisioning signals, and SuperAdmin Role Settings UI. *Reusability: High after removing `@wea.com`, `historical_archive@wea.com`, `medical_rep`, `rep_bypass_gps`, and fixing logout CSRF / session revocation.*
2. **`master_data` (Platform Settings, Geography, Media, Exports & Home Dashboard — 18 models, 30,027L):** `Area` (Gov->Brick), `CompanyProfile`, `LocationSettings`, `SalesSettings`, `PurchaseSettings`, `ExpenseType`, `AccountTypeReportGroup`, `ContactSpecialty`, `ContactAccountType`, `ClassificationMigrationBackup`, `ERPAttachment`, `R2StorageConfig`, `PendingStorageDeletion`, plus 5 legacy/unused models (`TicketType`, `ApprovalRequestType`, `AgreementType`, `ContactFieldSetting`, `DataSyncConfig`). Hosts `/home/` executive dashboard, Cloudflare R2 storage, ReportLab Arabic PDF engine, 10-entity Excel import engine, breadcrumbs, DB ops commands, **and 7,668 lines of WEA-only migration code (`wea_data/`, `wea_integration_service.py`)**. *Reusability: Core foundation, requires extracting WEA code & uncoupling circular imports.*
3. **`contacts` (CRM & Customer/Supplier Master — 7 models, 8,824L):** `Contact`, `ContactAddress` (multi-address + independent GPS), `ContactComment`, `ContactAttachment`, `ContactTodo`, `ContactActivity`, `ContactCommunicationMethod`. Features table/Kanban list, Gold VIP tagging, 360° tabbed Contact Detail, 9-source unified Timeline, O(1) brick-based `مسؤول` resolver, Excel import/export, and search APIs. *Reusability: High for B2B; needs `PROTECT` on Visits/Agreements, UDF save fix, and optional pharma field toggle (`specialty`, `is_kol`, `HH..LL`).*
4. **`activities` (Field Operations, Visit Planning & Agreements — 13 models, 22,632L):** `Visit`, `VisitPlan`, `PlannedVisitDay`, `PlannedVisitItem`, `VisitPlanEditRequest`, `VisitTemplate`, `VisitTemplateQuestion`, `Agreement`, `AgreementType`, `VisitSampleItem` (Admin-only), `VisitExpense` (Admin-only), `ApprovalAuditLog` (polymorphic 6-FK), `AgendaTodo`. Flagship field-force GPS check-in/out, 3 independent GPS bypass permissions, duplicate visit confirmation, bulk planning with unvisited filter, controlled edit sessions, and plan copy. *Reusability: ~75% generic field sales, ~25% pharma-hardcoded (`is_product_detailing_supported()`).*
5. **`catalog` (Product & Category Master — 4 models, 998L):** `ProductCategory`, `Product`, `ProductVolumeDiscountTier` (unwired), `ProductPriceList` (unwired). Basic CRUD, thumbnails, Excel import/export. *Reusability: Core commercial; needs UOM conversion, active price lists/volume discounts, and removing `product_create` WEA category auto-creation (`catalog/views.py:130`).*
6. **`inventory` (Multi-Warehouse Stock, Lots, Memos & Transfers — 7 models, 4,415L):** `Warehouse` (central/branch/rep), `InventoryStock` (WAC), `InventoryLot` (broken on sales), `InventoryMemo`/`Item`, `ProductTransferRequest`/`Item`. Strong canonical locking, WAC calculation, manual memo edit/reverse/delete, atomic transfers, order-aware `EffectiveAvailable` API. *Reusability: High; needs Sales lot/FEFO deduction and configurable reorder threshold (currently hardcoded `<= 5`).*
7. **`purchases` (Purchasing, Stock Receipt & Supplier Returns — 6 models, 7,306L):** `PurchaseOrder`/`Item`/`Attachment`/`Comment`, `PurchaseReturnOrder`/`Item`. All-status net-delta editing, IAS 2 landed-cost WAC allocation, submission posting flags, split PO, PDF/print, and Excel export. *Reusability: High; needs AJAX status fix, GRNI accrual on `picked`, and PO DataScope `is_company_area` parity.*
8. **`sales` (Sales Orders, Returns, Collections & Customer AR — 7 models, 11,971L):** `CustomerAccount`, `CustomerTransaction`, `SalesOrder`/`Item`, `Collection`, `SalesReturnOrder`/`Item`. All-status net-delta editing, submission posting flags, resalable/damaged returns, immutable collection delete-as-reversal, order-linked remaining caps, bulk O(1) overdue metrics, non-cash settlements, PDF invoices. *Reusability: Very High; needs credit-limit enforcement, order-discount tax fix, backdated ledger date alignment, and quotations/POS if targeting retail.*
9. **`treasury` (Vaults, Rep Custody, Vendor Payments & AP — 7 models, 6,122L):** `Vault`, `VaultTransaction`, `VendorAccount`, `VendorTransaction`, `VendorInstallment`, `VendorPayment`, `Settlement`. Explicit-role-only zero-balance vault settlement & controlled overdraft, deficit `عجز` UI, full vendor payment editing with installment reallocation, non-cash vendor settlements. *Reusability: Very High; needs vault reversal allowlist, `wallet` UI completion, `VaultTransaction.transaction_date`, and PDC/cheque clearing.*
10. **`accounting` (Chart of Accounts, GL, Operating Expenses & Financial Dashboard — 9 models, 11,047L):** `Account`, `AccountingSettings`, `FiscalYear`, `FiscalPeriod`, `JournalEntry`/`Line`, `ExpenseVoucher`, `RevenueVoucher` (backend-only), `VendorBill` (backend-only). Rock-solid double-entry GL engine + 18-event ERP-to-GL bridge + unified 8-source Financial Dashboard. *Reusability: Low-Medium until retired Statements UI, COA UI, Manual JE UI, and Fiscal Closing UI are built (`P1-03`) and expense approval bypass (`P0-03`) is fixed.*
11. **`hr` (Full Human Resources, Attendance, Leaves, Targets & Payroll — 40 models, 26,401L):** Org structure (`Administration`, `Department`, `JobTitle`), `CompanyBranch`, `WorkSchedule`, `Employee` + 4 history tables + versioned `EmployeeDocument`, GPS `AttendanceRecord` + `AttendanceExceptionRequest` + `AttendancePenaltyRule`, `Meeting`/`Attendance`, `LeaveType`/`Rule`/`Balance`/`Request`/`Ledger`, `EmployeeAdvance`/`Installment`, `EmployeeAdjustment` (`reward`/`allowance`/`penalty`), `RoleSalesTargetRule`/`EmployeeIncentiveAward`, `PayrollRun`/`Entry`/`Disbursement`, `EndOfServiceSettlement` (backend-only), `CompanyPolicy*`, `HRSettings`, `RoleSalaryDefault`. *Reusability: Very High for Egyptian SMEs once decoupled from `sales`/`inventory`, Egypt NID regex is configurable, and EOS/tax gaps are addressed.*
12. **`reports` (Performance Analytics & Composable Reports Engine — 4 models, 7,014L):** Active `ReportDefinition` (4 built-in reports, 7 filters, 13 sections + 2 auto-injected per-rep sections) + 3 orphaned legacy models (`SalesTarget`, `CustomerCall`, `CoachingEvaluation`). Outstanding HTML/PDF/Excel parity, **but lacks all generic ERP reports (Inventory, Purchases, Margin, Aging, HR)**. *Reusability: High for field sales; needs commercial report sections (`P1-07`).*
13. **`notifications` (Centralized Notifications & Capacitor FCM Push — 4 models, 5,942L):** `RoleNotificationRule`, `Notification`, `NotificationDevice`, `PushDeliveryAttempt`. 117 events across 12 modules, 4-layer DataScope, FCM HTTP v1 OAuth2, deep-link target verification. *Reusability: High once FCM is optional, dedupe bug (`P0-08`) is fixed, and `PushDeliveryAttempt` pruning is added.*

---

## 5. Page, URL, Model, and Feature Inventory

Complete row-by-row matrices of every user-facing page, route, permission, maturity state, and gap are maintained in [`FEATURE_MODULE_MATRIX.md`](FEATURE_MODULE_MATRIX.md). Summary distribution across the **708 non-admin routes** and **132 models**:

| Maturity Category | Count of Major Feature Areas | Key Examples |
|---|---:|---|
| **Fully Implemented (End-to-End)** | 44 | Users/Roles/DataScope, Contacts 360° & Multi-Address GPS, Planned/Unplanned Visits & Plan Copy/Edit, Warehouses/Stock/Memos/Transfers, Sales/Purchase Orders & Net-Delta Editing, Collections & Vendor Payments, Vaults & Zero Settlement, Unified Financial Dashboard, HR Employees/Attendance/Leaves/Penalties/Advances/Adjustments/Targets/Payroll/Policies, Reports Engine (Field), Notifications Inbox |
| **Partially Implemented (Material Gaps/Bugs)** | 15 | Branding (`CompanyProfile` ignored by chrome), Settings (18 dead toggles), `InventoryLot` (no Sales deduction/FEFO), Vault `'wallet'` & bank fields, Login/Password Reset security, Accounting Settings (20 GL FKs Admin-only), Payroll (no income tax/statutory social insurance), Notifications Push (dedupe bug + external worker), Excel Importers (blank-field crashes + `'check'`), Reports (no Inventory/Purchase/Aging/Margin) |
| **Backend-Only (No Web UI / Retired UI)** | 9 | **Financial Statements (TB/P&L/BS/CF/Subledger Recon — 302-redirected!)**, **Chart of Accounts**, **Manual Journal Entries (blocked in Admin too!)**, **Fiscal Period/Year Closing**, **`RevenueVoucher`**, **`VendorBill`**, **`EndOfServiceSettlement`**, **`VisitSampleItem`**, **`VisitExpense`** |
| **UI/DB-Only (Unwired / Dead)** | 7 | `ProductVolumeDiscountTier`, `ProductPriceList`, `Product.packing_boxes/cartons`, `Contact.custom_values` (broken UDF save), `HRSettings.allow_visit_attendance_sync`, `AccountingSettings.payroll_expense_presentation`, `PayrollRun.status='submitted'`, `accounting:cashflow/view` permission, 3 legacy `reports` models (`SalesTarget`, `CustomerCall`, `CoachingEvaluation`), 4 legacy `master_data` models (`TicketType`, `ApprovalRequestType`, `DataSyncConfig`, `AgreementType`) |
| **Company-Specific (Remove/Isolate)** | 4 | `master_data/wea_data/` + `wea_integration_service.py` + 5 WEA commands (7,668L), `FROZEN_CONTACT_SERIALS=(6489,)`, `catalog/views.py:130` auto-WEA category, `hr_bootstrap_employees` WEA org/branch defaults |

---

## 6. Code Quality and Architecture Assessment

### 6.1 Strengths (Genuine Engineering Discipline)
- **Transactional Discipline:** Financial, stock, and payroll mutations consistently reside in `*/services.py` wrapped in `@transaction.atomic` with canonical-order `select_for_update()` locking to prevent deadlocks (e.g., `InventoryMemoService.lock_stocks_canonical`, cross-vault sorted PK locking in `treasury/services.py` and `accounting/services.py`).
- **Decimal Precision:** Financial math consistently uses `Decimal` quantized with `ROUND_HALF_UP` to `0.01`, plus `parse_decimal_input()` and `|unlocalize` to prevent Arabic locale decimal corruption.
- **Explicit Auditability & Fail-Closed DataScope:** `ScopeResolutionService` (86 mapped models, failing closed on unmapped models) + `AuditLogService` + `EXPLICIT_ROLE_ONLY_PERMISSIONS` (blocking even `is_superuser` bypass on vault overdraft and vault zero-settlement) represent strong enterprise governance.
- **Unified Media & Export Primitives:** `ERPAttachment` + SHA-256 deduplication + `on_commit` R2 cleanup + `sanitize_excel_cell()` formula-injection defense + canonical HTML/PDF/Excel report payloads.

### 6.2 Architectural & Maintainability Weaknesses
1. **Severe Monolithic Files & Zero Django Forms in 7 Apps:**
   - Giant view/service files hurt maintainability and test isolation: `activities/views.py` (**6,164 lines**), `hr/views.py` (**3,781 lines**), `sales/services.py` (**3,678 lines**), `sales/views.py` (**3,607 lines**), `contacts/views.py` (**3,206 lines**), `hr/payroll_service.py` (**3,168 lines**), `purchases/services.py` (**2,939 lines**), `activities/services.py` (**2,461 lines**), `master_data/views.py` (**2,195 lines**), `purchases/views.py` (**2,156 lines**), `treasury/services.py` (**2,040 lines**), `hr/views_settings.py` (**1,406 lines**, with a single 1,280-line view dispatching 24 `if/elif section ==` blocks!).
   - **`accounts`, `contacts`, `catalog`, `inventory`, `purchases`, `sales`, `treasury`, `accounting`, and `hr` have ZERO `forms.py` files** — input parsing and validation are hand-rolled inline via `request.POST.get(...)`, causing repetitive validation bugs (`is_active=0` parsing, unvalidated scopes, unhandled `IntegrityError` 500s).
2. **Circular Cross-App Coupling:** Every app imports deeply into sibling apps (see §19 AST matrix). `master_data/urls.py:70-75` uses `__import__('hr.views_settings')` and `__import__('accounting.views_dashboard')` inline in URL routing. `activities.ApprovalAuditLog` holds direct FKs to `sales` and `purchases`. `contacts.detail_service` & `timeline_service` import 6 apps directly.
3. **Code Duplication & Drift:**
   - `is_representative` duplicated in `accounts/permissions.py:267` and `accounts/services.py:12` with slightly divergent logic.
   - `AgreementType` duplicated in `master_data/models.py:337` and `activities/models.py:7`.
   - `SalesTarget` duplicated conceptually between legacy `reports.SalesTarget` and active `hr.RoleSalesTargetRule`.
   - `Visit.outcome_display` (`activities/models.py:921`) duplicates `activities/visit_outcome.py` with an N+1 query.
   - Anti-self-approval was officially removed (Rule C.11), yet 5 legacy checks remain active in `activities`, `accounts`, and `notifications`.
   - Hardcoded low-stock threshold `<= 5` duplicated in `inventory/views.py:80` and `notifications/signals.py:322`.
4. **Dead Code & Unwired Schema Weight:** 18 unwired boolean settings flags, 7 dead/legacy models (`TicketType`, `ApprovalRequestType`, `DataSyncConfig`, `master_data.AgreementType`, `reports.{SalesTarget,CustomerCall,CoachingEvaluation}`), 4 dead permissions (`accounting:cashflow/view`, `settings:{expenses,tickets,requests}/manage`), 12 unused imports in `reports/services.py:11-15`, 3 non-existent notification calls (`notify_memo_*` in `inventory/services.py:550,616,668`), 1 broken seed command (`seed_activities.py:216`), and 1 orphan template (`detail_action_menu.html`).
5. **DB Writes on GET Requests & Admin Mixin Traps:** `User.get_default_warehouse()` (`accounts/models.py:160`) writes to DB on read; `get_grouped_permissions()` (`accounts/views.py:954`) mutates `auth_permission` on GET `/roles/create/`; `AccountingSeedService.ensure_chart_of_accounts()` runs 3 DB probes on every Finance GET; `ProtectedMasterAdminMixin.delete_model` (`master_data/admin_mixins.py:74`) flashes a false green "deleted successfully" banner even when deletion is blocked.

---

## 7. Security and Data Integrity Assessment

### 7.1 Verified Security Vulnerabilities & Impact Matrix

| Severity | Finding | Exact Location | Actual Exploit / Impact |
|---|---|---|---|
| **CRITICAL** | **Real Company Financial Workbook & 86 Media Files Tracked in Git** | Root `__حسابات WEA 2027_.xlsx`, `media/*` (86 files), `master_data/models.py:48-54`, `templates/*/*_print.html:32-35` | Delivering source code (Option B) leaks live WEA accounting/payroll data, customer invoices, visit evidence photos, and real legal/contact PII. |
| **CRITICAL** | **Expense Approval Threshold Bypass via Edit** | `accounting/views.py:423`, `accounting/services.py:338-649` | A `create`-only user creates a 1 EGP auto-posted voucher and immediately edits it to 100,000 EGP, draining vaults with zero approval. |
| **CRITICAL** | **Silent CASCADE Destruction of Visits & Agreements** | `activities/models.py:33,689,1182`, `contacts/views.py:1738` | Deleting any contact with visits/agreements (and no sales orders) permanently wipes its entire field history despite error message claiming protection. |
| **CRITICAL** | **Vault Reversal Guard Holes** | `treasury/services.py:1484-1522` | Manual reversal of `expense_voucher_edit`, `vendor_payment_adjustment`, `vendor_payment_transfer_*`, `collection_adjustment`, or `opening_balance` permanently desynchronizes Vault cash vs AR/AP subledger vs GL. |
| **HIGH** | **Open Redirects Across 8 Plan Endpoints** | `activities/views.py:1800,2188,4071,4107,4208,4398,4429,4687` | Unvalidated `POST['next']` / `HTTP_REFERER` enables phishing redirects after authenticated actions. |
| **HIGH** | **POST Mutation of In-Progress `'started'` Visits** | `activities/views.py:3578` vs `L3737` | Direct POST to `/visits/<pk>/edit/` modifies template/date/flags of a currently running visit. |
| **HIGH** | **Logout CSRF & Unrevoked Sessions on Password Reset** | `accounts/views.py:157,762` | GET logout enables forced logout CSRF; resetting a compromised user's password leaves their active session cookies valid! |
| **HIGH** | **Multi-Worker Rate-Limit Bypass & Spoofable Client IP** | `config/settings.py` (no `CACHES`), `accounts/views.py:77`, `notifications/views.py:113`, `accounts/services.py:210` | `LocMemCache` fails to share login/push/GPS rate limits across WSGI workers; leftmost `X-Forwarded-For` is client-spoofable. |
| **HIGH** | **Unauthenticated-Style Audit Search Leak & Uncapped Contact API** | `master_data/list_search_api.py:298`, `contacts/views.py:3062-3071` | `audit_logs` suggestions lack `@require_super_admin`; `customers_search_api?limit=100000` dumps entire authorized contact table (`?limit=abc` -> 500). |
| **HIGH** | **Permissive Delete Fallback & Unvalidated Scope POST** | `accounting/views.py:561`, `accounts/views.py:1148-1154,1333-1340` | `expenses/reverse` grants permanent deletion of reversed expenses; `role_create`/`edit` persist unvalidated scope strings. |
| **MEDIUM** | **Weak Password Policy, Existence Oracles & Cross-Scope Probes** | `config/settings.py:210` (min_length=6 only), `contacts/views.py:1110+`, `accounts/views.py`, `activities/views.py:3120`, `accounts/views.py:604` | Weak passwords allowed; 404-vs-403 object existence leakage on several mutation routes; `visit_check_duplicate_api` probes out-of-scope `owner_id`; `user_edit` leaks `Area.objects.all()` in context. |
| **MEDIUM** | **Unguarded Destructive WEA CLI Commands** | `master_data/management/commands/integrate_wea_data.py`, `reconstruct_wea_financials.py` | Missing `assert_not_production_command` guard. |

### 7.2 Data Integrity & Reliability Risks
1. **MySQL Drops All 3 Partial `UniqueConstraint`s (`config/settings.py:192`):** `unique_open_visit_per_owner`, `unique_template_question_system_key`, and `unique_pending_edit_req_per_plan` are enforced in SQLite tests but ignored at DB level in MySQL production.
2. **EOS Settlement GL Imbalance (`hr/payroll_service.py:3030-3142`):** Unbalanced `DR > CR` crashes GL posting whenever an employee has recovered `payroll_only` advances.
3. **Opening-Balance vs. Subledger Variance (`accounting_init_opening_balances.py:239`):** Fails to filter `payout_mode='vault_disbursement'` on `EmployeeAdvance`, immediately diverging from `get_subledger_reconciliation()`.
4. **Concurrent Sequence & Installment Races:** Non-locked `Max('serial_num') + 1` in `contacts`/`activities`; gap-lock race in `_next_entry_number`/`_next_doc_number`; `record_vendor_payment` queries `VendorInstallment` without `select_for_update()`.
5. **Backdated Date Drift (Subledger vs. GL):** `SalesOrderService._post_financials` and `SalesReturnOrderService._post_financials` stamp `CustomerTransaction.transaction_date = today` instead of `order.order_date`; `VaultTransaction` lacks `transaction_date` (filters by `created_at`).
6. **Tax Base Ignores Order-Level Custom Discount (`sales/models.py:456`, `purchases/models.py:143`):** Overstates VAT when an order-level discount is applied.
7. **PO `picked` vs. `settled` GRNI Gap:** Receiving stock before invoicing updates `InventoryStock` with zero GL posting -> `1300 Inventory` GL diverges from subledger until invoiced.
8. **Physical Deletion of Subledger Rows vs. Reversed GL (`sales/services.py:1994`, `purchases/services.py:850`):** Deleting an order physically deletes `CustomerTransaction`/`VendorTransaction` & `InventoryMemo` while keeping reversed `JournalEntry` rows (asymmetric audit trail).
9. **Double-Submit Protection Gap:** Missing idempotency tokens on `collection_create`, `vault_deposit/withdraw/transfer`, `sales_order_create`, `purchase_order_create`, and `expense_create`.
10. **Cairo Midnight Timezone Drift (`activities/views.py:3466,3789,5679,6084`, `activities/models.py:34,709`):** Uses UTC `timezone.now().date()` instead of `timezone.localdate()`.

---

## 8. Performance Assessment

The application performs well for small-to-medium datasets (~20–50 users, <10k records) and already includes smart composite indexes (`so_date_id_idx`, `po_date_id_idx`, `visit_date_ended_idx`, `coll_*`, `vpay_*`, `exp_*`), `select_related`/`prefetch_related` on hot lists, and set-based `compute_accounts_due_metrics` / `hydrate_payment_totals`. However, **10 verified scaling bottlenecks** will degrade performance at larger customer deployments (100+ users or 50k+ rows):

| # | Bottleneck | File & Line | Impact at Scale |
|---|---|---|---|
| 1 | **N+1 Payroll Generation inside Lock** | `hr/payroll_service.py:1712-1827` | ~9–12 queries per employee inside `select_for_update()` transaction (200 staff = ~2,000+ queries + lock contention). |
| 2 | **N+1 Customer Scope in Financial Dashboard & Export** | `accounting/dashboard_service.py:1003` | Calls `can_user_access_object()` per row (up to 150 on web, unbounded on export). Dashboard runs ~35–50 SQL queries/GET. |
| 3 | **In-Memory Full-Dataset Report Pagination** | `reports/views_reports.py:101-130` | Materializes every matching visit/order/collection over up to 732 days into Python lists before slicing 20 rows for screen view! |
| 4 | **O(R × C) Nested Loop in Per-Rep Statistics** | `reports/visit_analytics.py:1532-1551` | Loops every eligible contact × every rep in Python (200 reps × 10k contacts = 2M iterations/request). |
| 5 | **O(U) Per-User Notification Recipient Resolution + Per-Row MySQL Inserts** | `notifications/services.py:259-339`, `channels.py:42-45` | Per-user DataScope queries + N individual `save(force_insert=True)` + N `PushDeliveryAttempt.create()` per emitted event. |
| 6 | **O(N_sessions) Full Session Table Scan** | `accounts/services.py:287-294` | `revoke_user_sessions` base64-decodes every active row in `django_session` in Python. |
| 7 | **Unbounded In-Memory Exports & Account KPIs** | `accounting/views.py:282`, `contacts/views.py:2964`, `activities/views.py:4991`, `sales/views.py:2585`, `treasury/views.py:631`, `purchases/views.py:698` | Loads full querysets (or every supplier `VendorTransaction` on `purchase_order_detail`!) into Python memory. |
| 8 | **N+1 Return Item Queries & Contact List 5× `COUNT()`** | `purchases/views.py:1244,1607,2131`, `sales/views.py:2934-3044`, `contacts/views.py:424-435`, `accounts/views.py:1807` | Per-item `Sum('quantity')` loops on return forms; 5 separate `COUNT()` queries on Contacts list; `6*N` queries on `users_settings_view`. |
| 9 | **Repeated Hot-Path Overhead** | `accounting/posting_service.py:109`, `notifications/fcm_provider.py:78`, `master_data/views.py:1495` | 3 COA seed probes on every Finance GET; Firebase JSON re-read from disk per push; `geocoding_reverse_api` never calls `cache.set()`. |
| 10 | **Frontend Runtime Compilation & Global Assets** | `templates/layouts/base.html:16,356-357` | Tailwind Play CDN compiles CSS in browser on every page; Leaflet CSS/JS loaded even on pages with zero maps; no `ManifestStaticFilesStorage`. |

---

## 9. Complete Business Workflow Analysis

Full end-to-end lifecycle maps (entry points, permissions, DB writes, stock/balance/vault/GL effects, notifications, reversals, and failure modes across all 20 workflows) are documented in [`BUSINESS_WORKFLOW_MATRIX.md`](BUSINESS_WORKFLOW_MATRIX.md). Key cross-domain findings:

- **Order-to-Cash (CRM -> Visits -> Sales -> Inventory -> Collections -> GL):** Mature operational flow with strong all-status net-delta editing and per-order remaining visibility. Broken links: **zero `InventoryLot` deduction on Sales**, **unenforced `CustomerAccount.credit_limit`**, **tax before order discount**, **backdated `CustomerTransaction` date mismatch vs. GL**, and **inconsistent Sales Order status filter between Performance Overview and Report Sections**.
- **Procure-to-Pay (Supplier -> PO -> Receive -> Invoice -> Vendor Payment -> GL):** Strong IAS 2 landed-cost WAC allocation, order-linked payment caps, and installment reallocation on edit. Broken links: **no GRNI accrual when PO is `picked` before `settled`**, **broken AJAX status transition view**, **missing `select_for_update()` on `VendorInstallment` in `record_vendor_payment`**, and **instant cheque clearing (no PDC)**.
- **Field Force Operations (Bulk Plan -> Controlled Edit/Copy -> GPS Start/End -> Analytics):** Best-in-class field workflow with 3 stage-specific GPS bypass permissions, duplicate visit confirmation, and counted vs. unsuccessful visit separation. Broken links: **MySQL ignores partial open-visit constraint**, **`visit_edit` POST mutates `'started'` visits**, **open redirects**, **UTC midnight shift**, and **hardcoded pharma template names overriding `enable_product_detailing`**.
- **Hire-to-Pay (Employee -> GPS Attendance/Leaves/Advances/Targets -> Payroll -> Vault -> GL):** Remarkably comprehensive Egyptian SME HR workflow with configurable working periods, progressive auto-penalties, `بدل` Column E, and custody-vault offset on payroll approval. Broken links: **no automated Egyptian income tax or statutory social insurance**, **EOS Settlement has zero UI and unbalanced GL bug**, **external OS cron required for meetings & absences**, and **`detect_absences` checks wrong field name (`leaving_date`)**.
- **Finance & GL (`ExpenseVoucher` -> Vault -> GL -> Dashboard -> Statements):** Clean 8-source operational Financial Dashboard, **but critical approval-threshold bypass on expense edit**, **`accrued` mode disabled**, **retired Financial Statements UI (302 redirect)**, and **zero UI for COA / Manual JEs / Fiscal Closing / `RevenueVoucher` / `VendorBill`**.

---

## 10. Cross-Module Dependencies and Consistency

### 10.1 Verified Synchronization Strengths
- All 4 commercial order/return types share uniform `stock_posted` / `financial_posted` / `posting_policy_snapshot` flags and canonical `build_order_invoice_context()`.
- `ERPAccountingBridge` hooks 18 operational events cleanly under `should_auto_post_operational()` (preserving pre-cutover history while allowing reversals unconditionally).
- `ScopeResolutionService` enforces consistent `OWN`/`BRICK`/`AREA`/`ALL` isolation across lists, details, exports, APIs, notifications, and reports (86 models).
- `CompanyProfile.default_branch` safely preselects defaults without contaminating Attendance GPS or Visit GPS.

### 10.2 Verified Cross-Module Inconsistencies
1. **GL vs. Operational Toggle Split:** `ExpenseVoucher`, `RevenueVoucher`, and `VendorBill` ALWAYS post to GL even when `AccountingSettings.auto_post_operational_entries=False`, creating a partial GL if operational posting is off.
2. **Visit Expenses Disconnected from Finance:** `activities.VisitExpense` is free-text, Admin-only, never touches `Vault` or `ExpenseVoucher`, and never appears on `/finance/dashboard/`.
3. **Vault Type Reclassification Without GL Entry:** Changing `Vault.vault_type` or `is_rep_vault` via `VaultService.update_vault` does not post a reclassification JE between `1110`/`1120`/`1130`.
4. **Sales Reports Contradict Each Other:** Performance Overview & `financial_per_rep_statistics` count `pending` Sales Orders while `sales_and_returns` counts only `delivered`/`invoiced`.
5. **Contact Detail & Timeline Bugs:** `timeline_service.py:249` filters wrong `ApprovalAuditLog` action strings (`'disapproved'` instead of `'rejected'`), hiding visit rejections; `purchaseorder` DataScope omits `supplier__area__is_company_area=True` (inconsistent with `vendoraccount`/`vendorpayment`).
6. **Dead Notification & Audit Hook Gaps:** `inventory/services.py` calls non-existent `notify_memo_*` functions; `PURCHASE_ORDER_UPDATED`, `PURCHASE_RETURN_UPDATED`, `SALES_RETURN_UPDATED`, `TRANSFER_REQUEST_UPDATED/CANCELLED`, and `*_SETTLEMENT_CREATED` are unmapped in `AUDIT_ACTION_MAP`.

---

## 11. UI/UX Consistency Assessment

### 11.1 Strengths
- **Cohesive Component Library (26 components in `templates/components/`):** Widely adopted filter drawers (39 templates), multi-select with Arabic normalization (43 templates), pagination (38), active filter chips (38), Excel toolbars (30), table column manager (26), date range presets (25), row action menus (22), unified confirm-delete modal (58), unified camera/R2 attachment uploader (15), and centralized permission-safe breadcrumbs across 128 templates.
- **Solid Mobile Shell:** Collapsible RTL drawer, 5-item mobile bottom nav (`<1024px`), `44px` touch targets, `16px` mobile date-input font fix, native Capacitor WebView hooks, zero native browser `alert()`/`confirm()`.

### 11.2 Inconsistencies & Productization Friction (No Full Rewrite Needed — Targeted Consolidation Recommended)
1. **Two Competing Visual Generations:** Older apps (`contacts`, `activities`, `sales`, `purchases`, `catalog`, `settings`) hardcode `#27bebe` (**1,150 occurrences across 106 files**) and duplicate inline `<style>` blocks, whereas newer apps (`hr`, `accounting`, `reports`) use modern Tailwind `brand-*` tokens and `erp-page-hero` cards.
2. **Branding Ignored in Core Chrome:** `base.html`, `login.html`, and `admin/base_site.html` hardcode `WEA Pharma ERP`, `W` monogram, `عربي (EGP)`, and `© 2026 WEA Pharma` instead of reading `CompanyProfile`.
3. **Hardcoded Currency & Mixed Formatting:** `company.currency` is used in **0/170 templates** (`ج.م` hardcoded 441 times in templates / 904 times overall); date formats mix `Y-m-d` (55 templates), `d/m/Y` (13), and JS `ar-EG` (9); number formats mix `floatformat:2`, `intcomma`, `stat_number`, and JS `en-US`.
4. **Arabic Terminology Drift:** `الخزنة` (141) vs `الخزينة` (38); `المخزن` (188) vs `المستودع` (13); `أمر بيع` (27) vs `طلب بيع`; `جهة اتصال` (35) vs `العميل` (239); pharma-specific copy (`تصنيف علاجي معتمد`, `العمليات الدوائية`).
5. **Mobile Table Coverage Gap:** Only 21 templates have dedicated mobile card layouts; the rest rely on horizontal `overflow-x-auto` table scrolling.
6. **0% i18n / English LTR Readiness:** Only 1 `{% trans %}` tag in the entire codebase; `<html lang="ar" dir="rtl">` is hardcoded everywhere; no `LocaleMiddleware` or `.po` files.
7. **Verdict:** **Do NOT rewrite the frontend** (no React/Vue SPA migration needed!). Compiling Tailwind locally, binding CSS custom properties (`--brand-primary`) + currency tag to `CompanyProfile`, cleaning duplicated `<style>` blocks, and standardizing Arabic terms delivers a cohesive commercial product at a fraction of the cost and risk.

---

## 12. Current Company-Specific Dependencies

Every hardcoded company, pharma, regional, and infrastructure dependency found across the codebase is classified below using the mandatory **A–E taxonomy**:

- **A = Core Product Functionality** (must exist in reusable product)
- **B = Configurable Company Information** (must be supplied/configured per customer)
- **C = Optional Module** (independently enabled/disabled per customer package)
- **D = Industry-Specific Functionality** (enabled via industry preset)
- **E = Company-Specific Customization** (must be REMOVED/isolated from core product!)

| Dependency / Hardcoded Artifact | Verified Locations | Count / Size | Class | Action Required |
|---|---|---:|---|---|
| **WEA Real Legal Identity (Name, CR, Tax ID, 2 Phones, Street Address, Gmail)** | `master_data/models.py:48-54`, `migrations/0001_initial.py:21-26`, `templates/{purchases,sales}/*_print.html:32-35` | ~30 refs | **E -> B** | Replace defaults with neutral blanks; drive from `CompanyProfile`. |
| **WEA Data Migration/Reset/Reconcile Suite** (`wea_data/`, `wea_integration_service.py`, `wea_*`, `integrate_wea_data`, `reconstruct_wea_financials`) | `master_data/wea_data/*`, `master_data/management/commands/*` | **7,668 lines** (~355 KB) | **E** | Remove/extract from product repo into separate archive. |
| **Frozen Contact `#6489` & `W0047` Override** | `contacts/services.py:17,405`, `master_data/wea_data/*` | 33 hits | **E** | Remove from core `contacts/services.py`. |
| **Tracked Real Files (`__حسابات WEA 2027_.xlsx`, 86 `media/*`, `FINAL_RELEASE_READINESS_REPORT.md`)** | Git index (`git ls-files`) | 88 files | **E** | Untrack + purge Git history before delivery. |
| **WEA Brand Chrome, Export Prefixes, Login `@wea.com`, Archive User `historical_archive@wea.com`, Auto-Category `'WEA'`, JS `wea_*` keys** | `base.html`, `login.html`, `admin/base_site.html`, `config/urls.py:27-29`, `accounts/views.py:106`, `accounts/services.py:269`, `catalog/views.py:130`, `hr/views.py`, `accounting/views.py`, `master_data/views.py:1346`, `notifications/services.py:678`, `static/js/notifications_client.js` | **895 hits** (148 files) | **E -> B** | Drive from `CompanyProfile` (`company_name`, `export_prefix`, `login_domain_suffix`, generic `erp_*` keys). |
| **PythonAnywhere & Hosting Account (`Projecting`, `Projecting$WEA`, `/home/Projecting/*`, `projecting.pythonanywhere.com`, `wea-pharma-mobile`, `com.acme.WEA`, `@mandoby-app.iam.gserviceaccount.com`)** | `config/settings.py`, `scripts/pa_*.sh`, `scripts/local_refresh_from_prod.ps1`, `master_data/db_ops/safety.py`, `master_data/models.py:544` | 49+ hits | **E -> B** | Make 100% env-driven with zero hardcoded host/account fallbacks. |
| **Hardcoded Branch `HQ-01` & Real Branch Address/GPS + WEA Org Codes (`WEA-EXEC/ADMIN/COMM`, `'مرتبات 2027'`)** | `master_data/migrations/0020`, `hr/management/commands/hr_bootstrap_employees.py:94-233,349` | ~20 hits | **E -> B** | Remove real branch address/coords & WEA codes from bootstrap CLI. |
| **Hardcoded Currency (`ج.م` / `جنيه` / `EGP`) & `usd_to_egp_rate`** | 154 files (79 templates + all commercial/HR/accounting services + `format_egp()` in `notifications/formatters.py:67`) | **990 hits** | **B** | Centralize on `CompanyProfile.currency` + `currency_symbol` + `{% money %}`. |
| **Hardcoded Brand Color `#27bebe`** | 98 templates + 4 JS files + `pdf_core.py` | **1,150 hits** | **B** | CSS custom properties (`--brand-primary`) from `CompanyProfile`. |
| **Hardcoded Egypt Locale, Geocoding (`countrycodes=eg`, 22 Govs), 14-digit NID Regex, Sat–Fri Week, Fri/Sat Weekend, `Africa/Cairo`, `instapay`** | `config/settings.py:205-206`, `master_data/views.py:1311-1474`, `hr/models.py:12,398`, `reports/services.py:72`, `master_data/date_filter_utils.py`, `setup_egypt_areas.py` | ~80 hits | **B** | Env/settings-driven `TIME_ZONE`, `country_code`, optional NID pattern, `HRSettings.weekend_days`, optional Egypt area seed. |
| **Hardcoded WEA 35-Account COA, `3400` Drawings, `2027-01-01` Cutover Date** | `accounting/models.py:116`, `posting_service.py:35-90,213`, `erp_integration.py:678`, `accounting_init_opening_balances.py:39` | ~40 hits | **B / C** | Configurable COA template + `AccountingSettings.owner_drawings_account` + nullable `cutover_date`. |
| **Pharma Role (`medical_rep`), Medical Specialties (21), Healthcare Account Types (8), `Clinic`/`Polyclinic`, Detailing Template Name Override, Pharma Copy** | `accounts/models.py:25`, `setup_permissions.py`, `notifications/registry.py` (39 hits), `classification_service.py`, `activities/models.py:249-329`, `catalog/models.py:24,31`, `seed_activities.py` | ~300 hits | **D** | Convert to selectable Industry Preset (`pharma_distribution` vs `general_wholesale` vs `b2b_services`); remove name-string overrides. |
| **Field Visits & GPS Detailing (`activities`), HR & Payroll (`hr`), Double-Entry GL (`accounting`), Composable Reports (`reports`), FCM Push (`notifications` push)** | Respective apps | 5 major domains | **C** | Control via Server-Side `EnabledModules` entitlement layer (`P1-02`). |
| **Auth, RBAC/DataScope, Audit, Contacts, Catalog, Inventory, Sales, Purchases, Treasury Core** | Core apps | Foundation | **A** | Core reusable product engine. |

---

## 13. Productization Architecture Recommendations

### 13.1 Recommended Architecture: Configurable Modular Monolith (NOT Plugin Microservices or App Splitting)
Because AST and FK analysis prove circular imports and FK links across all 13 apps (`master_data` imports 12 apps, `accounts` imports 11, `hr` imports `sales`/`inventory`/`treasury`/`accounting`), **physically uninstalling Django apps from `INSTALLED_APPS` per customer would require months of risky refactoring and create multi-branch migration divergence**.

**Simplest Maintainable Architecture (Recommended):**
1. **One Shared Core Product Codebase** maintained in Git with semantic versioning (`v1.0.0`, `v1.1.0`, etc.).
2. **Declarative Tenant Configuration Layer (`config/product_config.py` + DB `CompanyProfile` + `ModuleEntitlement`):**
   - **Infrastructure & Deployment Secrets** live in `.env` (DB, host/domain, cache, storage backend, optional FCM, timezone, license/package manifest).
   - **Business Identity & Policy** live in DB singletons (`CompanyProfile` with branding/currency/theme/country/numbering, `SalesSettings`, `PurchaseSettings`, `LocationSettings`, `HRSettings`, `AccountingSettings`, `DocumentSequence`).
   - **Commercial Module Enablement (`ENABLED_MODULES`)**: Read from a signed deployment manifest / env / locked admin config (so Option A customers cannot self-enable unpaid modules!). Enforced at 5 clean choke points:
     1. `ModuleGateMiddleware` / `@require_module('<key>')` (returns 404 for disabled module URLs).
     2. `can_user_access_module()` + sidebar navigation (`base.html`).
     3. `/home/` dashboard KPI cards & sunbursts.
     4. Contact 360° tabs & timeline (`detail_service.py`, `timeline_service.py`) + HR offboarding/targets (`hr/services.py`, `hr/target_service.py`).
     5. Role Settings permission matrix & notification rules (hides permissions/events of disabled modules).
3. **Industry Presets (Data-Driven, Zero Code Branches):** During `bootstrap_company --preset=<name>`, seed the matching `ContactAccountType`, `ContactSpecialty`, `AccountTypeReportGroup`, `VisitTemplate`, `ExpenseType`, `Account` COA, and canonical `Role` display labels (`مندوب مبيعات` vs `مندوب دعاية طبية`) strictly as **database rows** — keeping 100% identical Python code across all industries!
4. **Customer-Specific Customizations Without Damaging Core:**
   - **Tier 1 (Preferred):** Configuration via DB settings, custom `ReportDefinition`s, `ContactFieldSetting` UDFs (once fixed), `VisitTemplate`s, `ExpenseType`s, `Account` COA, and custom `Role`s.
   - **Tier 2 (Template/Logo Overrides):** Optional external `CUSTOMER_TEMPLATES_DIR` prepended to `TEMPLATES[0]['DIRS']` for custom print invoice layouts without modifying core templates.
   - **Tier 3 (Code Extensions — Rare):** Only for custom-contract customers via an optional `local_extensions` app hook loaded from env (`EXTRA_INSTALLED_APPS`), keeping core Git history clean for painless upgrades.

### 13.2 Assessment of Current Settings Architecture
Current settings (`CompanyProfile`, `LocationSettings`, `SalesSettings`, `PurchaseSettings`, `HRSettings`, `AccountingSettings`, `UserSettings`, `R2StorageConfig`) already provide a solid singleton-plus-`SettingsService` (request-scoped cache) foundation. **Do NOT replace it with a generic key-value EAV table.** Instead:
- **Prune all 18 dead/unwired toggles** so admins only see controls that genuinely work.
- **Add missing essentials:** `CompanyProfile.{short_name, tagline, currency_symbol, primary_color, export_prefix, country_code, phone_prefix, login_domain_suffix}`, `DocumentSequence` (configurable numbering prefixes), `ModuleEntitlement`, and expose all `AccountingSettings` GL mappings + `cutover_date` in the web UI.

---

## 14. Independent Installation and Deployment Requirements

| Requirement | Current State | Required Change for Multi-Customer Product |
|---|---|---|
| **Independent Installation & Hosting** | Tied to PythonAnywhere (`/home/Projecting/WEA`, `touch wsgi.py`). No Docker/Nginx/systemd. | Provide `Dockerfile`, `docker-compose.yml` (Gunicorn + MySQL 8/MariaDB + Redis + Nginx + Cron worker), plus standalone Ubuntu VPS install script. Keep PythonAnywhere as an optional host, not the hardcoded default. |
| **Clean-Slate DB Initialization** | **BROKEN in prod** (`accounts.0005` calls prod-blocked `setup_permissions`); seeds WEA company defaults. | Fix `P0-02`; build interactive/CLI `python manage.py bootstrap_company` creating clean `CompanyProfile`, initial SuperAdmin, canonical roles, COA, fiscal year, and chosen industry preset. |
| **Environment Configuration** | `.env` loader works; hardcodes WEA/PA fallbacks; crashes without R2; no `CACHES`; no `TIME_ZONE`/`LANGUAGE_CODE` env vars. | Clean `.env.example` with zero WEA defaults; fail-fast on missing `SECRET_KEY`/`ALLOWED_HOSTS`/`DB_*` in prod; support Redis/DB `CACHES`; make `TIME_ZONE` configurable. |
| **Media & File Storage Portability** | Production hard-requires Cloudflare R2 (`r2_strict`). Local `/media/` blocked in prod. | Support 3 selectable production storage modes: (1) `r2` / S3-compatible (Cloudflare R2, AWS S3, MinIO), (2) `local_protected` (mounted Docker volume / VPS disk served ONLY via Django `X-Accel-Redirect` / authenticated view — never public `/media/`), and (3) `local_dev`. |
| **Background Jobs / Cron** | 3 commands (`process_push_queue`, `finalize_meeting_attendance`, `hr_detect_absences`) + daily backup require manual PA Scheduled Tasks. | Ship a lightweight `cron` sidecar container (or systemd timers) running on schedule + expose last-run health telemetry on `/settings/` so admins notice if cron stops! |
| **Database Backups & Restore** | `db_backup`/`db_verify_backup` are strong, **but `--set-gtid-purged=OFF` crashes on MariaDB** and `safety.py` checks `'pythonanywhere-services.com'`. | Auto-detect MySQL vs MariaDB flags; support S3/R2 off-site encrypted backup upload; verify automated restore drill in CI. |
| **Upgrades Without Clobbering Customer Data** | `pa_safe_deploy.sh` pattern (backup -> `migrate` -> `sync_permissions` -> additive `seed_notification_rules` -> `db_deploy_check`) is **excellent**! | Generalize into `scripts/upgrade_instance.sh` (works with Docker/systemd/PA); tag semantic Git releases (`v1.x.y`); guarantee all future migrations are strictly additive and never overwrite customer `Role`, `CompanyProfile`, or settings rows. |
| **Config Import/Export** | Not implemented. | Add `export_company_config` / `import_company_config` JSON CLI (roles, scopes, classifications, report groups, report definitions, COA, expense types, visit templates) for rapid cloning of industry starter setups. |
| **PDF Arabic Fonts & Static Assets** | OS-font dependent (`pdf_core.py:85`); Tailwind/Fonts/Leaflet on external CDNs. | Bundle TTF Arabic fonts in `static/fonts/`, compile Tailwind locally, vendor Leaflet, and enable WhiteNoise (`CompressedManifestStaticFilesStorage`). |

---

## 15. Source Code Included vs. Excluded Assessment

*(Note: This is a technical and operational engineering assessment, NOT legal advice. All commercial license agreements, IP ownership clauses, warranty limitations, and redistribution restrictions MUST be reviewed by a qualified commercial/IP lawyer in Egypt.)*

### Option A — Software WITHOUT Source Code (Deployed / Managed Working Application)
- **How It Works Technically:** Customer gets an independently deployed instance (either on a VPS/cloud server managed by you, or on customer-owned Linux/Docker infrastructure provisioned via private container registry / compiled deployment).
- **Technical & Operational Requirements:**
  1. **Code Protection Reality Check for Python/Django:** Standard Python `.py` files deployed onto a customer-root-access server can always be read. If deployed on *your managed VPS/cloud* (customer gets domain + admin UI + DB backups, no SSH root), source stays 100% private naturally. If deployed on *customer on-prem servers*, protection requires either compiled **Nuitka / Cython** `.so` binaries inside a stripped Docker image (keeping Django migrations/templates clean) or accepting **contractual IP protection** rather than relying solely on technical obfuscation (which complicates debugging and upgrades).
  2. **Lightweight Per-Installation License Manifest:** Sign a small offline Ed25519 JSON license file (`license.json` verified via embedded public key in code) binding `company_id`, `allowed_domain`, `enabled_modules`, and `edition` (`standard` vs `source_licensed`) — **no SaaS phone-home kill-switch needed** (respecting one-time ownership while preventing casual copying/self-enabling unpaid modules!).
  3. **Upgrades & Support:** Delivered via versioned Docker image pulls or managed `upgrade_instance.sh` under an optional annual maintenance/SLA contract.
  4. **Data Ownership Guarantee:** Customer can always trigger/download full SQL + media backups so they own 100% of their business data even without source code.

### Option B — Software WITH Source Code (Commercial Source License)
- **What MUST Be Scrubbed & Separated Before Handing Over Source Code (Mandatory Clean-Room Export Checklist):**
  - ❌ **ZERO other companies' data:** Remove `db.sqlite3`, `backups/`, `__حسابات WEA 2027_.xlsx`, all 86 tracked `media/*` files, `reports/wea/*`.
  - ❌ **ZERO credentials & secrets:** Remove `.env`, `secrets/`, Firebase JSON keys, R2 keys, real emails/phones/tax IDs in `master_data/models.py` & print templates.
  - ❌ **ZERO WEA internal code/docs:** Remove `master_data/wea_data/`, `wea_integration_service.py`, `wea_*` commands, `integrate_wea_data`, `reconstruct_wea_financials`, `FROZEN_CONTACT_SERIALS=(6489,)`, `FINAL_RELEASE_READINESS_REPORT.md`, `WEA_DATA_RESET_AND_REIMPORT_GUIDE.md`, `PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md`, `AGENTS.md` (or replace with clean developer guide), and **deliver as a clean squashed Git archive (NOT raw WEA Git history containing historical commits with real files/keys!)**.
  - ❌ **ZERO internal hosting scripts:** Remove `scripts/pa_safe_deploy.sh`, `pa_daily_backup.sh`, `local_refresh_from_prod.ps1` (replace with generic `deploy.sh`, `backup.sh`, `Dockerfile`, `docker-compose.yml`).
- **What MUST Accompany a Professional Source Delivery:**
  - Clean product repository with passing automated test suite (`requirements.txt`, `Dockerfile`, `docker-compose.yml`, `.env.example`).
  - Complete technical documentation (`ARCHITECTURE.md`, `AUTHORIZATION.md`, `BUSINESS_LOGIC.md`, `API_REFERENCE.md`, `DEPLOYMENT.md`, `DATABASE_OPERATIONS.md`, `CODING_STANDARDS.md`).
  - Written **Commercial License Agreement** (lawyer-drafted) clarifying: single-company internal use vs. anti-resale/anti-redistribution clause, support boundaries once customer modifies source code, and liability limits.

---

## 16. Industry Compatibility Matrix

*Readiness classifications reflect the product **immediately after completing core P0/P1 white-labeling & module gating** (with current pre-P1 gaps called out explicitly).*

| Industry | Required Modules | Existing Capabilities (Verified in Code) | Missing Functionality | Required Customization | Product Readiness |
|---|---|---|---|---|---|
| **Wholesale & FMCG Distribution** | Core, CRM, Catalog, Inventory, Sales, Purchases, Treasury, Reports (+ optional Field Visits, HR, Accounting) | Multi-warehouse (central/branch/rep vans), WAC stock, atomic transfers, credit sales, collections, overdue tracking, all-status order editing, rep custody vaults, GPS visit planning, sales targets | Price lists/volume tiers wired (`P2-01`), customer credit limit enforcement (`P1-08`), multi-UOM carton/box conversion (`P2-01`), PDC cheque clearing (`P2-06`), ETA e-invoicing (`P3-01`) | Industry preset (`general_wholesale`), enable credit limit & generic commercial reports | **Ready** *(with P0/P1)* |
| **Pharmaceutical & Medical Supplies Distribution** | Core, CRM, Field Activities, Catalog, Inventory, Sales, Purchases, Treasury, Reports (+ HR, Accounting) | Built natively for this vertical! Medical specialties (21), clinics/pharmacies/hospitals, territories/bricks, medical detailing, GPS anti-spoofing, duplicate visit rules, agreements, rep vans & custody, HR payroll | **Batch/Expiry FEFO deduction on Sales Orders (`P1-08`)**, near-expiry alerts, pharma bonus deals (10+1), multi-UOM (box/strip), ETA e-invoicing | Complete `P1-08` Lot/FEFO on sales + restore GL statements (`P1-03`) | **Minor Customization** *(Ready once `P1-08` Lot/FEFO lands)* |
| **General Trading & Commercial Distribution** (Cosmetics, Electronics, Auto Parts, Building Materials) | Core, CRM, Catalog, Inventory, Sales, Purchases, Treasury, Accounting, Reports (+ HR) | Full Order-to-Cash & Procure-to-Pay, multi-warehouse transfers, operating expenses, 8-source Financial Dashboard, supplier statements, HR & payroll | Quotations/Proforma (`P2-02`), partial deliveries, serial/IMEI tracking (for electronics), compatibility/vehicle fitment (for auto parts), multi-currency (for imports) | Disable pharma fields; add quotations & commercial reports (`P1-07`) | **Minor Customization** |
| **B2B Field-Sales & Direct Service Companies** (Medical Reps Agency, Cleaning/Security B2B, Agencies, Facility Contracts) | Core, CRM, Field Activities, Sales (service invoicing), Treasury, Accounting, HR, Reports | Contact 360°, GPS visit verification & templates, Agreements, invoicing & collections, operating expenses, GPS branch attendance, meetings, leaves, payroll | Service-item flag (invoicing without stock deduction!), recurring contract/retainer billing, ticketing/SLA helpdesk | Allow `Catalog.Product(is_service=True)` skipping warehouse stock check | **Minor Customization** |
| **Import & Export Businesses** | Core, CRM, Purchases, Inventory, Sales, Treasury, Accounting | PO landed-cost allocation (shipping fees into WAC), vendor installments & payments, warehouse transfers | **Multi-currency & FX gain/loss (`P3-03`)**, customs/freight third-party landed cost vouchers, LC (Letter of Credit) tracking, HS codes, commercial export docs | Major accounting & currency engine expansion | **Major Customization** |
| **Retail Shops & Chain Stores** | Core, Catalog, Inventory, Sales, Treasury, Accounting, HR | Multi-branch warehouses, cash/bank/wallet vaults, stock transfers, HR branch attendance & payroll | **Fast POS / Cashier screen (`P3-04`)**, barcode scanner checkout, shift/Z-report register, thermal 80mm receipt print, loyalty/promotions, ETA e-receipt | Full POS frontend & cashier shift engine | **Major Customization** |
| **Maintenance & Technical Field Service Companies** | Core, CRM, Field Activities, Inventory (spare parts), Sales, HR | GPS visit check-in/out, dynamic Q&A inspection forms, photo evidence capture, spare parts stock | Work Orders / Job Cards, asset/equipment serial registry, preventive maintenance schedules, technician time billing, warranty tracking | Dedicated Work Order & Asset module | **Major Customization** |
| **Supermarkets & Hypermarkets** | POS, High-Speed Barcode/Scale, Inventory, Purchases, Accounting | Basic multi-warehouse & purchasing | High-throughput offline POS, weight-embedded barcodes, shelf-label printing, automated supplier replenishment, fresh-item spoilage | Completely different retail POS core required | **Not Recommended** |
| **Manufacturing & Factories** | BOM, Production Orders, Shop Floor, Cost Accounting, Inventory, Purchases, Sales | Purchasing, raw warehouse stock, accounting GL | **Zero manufacturing capabilities** (no BOM, recipes, work orders, WIP, routing, scrap, batch production costing) | Build entire MRP/Manufacturing suite from scratch | **Not Recommended** |
| **Logistics & 3PL Freight Companies** | Fleet, Waybills, Route Optimization, Warehouse Billing, Tracking | Basic GPS & warehouses | Waybills/AWB, fleet maintenance/fuel, route optimization, volumetric billing, customer shipment tracking portal | Entire TMS/WMS core missing | **Not Recommended** |

---

## 17. Recommended Commercial Packages

All packages run on the **same unified core codebase**, controlled via the `EnabledModules` entitlement layer (`P1-02`) and industry data presets (`P1-06`).

| Package Name (Arabic / English) | Ideal Buyer | Business Problem Solved | Included Modules | Excluded Modules | Required Initial Config | Additional Features Needed for v1.0 | Independently Deliverable? | Readiness |
|---|---|---|---|---|---|---|---|---|
| **1. باقة إدارة العملاء والمناديب الميدانيين**<br>*(CRM & Field Force)* | Pharma promotion offices, B2B field-sales teams, distributor sales teams using external accounting | Tracking field reps, preventing fake visits, planning unvisited accounts, measuring rep coverage | Core, CRM Contacts, Field Activities (Visits/Plans/Agreements/GPS), Catalog (for detailing), Reports (Field), Notifications | Sales, Purchases, Inventory, Treasury, Accounting, HR | Branding, areas/bricks, classifications, visit templates, GPS rules | `P0-01`, `P0-02`, `P0-04`, `P0-06`, `P1-01`, `P1-02`, `P1-06` | **Yes** (cleanest standalone subset!) | **High** (Fastest to launch) |
| **2. باقة التجارة والمبيعات والمخازن**<br>*(Commercial Trading ERP)* | Wholesalers, general trading companies, spare-parts/cosmetics distributors (5–50 staff) | Controlling stock across warehouses, eliminating manual Excel invoices, tracking customer/supplier debts & cash vaults | Core, CRM Contacts, Catalog, Inventory, Sales, Purchases, Treasury, Reports (Commercial), Notifications | Field Activities, Accounting GL (uses Treasury/Sales/Purchase subledgers), HR | Branding, currency, warehouses, vaults, tax/approval rules, product/customer Excel import | `P0` bundle + `P1-01`, `P1-02`, `P1-04`, `P1-07` (commercial reports), `P1-08` (credit limit) | **Yes** | **High** (Broadest Egyptian SME market) |
| **3. باقة التوزيع المتكاملة**<br>*(Complete Distribution ERP — Flagship)* | Pharma, medical supplies, and FMCG distributors with field reps + van stock + warehouses | Unifying field visits, van stock, rep cash custody, credit invoicing, collections, supplier payments, expenses & financial dashboard | Core, CRM Contacts, Field Activities, Catalog, Inventory, Sales, Purchases, Treasury, Accounting (Dashboard + Expenses + GL Statements), Reports, Notifications | HR & Payroll | Full commercial + field setup, industry preset, COA & ExpenseTypes | All `P0` + `P1-01`..`P1-08` (incl. `P1-03` GL UI & `P1-08` Lot/FEFO for pharma) | **Yes** | **High** (Highest margin / strongest USP!) |
| **4. باقة الموارد البشرية والمالية**<br>*(HR, Attendance, Payroll & Expenses)* | Service firms, offices, clinics, multi-branch SMEs needing attendance, leaves, advances, payroll & expense tracking | Replacing biometric devices with mobile GPS attendance, automating leave rules/penalties/advances/payroll & office expenses | Core, HR & Payroll (excluding Sales Targets), Treasury (Vaults), Accounting (Expenses + Dashboard), Notifications | CRM/Sales/Purchases/Inventory/Field Activities | Branding, branches + geofences, org structure, schedules, leave/penalty rules, vaults | `P1-02` (gracefully decouple `hr` from `sales`/`inventory` offboarding & targets!), `P0-03`, `P0-07` | **Yes** *(after `P1-02` decoupling!)* | **Medium-High** |
| **5. الباقة الشاملة الكاملة**<br>*(Complete ERP + CRM + HR Enterprise)* | Established mid-market distribution/trading companies (30–300+ staff) | One unified system for CRM, Field Ops, Supply Chain, Finance/GL, HR/Payroll, and Executive Analytics | **All 13 modules enabled** | None | Full onboarding + Excel migration + role/DataScope workshop | All `P0` + `P1` items | **Yes** | **High** (Flagship enterprise ticket) |

---

## 18. Complete Module and Product Section Breakdown

Organizing the 13 Django apps into **11 Buyer-Facing Product Sections** (excluding Manufacturing and POS, which do not exist):

| # | Product Section | Underlying App(s) | Core Purpose & Key Users | Mandatory / Optional | Quality / Completeness | Key Commercial Gaps |
|---|---|---|---|---|---|---|
| 1 | **Core Platform, RBAC & Audit** | `accounts`, `config` | Auth, 269 permissions, 4-tier DataScope, audit logs (Admins, Executives) | **Mandatory** | High / 88% | Fix logout CSRF, session revocation, `@wea.com`, clean-slate `migrate`. |
| 2 | **Administration, Branding & Settings** | `master_data` | Company identity, geography, classifications, R2/local attachments, Excel importer, Home dashboard (Admins) | **Mandatory** | Mixed / 75% | Strip 7,668L WEA code, wire white-labeling/currency/theme, prune 18 dead flags. |
| 3 | **CRM & Customer/Supplier Management** | `contacts` | Customer/Lead/Supplier 360°, multi-address GPS, Gold VIP, timeline, todos (Sales, Reps, CS, Accounting) | **Core Commercial** | Good / 82% | Fix CASCADE delete (`P0-04`), broken UDF save, search limit cap. |
| 4 | **Field Operations & Visit Management** | `activities` | Daily agenda, bulk visit planning, controlled edit/copy, GPS visits, dynamic Q&A, agreements (Field Reps, Area Managers) | **Optional** | Mature / 85% | Fix open redirects, started-visit edit, MySQL partial index, pharma template hardcoding. |
| 5 | **Product Catalog & Pricing** | `catalog` | Products, SKUs, categories, pricing, import/export (Commercial, Warehouse) | **Required by Commercial** | Basic / 60% | Wire volume discounts & price lists, add UOM conversion, remove auto-WEA category. |
| 6 | **Inventory & Warehousing** | `inventory` | Multi-warehouse stock (central/branch/rep), WAC, manual memos, atomic transfers (Warehouse Keepers, Supply Chain) | **Required by Commercial** | Strong / 72% | Implement Sales lot/FEFO deduction, configurable reorder point, cycle counts. |
| 7 | **Sales, Collections & AR** | `sales` | Sales orders/returns (all-status edit), collections, customer accounts/overdue, settlements, PDF invoices (Sales, Reps, Accountants) | **Optional (Commercial)** | Strong / 84% | Enforce credit limit, fix tax-after-order-discount, backdated ledger date, add quotations. |
| 8 | **Purchasing & Supplier AP** | `purchases` | POs/returns (all-status edit), landed-cost WAC, stock receipt, invoice posting (Procurement, Accountants) | **Optional (Commercial)** | Strong / 80% | Fix AJAX status endpoint, add GRNI on `picked`, PR/RFQ workflow later. |
| 9 | **Treasury, Vaults & Vendor Payments** | `treasury` | Cash/bank/wallet/rep-custody vaults, transfers, zero-settlement, vendor payments/installments/overdue (Treasurers, Accountants) | **Required by Finance/Commercial/HR** | Strong / 82% | Tighten reversal allowlist, finish `wallet` UI, add `transaction_date` & PDC cheques. |
| 10 | **Accounting, GL & Expenses** | `accounting` | 8-source Financial Dashboard, operating expenses, double-entry GL, ERP bridge, supplier statements (Accountants, CFO) | **Optional** | Backend 80% / UI 55% | Fix expense approval bypass (`P0-03`); restore Statements/COA/JE/Fiscal UI (`P1-03`). |
| 11 | **HR, Attendance & Payroll** | `hr` | Employees, org chart, branches, GPS attendance/meetings, leaves, auto-penalties, advances, adjustments, sales incentives, payroll, policies (HR, Managers, All Staff) | **Optional** | Deep / 82% | Fix EOS GL bug & add UI; add Egypt tax/social insurance; decouple `sales`/`inventory` checks. |
| 12 | **Performance Analytics & Reports** | `reports` | Performance Overview, Composable Reports Hub (HTML/PDF/Excel parity) (Managers, Executives) | **Optional** | Good / 65% | Fix Sales status discrepancy; add Inventory, Purchase, Margin, Aging & HR reports. |
| 13 | **Notifications & Native Push** | `notifications` | 117-event DataScope-aware in-app inbox + optional Capacitor FCM push (All Users) | **Core (Push Optional)** | Good / 80% | Fix 90-day repeat-action dedupe drop, prune `PushDeliveryAttempt`, make FCM optional. |

---

## 19. Module Dependency Matrix

### 19.1 Verified Technical (Python AST & FK) vs. Business Dependencies

| Module | Technical Code/FK Dependencies (Verified by AST + ORM) | True Business Dependencies | Can Be Disabled via `EnabledModules`? | Separation Strategy |
|---|---|---|---|---|
| `accounts` + `master_data` | Mutually circular; import all other 11 apps (via `scope_service`, `home_view`, `breadcrumbs`, `media_service`) | None (Platform Core) | **No** (Always On) | Keep unified as Core Platform; guard optional-module references dynamically. |
| `notifications` | Code: `accounts`, `master_data`, `activities`, `catalog`, `contacts`, `inventory`, `reports` | Core Platform | In-app Always On; **FCM Push Optional** | Gate push/external worker via `ENABLE_PUSH_NOTIFICATIONS`. |
| `contacts` | FK: `accounts`, `master_data`. Code: `activities`, `sales`, `purchases`, `treasury`, `reports` | Core Platform | **Optional** (Hide if HR-only; Required by CRM/Sales/Purchases) | Dynamically hide disabled module tabs in `detail_service` & `timeline_service`. |
| `activities` | FK: `accounts`, `catalog`, `contacts`, `purchases`, `sales`. Code: + `master_data`, `notifications`, `reports` | `contacts` (+ optional `catalog`) | **Yes** | Gate routes/nav/tabs; keep `ApprovalAuditLog` table intact for Sales/Purchases (or move to Core later). |
| `catalog` | FK: `accounts`. Code: `inventory`, `master_data` | Core Platform | **Yes** (Required by Inventory/Sales/Purchases) | Gate stock widget on `product_detail` when `inventory` disabled. |
| `inventory` | FK: `accounts`, `catalog`, `master_data`. Code: `accounting`, `notifications`, `purchases`, `sales` | `catalog` | **Yes** (Required by Sales/Purchases unless service-only mode added) | Gate GL hooks via `accounting` enabled check. |
| `treasury` | FK: `accounting`, `accounts`, `contacts`, `master_data`, `purchases`. Code: `notifications`, `sales` | `contacts` (for vendor payments); standalone vaults need only Core | **Yes** (Required by Sales Collections, Vendor Payments, Expenses, HR Payroll) | Make PO/Vendor tabs conditional on `purchases` enabled. |
| `sales` | FK: `accounts`, `catalog`, `contacts`, `inventory`, `treasury`. Code: `accounting`, `activities`, `master_data`, `notifications`, `purchases` | `contacts`, `catalog`, `inventory`, `treasury` | **Yes** | Clean feature-flag toggle; hide from Contact 360° & Home when disabled. |
| `purchases` | FK: `accounts`, `catalog`, `contacts`, `inventory`. Code: `accounting`, `activities`, `master_data`, `treasury` | `contacts`, `catalog`, `inventory`, `treasury` | **Yes** | Clean feature-flag toggle; hide vendor PO links in Treasury when disabled. |
| `accounting` | FK: `accounts`, `contacts`, `hr`, `master_data`, `treasury`. Code: `activities`, `inventory`, `notifications`, `sales` | `treasury` (for paid_vault expenses); optionally bridges all commercial/HR modules | **Yes** | Dashboard already gates its 8 sources independently! Set `auto_post_operational_entries=False` when disabled. |
| `hr` | FK: `accounting`, `accounts`, `master_data`, `treasury`. Code: `inventory`, `notifications`, `sales` | Core Platform (+ `treasury` for vault payroll/advances; optional `sales` for targets) | **Yes** | Guard `sales` targets (`hr/target_service.py`) & `inventory` offboarding (`hr/services.py:302`) behind `is_module_enabled()` checks! |
| `reports` | FK: `accounts`, `activities`, `contacts`, `master_data`, `sales`. Code: `inventory`, `purchases` | At least one of `activities` or `sales` (plus `inventory`/`purchases`/`hr` after `P1-07`) | **Yes** | Filter available report definitions & sections dynamically by `EnabledModules`. |

### 19.2 Module Dependency Architecture Diagram (Target Productized Model)

```mermaid
flowchart TD
    CORE["Core Platform (accounts + master_data + notifications in-app)"]
    CRM["CRM & Contacts (contacts)"]
    CAT["Product Catalog (catalog)"]
    INV["Inventory & Warehouses (inventory)"]
    TRE["Treasury & Vaults (treasury)"]
    ACT["Field Activities & GPS (activities)"]
    SAL["Sales & Collections (sales)"]
    PUR["Purchases & Returns (purchases)"]
    ACC["Accounting, GL & Expenses (accounting)"]
    HR["HR, Attendance & Payroll (hr)"]
    REP["Analytics & Reports (reports)"]

    CRM --> CORE
    CAT --> CORE
    TRE --> CORE
    INV --> CAT
    ACT --> CRM
    ACT -.->|Optional detailing| CAT
    SAL --> CRM
    SAL --> INV
    SAL --> TRE
    PUR --> CRM
    PUR --> INV
    PUR --> TRE
    ACC --> TRE
    ACC -.->|Optional GL bridge| SAL
    ACC -.->|Optional GL bridge| PUR
    ACC -.->|Optional GL bridge| HR
    HR --> CORE
    HR -.->|Vault payroll & advances| TRE
    HR -.->|Optional sales targets| SAL
    REP -.->|Field sections| ACT
    REP -.->|Commercial sections| SAL
    REP -.->|Future P1-07| INV
```

**Can Key Business Questions Be Answered Directly?**
- *Can CRM operate without Inventory?* **Yes** (via `EnabledModules`, hiding Sales/Purchases/Inventory tabs on Contact Detail).
- *Can Sales operate without Accounting?* **Yes** (already works today because `AccountingSettings.auto_post_operational_entries` defaults to `False`!).
- *Can HR operate independently?* **Almost** — requires `treasury` if disbursing salaries/advances via vaults (or bank/cash-only payout mode without vaults) and guarding 2 imports (`hr/target_service.py` on `sales`, `hr/services.py` offboarding on `inventory`).
- *Does Inventory require Purchasing?* **No** — stock can be managed via Manual Inward/Outward Memos and Inter-Warehouse Transfers without enabling `purchases`.
- *Can Reporting operate with only selected modules?* **Yes**, once `reports/engine.py` filters built-in `ReportDefinition`s and sections by `EnabledModules` (and commercial report sections are added in `P1-07`).

---
## 20. Missing Features and Commercial Readiness Gap Analysis

Distinguishing **genuinely essential v1.0 gaps** from **nice-to-have / vertical-only features**:

### 20.1 Product Fundamentals (Mandatory Before Commercial Launch)
1. **Clean-Slate Bootstrap & First-Time Setup Wizard (`P0-02`, `P1-04`):** Currently `DJANGO_ENV=production python manage.py migrate` crashes on `accounts.0005`, and no onboarding CLI/wizard exists to initialize a new customer's company profile, SuperAdmin, currency, timezone, industry preset, and COA.
2. **True White-Labeling & Dynamic Currency (`P1-01`):** Core UI chrome (`base.html`, `login.html`, `admin/base_site.html`, print templates) must read `CompanyProfile` instead of hardcoding `WEA Pharma`, `#27bebe` (1,150 hits), and `ج.م` (904 hits).
3. **Configurable Module Enablement Layer (`P1-02`):** Required so customers purchasing selected packages (e.g., Commercial ERP without HR/Field Ops) only see and access their licensed modules.
4. **Offline-Resilient Local Assets & Portable Deployment (`P1-04`, `P1-05`):** Compile Tailwind locally, self-host Cairo/Material Symbols/Leaflet, bundle Arabic PDF TTF fonts, provide Docker/VPS deployment templates, and make Cloudflare R2 & Firebase FCM optional rather than mandatory boot crashers.
5. **Configurable Document Numbering (`P0-09`):** Replace hardcoded `#<serial>`, `SO-`, `SRET-`, `JE-YYYY-` sequences with a locked `DocumentSequence` table supporting customer prefixes and fiscal-year resets.
6. **Reliable Multi-Entity Excel Importers (`P1-08`):** Fix `CollectionsExcelImporter` (`'check'` bug), `Products/Categories/Warehouses` blank-field `IntegrityError` crashes, and multi-container staging (`ImportBatchStore` currently uses OS `/tmp/`).

### 20.2 Business Capabilities (Priority-Tiered)
- **Essential for v1.0 Commercial Sales:**
  - **Restore Accounting Statements, COA, Manual JE & Fiscal Closing UI (`P1-03`):** Without Trial Balance, P&L, Balance Sheet, Cash Flow, Account Ledger, and Manual JE UI, the Accounting module cannot credibly be sold as full ERP accounting.
  - **Core Commercial Reports (`P1-07`):** Inventory Valuation/Low-Stock, Sales & Margin by Product/Customer, AR/AP Aging Buckets (30/60/90+), Purchases Summary, and HR Attendance/Payroll Summary.
  - **Sales Credit Limit Enforcement (`P1-08`)** & **Order-Discount Tax Fix (`P0-07`)**.
  - **Batch/Expiry FEFO on Sales Orders (`P1-08`):** Mandatory before selling to Pharmaceutical or FMCG distributors.
  - **Prune 18 Dead Settings Toggles (`P1-08`):** Customers must never see settings checkboxes that have zero effect in code.
- **High-Value v1.1 Commercial Upgrades (Not Blockers for First Wholesale/Field-CRM Deals):**
  - Quotations / Proforma Invoices & Partial Deliveries/Receipts (`P2-02`).
  - Wire Catalog Price Lists, Volume Discount Tiers & Multi-UOM Conversion (`P2-01`).
  - Post-Dated Cheques (PDC / Under-Collection / Bounced) & Bank Reconciliation (`P2-06`).
  - Automated Egyptian Payroll Income Tax & Statutory Social Insurance + EOS Web UI (`P2-05`).
- **Strictly Deferred / Vertical-Specific (Do NOT Build for v1.0):**
  - Egyptian ETA E-Invoicing (`P3-01`), Full English LTR i18n (`P3-02`), Multi-Currency (`P3-03`), Retail POS (`P3-04`), Fixed Assets/Budgets (`P3-05`), Manufacturing/BOM (`P3-06`), Offline-First Mobile Sync (`P3-07`).

### 20.3 Commercial & Operational Readiness Gaps
- **Zero Customer Documentation:** Missing Arabic User Guide, Admin/Deployment Guide, and generic Upgrade Runbook.
- **No Automated Clean-Room Release Builder (`P1-09`):** Needed to prevent accidentally shipping WEA spreadsheets, media, `.env`, or internal reports in Option B source deliveries.
- **No License Manifest Verification (`Option A`):** Needed to bind enabled modules & domain cleanly without SaaS phone-home dependencies.
- **No Demo Environment (`Phase 3`):** Currently only real WEA data exists; fictional demo dataset + screenshots/videos are mandatory before marketing.

---

## 21. Testing and QA Assessment

### 21.1 Empirical Test Execution Results (Executed Safely on Isolated In-Memory SQLite)
No production or local MySQL/SQLite database was touched. All tests ran in isolation (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`, auto-cleaned temp `MEDIA_ROOT`).

| Test Suite | Command Executed | Total | Passed | Failed | Errors | Duration |
|---|---|---:|---:|---:|---:|---:|
| **Django System Check** | `python manage.py check` | 1 | 1 (0 issues) | 0 | 0 | <2s |
| **Migration Sync Check** | `python manage.py makemigrations --check --dry-run` | 183 migs | Clean (`No changes detected`) | 0 | 0 | <3s |
| **Node.js Frontend Unit Tests** | `node --test static/js/tests/*.mjs` | 15 | **15** | 0 | 0 | 0.12s |
| **Full Django Automated Suite** | `python manage.py test --verbosity=1` | **1,225** | **1,207** | **4** | **14** | 12m 06s |

### 21.2 Exact Existing Failures & Errors Discovered During Audit (18 Regressions)
1. **13 Errors — `treasury.tests.VaultBalanceExceedingPaymentTestCase.*` (`treasury/tests.py:1038`):** `Permission.objects.get_or_create(codename=...)` raises `MultipleObjectsReturned` (`get() returned 2`) inside `setUp()`, exposing duplicate `auth.Permission` codenames across content types after recent permission migrations!
2. **1 Error — `reports.tests.test_visit_analytics_phase2.Phase2VisitAnalyticsAndSettingsTests.test_security_tampered_and_malformed_query_params`:** Unhandled exception on malformed query params.
3. **Failure 1 — `activities.tests.VisitsScopeGbsTests.test_02_contact_and_address_brick_relationships` (`activities/tests.py:5137`):** `AssertionError: 200 != 302` on contact create test.
4. **Failure 2 — `activities.tests_plan_editing_and_copy.PlanEditingAndCopyTests.test_multiselect_and_smart_search_filters_on_edit_and_copy_pages` (`L795`):** Stale test still asserts `'account_type_multiselect.js'`, which was retired in favor of `choice_multiselect.js`.
5. **Failure 3 — `hr.tests_improvements.HRImprovementsTests.test_employees_list_defaults_to_active_and_respects_all_and_specific_status` (`hr/tests_improvements.py:92`):** `resp_all.context['selected_status']` returned `'active'` instead of `'all'` — **real functional regression** on `?status=all` after HR multi-select filter rollout!
6. **Failure 4 — `master_data.tests_contact_classifications.ContactClassificationsStandardizationTests.test_contact_create_edit_and_admin_enforce_validation` (`L243`):** `AssertionError: 200 != 302`.

### 21.3 Test Coverage Breakdown & Critical Blind Spots
- **Coverage Volume:** 109 test files, 53,927 lines, 211 `TestCase` classes (strongest in `activities` 236 tests, `master_data` 219, `accounts` 170, `hr` 134, `contacts` 81, `sales` 80, `accounting` 75, `treasury` 74; thinnest in `catalog` 18, `notifications` 18, `inventory` 33).
- **Major Blind Spots:**
  1. **Zero Clean-Install / Empty-DB Smoke Tests:** No test verifies booting from a fresh `migrate` + `bootstrap_company` across `/auth/login/`, `/home/`, settings, and all 13 modules (which is why the `accounts.0005` production `migrate` crash went undetected!).
  2. **MySQL Runtime Parity Gap:** Production runs MySQL (`STRICT_TRANS_TABLES`, no partial `UniqueConstraint` enforcement), while tests run exclusively on SQLite. Only 1 `TransactionTestCase` exists (`notifications/tests.py`).
  3. **No CI/CD Pipeline:** Zero `.github/workflows/` or automated test gate before deploy.
  4. **80% of Frontend JS Untested:** 12 of 15 JS modules (including `smart_select.js` 1,012L, `notifications_client.js` 703L, `order_form_calc.js` 143L, `area_brick_multiselect.js` 447L) have zero tests.
  5. **Zero E2E Browser / Mobile / Print Tests** and **Zero Rebranding / Module-Toggle Matrix Tests** (verifying all 5 commercial packages boot & operate cleanly with disabled modules off).

### 21.4 Prioritized Productization Testing Plan
1. **Immediate (Stage 1):** Fix all 18 failing/erroring existing tests (`treasury` duplicate permission codename, `hr` `?status=all` regression, `activities`/`master_data`/`reports` failures) + add security/integrity regression tests for all P0 fixes (`P0-02`..`P0-09`).
2. **Release Gate (Stage 2):** Add `tests_clean_install.py` (empty DB -> `DJANGO_ENV=production migrate` -> `bootstrap_company` -> HTTP 200 smoke test across all enabled modules) + `tests_module_packages.py` (testing all 5 commercial package profiles with disabled routes returning 404).
3. **CI / MySQL Parity (Stage 3):** Add GitHub Actions CI running the full suite against **real MySQL 8.0** + Node.js JS tests + `makemigrations --check --dry-run` + `scripts/verify_clean_release.py` (asserting 0 WEA PII/media leaks).

---

## 22. Demo Database and Data Anonymization Plan

*(Full actionable Phase 3 blueprint is documented in [`DEMO_PREPARATION_SPEC.md`](DEMO_PREPARATION_SPEC.md).)*

- **Mandatory Strategy:** **NEVER clone and rename WEA's production or local `db.sqlite3`.** Sensitive data is deeply duplicated across **35+ tables** including JSON snapshots (`SecurityAuditLog.previous_values/new_values`, `ApprovalAuditLog.changes`, `Notification.title/body/metadata`, `PushDeliveryAttempt.payload_snapshot`, `Visit.questionnaire_answers`), GPS tracks, and uploaded files across 10 `media/` paths (`avatars/`, `branding/`, `attachments/`, `contacts/attachments/`, `products/thumbnails/`, `purchase_orders/attachments/`, `visits/evidence/`, `hr/photos/`, `hr/documents/`, `hr/documents/leaves/`).
- **Phase 3 Approach:** Provision a completely isolated `erp_demo` database + isolated demo media folder, disable Firebase FCM & real email backends (`FIREBASE_SERVICE_ACCOUNT_PATH=""`, console email backend), ensure `NotificationDevice` is empty (zero push risk to real phones), and execute an idempotent `seed_demo_company` command generating a 100% fictional company (`شركة النخبة للتجارة والتوزيع`, 3 branches, 12 fictional employees across 4 roles, 45 fictional customers + 8 suppliers, 20 synthetic products, and 90 days of realistic interconnected transactions: 65 sales orders, 42 collections, 14 POs, 10 vendor payments, 120 visits, 28 expenses, 60 days of attendance, and 2 finalized + 1 draft payroll run).

---

## 23. Recommended Screenshots and Video Demonstrations

*(Complete 12-screen shot list, role assignments, privacy checks, and 4 video scripts are detailed in [`DEMO_PREPARATION_SPEC.md`](DEMO_PREPARATION_SPEC.md) §4.)*

- **Top 12 High-Conversion Screens (All Verified Real):** (1) Executive Home Dashboard + ECharts Sunbursts, (2) Contact 360° Profile & Unified Timeline, (3) Sales Orders + Smart Picker + Arabic PDF Invoice, (4) Customer Accounts & Live Overdue Debt, (5) Multi-Warehouse Stock & Atomic Transfers, (6) Purchases & Rep Custody Vaults, (7) Unified 8-Source Financial Dashboard + Expense Donut, (8) Mobile Agenda & GPS Visit Execution, (9) Bulk Visit Planning with `Unvisited This Month` Filter, (10) HR GPS Attendance + Leaflet Map Preview & Leaves, (11) Automated Monthly Payroll Run & Payslip, (12) Performance Analytics + Reports Hub + 269-Permission / 4-Tier DataScope Matrix.
- **4 Focused Demo Videos (60–120s each):** Hero Platform Overview, Order-to-Cash + Inventory + Rep Vault Flow, Mobile-First Field Force GPS Visit Flow, and Hire-to-Pay + Financial Dashboard Flow.

---

## 24. Arabic Landing Page Product Information

*(Complete Stitch AI design brief is documented in [`LANDING_PAGE_PRODUCT_BRIEF.md`](LANDING_PAGE_PRODUCT_BRIEF.md).)*

- **Market Positioning (Egypt):** *"نظام ERP و CRM عربي متكامل تمتلكه شركتك بالكامل — دفعة واحدة بدون اشتراكات شهرية متكررة، بقاعدة بيانات مستقلة 100%، ووحدات مرنة تُفصَّل على مقاس نشاطك."*
- **Strongest Verified Selling Points:** One-time purchase (anti-SaaS fatigue), independent isolated DB & optional full source code, built-in GPS field-force & territory governance (`OWN`/`BRICK`/`AREA`/`ALL`), rep van warehouses & cash custody vaults tied directly into payroll, 8-source interactive Financial Dashboard, mobile-first Arabic RTL + camera capture + native push readiness.
- **Strict Honesty Guardrails (Do NOT Claim):** Manufacturing/BOM, Supermarket POS/Cashier, Egyptian ETA E-Invoicing, Multi-Currency, Full English LTR UI, Automated Egypt Income Tax / Statutory Social Insurance brackets, PDC Cheque Clearing, or Customer Self-Service E-Commerce Portal.

---

## 25. Interactive Company Selector Requirements

*(Complete 5-step decision tree & output card spec is in [`LANDING_PAGE_PRODUCT_BRIEF.md`](LANDING_PAGE_PRODUCT_BRIEF.md) §3.)*

- **5 Fast Questions (~30 seconds):** (1) Industry Type (4 verified segments + Custom), (2) Needed Modules (multi-select cards with silent dependency auto-inclusion — e.g. Sales auto-includes Catalog + Inventory + Treasury; Payroll auto-includes Treasury), (3) Team & Branch Scale (used ONLY for server sizing & onboarding hours — explicitly NOT per-seat pricing!), (4) Ownership Model (Deployed Operational Copy vs. Full Source Code), (5) Optional Turnkey Services (Hosting/Domain, Excel Migration, Training & Annual Support).
- **Output:** Tailored package name, module checklist, ownership summary, one-time vs. optional annual breakdown, and instant Pre-Filled Quote Form + WhatsApp message CTA.

---

## 26. Commercial Pricing and Purchase Model Recommendations

*(Pricing structure formula & variables — with zero invented prices — are detailed in [`LANDING_PAGE_PRODUCT_BRIEF.md`](LANDING_PAGE_PRODUCT_BRIEF.md) §4.)*

- **Commercial Separation Principle:** Always present **Two Distinct Columns** on proposals and the landing page so buyers immediately trust the non-SaaS model:
  1. **One-Time Software Purchase (شراء لمرة واحدة):** `Core Platform + Selected Modules (with 15–25% package bundle discount) × Source Code Multiplier (1.0× Deployed-Only vs. 1.8×–2.5× Full Source Code) + One-Time Setup/Migration/Training`.
  2. **Optional Third-Party / Managed Annual Services (خدمات اختيارية منفصلة):** Managed VPS/Cloud Hosting + Daily Backups, `.com`/`.eg` Domain Registration/Renewal, and Optional Annual SLA Support & Core Version Upgrades. Buyers may always host on their own VPS/server with zero recurring fee to you.

---

## 27. Prioritized Productization Roadmap

*(Full item-by-item specifications, affected files, dependencies, complexity, and acceptance criteria are in [`PRODUCTIZATION_BACKLOG.md`](PRODUCTIZATION_BACKLOG.md).)*

| Priority | Item Count | Focus Areas | Mandatory for First Commercial Release (v1.0)? |
|---|---:|---|---|
| **P0 — Critical** | **9 items** (`P0-01`..`P0-09`) | Purge tracked WEA workbook/media/PII from Git & code; fix clean-slate prod `migrate` crash; fix expense approval bypass; change Visit/Agreement `CASCADE` -> `PROTECT`; lock down vault reversal allowlist; fix 8 open redirects / started-visit POST / logout CSRF / session revocation; fix 7 GL/financial integrity bugs (EOS, opening balance, installments, backdated dates, PO AJAX, order-discount tax, GRNI); fix notification 90-day dedupe drop & queue pruning; MySQL-safe open-visit constraint & `DocumentSequence`. | **100% MANDATORY** |
| **P1 — Commercial Readiness** | **9 items** (`P1-01`..`P1-09`) | Full white-labeling (branding, dynamic currency, CSS theme tokens); `EnabledModules` entitlement layer; restore Accounting UI (Statements, COA, Manual JE, Fiscal Closing); Docker/Linux VPS deployment + pluggable storage + `bootstrap_company` wizard + bundled PDF fonts; local compiled Tailwind/Fonts/Leaflet; decouple pharma hardcoding into industry presets; add 5 core commercial ERP reports & fix Sales report mismatch; fix operational bugs (Sales Lot/FEFO, credit limit, UDF save, timeline actions, absence `leaving_date`, Excel importers, breadcrumbs, wallet vaults, prune 18 dead toggles); clean docs & release packager. | **MANDATORY** *(subset of `P1-03`/`P1-08` Lot/FEFO can stage per package sold)* |
| **P2 — Important Improvements** | **10 items** (`P2-01`..`P2-10`) | Wire catalog price lists/volume tiers/multi-UOM; Quotations & partial deliveries; fix 10 N+1/scaling bottlenecks; financial double-submit idempotency; Egypt payroll tax/social insurance & EOS UI; PDC cheques & bank recon; refactor giant views & add Django Forms; UI/UX consolidation; MySQL CI + JS tests + fix 18 existing test regressions; dead-model cleanup. | Post-v1.0 / v1.1 (fix 18 test regressions during P0!) |
| **P3 — Future Enhancements** | **8 items** (`P3-01`..`P3-08`) | Egyptian ETA E-Invoicing, full English LTR i18n, Multi-Currency/FX, Retail POS, Fixed Assets/Budgets, Manufacturing/BOM, JWT/Offline Mobile API, WhatsApp/Customer Portal. | Future v2.0+ vertical add-ons |

---

## 28. Risks, Assumptions, and Unresolved Decisions

### 28.1 Technical & Commercial Risks
1. **Git History Scrubbing Risk:** Simply deleting `__حسابات WEA 2027_.xlsx` and `media/*` in a new commit leaves them recoverable in Git history. External source deliveries (Option B) MUST be exported from a clean squashed release repo or rewritten via `git-filter-repo`.
2. **Live WEA Production Backward Compatibility:** If WEA Pharma continues receiving upgrades from the same product repository, removing `master_data/wea_data/` or changing `CompanyProfile` defaults must NOT alter existing WEA database rows (only clean installs should use neutral defaults; WEA's existing DB values remain preserved).
3. **Accounting UI Scope vs. Time-to-Market:** Building complete COA + Manual JE + Fiscal Year Closing + Statements UI (`P1-03`) is `Very Large`. Launching **Package 1 (CRM & Field Force)** and **Package 2 (Commercial Trading ERP)** first lets you generate revenue while finishing `P1-03` for Accounting-heavy buyers.
4. **Python Source Protection on Customer-Owned Servers (Option A):** Pure Python on a customer-root VPS cannot be 100% protected technically; prefer hosting Option A on vendor-managed VPS/cloud (with full DB backup access for the client) plus strong contractual IP clauses.
5. **External Cron Dependency:** `process_push_queue`, `finalize_meeting_attendance`, and `hr_detect_absences` fail silently if OS cron stops; Docker cron sidecar + UI health indicator is essential.

### 28.2 Explicit Assumptions
- First commercial target market is **Egypt (Arabic RTL)** with single-currency per installation (configurable symbol, defaulting to `ج.م` / `EGP`).
- Existing WEA production deployment remains untouched during Phase 1 and will migrate onto the productized core only after full regression verification in Phase 2.
- All commercial licensing, IP ownership, warranty, and anti-resale terms will be drafted/reviewed by legal counsel prior to closing Option A or Option B contracts.

### 28.3 Unresolved Decisions Requiring Product Owner Input (Before Phase 2)
1. **Product Brand Name & Domain:** Choose the new generic commercial product brand name (replacing `WEA Pharma ERP`), logo, and default primary color for the reusable product & landing page.
2. **Dual-Repo vs. Single-Repo Strategy for WEA:** Should WEA Pharma stay on an isolated internal branch while the productized codebase becomes a clean new Git repository (recommended to guarantee zero WEA history leakage)?
3. **First Release Package Priority:** Launch **Package 1 (Field CRM)** + **Package 2 (Trading ERP)** first (faster ~4–6 weeks), or wait until **Full Accounting GL UI (`P1-03`)** and **Pharma Lot/FEFO (`P1-08`)** are ready for a unified v1.0 launch?
4. **Hosting & Support Policy for Option A:** Will Option A (no source code) be delivered exclusively on vendor-managed VPS/cloud servers, or also on customer on-premises Linux servers (determining whether Nuitka/Cython compilation is needed)?
5. **Accounting Cutover & Dead Features Disposition:** Confirm whether to wire UI for `RevenueVoucher`, `VendorBill`, `accrued` expenses, `EndOfServiceSettlement`, `VisitSampleItem`, and `VisitExpense` in v1.0 or explicitly hide/defer them.
6. **Pricing Calculator Numbers:** Supply base figures (`P_CORE`, `P_MOD[k]`, `M_SOURCE`, `S_SETUP`, `R_ANNUAL`) before building the live Phase 4 landing page calculator.

### 28.4 Areas That Could Not Be Verified Directly (With Reasons)
- **Live Production MySQL Environment (PythonAnywhere):** Read-only local workspace audit only; production `.env`, live MySQL server (`Projecting$WEA`), live Cloudflare R2 bucket contents, and live Firebase console/Capacitor Android wrapper source code (external repo) were not accessed or tested.
- **Real MySQL Automated Test Execution:** Isolated tests ran against in-memory SQLite (`DB_ENGINE=sqlite`) to guarantee zero impact on local MySQL (`wea_local`) or `db.sqlite3`. MySQL-specific locking and `STRICT_TRANS_TABLES` behavior were audited statically via code & `tests_db_mysql_portability.py`, not executed live against MySQL.
- **Live Browser / Visual Rendering Audit:** Templates, CSS, and JS were audited statically (plus 15 Node.js VM unit tests); no live server was started and no browser rendering screenshots were captured during Phase 1.

---

## 29. Recommended Implementation Sequence (Phase 2 Stages)

Ordered strictly by technical dependencies to avoid breaking live workflows:

```mermaid
flowchart LR
    S1["Stage 1: Stabilize & Fix P0 Defects + 18 Failing Tests"] --> S2["Stage 2: Purge WEA Data/PII & Clean Git Hygiene"]
    S2 --> S3["Stage 3: White-Labeling, Dynamic Currency & Local Assets"]
    S3 --> S4["Stage 4: EnabledModules Gate & Industry Presets"]
    S4 --> S5["Stage 5: Docker/VPS Deploy, Pluggable Storage & Bootstrap CLI"]
    S5 --> S6["Stage 6: Commercial Feature Parity (GL UI, Reports, FEFO, Credit Limit)"]
    S6 --> S7["Stage 7: MySQL CI, Multi-Package QA & Docs Rewrite"]
    S7 --> S8["Stage 8 (Phase 3): Isolated Demo DB & Media Assets"]
    S8 --> S9["Stage 9 (Phase 4): Stitch AI Arabic Landing Page"]
```

1. **Stage 1 — Stabilize Baseline & Fix All P0 Security/Integrity Defects (`P0-02`..`P0-09` + 18 existing test regressions):** Fix duplicate permission codename in `treasury` tests, `hr` `?status=all` regression, clean-slate `migrate`, expense approval bypass, contact CASCADE -> PROTECT, vault reversal allowlist, open redirects/CSRF/session revocation, GL/EOS/opening-balance/tax bugs, notification dedupe, and MySQL sequence/open-visit constraints.
2. **Stage 2 — Purge WEA Company Data & Isolate WEA-Specific Code (`P0-01`):** Untrack `__حسابات WEA 2027_.xlsx` & 86 `media/*` files, remove hardcoded WEA legal PII defaults from `CompanyProfile`/print templates, extract 7,668L of `wea_data/` & WEA commands, remove `#6489`, auto-`'WEA'` category, and `@wea.com`.
3. **Stage 3 — White-Labeling, Dynamic Currency & Offline-Ready Frontend (`P1-01`, `P1-05`):** Wire `CompanyProfile` into all chrome/admin/exports, replace 904 `ج.م` & 1,150 `#27bebe` hardcodes, compile Tailwind locally, vendor fonts/icons/Leaflet/PDF Arabic TTFs.
4. **Stage 4 — Modular Packaging & Industry Presets (`P1-02`, `P1-06`):** Implement `EnabledModules` middleware/nav/dashboard/tabs/permissions gating and data-driven industry presets (`general_wholesale`, `pharma_distribution`, `b2b_services`); remove hardcoded pharma template-name overrides and Egypt NID hardcoding.
5. **Stage 5 — Portable Deployment & Onboarding (`P1-04`):** Refactor `config/settings.py` (pluggable storage, optional FCM, Redis/DB cache, PostgreSQL/MariaDB support), ship `Dockerfile`/`docker-compose.yml`/Cron sidecar/`bootstrap_company` wizard, and fix MariaDB backup flags.
6. **Stage 6 — Commercial Completeness (`P1-03`, `P1-07`, `P1-08`):** Restore Accounting Statements + COA + Manual JE + Fiscal Closing UI; add 5 core commercial reports; implement Sales Lot/FEFO, credit limit enforcement, UDF save, wallet vault UI, importer/breadcrumb fixes, and prune 18 dead settings.
7. **Stage 7 — Multi-Package Verification, MySQL CI & Customer Docs (`P1-09`, `P2-09`):** Pass 100% of Django tests on real MySQL 8 + clean-install tests across all 5 packages + release scrub script + rewritten customer documentation.
8. **Phase 3 (Separate) — Demo Environment & Marketing Media:** Execute [`DEMO_PREPARATION_SPEC.md`](DEMO_PREPARATION_SPEC.md).
9. **Phase 4 (Separate) — Stitch AI Arabic Landing Page:** Feed [`LANDING_PAGE_PRODUCT_BRIEF.md`](LANDING_PAGE_PRODUCT_BRIEF.md) + Phase 3 assets to Stitch AI.

---

## 30. Final Product Readiness Assessment

| Dimension | Current Score | Status | Verdict |
|---|---:|---|---|
| **Core Operational & Domain Depth** | **82 / 100** | Strong | Genuine enterprise workflows across CRM, Field GPS Ops, Sales, Purchases, Inventory, Treasury, and HR. |
| **Security & Financial Integrity** | **64 / 100** | Needs P0 Fixes | Strong RBAC/DataScope foundation, undermined by 9 concrete P0 defects (Git PII leak, expense bypass, CASCADE delete, vault reversal gap, open redirects, GL edge bugs). |
| **Accounting Commercial Completeness** | **55 / 100** | Incomplete UI | Solid double-entry backend, but retired Statements UI + missing COA/Manual JE/Fiscal Closing UI prevent selling full Accounting today. |
| **Multi-Company Productization & White-Labeling** | **28 / 100** | Not Ready | Heavy WEA/Egypt/PythonAnywhere/Pharma hardcoding, 0 module gating, broken clean-slate prod `migrate`, CDN-only frontend. |
| **Deployment Portability & Source Delivery Safety** | **30 / 100** | Not Ready | Tracked real spreadsheet & media in Git, mandatory R2/FCM crashers, no Docker/VPS/bootstrap tooling. |
| **Automated QA & Regression Health** | **70 / 100** | Good Base, Needs Repair | Impressive 1,240 tests, but 18 currently fail/error, 0 clean-install tests, 0 MySQL CI. |
| **OVERALL COMMERCIAL PRODUCT READINESS** | **58 / 100** | **NOT READY FOR AS-IS SALE** | **High-potential asset.** Executing Stages 1–7 (`P0` + `P1`) cleanly transforms this into a standout, independently deployable Arabic ERP/CRM product with clear competitive differentiation in the Egyptian distribution and SME market. |


# Productization Backlog — Actionable Prioritized Work Items

> **Companion to:** [`PRODUCTIZATION_AUDIT_REPORT.md`](PRODUCTIZATION_AUDIT_REPORT.md)
> **Purpose:** Engineering-ready backlog for Phase 2 implementation agents. Every item cites exact affected files, root evidence, business/technical impact, recommended fix, dependencies, complexity, and concrete acceptance criteria.
> **Priority Legend:**
> - **P0 (Critical):** Security, data integrity, broken core workflows, PII/data leaks, or blockers preventing safe independent deployment. **Mandatory before ANY commercial sale.**
> - **P1 (Commercial Readiness):** Essential productization, white-labeling, missing core ERP UI, packaging/module gating, clean-slate installation, and reliability. **Mandatory for First Commercial Release (v1.0).**
> - **P2 (Important Improvements):** Maintainability, performance, UX consistency, optional modularization, and commercial value amplifiers.
> - **P3 (Future Enhancements):** Nice-to-have ERP extensions, industry-specific add-ons, and third-party integrations.

---

## P0 — Critical (Blockers to Safe Deployment, Security & Data Integrity)

### `P0-01` — Purge Tracked Company Data & Real Legal PII from Git and Source Code
- **Category:** Security / Data Privacy / Commercial Delivery Blocker
- **Evidence:**
  - `git ls-files` tracks `"__حسابات WEA 2027_.xlsx"` (387 KB real financial/payroll workbook) and **86 files under `media/`** (customer invoices, sales order photos, 51 visit evidence photos, WEA product thumbnails).
  - `master_data/models.py:48-54`, `master_data/migrations/0001_initial.py:21-26`, and print templates (`templates/purchases/purchase_order_print.html:32-35`, `purchase_return_order_print.html:32-35`, `sales/sales_return_order_print.html:32-35`) hardcode WEA's real company name, commercial registry, tax ID, two phone numbers, street address, and email.
  - `master_data/models.py:544` & `migrations/0003`: legacy `@mandoby-app.iam.gserviceaccount.com` email.
  - `hr/management/commands/hr_bootstrap_employees.py:200-233, 349`: real branch street address & GPS coordinates.
  - `FINAL_RELEASE_READINESS_REPORT.md` & `docs/WEA_DATA_RESET_AND_REIMPORT_GUIDE.md` expose internal balances, customer codes, workstation paths, and credential-leak history.
- **Business Impact:** Delivering source code (Option B) or sharing repo clones leaks real customer/company financial & legal PII, creating severe legal/reputational liability; every fresh install inherits WEA's real tax ID and address.
- **Recommended Solution:**
  1. Remove `"__حسابات WEA 2027_.xlsx"`, all `media/*`, and internal WEA release reports from Git tracking; prepare a clean product release branch / `git-filter-repo` history purge before any external source delivery.
  2. Replace `CompanyProfile` model defaults and print template `|default:` fallbacks with neutral placeholders (`""` / `"اسم الشركة"`). Add a non-destructive data migration or clean-install template without breaking existing WEA DB rows.
  3. Move `master_data/wea_data/`, `master_data/wea_integration_service.py`, `wea_*`, `integrate_wea_data`, `reconstruct_wea_financials`, and `FROZEN_CONTACT_SERIALS = (6489,)` (`contacts/services.py:17`) out of the core product repo (or isolate behind an archived internal branch).
- **Affected Files:** `master_data/models.py`, `templates/{purchases,sales}/*_print.html`, `hr/management/commands/hr_bootstrap_employees.py`, `contacts/services.py`, `catalog/views.py:130` (auto-creating `'WEA'` category), `.gitignore`, Git history.
- **Dependencies:** None (first task!).
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** `git ls-files` contains zero `.xlsx` files, zero `media/` files, zero real phone/tax/CR/address strings; `grep` for WEA legal/contact identifiers returns 0 hits in product repo.

### `P0-02` — Fix Clean-Slate Production `migrate` Crash (`accounts.0005` / `0011` vs `setup_permissions`)
- **Category:** Deployment Blocker / Defect
- **Evidence:** `accounts/migrations/0005_seed_erp_permissions.py:6` and `accounts/migrations/0011_seed_phase2_permissions.py:6` call `call_command('setup_permissions', no_audit=True)`, while `accounts/management/commands/setup_permissions.py:53-62` raises `CommandError("SAFETY BLOCK")` whenever `DJANGO_ENV == 'production'`.
- **Business Impact:** Impossible to initialize a brand-new customer MySQL database in production with `DJANGO_ENV=production python manage.py migrate`.
- **Recommended Solution:** Detect migration execution context (or check if `Role.objects.exists()` / pass `allow_in_migration=True` or replace migration call with non-destructive `sync_permissions` + idempotent initial-only role seeding when 0 roles exist), keeping CLI `setup_permissions` blocked on populated production databases.
- **Affected Files:** `accounts/management/commands/setup_permissions.py`, `accounts/migrations/0005_seed_erp_permissions.py`, `accounts/migrations/0011_seed_phase2_permissions.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Automated test proves `DJANGO_ENV=production python manage.py migrate` succeeds cleanly from an empty database without errors, while manually running `setup_permissions` on a populated production DB still fails closed.

### `P0-03` — Fix Expense Approval Threshold Bypass & Permissive Edit/Delete Fallbacks
- **Category:** Security / Internal Control Defect
- **Evidence:** `accounting/views.py:423` allows `accounting:expenses/create` (without `edit`) to call `expense_edit`, `accounting/views.py:561` allows `expenses/reverse` to call `expense_delete`, and `accounting/services.py:338-649` (`ExpenseService.update_expense`) never checks `AccountingSettings.require_expense_approval_above` on posted vouchers. Also `templates/accounting/expenses_list.html:246-256` leaks edit/delete buttons on mobile cards.
- **Business Impact:** Any user with `expenses/create` only can create a 1 EGP auto-posted voucher and immediately edit it to 100,000 EGP, draining vaults and bypassing manager approval completely.
- **Recommended Solution:** Restrict `expense_edit` strictly to `accounting:expenses/edit` (or allow `create` only on `draft`/`pending_approval` own vouchers), restrict `expense_delete` strictly to `accounting:expenses/delete`, enforce `require_expense_approval_above` inside `ExpenseService.update_expense` (reverting to `pending_approval` or blocking when non-approver exceeds threshold), and align mobile card checks with desktop `manageable_ids`.
- **Affected Files:** `accounting/views.py`, `accounting/services.py`, `templates/accounting/expenses_list.html`, `accounting/tests_*.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Regression test verifies a `create`-only user cannot edit a posted expense above threshold (or edit posted expenses at all); `reverse`-only user receives 403 on `expense_delete`.

### `P0-04` — Prevent Silent CASCADE Destruction of Visits & Agreements on `contact_delete`
- **Category:** Data Integrity Defect
- **Evidence:** `contacts/views.py:1738-1741` assumes `ProtectedError` protects visits/agreements, but `activities.Visit.contact` (`activities/models.py:689`), `activities.Agreement.customer` (`activities/models.py:33`), and `activities.PlannedVisitItem.contact` (`activities/models.py:1182`) all declare `on_delete=models.CASCADE`.
- **Business Impact:** Deleting a customer with visit/agreement history (and no sales orders) permanently destroys field history, analytics, and audit evidence without warning.
- **Recommended Solution:** Change `on_delete=models.PROTECT` on `Visit.contact`, `Agreement.customer`, and `PlannedVisitItem.contact` via migration, AND add explicit pre-delete reference checks in `contact_delete` returning a clear Arabic message listing blocking related records (recommending deactivation `status='inactive'` instead).
- **Affected Files:** `activities/models.py`, new migration in `activities/migrations/`, `contacts/views.py`, `contacts/tests*.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Attempting to delete a `Contact` with any `Visit`, `PlannedVisitItem`, or `Agreement` fails cleanly with a user-friendly message and preserves all records.

### `P0-05` — Fix Vault Transaction Manual Reversal Guard Holes
- **Category:** Financial Integrity Defect
- **Evidence:** `treasury/services.py:1484-1522` (`reverse_vault_transaction`) fails to block `expense_voucher_edit` (`accounting/services.py:506,521,546,568`), `vendor_payment_adjustment`, `vendor_payment_transfer_out`, `vendor_payment_transfer_in`, `collection_adjustment`, and `opening_balance`.
- **Business Impact:** A treasury user can manually reverse an edit/adjustment vault transaction independently of its parent Expense, Collection, or Vendor Payment — permanently desynchronizing Vault cash vs AR/AP subledger vs GL.
- **Recommended Solution:** Convert the blocklist in `reverse_vault_transaction` into an explicit **allowlist** of manually reversible `reference_type` values (`manual_deposit`, `manual_withdrawal`, `vault_zero_balance`, etc.) so any future service-managed reference type is protected by default!
- **Affected Files:** `treasury/services.py`, `treasury/tests*.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Unit tests prove all 6 system-managed reference types are rejected with `ValidationError` by `reverse_vault_transaction`.

### `P0-06` — Fix Open Redirects, `visit_edit` Started-Visit Mutation, Logout CSRF & Password Reset Session Revocation
- **Category:** Security Defect Bundle
- **Evidence:**
  - 8 plan views in `activities/views.py` (`L1800, 2188, 4071, 4107, 4208, 4398, 4429, 4687`) redirect to unvalidated `POST['next']`/`HTTP_REFERER`.
  - `activities/views.py:3578` (`visit_edit` POST) allows mutating `'started'` visits (contradicting GET at `L3737`).
  - `accounts/views.py:157` (`logout_view`) accepts `GET`; `accounts/views.py:762` (`user_reset_password`) lacks `@require_POST` and omits `revoke_user_sessions(target_user)`.
  - `accounts/views.py:1148-1154, 1333-1340` save unvalidated POST `view_scope`/`manage_scope`; `accounts/views.py:424` boolean bug (`is_active=0` creates active user).
  - `master_data/list_search_api.py:298` allows `audit_logs` search without `@require_super_admin`.
  - `contacts/views.py:3062-3071` (`customers_search_api`) has uncapped/unvalidated `int(limit)`.
  - `activities/views.py:3120-3124` (`visit_check_duplicate_api`) allows cross-scope `owner_id` probing.
- **Business Impact:** Phishing via open redirects, hijacked active sessions surviving admin password reset, mid-visit tampering, DoS via `?limit=999999`, and RBAC bypass on audit log suggestions.
- **Recommended Solution:** Apply `url_has_allowed_host_and_scheme` helper across all redirects; block `status in ('started', 'finished', 'cancelled')` on `visit_edit` POST; enforce `@require_POST` on logout & password reset + call `revoke_user_sessions`; allowlist scope enums; clamp `limit` (`1..200`); gate `audit_logs` suggestions on `is_super_admin`; scope `owner_id` in duplicate check.
- **Affected Files:** `activities/views.py`, `accounts/views.py`, `master_data/list_search_api.py`, `contacts/views.py`, `templates/layouts/base.html` (POST logout form).
- **Dependencies:** None.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Dedicated security regression test suite covers every item above (external `next=https://evil.com` ignored, POST logout required, reset password invalidates old session cookie, `?limit=abc` & `?limit=99999` safe).

### `P0-07` — Fix Accounting GL Integrity Bugs (EOS Imbalance, Opening Balance Advance Mismatch, Concurrent Installments, Backdated Dates)
- **Category:** Financial & Accounting Integrity Defect
- **Evidence:**
  1. `hr/payroll_service.py:3030-3142`: `EndOfServiceService` produces unbalanced JE (`DR > CR`) when `payroll_only` advances exist.
  2. `accounting/management/commands/accounting_init_opening_balances.py:239`: sums all advances instead of filtering `payout_mode='vault_disbursement'` (contradicting `reporting_service.py:495-500`).
  3. `treasury/services.py:693-736`: `record_vendor_payment` queries `VendorInstallment` without `select_for_update()`.
  4. `sales/services.py:1372, 3199`: `CustomerTransaction.transaction_date` stamps `now_dt.date()` instead of `order.order_date` (diverges from GL `entry_date`).
  5. `purchases/views.py:828-845`: `purchase_order_update_status_ajax` always raises `ValidationError` on `pending -> picked`/`settled`.
  6. `sales/models.py:456, 495` & `purchases/models.py:143, 487`: Line `tax_amount` ignores order-level `custom_discount_amount`.
  7. `purchases/services.py:1354-1495`: `picked` POs update `InventoryStock` with no GRNI GL accrual until invoiced.
- **Business Impact:** Crashed EOS settlements, out-of-balance Trial Balance vs subledgers on Day 1 cutover, double-settled vendor installments, tax overstatement on discounted invoices, and broken PO AJAX status transitions.
- **Recommended Solution:** Fix all 7 defects with unit/integration tests; add configurable GRNI clearing account (`2150`) or enforce simultaneous stock+financial policy clearly when `auto_post_operational_entries=True`; make order-discount tax behavior configurable (`SalesSettings.apply_tax_after_order_discount`, defaulting safely for legacy orders).
- **Affected Files:** `hr/payroll_service.py`, `accounting/management/commands/accounting_init_opening_balances.py`, `treasury/services.py`, `sales/services.py`, `sales/models.py`, `purchases/views.py`, `purchases/services.py`, `purchases/models.py`.
- **Dependencies:** None.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Zero variance on 6-account subledger reconciliation across sales/purchases/returns/collections/payments/advances/payroll/EOS; backdated SO subledger date == GL `entry_date`; discounted invoice tax matches Egyptian VAT rules.

### `P0-08` — Fix Notification Dedupe Drop Bug & `PushDeliveryAttempt` Unbounded Growth
- **Category:** Reliability Defect
- **Evidence:** `notifications/hooks.py:157-163` reuses `f"audit:{action_type}:{record_id}"` across 90 days (silently dropping 2nd+ edits/approvals/toggles on the same record); `notifications/services.py:752-755` (`prune_old_notifications`) never prunes `PushDeliveryAttempt` rows.
- **Business Impact:** Managers stop receiving notifications after the first edit or approval of any order, collection, visit, or user; `PushDeliveryAttempt` JSON payloads grow database size indefinitely.
- **Recommended Solution:** Append `:log{log_entry.pk}` (or short-window timestamp bucket) to repeatable audit `dedupe_key`s; extend `prune_old_notifications` to prune terminal `PushDeliveryAttempt` rows older than configurable retention days.
- **Affected Files:** `notifications/hooks.py`, `notifications/services.py`, `notifications/tests.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Editing the same `SalesOrder` twice emits 2 distinct notifications; `prune_old_notifications` deletes aged `PushDeliveryAttempt` rows.

### `P0-09` — Enforce MySQL-Safe Concurrency & Sequence Locking (`unique_open_visit_per_owner`, `serial_num`, `entry_number`)
- **Category:** Database Integrity / MySQL Portability
- **Evidence:** `config/settings.py:192` silences `models.W036` because MySQL drops all 3 partial `UniqueConstraint(condition=...)` constraints (`Visit`, `VisitTemplateQuestion`, `VisitPlanEditRequest`). Non-locked `Max('serial_num') + 1` in `Contact.save`, `Visit.save`, `Agreement.save`, `VisitPlan.save`; gap-lock race in `_next_entry_number` / `_next_doc_number`.
- **Business Impact:** Duplicate open visits or `IntegrityError` crashes under concurrent load on production MySQL.
- **Recommended Solution:** Add a centralized DB-backed `DocumentSequence` table with `select_for_update()` for serial/document numbers (also solving configurable customer numbering prefixes like `INV-2027-0001`!), and add a MySQL-compatible nullable generated/sentinel column (`open_visit_owner_id`, NULL when closed, `owner_id` when `status='started' AND ended_at IS NULL`) with a standard MySQL `UNIQUE` index!
- **Affected Files:** `master_data/models.py` (new `DocumentSequence`), `activities/models.py`, `contacts/models.py`, `accounting/posting_service.py`, `accounting/services.py`, `sales/models.py`, `purchases/models.py`, `treasury/models.py`.
- **Dependencies:** None.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** MySQL enforces single open visit at DB index level; concurrent document creation produces unique sequential numbers with zero `IntegrityError`.

---

## P1 — Required for Commercial Readiness (v1.0 Reusable Product)

### `P1-01` — Complete White-Labeling, Branding, Dynamic Currency & CSS Theme Tokens
- **Category:** Productization Architecture (Core)
- **Evidence:**
  - `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `config/urls.py:27-29` hardcode `WEA Pharma ERP`, `W` monogram, `عربي (EGP)`, `© 2026 WEA Pharma`.
  - `company.currency` is used in **0/170 templates** while `ج.م` is hardcoded **904 times across 154 files** (441 in 79 templates).
  - `#27bebe` is hardcoded **1,150 times across 106 files**.
  - Export filenames hardcode `WEA_*` across `accounting`, `hr`, `master_data`; `accounts/views.py:106` hardcodes `@wea.com`; `accounts/services.py:269` hardcodes `historical_archive@wea.com`; JS storage keys use `wea_*`.
- **Recommended Solution:**
  1. Extend `CompanyProfile` with `short_name`, `tagline`, `currency_symbol` (e.g., `ج.م` / `ر.س` / `$`), `primary_color` (`#27bebe` default), `login_domain_suffix` (optional), `export_prefix`, `country_code` (default `EG`), `phone_country_code` (`+20`), `week_start_day` (`Saturday`), `default_timezone` (`Africa/Cairo`), `show_powered_by`.
  2. Inject CSS custom properties (`--brand-primary`, `--brand-50..900`) from `CompanyProfile` in `base.html`/`login.html` and replace hardcoded `#27bebe` with `var(--brand-primary)` / Tailwind `brand-*` classes.
  3. Add template tag `{% money amount %}` / `company_currency_symbol` and Python helper `format_currency(amount)` replacing all 904 hardcoded `ج.م` / `EGP` strings.
  4. Wire `CompanyProfile.company_name`, `logo`, and `tagline` into `base.html`, `login.html`, `admin/base_site.html`, `config/urls.py`, PDF/Excel builders, and notification test titles.
- **Affected Files:** `master_data/models.py`, `master_data/context_processors.py`, `master_data/templatetags/erp_tags.py`, `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `templates/settings/branding_settings.html`, `config/urls.py`, `accounts/views.py`, `accounts/services.py`, ~100 templates & services.
- **Dependencies:** `P0-01`.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Changing `CompanyProfile` name, logo, currency symbol (`ر.س`), and primary color (`#1d4ed8`) immediately rebrands login, sidebar, admin, invoices, PDF/Excel exports, and notifications with zero occurrences of `WEA`, `ج.م`, or `#27bebe` remaining.

### `P1-02` — Configurable Module Enablement / Feature-Flag Layer (`EnabledModules`)
- **Category:** Productization Architecture (Commercial Packaging)
- **Evidence:** AST import analysis proves all 13 Django apps have circular code/FK imports (`master_data` imports 12 apps, `accounts` imports 11 apps, `hr` imports `sales`/`inventory`/`treasury`/`accounting`). Currently **0 module-gating mechanisms** exist (`can_user_access_module` checks only role permissions).
- **Recommended Solution:** Do **NOT** break the monolith into separate installable Django packages (risks circular migration hell). Instead, implement a **Server-Side Product Configuration / Module Entitlement Layer**:
  1. Add `ProductModuleConfig` (or env/signed-config + DB `ModuleSettings` singleton) defining enabled modules: `core` (always on), `crm_contacts`, `field_activities`, `catalog`, `inventory`, `sales`, `purchases`, `treasury`, `accounting`, `hr`, `reports`, `push_notifications` + industry profile toggles (`enable_pharma_fields` for `specialty`/`is_kol`/`HH..LL`/`detailing`, `enable_batch_expiry`).
  2. Enforce module enablement centrally in: (a) Middleware/URL decorator (`@require_module('hr')` returning 404/module-disabled page), (b) `can_user_access_module()` & sidebar nav, (c) `/home/` KPI cards & sunbursts, (d) `contacts/detail_service.py` & `timeline_service.py` tabs, (e) Role Settings permission & notification rule matrices (hide disabled modules' permissions/events!), (f) `hr/services.py` offboarding & `target_service.py` (gracefully skip `sales`/`inventory` checks when disabled).
- **Affected Files:** `master_data/models.py`, `master_data/module_registry.py` (new), `accounts/permissions.py`, `templates/layouts/base.html`, `master_data/views.py` (`home_view`), `contacts/detail_service.py`, `contacts/timeline_service.py`, `hr/services.py`, `hr/target_service.py`, `notifications/services.py`.
- **Dependencies:** None.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Deploying a "CRM + Sales + Inventory" package with `hr=False, accounting=False, field_activities=False` hides all disabled menus/tabs/permissions/dashboard cards, returns 404 on direct `/hr/*`, `/finance/*`, `/visits/*` URLs, and runs zero errors across all enabled workflows.

### `P1-03` — Restore Accounting Web UI (COA, Manual Journal Entries, Fiscal Periods, Financial Statements)
- **Category:** Missing Commercial Feature (High Commercial Impact)
- **Evidence:** `accounting/views.py:665-685` unconditionally 302-redirects `/finance/statements/` to `/finance/dashboard/`; `FinancialReportingService` (1,234L) is completely unreachable; COA (`Account`), Manual Journal Entries (`JournalEntry`), Fiscal Periods (`close_period`/`reopen_period`), `RevenueVoucher`, and `VendorBill` have ZERO web UI (and `JournalEntryAdmin` is read-only!).
- **Recommended Solution:**
  1. Restore `/finance/statements/` UI tabs (behind `accounting:reports/view`) rendering the already-built `FinancialReportingService` reports: Trial Balance, GL Monthly P&L, Balance Sheet, Cash Flow Statement, Subledger Reconciliation (6 accounts), plus a new **Account Ledger (كشف حساب أستاذ)** drill-down view, all with HTML/PDF/Excel parity.
  2. Build minimal, clean ERP UI views for: Chart of Accounts tree/CRUD, Manual Journal Entry create/draft/post/reverse, Fiscal Year/Period management + Year-End Closing entry wizard (`3200` Retained Earnings), and `AccountingSettings` GL account mapping + `cutover_date` editor.
  3. Either wire UI for `RevenueVoucher`, `VendorBill`, and `accrued` expense settlement OR clearly gate them as `accounting_full_gl` features so dead code doesn't confuse customers.
  4. Remove or implement dead `accounting:cashflow/view` permission and dead `payroll_expense_presentation` setting.
- **Affected Files:** `accounting/urls.py`, `accounting/views.py`, `accounting/views_dashboard.py`, `accounting/reporting_service.py`, `accounting/posting_service.py`, `templates/accounting/*`, `templates/layouts/base.html`.
- **Dependencies:** `P0-03`, `P0-07`.
- **Complexity:** Very Large | **Required for v1.0:** **YES** (for any package selling Accounting)
- **Acceptance Criteria:** Accountant can view/export Trial Balance, P&L, Balance Sheet, Cash Flow, Account Ledger, and Subledger Reconciliation in UI; can create/post/reverse a balanced manual JE; can close a fiscal period and close a fiscal year.

### `P1-04` — Independent Deployment, Containerization, Pluggable Storage & Clean-Slate Bootstrap Wizard
- **Category:** Deployment & Onboarding Architecture
- **Evidence:**
  - `config/settings.py` hardcodes PythonAnywhere defaults (`Projecting$WEA`, `projecting.pythonanywhere.com`), crashes in production without Cloudflare R2 (`L217-226`), rejects PostgreSQL, defines no `CACHES` backend (`LocMemCache` only), no WhiteNoise/cache-busting.
  - `db_deploy_check.py:55-67` fails production checks without Firebase FCM.
  - `pdf_core.py:85-95` depends on OS fonts (breaks Arabic PDFs in minimal Linux/Docker).
  - `master_data/db_ops/backup.py:114` breaks on MariaDB (`--set-gtid-purged=OFF`).
  - Zero `Dockerfile`, `docker-compose.yml`, Nginx/Gunicorn/systemd templates, or `bootstrap_company` onboarding CLI/wizard.
- **Recommended Solution:**
  1. Refactor `config/settings.py`: remove all `Projecting`/`WEA`/`PythonAnywhere` defaults; support pluggable `MEDIA_STORAGE_MODE` (`r2`, `s3`, `local_protected`); make Firebase FCM strictly optional (`ENABLE_PUSH_NOTIFICATIONS=False` default); support `DB_ENGINE` in (`mysql`, `mariadb`, `postgresql`, `sqlite`); configure env-driven `CACHES` (Redis or Django DB cache) and `TIME_ZONE`/`LANGUAGE_CODE`; add WhiteNoise (`CompressedManifestStaticFilesStorage`) option.
  2. Bundle open-licensed Arabic TTF fonts (`Cairo` / `DejaVuSans` / `NotoSansArabic`) in `static/fonts/` and load them first in `pdf_core.py`.
  3. Create idempotent `python manage.py bootstrap_company` CLI + first-login Setup Wizard (company identity, currency, timezone, enabled modules, industry preset, initial SuperAdmin, COA seed, optional areas/classifications).
  4. Provide production-ready `Dockerfile`, `docker-compose.yml` (App + MySQL/MariaDB + Redis + Nginx + Cron sidecar for `process_push_queue`, `finalize_meeting_attendance`, `hr_detect_absences`), generic `scripts/deploy.sh` & `scripts/backup.sh` (auto-detecting MySQL vs MariaDB).
- **Affected Files:** `config/settings.py`, `master_data/pdf_core.py`, `master_data/db_ops/backup.py`, `master_data/db_ops/safety.py`, `master_data/management/commands/db_deploy_check.py`, `master_data/management/commands/bootstrap_company.py` (new), `Dockerfile` (new), `docker-compose.yml` (new), `.env.example` (new), `scripts/deploy.sh` (new).
- **Dependencies:** `P0-01`, `P0-02`.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** A fresh customer instance boots from zero via `docker compose up` + `bootstrap_company` in <5 minutes on Linux without R2 or Firebase, renders Arabic PDFs cleanly, and passes `db_deploy_check`.

### `P1-05` — Replace Tailwind Play CDN & External CDNs with Local Compiled Assets
- **Category:** Frontend Reliability & Performance
- **Evidence:** `templates/layouts/base.html:9-16,356-357`, `login.html`, and 4 print templates load Tailwind Play CDN (`cdn.tailwindcss.com`), Google Fonts (`Cairo`), Material Symbols, and Leaflet 1.9.4 exclusively from third-party CDNs on every page.
- **Recommended Solution:** Introduce a minimal build step (`package.json` + standalone Tailwind CLI outputting `static/css/app.min.css`), self-host `Cairo` woff2 + `Material Symbols` woff2 in `static/fonts/`, and vendor `leaflet.min.js`/`css` locally (loaded only on map-enabled pages via `{% block extra_head %}`).
- **Affected Files:** `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `templates/{sales,purchases}/*_print.html`, `static/css/*`, `static/fonts/*`, `static/libs/leaflet/*`.
- **Dependencies:** `P1-01`.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** App renders identically with zero external CDN requests when internet access is blocked (except optional live map tiles).

### `P1-06` — Decouple Pharma-Specific Hardcoding & Industry Presets
- **Category:** Productization / Multi-Industry Compatibility
- **Evidence:**
  - `activities/models.py:293-329` (`VisitTemplate.is_product_detailing_supported`) overrides the DB boolean flag with hardcoded Arabic/English pharma strings (`dr`/`pharmacy`/`طبيب`/`صيدلية`).
  - `activities/models.py:249-260` (`is_contact_eligible`) infers account types from pharma prefixes.
  - `accounts/models.py:25` & `setup_permissions.py` hardcode `medical_rep` (`مندوب دعاية طبية`) as a system role; `notifications/registry.py` hardcodes role names in 39 places.
  - `master_data/classification_service.py` seeds only medical specialties & healthcare account types.
  - `hr/models.py:12` hardcodes Egypt 14-digit NID regex (`^[23]\d{13}$`); `master_data/views.py:1311-1474` locks geocoding to Egypt.
- **Recommended Solution:** Make `VisitTemplate.enable_product_detailing` strictly honor the DB boolean; replace hardcoded `medical_rep` role-name checks with `Role.is_rep` / permissions; create selectable industry seed presets (`pharma_distribution`, `general_wholesale`, `retail_trading`, `services_b2b`) for `ContactSpecialty`, `ContactAccountType`, `AccountTypeReportGroup`, and `VisitTemplate`; make NID validation regex and geocoding country code configurable in `HRSettings`/`CompanyProfile`.
- **Affected Files:** `activities/models.py`, `accounts/models.py`, `accounts/permissions.py`, `accounts/management/commands/setup_permissions.py`, `master_data/classification_service.py`, `master_data/views.py`, `hr/models.py`.
- **Dependencies:** `P1-02`.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** A non-pharma trading company can initialize with `general_wholesale` preset seeing "العملاء" / "المناديب" / generic business types, zero medical specialties, and functional visit product presentation toggled solely by DB flag.

### `P1-07` — Add Core Commercial ERP Reports & Fix Sales Report Status Discrepancy
- **Category:** Commercial Readiness / Defect
- **Evidence:** `reports/` has ZERO Inventory, Purchase, Profitability/Margin, AR/AP Aging, or HR reports (62% of sections are pharma visit detailing); `reports/services.py:278` & `build_financial_per_rep_breakdown` count pending Sales Orders while `_handle_sales_and_returns` counts only `delivered`/`invoiced`; `reports/services.py:72` hardcodes Fri/Sat weekend.
- **Recommended Solution:**
  1. Align Sales Order status filter consistently across Performance Overview, `financial_per_rep_statistics`, and `sales_and_returns` (clearly distinguishing "Posted/Invoiced Sales" vs "Pending Orders").
  2. Read working days/weekends from `HRSettings.weekend_days` instead of hardcoded `(4, 5)`.
  3. Add 5 essential generic ERP report sections/built-ins to `reports/section_registry.py`: (a) Inventory Valuation & Low-Stock / Lot-Expiry Report, (b) Sales & Margin by Product / Category / Customer, (c) AR & AP Aging Buckets (0–30 / 31–60 / 61–90 / 90+), (d) Purchases & Vendor Spend Summary, (e) HR Attendance & Payroll Cost Summary.
- **Affected Files:** `reports/services.py`, `reports/section_registry.py`, `reports/filter_registry.py`, `reports/migrations/`.
- **Dependencies:** `P1-02`.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Non-pharma trading customers get complete Inventory, Aging, Purchases, and Margin reports with HTML/PDF/Excel parity; sales totals reconcile 100% across all report sections.

### `P1-08` — Fix High-Impact Operational Defects (Lot Deduction on Sales, Credit Limit Enforcement, Unwired Settings, UDF Save, Importers)
- **Category:** Business Workflow Integrity
- **Evidence:**
  1. `InventoryLot` is never deducted on `SalesOrder` (`SalesOrderItem` lacks lot/batch/expiry; zero FEFO/expiry check; zero lot UI).
  2. `CustomerAccount.credit_limit` is never enforced in `SalesOrderService` (unlike `VendorAccount.credit_limit` in Purchases).
  3. `contacts/views.py:791-817`: UDF `custom_values` save path broken (`ContactFieldSetting` unimported & uncalled).
  4. `contacts/timeline_service.py:249`: wrong `ApprovalAuditLog` actions hide visit rejections.
  5. `hr/attendance_service.py:1968`: `detect_absences_for_date` checks non-existent `employment_end_date` instead of `leaving_date`.
  6. `master_data/excel_importers.py`: `'check'` vs `'cheque'` mismatch + blank-code `IntegrityError` crashes.
  7. `master_data/breadcrumbs.py`: 4 unregistered perm codenames + 5 mismatched URL names.
  8. `treasury`: `'wallet'` vault type broken in UI/export/admin; `bank_name`/`iban`/`gl_account` missing from UI.
  9. 18 dead boolean settings in `SalesSettings`/`PurchaseSettings`/`LocationSettings`/`CompanyProfile` & dead `HRSettings.allow_visit_attendance_sync`.
- **Recommended Solution:** Implement lot/FEFO selection (when `CompanyProfile.use_batch_number=True`) + Stock Lots UI tab; add configurable `SalesSettings.enforce_customer_credit_limit` check; fix UDF save, timeline actions, absence `leaving_date`, Excel importers, breadcrumbs, and wallet vault UI; remove or explicitly wire all 18 dead settings flags so customers never toggle settings that do nothing!
- **Affected Files:** `sales/models.py`, `sales/services.py`, `inventory/services.py`, `templates/inventory/stock_list.html`, `contacts/views.py`, `contacts/timeline_service.py`, `hr/attendance_service.py`, `master_data/excel_importers.py`, `master_data/breadcrumbs.py`, `treasury/views.py`, `templates/treasury/vault_form.html`.
- **Dependencies:** `P0-07`.
- **Complexity:** Very Large | **Required for v1.0:** **YES** (credit limit, UDF, importers, breadcrumbs, dead settings cleanup); Lot/FEFO mandatory for Pharma/FMCG packages.
- **Acceptance Criteria:** Every visible setting toggle has real verified behavior; UDF fields save/display cleanly; FEFO deducts lots on Sales Orders when batch mode is enabled; credit limit blocks/warns per setting.

### `P1-09` — Clean Documentation Set & Commercial License / Delivery Packaging
- **Category:** Commercial Readiness
- **Evidence:** All 14 `docs/` files have contradictions (see Report §3) and WEA/PythonAnywhere specifics; no customer User Manual, Admin Guide, or generic Installation Guide exists; no license-key/deployment-manifest mechanism for Option A (no source) or clean export script for Option B (with source).
- **Recommended Solution:**
  1. Reconcile & rewrite core technical docs (`ARCHITECTURE`, `AUTHORIZATION`, `BUSINESS_LOGIC`, `API_REFERENCE`, `DEPLOYMENT`, `TESTING`, `UI_UX_GUIDE`) to match actual code with zero WEA specifics.
  2. Author Arabic User Guide + Admin/Deployment Guide.
  3. Create automated `scripts/build_customer_release.py` (verifies zero WEA files/PII/tests/internal docs before exporting source package or building obfuscated/containerized image).
- **Affected Files:** `docs/*`, `scripts/build_customer_release.py` (new).
- **Dependencies:** `P0-01`, `P1-01`..`P1-06`.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Release build script fails automatically if any WEA marker, `.xlsx`, `media/`, `.env`, or internal doc is present; fresh team member can deploy solely from `docs/DEPLOYMENT.md`.

---

## P2 — Important Improvements (Maintainability, Performance, UX & Commercial Value)

| ID | Title | Evidence & Affected Files | Complexity | Business / Technical Value |
|---|---|---|---|---|
| `P2-01` | **Wire Catalog Price Lists, Volume Discount Tiers & Multi-UOM Conversion** | `catalog/models.py:67-92` (`ProductVolumeDiscountTier`, `ProductPriceList`, `packing_boxes/cartons` are unwired). Wire into `sales/services.py` & `purchases/services.py`. | Large | Unlocks wholesale tiered pricing, customer-segment price lists, and carton/box/strip conversions. |
| `P2-02` | **Implement Quotations / Proforma Invoices & Partial Deliveries/Receipts** | Missing from `sales/` & `purchases/`. Add `SalesQuotation` (converts to `SalesOrder`) and partial delivery/receipt tracking. | Large | Major B2B wholesale & trading expectation (currently orders deliver 100% all-or-nothing). |
| `P2-03` | **Fix Top Performance Bottlenecks (N+1 & In-Memory Pagination)** | `accounting/dashboard_service.py:1003` (N+1 customer scope), `hr/payroll_service.py:1712` (N+1 payroll generation), `reports/views_reports.py:101` (in-memory pagination), `reports/visit_analytics.py:1532` (O(R×C) loop), `purchases/views.py:698` (full vendor tx load), `accounts/services.py:287` (session scan), `posting_service.py:109` (seed probe on GET), `notifications/services.py:259` (O(U) recipient loop). | Large | Scales smoothly from 20 users / 5k records to 500+ users / 500k+ records. |
| `P2-04` | **Add Double-Submit Idempotency Across All Financial Mutations** | Currently only `inventory_memo_create` & `vendor_payment_create` have tokens; missing on `collection_create`, `vault_deposit/withdraw/transfer`, `sales_order_create`, `purchase_order_create`, `expense_create`. | Small | Eliminates duplicate collections/orders on flaky Egyptian mobile networks. |
| `P2-05` | **Egyptian Payroll Statutory Engine (Income Tax + Social Insurance) & EOS Web UI** | `hr/models.py:458,1430` (flat manual insurance only, zero income tax); `EndOfServiceSettlement` has no UI. | Large | High-value upgrade for Egyptian SMEs with 20+ formal insured employees. |
| `P2-06` | **Cheque Lifecycle (PDC / Under-Collection / Bounced) & Bank Reconciliation** | `sales`/`treasury` treat `payment_method='cheque'` as instant cash; `VaultReconciliation` dropped in `accounting.0003`. | Large | Critical for B2B wholesale companies dealing heavily in post-dated cheques. |
| `P2-07` | **Refactor Giant Monolithic View/Service Files & Introduce Django Forms** | `activities/views.py` (6,164L), `hr/views.py` (3,781L), `sales/views.py` (3,607L), `contacts/views.py` (3,206L), `hr/views_settings.py` (1,406L) — zero `forms.py` in `contacts`, `sales`, `purchases`, `treasury`, `accounting`, `hr`, `accounts`. | Very Large | Dramatically lowers maintenance & bug rate across future upgrades. |
| `P2-08` | **UI/UX Consolidation (Unified Design Tokens, Mobile Cards & Terminology)** | Unify older `#27bebe`/inline-`<style>` templates with newer Tailwind tokens; standardize `الخزنة` vs `الخزينة`, `المخزن` vs `المستودع`, `أمر بيع` vs `طلب بيع`; remove orphan `detail_action_menu.html`; standardize date/number formatting. | Medium | Makes the entire ERP look and feel like one cohesive modern product. |
| `P2-09` | **QA Hardening: Clean-Install Test Suite, MySQL CI Pipeline & Frontend JS Tests** | Zero clean-install smoke test; zero CI workflow; MySQL vs SQLite parity untested; 12/15 JS files (including `smart_select.js` & `notifications_client.js`) untested; fix existing failing Django tests discovered in audit! | Medium | Prevents shipping regressions to paying customer installations. |
| `P2-10` | **Remove Orphan/Dead Models & Fix Minor Audit/Admin Drift** | Remove or retire `reports.{SalesTarget,CustomerCall,CoachingEvaluation}`, `master_data.{TicketType,ApprovalRequestType,DataSyncConfig,AgreementType}`, `User.{bypass_location_verification,has_custom_permissions}`; fix `SecurityAuditLog.ACTION_CHOICES`, `ProtectedMasterAdminMixin.response_delete`, `AgreementAdmin.mark_as_approved`, `seed_activities.py`, `VisitSampleItem`/`VisitExpense` UI decision, UTC `timezone.now().date()` -> `localdate()` in `activities/`. | Medium | Eliminates confusing dead UI/admin artifacts and subtle timezone/audit bugs. |

---

## P3 — Future Enhancements (Market Expansion & Vertical Add-Ons)

| ID | Title | Target Industries | Complexity | Notes |
|---|---|---|---|---|
| `P3-01` | **Egyptian ETA E-Invoicing & E-Receipt Integration** | All Egyptian B2B/B2C companies | Very Large | Requires ETA API v1.0 signing (USB token/HSM), GPC/GS1 item codes, WHT (1%/3%/5%), QR code on invoices. Strong local selling point. |
| `P3-02` | **Full i18n (Arabic RTL + English LTR Switcher)** | Multinationals, Gulf/MENA expansion | Very Large | Currently 0% i18n (1 `{% trans %}` tag). Needs `LocaleMiddleware`, `.po` catalogs, mirrored RTL/LTR CSS. |
| `P3-03` | **Multi-Currency & FX Gain/Loss Engine** | Import/Export, Trading, Gulf | Very Large | Add `Currency`, `ExchangeRate`, foreign-currency orders/vaults, realized/unrealized FX JEs. |
| `P3-04` | **Point of Sale (POS) & Barcode Scanning UI** | Retail, Pharmacies, Supermarkets | Very Large | Fast cashier screen, barcode scanner input, shift open/close Z-reports, thermal 80mm receipt printer. |
| `P3-05` | **Fixed Assets, Depreciation, Cost Centers & Budgets** | Medium/Large Enterprises | Large | Extends existing `accounting` GL & `JournalEntryLine` dimensions. |
| `P3-06` | **Manufacturing / Light Assembly (BOM & Work Orders)** | Factories, Pharma/Cosmetics Packaging | Very Large | Completely absent today; only pursue if targeting manufacturers. |
| `P3-07` | **Token/JWT REST API & Offline-First Mobile Sync** | Field Force in low-connectivity areas | Very Large | Replace session+CSRF-only `/api/v1/` with JWT/DRF or token auth + offline visit/order queue. |
| `P3-08` | **Customer/Vendor Portal & WhatsApp Automated Notifications** | B2B Distribution, Services | Medium | Auto-send WhatsApp PDF invoices/statements/payment reminders (huge demand in Egypt). |


ERP/CRM Productization — Progress Report & Remaining Prompt Roadmap
1. Where We Have Reached (Executive Dashboard)

We are approximately 35–40% through the end-to-end commercial productization journey, with the entire Audit (Phase 1), Engineering Blueprint (Phase 2A), and Core P0 Technical Hardening (Phase 2B: Stages 1A, 1B, 1C + Independent Technical Review) complete and verified.

Overall Phase & Stage Tracker
Phase / Stage	Objective	Status	Verified Result / Artifact
Phase 1 — Full Audit	Codebase, workflow, security, productization, demo & landing audit	DONE	6 audit docs in docs/productization-audit/
Phase 2A — Blueprint	Detailed architecture & stage-by-stage implementation plan	DONE	PHASE_2_IMPLEMENTATION_PLAN.md
Phase 2B — Stage 1A	Baseline stabilization (3 real bugs + 3 stale tests)	DONE	1,225/1,225 Django + 15/15 JS PASS (Report)
Phase 2B — Stage 1B	P0-02..P0-06: Clean migrations, Expense security, Contact PROTECT, Vault allowlist, Security bundle	DONE	1,243/1,243 Django + 15/15 JS PASS (Report)
Phase 2B — Stage 1C	P0-07 (5 deterministic financial fixes), P0-08 (notifications & queue health), P0-09 (MySQL sentinels & DocumentSequence)	DONE	1,260/1,260 Django + 15/15 JS PASS (Report)
Independent P0 Review	Adversarial read-only verification of Stages 1A–1C	DONE (PASS WITH CONDITIONS)	0 Critical, 2 High, 6 Medium, 3 Low findings (Review Report)
Stage 1D (New) — P0 Hardening Micro-Patch	Fix REV-001..REV-007 + commit clean P0 baseline + live MySQL 8.0 verification	NEXT STEP	Required before Stage 2 (REV-002 blocks Stage 2; REV-001/REV-012 block prod MySQL)
Stage 2 — P0-01 WEA Separation	Strip WEA PII/scripts/media & create clean commercial product repo	PENDING	Needs Decision #2 (separate repo approval)
Stage 3 — P1-01 + P1-05	Complete white-labeling (currency, branding, theme tokens) + zero-CDN local Tailwind/fonts/Leaflet	PENDING	Needs Decision #1 (product brand name/color)
Stage 4 — P1-02 + P1-06	Server-side EnabledModules entitlements + 4 data-driven industry presets	PENDING	Unlocks selling modular packages
Stage 5 — P1-04	Independent deployment (Docker/VPS, local_protected + R2/S3, bootstrap_company, cron, MariaDB backup)	PENDING	Needs Decision #4 (Option A hosting/license model)
Stage 6A — P1-07 + P1-08	5 Commercial ERP reports, Sales FEFO lots, Credit Limits, UDF, Breadcrumbs, dead-settings cleanup	PENDING	Packages 1 & 2 commercially sellable after 6A
Stage 6B — P1-03	Restore Accounting Web UI (COA, Manual JEs, 6 Financial Statements, Period & Year-End Closing)	PENDING	Packages 3, 4 & 5 commercially sellable after 6B
Stage 7 — P1-09 & Release QA	Commercial docs, Arabic user/admin guides, build_customer_release.py, MySQL/MariaDB CI matrix	PENDING	Final v1.0 release gate
Phase 3 — Commercial Demo	Clean synthetic demo DB generator (seed_demo_company), live demo instance & UI screenshots	PENDING	Governed by DEMO_PREPARATION_SPEC.md
Phase 4 — Landing Page & Sales Kit	Arabic/English commercial landing page, interactive package/source-code price calculator	PENDING	Governed by LANDING_PAGE_PRODUCT_BRIEF.md
Current Technical Snapshot
Working Tree: main @ 6ee24d3 with 49 modified files (+1,114 / -426 lines) + 9 new code/migration/test files + 11 docs in docs/productization-audit/ (all uncommitted so far — needs a clean commit after Stage 1D).
Verified Isolated Test Baseline: 1,260/1,260 Django tests passing (0 failures, 0 errors) + 15/15 Node.js JS tests passing + 0 Django system check issues + 0 pending migration drift.
Safety: Production DB and local wea_local DB remain 100% untouched. Tax-after-order-discount and GRNI (2150) remain 100% untouched awaiting accounting sign-off.
2. Decisions Required From You (And When Each Is Needed)

You do not need to decide everything upfront — here is the exact timing:

#	Decision	Needed Before	Options
D1	Repository Strategy (P0-01)	Stage 2	Recommended: Create a clean squashed commercial repo (erp-core-product) while keeping the existing WEA repo intact and unrisked.
D2	Product Brand Name, Logo & Default Color	Stage 3 & Phase 4	Supply the commercial product name (Arabic/English) and default primary hex color (or keep neutral placeholder until Phase 4).
D3	Option A (No Source Code) Delivery Model	Stage 5	Recommended: Vendor-managed isolated VPS hosting (strongest IP protection) + optional on-prem Docker with offline Ed25519 license.json by contract.
D4	CPA Sign-Off: Tax-After-Order-Discount & GRNI (2150)	Stage 6B (optional earlier)	Confirm whether to add opt-in apply_tax_after_order_discount and choose GRNI Option A (2150 clearing) vs Option B (coupled receipt+invoice).
D5	Launch Order: Staged vs All-in-One v1.0	Stage 6A/6B	Option A (Recommended): Launch Packages 1 & 2 after Stage 6A, then full Accounting GL UI in Stage 6B; or Option B: Wait for Stage 6B to launch all 5 packages together.
D6	Commercial Pricing Constants	Phase 4	Base core price, per-module prices, source-code multiplier (e.g., 2.0x), setup/hosting fees for the landing page calculator.
3. Exact Remaining Prompts You Need to Reach the Goal

To finish cleanly without context overload or regressions, run 10 focused prompts in this exact order (you can run one prompt per fresh session or consecutively, and use /plan or /boost on the larger stages like Stage 4 and Stage 6B):

Prompt 1 — Stage 1D: P0 Hardening Micro-Patch & MySQL Verification (Run Next!)
Purpose: Close every High/Medium finding from P0_INDEPENDENT_REVIEW_REPORT.md (REV-001, REV-002, REV-003, REV-004, REV-006, REV-007), run live isolated MySQL 8.0 concurrency tests (after you start Docker Desktop or supply a test MySQL user), and prepare a clean Git commit for the P0 baseline.
Prompt to send:

Execute Stage 1D (P0 Hardening Micro-Patch) based on docs/productization-audit/P0_INDEPENDENT_REVIEW_REPORT.md. Fix REV-002 (accounts/services.py:416 open-visit sentinel sync on user archive), REV-001 (treasury/services.py:1280-1284 canonical Vault -> PurchaseOrder lock order in reverse_vendor_payment), REV-003 (hr/payroll_service.py EOS non-negative inputs & non-None actor), REV-004 (sales/services.py so:cogs: date sync & create_return_order localdate + purchases/services.py PO edit date sync), REV-006 (contacts/services.py JournalEntryLine.contact guard), and REV-007 (historical apps.get_model in bootstrap_permissions_for_migration). Add regression tests for all 6, run the full isolated SQLite suite + JS suite + isolated MySQL 8.0 concurrency tests (master_data.tests_stage_1c), and produce PHASE_2_STAGE_1D_REPORT.md. Do not start Stage 2.

Prompt 2 — Stage 2: P0-01 WEA De-Branding & Clean Commercial Product Repository
Prerequisite: Prompt 1 complete + your approval of Decision D1 (separate clean repo).
Prompt to send:

Execute Stage 2 (P0-01 — WEA Isolation & Clean Product Preparation) per docs/productization-audit/PHASE_2_IMPLEMENTATION_PLAN.md. Neutralize hardcoded WEA defaults in CompanyProfile (additive AlterField only — never alter existing WEA DB rows), remove WEA legal |default: fallbacks from all print templates, remove FROZEN_CONTACT_SERIALS, auto-'WEA' catalog category, @wea.com hardcoding, and real branch GPS from hr_bootstrap_employees.py. Create a clean commercial product export/repository script (scripts/export_clean_product_repo.py) and an automated zero-leak verification test suite (tests_clean_release.py) proving 0 WEA PII, .xlsx, media/, wea_data/, or internal docs exist in the commercial export. Run full tests and do not start Stage 3.

Prompt 3 — Stage 3: P1-01 White-Labeling & P1-05 Zero-CDN Local Frontend Assets
Prerequisite: Prompt 2 complete + Decision D2 (default commercial brand name/color, or neutral defaults).
Prompt to send:

Execute Stage 3 (P1-01 Complete White-Labeling & P1-05 Local Compiled Assets) per docs/productization-audit/PHASE_2_IMPLEMENTATION_PLAN.md. Extend CompanyProfile with white-label identity, dynamic currency symbol, primary_color CSS theme tokens (--brand-*), export_prefix, country_code, week_start_day, and default_timezone. Replace all hardcoded WEA Pharma, ج.م (~904 sites), and #27bebe (~1,150 sites) with centralized CompanyProfile + format_money / |money template filter + CSS custom properties across web UI, login, Django Admin, PDF/Excel exports, and notifications. Compile Tailwind locally (static/css/app.min.css), self-host Cairo/Material Symbols/Leaflet + Arabic PDF TTF fonts, remove all runtime CDN tags, add multi-brand + zero-CDN automated tests, and run the full test suite.

Prompt 4 — Stage 4: P1-02 Server-Side Module Entitlements & P1-06 Industry Presets
Prerequisite: Prompt 3 complete.
Prompt to send:

Execute Stage 4 (P1-02 Configurable Module Entitlements & P1-06 Industry Presets) per docs/productization-audit/PHASE_2_IMPLEMENTATION_PLAN.md. Implement master_data.ModuleEntitlement, module_registry.py, and ModuleEntitlementMiddleware enforcing all 12 module keys across middleware, can_user_access_module(), has_perm_or_admin() (before superuser short-circuit), sidebar, /home/, Contact 360° tabs, Role Settings, Notifications, Reports, and cross-app HR/Accounting hooks. Decouple pharma hardcoding (VisitTemplate.is_product_detailing_supported, medical_rep strings, Egypt-only NID regex/geocoding, enable_pharma_fields) and implement the 4 data-driven presets (general_wholesale, pharma_distribution, b2b_services, retail_trading). Add end-to-end package isolation tests covering all 5 commercial packages.

Prompt 5 — Stage 5: P1-04 Independent Installation, Storage Portability & bootstrap_company
Prerequisite: Prompt 4 complete + Decision D3 (Option A hosting/licensing policy).
Prompt to send:

Execute Stage 5 (P1-04 Independent Deployment & Customer Onboarding) per docs/productization-audit/PHASE_2_IMPLEMENTATION_PLAN.md. Clean up config/settings.py (remove PythonAnywhere/WEA defaults, add env-driven Redis/Database CACHES, make Firebase FCM optional via ENABLE_PUSH_NOTIFICATIONS=False), implement MEDIA_STORAGE_MODE (r2, s3, local_protected via RBAC-gated views, local_dev), fix MariaDB backup compatibility in db_ops/backup.py, build idempotent python manage.py bootstrap_company (creating company profile, module entitlements, sequences, SuperAdmin, roles, preset classifications/templates, COA, and fiscal year), and add Dockerfile, docker-compose.yml (app + MySQL/MariaDB + Redis + Nginx + cron sidecar), .env.example, /healthz/, and scripts/{deploy,backup,upgrade_instance}.sh. Verify a clean production-mode boot + db_deploy_check + Arabic PDF render without R2 or FCM.

Prompt 6 — Stage 6A: P1-07 Commercial ERP Reports & P1-08 Business Workflow Fixes (FEFO, Credit Limits, Dead Settings)
Prerequisite: Prompt 4/5 complete.
Prompt to send:

Execute Stage 6A (P1-07 Commercial ERP Reports & P1-08 Operational Workflow Fixes) per docs/productization-audit/PHASE_2_IMPLEMENTATION_PLAN.md. Reconcile Sales Order status totals across Performance Overview and Reports, read weekend days from HRSettings, and add the 5 module-gated commercial reports (inventory_valuation_and_lots, sales_margin_breakdown, ar_ap_aging_buckets, purchases_vendor_summary, hr_attendance_payroll_summary) with HTML/PDF/Excel parity. Implement Sales FEFO InventoryLot deduction across all 4 SalesOrder stock mutation paths + Lots/Expiry UI, configurable enforce_customer_credit_limit, Contact UDF create/edit save path, Contact timeline rejection filter, HR absence leaving_date fix, Excel importer validation/cheque mapping, breadcrumb fixes, wallet/bank vault fields, and clean removal/hiding of the 36 verified dead settings fields.

Prompt 7 — Stage 6B: P1-03 Accounting Web UI Restoration (+ Optional Approved Tax/GRNI Policies)
Prerequisite: Prompt 4/5 complete + Decision D4 (CPA sign-off on Tax-after-discount & GRNI 2150, if desired in v1.0).
Prompt to send:

Execute Stage 6B (P1-03 Accounting Web UI Restoration) per docs/productization-audit/PHASE_2_IMPLEMENTATION_PLAN.md. Restore /finance/statements/ (Trial Balance, Monthly P&L, Balance Sheet, Cash Flow, Account Ledger, Subledger Reconciliation with HTML/PDF/Excel exports), build ERP web UI for Chart of Accounts CRUD (/finance/accounts/), Manual Journal Entries (/finance/journals/ draft/post/reverse), Fiscal Years & Periods + Year-End Closing Wizard (/finance/periods/), and expose GL mappings & cutover_date in /settings/accounting/. (Include approved Tax-after-order-discount and/or GRNI 2150 implementation ONLY if CPA sign-off is provided here.) Verify full accounting lifecycle tests with 0.00 reconciliation variance.

Prompt 8 — Stage 7: P1-09 Commercial Documentation, Release Packager & Full MySQL/MariaDB CI Gate
Prerequisite: Prompts 5, 6, 7 complete.
Prompt to send:

Execute Stage 7 (P1-09 Commercial Documentation, Clean Release Packager & Multi-Package QA Gate) per docs/productization-audit/PHASE_2_IMPLEMENTATION_PLAN.md. Rewrite the technical docs (docs/{ARCHITECTURE,AUTHORIZATION,BUSINESS_LOGIC,API_REFERENCE,DEPLOYMENT,TESTING,UI_UX_GUIDE}.md), author commercial Arabic User & Admin Guides plus UPGRADE_RUNBOOK.md and SOURCE_DELIVERY_GUIDE.md, finalize scripts/build_customer_release.py (with optional Ed25519 offline manifest verifier for Option A), add GitHub Actions CI running the full suite on MySQL 8.0 + MariaDB 10.11 + Node.js, and execute the final cross-package QA sign-off report.

Prompt 9 — Phase 3: Synthetic Commercial Demo Environment & Marketing Screenshots
Prerequisite: Prompt 8 complete (v1.0 clean product ready).
Prompt to send:

Execute Phase 3 (Commercial Demo Preparation) strictly following docs/productization-audit/DEMO_PREPARATION_SPEC.md. Build an idempotent python manage.py seed_demo_company command generating realistic, 100% synthetic Arabic business data (zero WEA data!) across all 12 modules with balanced GL (0.00 variance), pre-configured role demo accounts, reset script for live customer demos, and verification that every dashboard, chart, map, and PDF/Excel report renders cleanly.

Prompt 10 — Phase 4: Commercial Landing Page & Interactive Package/Pricing Calculator
Prerequisite: Prompt 8/9 complete + Decisions D2 & D6 (final brand identity + pricing numbers). (Note: Can also be designed earlier in parallel using Stitch MCP once D2 & D6 are set.)
Prompt to send:

Execute Phase 4 (Commercial Landing Page & Product Website) based on docs/productization-audit/LANDING_PAGE_PRODUCT_BRIEF.md, using our finalized brand [Brand Name], domain, and pricing constants [P_CORE, P_MOD, M_SOURCE, S_SETUP]. Build the responsive Arabic RTL (with optional English toggle) marketing site featuring module showcases, 5 commercial packages, interactive one-time license + source-code vs deployed-only price calculator, demo request CTA, and authentic demo screenshots.

Quick Summary of Next Action
Immediate next prompt: Send Prompt 1 (Stage 1D — P0 Hardening Micro-Patch) (start Docker Desktop first if you want us to run the live MySQL 8.0 concurrency tests in the same pass!).
At the same time, confirm Decision D1 (confirming we will isolate the commercial product into a clean squashed repository in Stage 2 while leaving the existing WEA repository untouched).
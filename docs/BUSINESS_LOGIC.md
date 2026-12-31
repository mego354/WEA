# Authoritative Business Logic & Domain Rules

This document summarizes the verified domain rules enforced across all 13 applications.

---

## 1. Contacts & CRM (`contacts`)

- **Canonical Statuses:** `customer`, `lead`, and `inactive` (synchronized via `contacts.services.sync_contact_statuses`).
- **Selector Rules:**
  - Sales Orders and Unplanned Visits strictly require `is_customer=True, status='customer'` (historical `lead` orders can still be edited without switching to another `lead`, and returns/collections against historical `lead` debt remain supported).
  - Planned Visits allow active `customer` and `lead` contacts within the user's authorized Brick/Area scope.
- **Per-Address GPS & In-Place Editing:** Each `ContactAddress` stores independent `(latitude, longitude)`. Editing a contact updates addresses in place by `address_id[]` to preserve primary keys referenced by visits and delivery orders. Device GPS is **never** auto-saved onto contact addresses during visits.
- **Gold VIP & Custom Fields (UDF):** `Contact.is_gold` is governed by `contacts:contacts/manage_gold`. Active `ContactFieldSetting` definitions render and persist via `Contact.custom_values` on create, edit, and 360° detail views.
- **Historical Data Protection (`delete_contact_safely`):** Database-level `on_delete=PROTECT` plus atomic service validation block deleting any contact with visits, agreements, planned visits, sales/purchase orders, collections, vendor payments, non-zero/historical subledger transactions, or GL `JournalEntryLine` references.

---

## 2. Field Visits, Plans & GPS Integrity (`activities`)

- **Single Open Visit Constraint:** Nullable unique column `Visit.active_open_owner_id` + row-level `select_for_update()` locking enforce at most **one** open visit (`status='started'`, `ended_at IS NULL`) per `visit.owner` across all roles.
- **Atomic Unplanned Visits:** Creating an unplanned visit locks `date=timezone.localdate()` and atomically creates + starts the visit (rolling back completely on GPS or validation failure).
- **Address Snapshot & GPS Verification:** Visits snapshot the selected `ContactAddress` coordinates and text at creation and validate both Start and End GPS against that snapshot (respecting template tolerance override and the 3 stage-specific GPS bypass permissions).
- **Post-Approval Editing:** Editing an already-approved visit as a representative invalidates approval (`approval_status='pending'`, `waiting_for_reapproval=True`) while preserving `ApprovalAuditLog` history.
- **Mutually Exclusive Agenda:** `/agenda/` splits non-cancelled visits cleanly into unfinished (`زيارات اليوم`) and finished (`الزيارات الفعلية`).
- **Counted Visit Eligibility (`reports/visit_analytics.py`):** Counted visits require `status='finished'`, `approval_status!='disapproved'`, and `outcome_eligibility != 'unsuccessful'`. Unsuccessful finished visits are reported separately without inflating coverage.

---

## 3. Inventory & FEFO Lot Allocation (`inventory`, `catalog`)

- **Weighted Average Cost (WAC):** Incoming purchases and inward memos recalculate `InventoryStock.product_cost` using exact `Decimal` WAC math (`0.01`, `ROUND_HALF_UP`).
- **FEFO Sales & Return Lot Reconciliation (`InventoryLotService`):**
  - Driven by `CompanyProfile.use_batch_number`, `use_expiry_date`, `is_batch_mandatory`, and `is_expiry_mandatory`.
  - Locks `InventoryLot` rows (`select_for_update()`) ordered by earliest `expiry_date` (`nulls_last`), strictly skips expired lots (`expiry_date < localdate()`), slices exact `(batch_number, expiry_date, quantity)` lines onto `InventoryMemoItem`, and restores/reconciles exact lot quantities on sales order edits, cancellations, reversals, resalable sales return creation/editing/deletion, and purchase return stock posting—without altering WAC or GL `1300`/`5100`.
- **Inter-Warehouse Transfers:** Execute immediately and atomically on creation (paired outward + inward memos), with net-delta editing and destination-validated reversal.

---

## 4. Sales, Purchases, Credit Limits & Treasury (`sales`, `purchases`, `treasury`)

- **Single Source of Truth for Balances:** `CustomerAccount` + `CustomerTransaction` (AR) and `VendorAccount` + `VendorTransaction` (AP) are the sole authoritative balance ledgers.
- **Per-Order Remaining Balance & Payment Caps:** Computed as `max(0, grand_total - active_payments - eligible_returns)` via subquery annotations (never overridden by manual `payment_status`). Order-linked `Collection` and `VendorPayment` entries are concurrency-capped at the selected order's remaining balance; free payments remain uncapped at the order level. Collection order pickers (`/sales/collections/create/` & `/sales/api/search/orders/?unpaid_only=1`) filter by authoritative Remaining > 0 and surface Remaining first, while `CustomerTransaction(reason='collection')` records the `sales_order` FK when order-linked.
- **Per-Line VAT UI (`SYS-04` Phase A) & Accounting Policy Boundary:** Sales Order and Purchase Order Create/Edit forms expose per-line `tax_percentage[]` auto-populated from `Product.tax_percentage` (`0 <= tax_pct <= 100` validated server-side across Sales Orders, Purchase Orders, Sales Returns, and Purchase Returns) with live subtotal/discount/VAT/grand-total calculation matching backend `SalesOrderItem.save()`. *(Note: Tax-After-Order-Discount and Output/Input VAT GL account split remain frozen pending Owner + CPA sign-off.)*
- **Independent Fiscal Invoice & Credit Note Numbering (`SYS-06`, `sales.0018`):** Financially posted `SalesOrder` records allocate an immutable yearly fiscal invoice number (`INV-YYYY-00001`, `invoice_number`/`invoice_date`) and financially posted `SalesReturnOrder` records allocate an immutable credit note number (`CN-YYYY-00001`, `credit_note_number`/`credit_note_date`) via `DocumentSequenceService.next_yearly_code()`. Draft/pending unposted orders retain `NULL` fiscal numbers; if an order already posted financially on submission is later rejected, its allocated `invoice_number` is preserved immutably (never reused) and referenced in the financial reversal entry. Historical orders are never retroactively numbered, and HTML Print + ReportLab PDFs surface fiscal numbers alongside labeled legal company/party identifiers (`س.ت`, `ب.ض`).
- **Piece Count Integrity:** `PurchaseOrder`, `PurchaseReturnOrder`, and `SalesReturnOrder` expose `effective_items_quantity` summing line quantities whenever cached `items_quantity` is unset, backed by additive backfill migrations (`purchases.0013`, `sales.0017`).
- **Customer Credit Limit Enforcement:** Configured via `SalesSettings.enforce_customer_credit_limit` (`off` | `warn` | `block`, default `off`). Checked on `SalesOrderService.create_order()` and `update_order()` whenever `CustomerAccount.credit_limit > 0` and `current_balance + net_order_delta > credit_limit`.
- **All-Status Net-Delta Editing:** Non-cancelled Sales Orders and Purchase Orders support atomic net-delta editing (adjusting stock, FEFO lots, subledger balances, and reversing/reposting GL entries on date or amount changes) provided customer/supplier is unchanged and `new_net_total >= total_paid`.
- **Immutable Payments & Protected Vault Reversals:** `Collection` and `VendorPayment` are never physically deleted; they support atomic audited reversals. Direct manual `VaultTransaction` reversal is restricted to an explicit allowlist of manual reference types; service-managed transactions must be reversed through their owning parent service.
- **Non-Cash Settlements:** Customer and vendor account settlements adjust subledger balances via `reason='settlement'` with zero vault, cash, or inventory impact.

---

## 5. General Ledger & Financial Statements (`accounting`)

- **Immutable Double-Entry GL (`AccountingPostingService`):** Every `JournalEntry` requires balanced `total_debit == total_credit` (`0.01`), ≥2 lines, active accounts, and an open `FiscalPeriod`. Posted entries are immutable and can only be reversed via an audited inverse `JournalEntry`.
- **ERP-to-GL Bridge (`ERPAccountingBridge`):** When `AccountingSettings.auto_post_operational_entries=True` (and on/after `cutover_date` once opening balances are posted), operational documents automatically post idempotent balanced JEs using configurable GL mappings in `AccountingSettings` (including `owner_drawings_account` and `retained_earnings_account`).
- **Web GL Suite:**
  - **6 Financial Statements** (`/finance/statements/`): Trial Balance, Monthly GL P&L, Balance Sheet, Direct Cash Flow, Subledger Reconciliation, and Account Ledger — with HTML, PDF, and Excel parity.
  - **Chart of Accounts** (`/finance/accounts/`): Tree management with strict system/control/posted-line protection.
  - **Manual Journal Entries** (`/finance/journals/`): Draft creation/editing/deletion, balanced posting, PDF voucher export, and audited reversal.
  - **Fiscal Years, Periods & Year-End Closing** (`/finance/periods/`): Period lock/reopen and atomic `FiscalPeriodService.close_fiscal_year()` zeroing revenue/expense accounts into Retained Earnings (`3200`).
- **Operating Expenses:** Configurable approval threshold (`require_expense_approval_above`) enforced across create, edit, approve, reverse, and delete workflows with `SecurityAuditLog`.

---

## 6. HR, Attendance & Payroll (`hr`)

- **GPS Attendance:** Branch geofence verification, shift/grace timing windows, exception requests, auto-penalties, and `detect_absences_for_date` guarding strictly against `employment_status != 'active'` and past `leaving_date`.
- **Advances & Payroll:** Distinguishes `vault_disbursement` (cash-funded, posted to GL `1400`) from `payroll_only` (deducted purely on payroll without cash outflow). Payroll runs aggregate salaries, allowances, rewards, penalties, advances, sales incentives, and rep custody offsets, with atomic disbursement and reversal.
- **End-of-Service Settlements (`EndOfServiceService`):** Balances vault-disbursed vs. payroll-only advance recovery accurately to `0.00` GL variance and enforces non-negative monetary inputs and object-level DataScope.

---

## 7. Performance Analytics & Composable Reports (`reports`)

- **Sales Reconciliation:** Performance Overview, Per-Rep Financial Breakdown, and Customer Financial Reports consistently report **Invoiced / Delivered Net Sales** (`status__in=('delivered', 'invoiced')` minus eligible returns), displaying Pending Orders separately as a non-additive metric.
- **9 Built-In Composable Reports (Module-Gated, HTML/PDF/Excel Parity):**
  - Field & Account: `user-performance`, `customer-field-activity`, `customer-financial`, `account-status`
  - Commercial ERP: `inventory-valuation-lots`, `sales-margin-analysis`, `ar-ap-aging`, `purchases-vendor-summary`, `hr-attendance-payroll` (payroll columns strictly gated on `hr:payroll/view` and restricted to `approved`/`partially_paid`/`paid` runs)

---

## 8. Database Backup Management & Failure Alerting (`master_data`, `notifications`)

- **Logged Backup Service (`master_data/db_ops/backup.py::run_logged_backup`):** Both CLI (`python manage.py db_backup`) and Web UI (`POST /settings/backups/create/`) acquire a process-safe non-blocking backup lock and persist immutable `master_data.BackupRunLog` entries with actor, trigger (`manual`/`scheduled`/`cli`), engine (`vendor`), file name (`artifact_filename`), size, SHA-256 checksum, `started_at`/`finished_at` timestamps, and sanitized error messages, write `SecurityAuditLog`, and emit `system.backup_failed` on failure (deduplicated per day for scheduled runs).
- **Explicit Local-Only Disclaimer:** Web UI backups are stored locally on the application server (`DB_BACKUP_DIR`); operators are explicitly advised to copy backups offsite or mount persistent external storage for disaster recovery.

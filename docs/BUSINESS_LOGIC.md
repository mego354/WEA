# Core Business Logic & Workflows

This document describes the business rules, transaction invariants, lifecycle status machines, and financial/inventory logic implemented in WEA Pharma ERP.

---

## 1. Field Visit Lifecycle (`activities`)

```mermaid
stateDiagram-v2
    [*] --> Planned : Bulk Planning (/planned-visits/)
    [*] --> InProgress : Direct Unplanned Visit (/visits/create/ Atomic Start)

    Planned --> PendingApproval : Rep Submits Plan (Requires Manager Approval)
    Planned --> Approved : Manager Submits Plan (Auto-Approved)
    PendingApproval --> Approved : Manager Approves (plan_action / visit_action)
    PendingApproval --> Disapproved : Manager Rejects

    Approved --> InProgress : Start Visit (start_visit)
    InProgress --> Completed : Checkout / End Visit (end_visit)
    Completed --> PendingApproval : Creator Edits Answers (waiting_for_reapproval=True)
    Completed --> [*]
```

### 1.1 Automatic Planned vs. Unplanned Determination & Plan-Based Approval Lifecycle
- **Zero Ambiguity**: Manual selection of planned vs. unplanned visit type has been eliminated.
- **Bulk Planned Visits & Visit Plans (`activities.VisitPlan`)**:
  - Generated via bulk daily planning (`/planned-visits/bulk-add/`).
  - Each submission creates a distinct `VisitPlan` with a unique ID (`plan_id`, e.g. `PLAN-YYYYMMDD-0001`) and links all planned visits to it.
  - Form notes/comments are stored strictly as the plan comment (`plan.comment`), displayed directly above each plan in `planned-visits/` and `agenda/`.
  - **Notifications**: Bulk planning suppresses individual visit-creation notifications at source (`plan_id` / `_suppress_creation_notification`) and emits one single plan-level notification (`activities.plan_submitted`).
  - **Approval Workflow**: If the plan creator lacks `activities:visits/approve`, the plan and its visits are created with `approval_status='pending'`. Authorized managers within the data scope can approve/reject the entire plan via `/planned-visits/plan/<pk>/action/<action>/` or approve individual visits.
- **Unplanned Visits (Atomic Create + Start)**: Initiated via `/visits/create/` (when not `planned_item_id`). Backend forces `is_planned=False`, locks `date=timezone.localdate()`, auto-approves (`approval_status='approved'`), and executes creation + `start_visit` inside `transaction.atomic()` (`create_and_start_unplanned_visit`)—rolling back completely (0 unstarted visits, 0 notifications) if GPS verification, required `start_only` questions, or single-open-visit validation fails.
- **Single Open Visit per Owner**: A partial DB `UniqueConstraint` (`unique_open_visit_per_owner` on `owner` where `status='started'` and `ended_at IS NULL`) and service/model validation enforce at most one open visit per `visit.owner` across all roles (no SuperAdmin/Manager bypass).
- **Date Restriction**: Visits can only be started when the visit date matches the actual current local date (`visit.date == timezone.localdate()`). Visit time fields have been completely removed.
- **Agenda Counts**: `agenda_view` computes separate `planned_visits_count` (`is_planned=True` / plan items), `unplanned_visits_count` (`is_planned=False`), and `total_visits_count`.
- **Re-approval Trigger on Edits**: Any permitted edit to a visit's date or template (pre-start/pre-end) or questionnaire answers (post-end) immediately invalidates existing approval: sets `approval_status='pending'`, `waiting_for_reapproval=True`, clears prior approver info, and writes structured changes with `approval_required=True` to the Complete Visit Timeline.

### 1.2 GPS Distance Validation, Geofencing, & Forced Bypass Tracking
- **Configurable Allowed Distance**:
  - Global default: `LocationSettings.tolerance` (default 300 meters).
  - Template override: If `LocationSettings.allow_template_distance_override` is enabled and `VisitTemplate.has_special_location_settings=True`, the template's `special_tolerance` takes precedence.
- **Coordinate Handling & Decimal Separator Resilience**:
  - The distance calculation engine (`calculate_haversine_distance`) and verification services sanitize input coordinates by converting comma decimal separators to standard dots prior to float and Decimal conversion, preventing localization crashes.
- **Stage-Specific Validation (`verify_visit_location`)**:
  - **Start (`stage='start'`)**: Mandatory when starting a visit (`start_visit` or atomic unplanned `visit_create`) if `LocationSettings.verify_visits=True`. Missing or out-of-range coordinates are strictly rejected unless bypassed by an authorized user with `activities:visits/bypass_gps` (bypass UI stays hidden unless distance exceeds tolerance or GPS fails/is denied, and stale modal bypass state is reset when opening or back within tolerance).
  - **Completion (`stage='end'`)**: Mandatory when ending a visit (`end_visit`) if `LocationSettings.verify_end_visit_distance=True`.
- **Forced GPS Start & End Separation**:
  - Forced GPS bypass at start is recorded distinctly in `gps_forced_start`, `gps_forced_start_by`, and `gps_forced_start_at`.
  - Forced GPS bypass at end is recorded distinctly in `gps_forced_end`, `gps_forced_end_by`, and `gps_forced_end_at`.
  - Both actions generate separate `ApprovalAuditLog` records and display dedicated badges in visit list and detail views.
- **Server-Side GPS Integrity / Suspicious Location Detection (`activities/gps_integrity.py`)**:
  - Runs non-blockingly inside `verify_visit_location()` at start/end without altering `distance`/`allowed_distance` rules, warning the rep, or auto-rejecting visits.
  - Evaluates technically supported web/server signals (`invalid_or_zero_accuracy`, `impossible_travel_speed`, `exact_coordinate_clone`, `stale_or_drifted_timestamp`). Browser-based detection cannot inspect OS-level mock location apps/APIs; VPN/IP signals are never treated as standalone proof of GPS spoofing.
  - Classifies `Visit.gps_integrity_status` as `normal`, `suspicious`, `confirmed_manipulation` (only when multiple high-confidence signals concur), or `undetermined` (missing coords or evaluation failure).
  - Visibility in `visit_detail`, `visits_list`, `visits_list` filtering (`?gps_integrity=`), and `visits_export` is strictly gated on `activities:visits/view_gps_suspicion` + `ScopeResolutionService`.
- **Evidence Photos Removed**:
  - Photo evidence capture, storage, and permission (`activities:visits/evidence`) have been completely removed across the entire application.

### 1.3 Visit Outcome & Questionnaire Architecture
- **Visit Outcome via Questionnaire**:
  - Visit-level `visit_outcome` and `feedback` model fields have been removed completely.
  - The visit outcome is collected as Question #1 (`نتيجة الزيارة`) in every `VisitTemplate`.
  - Answers are stored in `visit.questionnaire_answers` and rendered dynamically via `visit.outcome_display` and `visit.get_qa_display_list()`.
- **Pre-Start / Pre-End Visit Editing (`visit_edit` / `POST /visits/<pk>/edit/`)**:
  - Editing is restricted strictly to date, template, and double-visit flag while unended (`status not in ('finished', 'cancelled')`).
  - All permitted edits trigger re-approval (`approval_status='pending'`, `waiting_for_reapproval=True`).
  - **Creator Edit Tracking**: Whenever the original visit creator (`visit.created_by_id == user.id`) applies an actual field change (or edits questionnaire answers post-end via `visit_update_answers`), `visit.edited_by_creator` is marked `True` along with `last_edited_by` and `last_edited_at`. Non-creator (e.g. manager) edits record `last_edited_by`/`last_edited_at` without setting `edited_by_creator=True`, and no-op submissions leave `edited_by_creator` untouched. Filterable on `visits/` and `visits/export/` via `?edited_by_creator=yes|no` within `ScopeResolutionService`.
- **Suggested Products Questionnaire Question (`question_type='suggested_products'`) & Per-Question Product Restrictions**:
  - `VisitTemplateQuestion` supports `'suggested_products'` as a first-class question type managed in the Question Builder (`options` cleared to `[]`) and exposed across `visit_templates_api`, template preview, visit completion, visit dossier, `visits_list` (`Answers` modal via batch preloading `preload_visit_qa_product_map`), `visits_export`, and post-end Answer Editing.
  - **Independent Per-Question Restrictions (`restrict_products` + `allowed_products` M2M)**: Each `suggested_products` question resolves its pool via `VisitTemplateQuestion.get_effective_products_pool()`:
    - When `restrict_products=True` (or explicit `allowed_products` are configured), ONLY that question's active+sellable `allowed_products` are offered and accepted (isolated from sibling questions and template-level defaults).
    - When `restrict_products=False` and `allowed_products` is empty (default for all existing templates), the question is **unrestricted** and falls back to `VisitTemplate.get_suggested_products_pool()` (`template.get_eligible_suggested_products()`, else global `LocationSettings.get_eligible_suggested_products()`, else `Product.get_eligible_for_visits()`).
    - Non-`suggested_products` question types always force `restrict_products=False` and clear `allowed_products`.
  - Submissions store validated lists of product IDs in `visit.questionnaire_answers[str(q.id)]` and sync `visit.detailed_products` when detailing is supported. Server validation (`get_question_product_choices`, `parse_suggested_products_submission`, `validate_submitted_question_ids`) enforces `is_required`, rejects products outside the specific question's allowed pool, rejects cross-template/manipulated question IDs and invalid/inactive/non-sellable product IDs, yet preserves previously stored historical products so historical edits can keep or remove prior selections without failing validation.
- **Post-End Questionnaire Answer Editing (`visit_update_answers` / `POST /activities/visits/<pk>/update-answers/`)**:
  - Allowed **only after the visit has finished** (`status == 'finished'`) by the visit owner/creator (or SuperAdmin) with `activities:visits/edit_answers` or `activities:visits/edit`.
  - Supports all question types including `suggested_products`, plus legacy `detailed_products` (`detailed_products_present=1`) on templates without a `suggested_products` question.
  - Updating questionnaire answers triggers re-approval (`approval_status='pending'`, `waiting_for_reapproval=True`), records before/after answer diffs (with readable product names) in `ApprovalAuditLog` and `SecurityAuditLog`, updates `edited_by_creator` / `last_edited_by` / `last_edited_at`, and appears in the Complete Visit Timeline.
- **Agenda Start-Visit Execution**:
  - Clicking «بدء الزيارة» from `agenda/` executes the exact same start workflow as the visit details page (capturing GPS, verifying geofence, displaying authorized bypass options when out of range, and answering check-in questions), rather than merely redirecting.
- **Removal of Cancellation Actions & Any-Stage Visit Deletion Rules**:
  - Visit cancellation buttons and actions have been completely removed from the UI.
  - Authorized users holding `activities:visits/delete` (`حذف الزيارات`) within object-level DataScope can delete visits at **any lifecycle stage** (`planned`, `started`, `finished`, `cancelled`), completely decoupled from `LocationSettings`.
  - Deleting a visit removes associated `PlannedVisitItem` records (and empty parent `VisitPlan` rows), safely cleans up unshared `ERPAttachment` / `Visit.photo` files, and preserves a complete snapshot + `ApprovalAuditLog` history in `SecurityAuditLog(action_type='VISIT_DELETED')`.
  - Deleting items in `/planned-visits/` (`planned_visit_item_delete`) is allowed regardless of `pending` approval status; when the linked visit has already started or finished, it additionally enforces `activities:visits/delete` + visit-level DataScope and delegates to the same atomic visit-deletion cleanup.
  - RBAC and DataScope are checked before revealing visit existence.
- **Visit Detail Actions**:
  - Direct manual status overrides (`change_status` / `manage_status`) are prohibited; visits progress exclusively through `approve`, `disapprove` (only while `approval_status != 'approved'`), `start`, and `complete`.

### 1.4 Visit Start Workflow & Questionnaire Stages
- **Separation of Stages**:
  - `start_only`: Check-in questions answered when starting the visit (e.g. site open status, arrival observations).
  - `end_only` / `all`: Completion questions answered when documenting and concluding the visit (e.g. detailing outcome, objections, sample delivery).
- **Check-In Validation**:
  - Required `start_only` questions are validated server-side during the `start_visit` mutation.
  - Successful start transitions the visit to `status = 'started'`, sets `started_at`, and populates `visit.questionnaire_answers`.
- **Elimination of Duplicate Start**:
  - Once started, the active visit dossier immediately renders the completion form and the "End Visit" (`complete`) action.
  - The "Start Visit" button is hidden once active, and duplicate start POST requests redirect safely without state degradation.
- **Visit ContactAddress Binding & No Auto-Saved GPS**:
  - Starting a planned visit (`start_visit`) or creating+starting an unplanned visit (`create_and_start_unplanned_visit`) accepts `contact_address_id` (validated server-side to belong to `visit.contact`, defaulting to `contact.main_address`).
  - Both live FK (`Visit.contact_address`, `SET_NULL`) and immutable historical snapshots (`contact_address_title`, `contact_address_text`, `customer_latitude_snapshot`, `customer_longitude_snapshot`) are stored and used consistently for Start and End GPS verification (`verify_visit_location`) and GPS integrity checks.
  - When the selected address has no registered GPS coordinates, `verify_visit_location` **never** auto-saves device coordinates onto any `ContactAddress` or `Contact`; when verification is active, authorized `activities:visits/bypass_gps` is required.
- **Mutually Exclusive Agenda Sections (`/agenda/`)**:
  - **Top (`زيارات اليوم`)**: all unfinished visits (`planned`, `started`, unfinished unplanned visits, uncreated `PlannedVisitItem`s), preserving `VisitPlan` grouping, comments, and plan-level approval actions.
  - **Bottom (`الزيارات الفعلية`)**: all finished visits (`status='finished'` or `ended_at IS NOT NULL`), preserving quick approve/reject actions for pending finished visits.
  - Strictly mutually exclusive (zero duplicates, `today_visits_count + actual_visits_count == total_visits_count`), with `cancelled` visits excluded from both sections.

### 1.5 Visit Templates & Mandatory Questions
- **Role Restrictions**: Templates can be restricted to specific roles (`restricted_roles`). Unrestricted templates are available to all authorized roles.
- **Client-First Filtering**: Available templates dynamically filter based on the selected contact's account type (`is_contact_eligible(contact)`).
- **Mandatory Completion Validation**: When ending a visit (`can_end_visit`), every required question in the template (including active conditional questions) must have non-empty answers.

---

## 2. Data Integrity, Foreign Key Protection & Unified Deletions
- **Protected Relations (`ProtectedError`)**: Physical deletion of core entities (Products, Contacts, Areas, Roles) is protected by foreign key constraints. If related records exist (e.g. stock movements, invoices, visits, subareas, users), deletion is prevented and a clear, descriptive Arabic error message is displayed.
- **Audit Trails & Reversals**: Financial transactions (e.g. `VaultTransaction`) and inventory documents are never hard-deleted; instead, business logic requires financial reversal (`vault_transaction_reverse`) creating an explicit reversing entry and balancing the ledger.
- **Global Confirmation Standard**: All deletion and reversal actions trigger the unified modal (`showConfirmDeleteModal`) rather than native browser alerts.

---

## 2. Sales Order Lifecycle (`sales`)

```mermaid
stateDiagram-v2
    [*] --> Invoiced : Direct Creation (Atomic Stock Deduction + Customer Debit + Status 'invoiced')
    Invoiced --> Invoiced : Manual Payment Status Update (Credit / Partial / Paid / Returned)
    Invoiced --> [*] : Deleted (Atomic Stock & Balance Reversal, only if no collections exist)
```

### 2.1 Direct Execution Architecture & Safe Reversal Engine
- **Direct Automation on Creation (`create_order`)**: To eliminate multi-step status machine overhead and support rapid ERP commercial operations:
  1. Validates available warehouse stock for all line items atomically with row-level locks (`select_for_update()`). If stock is insufficient, creation is rejected immediately with a descriptive validation error.
  2. Posts an inward/outward balanced `InventoryMemo` (`memo_type='out'`, `status='posted'`), directly reducing `qty_on_hand` and updating batch lots.
  3. Records the financial debit entry in the customer ledger (`CustomerAccount`) via `CustomerTransaction` (`reason='sales'`), increasing customer receivables.
  4. Directly sets the order status to `invoiced` (`status='invoiced'`) and payment status to `credit` (`payment_status='credit'`).
- **Safe Delta Reconciliation on Edit (`update_order`)**:
  - Modifications to quantities or items compute stock and financial deltas atomically.
  - Decreasing quantity restores stock to warehouse; increasing quantity validates availability and deducts stock.
  - Customer account balance is adjusted by the exact difference in order grand total.
  - **Protection Invariant**: Orders in any non-cancelled status (including orders with linked collections) support net-delta editing provided the customer is unchanged and `new_net_total >= total_paid` (see `AGENTS.md` Rule 19). Orders with linked active collections remain blocked from physical deletion.
- **Safe Reversal on Deletion (`delete_order`)**:
  - Requires permission `sales:orders/delete` and manage scope.
  - **Collection Block**: Deletion is strictly blocked if any payment collections are linked to the order (`order.collections.exists()`).
  - Restores deducted stock to the warehouse, reverts customer account balance, deletes related `CustomerTransaction` and `InventoryMemo`, and logs `SALES_ORDER_DELETED` in `SecurityAuditLog`.
- **Backward Compatibility**: Downstream service methods (`prepare_order`, `deliver_order`, `invoice_order`) remain idempotent and safe if called by legacy scripts.
- **Customer-Only Selectors & Preserved Historical Leads**:
  - All general Sales/Returns/Collections/Accounting customer dropdowns, filter drawers, and `sales_customers_search_api` use `ScopeResolutionService.get_scoped_choices(user, 'customers', 'sales')` filtered strictly to `is_customer=True, status='customer'`.
  - `validate_sales_customer_eligibility()` in `sales/services.py` strictly enforces `status='customer'` on new `SalesOrder` creation, allows editing an existing historical `lead` `SalesOrder` while keeping its current customer (rejecting switches to other `lead`/`inactive` contacts), and permits Sales Returns and Collections (including `CollectionsExcelImporter`) against legitimate historical `lead` orders/balances while rejecting `inactive` or history-less `lead` contacts. Historical `lead` records remain intact in lists, statements, ledgers, reports, and exports.

### 2.2 Operational Payment Status (`payment_status`)
- Independent from order fulfillment, `SalesOrder` maintains an operational `payment_status` tracking settlement progress:
  - `credit` (آجل) — default on creation.
  - `partial` (جزئي) — partial collection received.
  - `paid` (مدفوع بالكامل) — fully collected.
  - `returned` (مرتجع) — refunded or returned.
- **Authority**: Managed via dedicated modal action on `sales_order_detail.html` restricted to users with permission `sales:orders/manage_payment_status`.
- **Audit Logging**: Every transition generates entries in both `ApprovalAuditLog` and `SecurityAuditLog`.
- **Advanced List Filtering**: Replaced obsolete fulfillment status tabs with active payment status filters, total amount range (`total_min` / `total_max`), and remaining balance range (`remaining_min` / `remaining_max`) with active filter chips.

### 2.3 Live Available Stock Display & Strict Atomic Validation
- On order creation and editing, available warehouse stock is displayed in real-time next to product selections via `/inventory/api/warehouse-stock/`.
- Clear red visual alerts warn the user if requested quantities exceed available stock.
- On order drafting/submission, orders are saved with pending status. Authoritative stock validation and atomic deduction execute strictly during order approval under `select_for_update()`.
- Sales by representatives are strictly constrained to warehouses accessible within their configured data scope.

### 2.4 Pricing, Discounts, and Taxes
- **Line-Item Discounts**: Verified to be between 0% and 100%.
- **Order-Level Discounts**: Verified not to exceed subtotal.
- **Shipping Fees**: Strictly non-negative.
- **Taxation Modes**: Inclusive or Exclusive based on `CompanyProfile.tax_mode`.

---

## 3. Purchase Order Lifecycle (`purchases`)

```mermaid
stateDiagram-v2
    [*] --> Settled : Direct Creation (Credit Limit Check + Stock Increment + Vendor Credit + Status 'settled')
    Settled --> Settled : Manual Payment Status Update (Credit / Partial / Paid / Returned)
    Settled --> [*] : Deleted (Atomic Stock, Lot, Installment & Vendor Balance Reversal)
```

### 3.1 Direct Execution Architecture & Supplier Credit Limit Validation
- **Supplier Credit Limit Check**: During PO creation (`PurchaseOrderService.create_order`), if the supplier has a configured `credit_limit > 0`, the system verifies that `current_balance + order_total <= credit_limit`. If violated, order creation is rejected with a descriptive error.
- **Immediate Stock Inward & Recalculation**:
  - Automatically posts an inward `InventoryMemo` (`memo_type='in'`, `status='posted'`).
  - Increments warehouse stock (`InventoryStock.qty_on_hand`) and updates batch lots.
  - Recalculates product weighted average unit cost:
    $$\text{New Cost} = \frac{(\text{Current Qty} \times \text{Current Cost}) + (\text{Received Qty} \times \text{Purchase Price})}{\text{Current Qty} + \text{Received Qty}}$$
- **Immediate Financial Recording**:
  - Creates a credit transaction on `VendorAccount` (`VendorTransaction` with `reason='purchase'`), increasing accounts payable.
  - Automatically creates a open `VendorInstallment` for the net total.
  - Sets order status directly to `settled` (`status='settled'`).
- **Operational Payment Status (`payment_status`)**:
  - Independent operational field (`credit`, `partial`, `paid`, `returned`).
  - Managed via modal on `purchase_order_detail.html` restricted to users with permission `purchases:orders/manage_payment_status`.
- **Safe Reversal on Deletion (`delete_order`)**:
  - Requires permission `purchases:orders/delete` and manage scope.
  - **Reversal Blocks**: Strictly blocks deletion if payments exist (`order.payments.exists()`), if any installments have been settled (`settled_amount > 0`), or if any purchase return orders reference this order (`order.returns.exists()`).
  - **Stock Availability Verification**: Verifies warehouse has sufficient stock to deduct before reversing.
  - Atomically reverses stock, decrements lots, reverses vendor account balance, deletes installments, transactions, memos, and the order itself, logging `PURCHASE_ORDER_DELETED` in `SecurityAuditLog`.

---

## 4. Multi-Warehouse Inventory Transfers (`inventory`)

- **Immediate Atomic Execution (`ProductTransferService.create_request`)**: Transfers execute immediately upon creation (`status='transferred'`) with zero pending approval or manual `تنفيذ التحويل المخزني` step, reusing `InventoryMemoService._apply_memo_core` with canonical `(warehouse_id, product_id)` locking to generate paired `outward_memo` and `inward_memo`, update source/destination stock & lots, recalculate destination WAC (positive costs only), and emit `TRANSFER_REQUEST_EXECUTED`.
- **Net-Delta Editing (`ProductTransferService.update_transfer`)**: Reconciles only net differences per `(warehouse_id, product_id)` across source/destination warehouses without failing when unrelated destination stock was subsequently consumed.
- **Safe Reversal (`ProductTransferService.reverse_transfer` / `cancel_request`)**: Validates destination warehouse `qty_available` and lot balances before atomically restoring source stock, deducting destination stock, cancelling linked memos, and preventing double reversals.
- **Timeline**: Complete chronological history rendered via `build_transfer_timeline`.

### 4.1 Warehouse Lifecycle, CRUD, Scoping & Safe Deletion Integrity (`inventory.Warehouse`)
1. **Permissions & Scoping**: Managed via `inventory:warehouses/manage` and `inventory:warehouses/delete`. SuperAdmin accesses all warehouses; Managers manage warehouses in their assigned Main Area and its child subareas; Representatives access only their assigned custody warehouse.
2. **Safe Deletion Validation (`WarehouseService.delete_warehouse`)**: Deletion is strictly prevented if:
   - Any stock on hand exists (`qty_on_hand > 0`).
   - Any inventory memos (`InventoryMemo`) are linked to the warehouse.
   - Any pending or completed transfer requests (`ProductTransferRequest`) reference the warehouse.
   - Any sales orders (`SalesOrder`) or purchase orders (`PurchaseOrder`) reference the warehouse.
3. **Advanced Filters & Scoped Statistics**: The list view (`warehouses_list`) includes an off-canvas drawer filtering by type (`main`, `rep`, `standard`), status (`active`, `inactive`), governorate/area, assigned custodian, and search terms, with dynamically calculated stats cards.

### 4.2 Warehouse Stock Listing & Historical Specific-Day Snapshot (`/inventory/`, `/inventory/export/`)
- **Single Source of Truth (`InventoryStockQueryService.build_stock_snapshot`)**: Both `/inventory/` (`inventory_stock_list`) and `/inventory/export/` (`inventory_stock_export`) share one service enforcing `get_scoped_queryset(..., 'inventorystock')` DataScope and supporting inline **Warehouse** (`warehouse`) and **Specific Day** (`as_of_date`) filters alongside multi-select drawer filters (`warehouse`, `category`, `stock_status`) and Arabic search.
- **Historical End-of-Day Reconstruction (`as_of_date < today` in `Africa/Cairo`)**: Executes one bounded `InventoryMemoItem` SQL aggregation over visible `(warehouse_id, product_id)` pairs using cutoff `as_of_date + 1 day 00:00:00 Africa/Cairo`:
  $$\text{Stock}_{\text{as-of}} = \max\!\bigl(0,\; \text{qty\_on\_hand}_{\text{now}} - \text{AppliedIn}_{\ge \text{cutoff}} + \text{AppliedOut}_{\ge \text{cutoff}} + \text{ReversedIn}_{\text{active on day}} - \text{ReversedOut}_{\text{active on day}}\bigr)$$
  This preserves opening balances seeded without a memo, accurately accounts for memos reversed/cancelled after `as_of_date`, ignores draft/never-applied cancelled memos, displays `—` for live-only reservations (`display_qty_reserved = 0`), reconciles KPI cards and `stock_status` filtering across the full filtered set, and carries exact date-labeled columns/filename into Excel exports.

---

## 5. Treasury Operations (`treasury`)

- **Cash Vaults (`Vault`)**: Each representative has a dedicated cash vault for collections. Central vaults hold corporate funds.
- **Deposit / Withdraw Operations**: Viewing a vault does not grant funds mutation rights. Deposits and withdrawals require `treasury:vaults/transfer` or `treasury:transactions/create` permissions.
- **Concurrency Safety**: Vault balances are locked using `select_for_update()` during deposits, withdrawals, and collections.
- **Negative Balance Prevention & Controlled Vendor Payment Exception**: Withdrawals (`withdraw_funds`), manual outflows (`record_vault_manual_transaction`), outgoing transfers (`transfer_funds`), inflow reversals (`reverse_vault_transaction`), customer collection reversals (`CollectionService.reverse_collection`), and bulk Excel vendor payment imports (`VendorPaymentsExcelImporter`) strictly prohibit exceeding the vault's available balance. The **sole** controlled exception is direct vendor payment creation via `/treasury/payments/create/` (and `/vendor-payments/create/`), where `TreasuryService.record_vendor_payment(..., allow_negative_vault_balance=True)` permits a negative resulting balance **only** when the acting user holds the explicit Role Settings permission `treasury:payments/allow_vault_balance_exceeding` (non-bypassable even for SuperAdmin/superuser; initially enabled for `accountant` and `superadmin`). Reversing an overdraft `VendorPayment` (`reverse_vendor_payment`) restores the exact prior vault balance via an `inflow` `VaultTransaction`, and `VENDOR_PAYMENT_CREATED` audit logs record `previous_vault_balance`, `new_vault_balance`, `vault_balance_exceeded`, `overdraft_amount`, and `override_permission_used`. `vendor_payment_create` also enforces session + cache `idempotency_token` deduplication to prevent duplicate disbursements.

### 5.1 Vault Lifecycle, CRUD, Scoping & Financial Integrity (`treasury.Vault`)
1. **Permissions & Scoping**: Controlled via `treasury:vaults/manage` and `treasury:vaults/delete`. Scoped by `ScopeResolutionService` across `OWN`, `AREA`, and `ALL`.
2. **Opening Balance Setup**: Non-zero initial balance is posted atomically inside `@transaction.atomic` as a `VaultTransaction` with `reference_type='opening_balance'` and audited via `SecurityAuditLog`.
3. **Safe Deletion Validation (`VaultService.delete_vault`)**: Deletion is strictly blocked if:
   - Current balance is non-zero (`current_balance != 0.00`).
   - Any financial movements exist (`VaultTransaction`).
   - Any vendor payments (`VendorPayment`) or customer collections (`Collection`) are linked to the vault.
4. **Advanced Filters**: The list view (`vaults_list`) includes an off-canvas filter drawer covering vault type (`cash`, `bank`), custody type (`rep`, `central`), active status, area, assigned custodian, and numerical balance range (`balance_min`, `balance_max`).
5. **Vault Zero-Balance Settlement (`TreasuryService.settle_vault_to_zero`)**: Authorized users holding explicit Role Settings permission `treasury:vaults/settle` (in `EXPLICIT_ROLE_ONLY_PERMISSIONS`, seeded to `superadmin` only) within vault manage scope may zero any non-zero vault balance (positive or negative) directly to `Decimal('0.00')` with a mandatory reason. Arbitrary target balances are prohibited. Settlement creates `VaultTransaction(transaction_type='settlement', previous_balance=..., amount=abs(prev), running_balance=0.00, reference_type='vault_zero_balance')` without inflating cash inflow/outflow metrics, logs `VAULT_BALANCE_SETTLED`, and emits `treasury.vault_balance_settled`. Reversing a settlement (`reverse_vault_transaction`) requires `treasury:vaults/settle`, restores the exact prior delta via `settlement_reversal` without artificial inflow/outflow, and logs `VAULT_SETTLEMENT_REVERSED`. Negative vault balances display `dir="ltr"` + rose styling + `عجز` consistently across views, APIs, and Django Admin.

### 5.2 Bi-directional User Account Linked Assets Assignment (`accounts`)
1. **Direct Profile Assignment**: From the user profile edit interface (`/settings/users/<pk>/edit/`), managers and administrators can view and assign the user's default custody warehouse and vault.
2. **Data Scope Enforcement**: Selectable warehouses and vaults are strictly scoped to the editing user's `manage_scope`.
3. **Audit Trail**: Modifications are audited in `SecurityAuditLog` with explicit before/after values under `USER_UPDATED`.

---

## 7. Agreements Lifecycle (`activities.Agreement`)

- **2-Status Lifecycle**: `new` (جديدة) and `done` (منجزة).
- **Client Scoping**: Agreement client dropdown is dynamically scoped using `get_visit_eligible_contacts_queryset(qs, request.user)` (SuperAdmin = all, Manager = Main Area + child bricks, Rep = assigned Bricks).
- **Status Transitions & Auto-Approval**:
  - Marking an agreement as completed (`done`) or reopening it (`new`) requires `activities:agreements/approve` and manage scope (`can_user_access_object(user, agreement, 'approve')` / `can_user_access_object(user, agreement, 'done')`).
  - Anti-self-approval has been removed: users holding `activities:agreements/approve` auto-approve agreements they create and may approve/transition their own agreements within scope. Users without `activities:agreements/approve` remain blocked.
- **Scoped Edit and Deletion Status Rules**:
  - Agreements may be edited (`/activities/agreements/<pk>/edit/`) or deleted (`/activities/agreements/<pk>/delete/`) **only while in unapproved state** (`status in ('new', 'disapproved')`) by users holding `activities:agreements/edit` or `activities:agreements/delete` within `ScopeResolutionService` (`can_edit_agreement` / `can_delete_agreement`).
  - Deletion (`POST` only) removes linked `ERPAttachment` records atomically and writes permanent `AGREEMENT_DELETED` entries to `SecurityAuditLog`. List row actions use the `more_vert` popup menu (`row_action_menu.js`) and global confirmation modal (`confirm_delete_modal.html`).
- **Clean Isolated Timeline**: `build_agreement_timeline` strictly isolates agreement events (`action_type__startswith='AGREEMENT_'`), eliminating any foreign visit or plan events.
- **Advanced List Filtering**: Slide-out filter drawer matching visits UX with dynamic active filter chips, customer selector, status, governorate, brick, amount range (`amount_min` / `amount_max`), and date range.

---

## 8. Sales Returns & Purchase Returns

### 8.1 Sales Return Orders (`sales.SalesReturnOrder`)
- **Direct Automation on Creation**: Returns reference an eligible invoiced sales order.
- **Immediate Stock Restocking**:
  - Resalable items (`condition='resalable'`) generate an inward memo and increment `InventoryStock.qty_on_hand` and batch lots.
  - Damaged items (`condition='damaged'`) are logged in the inward memo for documentation but are excluded from sellable inventory.
- **Immediate Financial Settlement**:
  - Generates a credit transaction on `CustomerAccount` (`reason='sales_return'`), reducing customer receivables.
  - Status is set directly to `settled` (`status='settled'`).
- **Safe Reversal on Deletion (`delete_return_order`)**:
  - Requires permission `sales:returns/delete` and manage scope.
  - Atomically deducts restocked inventory (for resalable items), restores customer receivables balance, deletes the credit transaction and memo, and logs `SALES_RETURN_DELETED`.

### 8.2 Purchase Return Orders (`purchases.PurchaseReturnOrder`)
- **Direct Automation on Creation**: Linked to an existing settled purchase order.
- **Returnable Quantity Invariant**: Cannot return more than originally received quantity minus previous returns.
- **Immediate Warehouse Dispatch**:
  - Verifies sufficient stock availability in the warehouse under `select_for_update()`.
  - Generates an outward memo and decrements `InventoryStock.qty_on_hand` and lot quantities.
- **Immediate Financial Settlement**:
  - Generates a debit note on `VendorAccount` (`reason='purchase_return'`), reducing accounts payable.
  - Status is set directly to `settled` (`status='settled'`).
- **Safe Reversal on Deletion (`delete_return_order`)**:
  - Requires permission `purchases:returns/delete` and manage scope.
  - Atomically restores deducted stock to the warehouse, restores lot balances, restores accounts payable balance, deletes debit transaction and memo, and logs `PURCHASE_RETURN_DELETED`.

---

## 9. Vendor Payments (`treasury.VendorPayment`), Order Balances & Invoice State

- **Direct Vendor Payment Flow (`/treasury/payments/create/`)**: The obsolete `VendorPaymentRequest` (`treasury/payment-requests/`) workflow and table have been completely removed. All vendor disbursements originate directly from `/treasury/payments/create/` (`TreasuryService.record_vendor_payment`) with AJAX Purchase Order lookup (`purchases_orders_search_api?unsettled=1` returning non-cancelled/non-rejected POs with `_annotated_remaining > 0`) and direction-clear vendor balance lookup (`treasury_vendor_balance_api`).
- **Authoritative Per-Order Remaining Formula (`with_payment_totals()`)**:
  - `SalesOrder` / `PurchaseOrder` remaining = `0.00` for `cancelled`/`rejected`, else `max(0.00, grand_total - active_non_reversed_payments - eligible_returns(approved|delivered|settled))`. Manual `payment_status` never overrides this arithmetic.
  - Derived financial status (`derived_payment_status`): `cancelled`, `settled` (`remaining == 0`), `partial` (`paid > 0 and remaining > 0`), or `unpaid` (`paid == 0 and remaining > 0`).
  - List filters (`remaining_min`, `remaining_max`, `financial_status`, `has_returns`) and KPI cards aggregate directly from `_annotated_remaining`, `_annotated_total_paid`, and `_annotated_total_returned`.
- **Order-Linked Cap vs. Free Payments**:
  - When a `purchase_order` is selected, view-level `manage` scope + supplier ownership check and backend validation under `select_for_update()` enforce `amount <= purchase_order.outstanding_balance`.
  - Free payments (`purchase_order=None`) remain uncapped at the order level and adjust `VendorAccount` + FIFO open `VendorInstallment`s.
- **Purchase Order Invoice Posting State (`PurchaseOrder.is_invoice_posted`)**:
  - Determined from real accounting evidence (`invoiced_at` or an active linked `VendorTransaction(reason='purchase', transaction_type='credit', is_reversed=False)`), never faked from order status. Legacy link repair is handled via `python manage.py repair_purchase_invoice_links [--apply]`.
- **Immutable Reversal (`TreasuryService.reverse_vendor_payment`)**:
  - `VendorPayment` (and `Collection` via `CollectionService.reverse_collection`) are never physically deleted; authorized users reverse them atomically with a mandatory reason, posting reversing `VaultTransaction` and `VendorTransaction`/`CustomerTransaction` entries, restoring exact `Settlement`/`VendorInstallment` allocations, releasing the linked order's paid balance, and blocking duplicate reversals.

---

## 10. Arabic Search Normalization Service (`master_data.search_utils`)

All search operations across contacts, catalog, purchases, sales, treasury, and activities utilize unified normalization:
- **Alef Normalization**: `أ`, `إ`, `آ`, `ٱ` → `ا`.
- **Ta Marbuta**: `ة` → `ه`.
- **Ya / Alef Maqsura**: `ى` → `ي`.
- **Diacritics & Tatweel**: Tashkeel (harakat) and Kashida (`ـ`) stripped.
- **SQL Portability**: Sequential SQL `Replace` functions evaluated natively in SQLite and PostgreSQL.
- **Signature Tolerance**: Accepts both `(queryset, fields, query)` and `(queryset, query, fields)` dynamically.

---

## 11. Form Error Recovery & Data Preservation

To protect data entry against accidental loss during server-side validation failures:
- **Zero Redirect on Error**: Form submissions that fail validation re-render the template directly with HTTP 400 Bad Request instead of redirecting.
- **Input & Dynamic Row Re-population**: All scalar inputs, selected relationships, and dynamic item rows (products, quantities, unit prices, discounts, conditions, notes) are packaged as `submitted_items` / `submitted_data` and injected directly into template contexts and JavaScript initialization scripts.
- **Consistent Across Modules**: Enforced across Sales Orders (`sales_order_create`, `sales_order_edit`), Sales Returns (`sales_return_order_create`), Purchase Returns (`purchase_return_order_create`), and Inventory Memos/Transfers (`memo_create`, `product_transfer_create`).

---

## 12. Integer-Only Quantities, Visit Questionnaire & Safe User Deletion

- **Integer-Only Quantities (`master_data.validation_utils.parse_positive_integer_quantity`)**: All Sales, Purchases, Inventory Memos, and Product Transfer quantities must be positive whole integers (`>= 1`, or `>= 0` where zero-qty return rows are skipped). Both HTML inputs (`step="1" min="1"`) and backend services enforce integer-only values.
- **Visit Template Questions (`end_only`)**: New and edited `VisitTemplateQuestion` records enforce `stage='end_only'` so questionnaire answers are collected during visit completion; historical `start_only` answers remain accepted if already recorded on in-progress visits. `Visit.get_qa_display_list()` maps stored option keys (`yes`/`no`, `successful`/`unsuccessful`, and choice `value`s) to Arabic labels.
- **Safe User Deletion (`accounts.services.delete_user_safely`)**: Protected by `users:users/delete`. Blocks self-deletion, SuperAdmin deletion, and deletion of users holding active warehouse stock or non-zero vault balances. Revokes active sessions, reassigns `PROTECT`-ed historical records (`Visit`, `VisitPlan`, `PlannedVisitDay`, `SalesTarget`, `CustomerCall`, `CoachingEvaluation`) to the inactive `historical_archive@wea.com` archive account, and records `USER_DELETED` in `SecurityAuditLog`.

---

## 13. WEA ERP Historical Data Integration (`master_data.wea_integration_service`)

Historical and operational ERP records from the Bricks-Rep WEA exports (`wea data/*.xlsx` and `data_folder/users.xlsx`) are integrated via the idempotent management command `python manage.py integrate_wea_data` (supporting `--dry-run`, `--wea-dir`, and `--data-dir`) **without modifying the database schema**:

- **Matching & Idempotency**:
  - `Contact` matched by `serial_num` (primary) and `code` (secondary); literal `code='nan'` cleaned to `''`; pure suppliers set to `is_customer=False`.
  - `Product` matched by `sku_code`; `Warehouse` and `Vault` matched via canonical name maps (`WH-REP-0095` renamed to `عهدة د. أحمد عبد العظيم`; `خزنة الحسابات` provisioned).
  - Transactional models (`PurchaseOrder`, `PurchaseReturnOrder`, `SalesOrder`, `SalesReturnOrder`, `Collection`, `VendorPayment`, `InventoryMemo`, `CustomerTransaction`, `VendorTransaction`) are idempotently keyed by their unique `serial_num` / `serial` / `memo_number`.
  - `customers accounts.xlsx` pagination duplicates (`299` exact duplicate `AccountID` rows) are deduplicated, and the `299` dropped accounts present in `customer transactions 1 & 2` are recovered automatically.
- **Historical Warehouse & Vault Resolution**:
  - `memos.xlsx` (`9,107` memos) provides exact historical warehouses for `5,447` Sales Orders, `279` Sales Returns, and `9` Purchase Orders. Unmatched orders fall back to the creator's rep custody warehouse (for rep-created SOs/SROs) or `المخزن الرئيسي بضاعه` / `مخزن المستلزمات` (for admin/POs).
  - Current `InventoryStock` and `InventoryLot` balances are loaded authoritatively from `inventory stock.xlsx` without replaying historical order stock deductions.
  - `vaults transactions.xlsx` (`3,758` entries from `2026-01-10` onward) provides exact vaults for `35/35` vendor payments and `1,592` collections; earlier collections map to the creator's rep vault or `الخزينة الرئيسية - المقر الرئيسي` without altering reconciled vault closing balances.
- **Historical Archive Users**: `17` former/system users referenced in Excel are stored as inactive archive accounts (`is_active=False`, `role=None`, unusable password) so attribution is preserved without granting access or triggering rep warehouse/vault provisioning.
- **Documented Source Exceptions & Schema Limitations**:
  - Customer `[W0047] مخزن ميجا فارم العياط` uses the approved `customers accounts.xlsx` balance (`1,988.20 EGP`) while preserving all 69 source transactions (net `-846.80 EGP`, documented discrepancy `2,835.00 EGP`).
  - `VendorPayment #10000` (`6,500.00 EGP`, `مصنع البطل للبخاخات دمياط`) is imported as `status='cleared'` linked to `خزنة WEA` with `debit_transaction=None` because no corresponding row exists in `vendor transactions.xlsx`.
  - Because the existing schema is preserved without migrations, Bricks-Rep collection status/cheque metadata is preserved inside `Collection.notes`, and historical timestamps on `VaultTransaction` and `InventoryMemo` are preserved on `created_at`.

---

## 14. Automatic Posting, Account Zeroing, Global Excel Engine, Notifications & Admin Deletion Policy

- **Automatic Accounting & Inventory Posting (Zero Manual Invoicing)**:
  - Manual `فوترة وترحيل للحسابات` / `ترحيل للحسابات` UI actions have been removed from Sales Orders, Sales Returns, Purchase Orders, and Purchase Returns.
  - When `SalesSettings.require_manager_approval` / `PurchaseSettings.require_manager_approval` is enabled (and actor is non-SuperAdmin), orders start as `pending` and automatically post stock + customer/vendor ledger entries immediately upon manager approval (`invoiced` / `settled`). When disabled, posting executes atomically upon creation.
  - All posting paths (`_post_order_stock_and_ledger`, `_post_return_stock_and_ledger`) are idempotent under `select_for_update()` and prevent double-posting.
  - Safe historical reconciliation command: `python manage.py backfill_accounting_postings [--apply] [--report-json=...]` links existing ledger transactions to non-invoiced/delivered orders with zero balance drift and zero stock replay while preserving unresolved pending orders for manual review.
- **Account Zeroing (`تصفير الحساب`)**:
  - `CustomerAccountService.zero_balance()` (`/sales/customers/accounts/<pk>/zero/`, permission `sales:customers/zero_balance`) and `TreasuryService.zero_vendor_balance()` (`/treasury/vendors/<pk>/zero/`, permission `treasury:vendors/zero_balance`).
  - Posts a non-cash accounting adjustment (`reason='adjustment'`) setting `current_balance = 0.00` and `overdue_balance = 0.00`.
  - **Strict Invariants**: Never alters vault balances, never creates fake `Collection` or `VendorPayment` records, never modifies individual `SalesOrder`/`PurchaseOrder` `payment_status`, preserves complete transaction history, enforces `ScopeResolutionService`, writes `SecurityAuditLog`, and emits centralized notifications.
- **Global Reusable Excel Import/Export Engine (`master_data/excel_import_engine.py`, `excel_importers.py`)**:
  - File-backed temporary staging under `MEDIA_ROOT/tmp_imports/` (24h TTL, zero session bloat, zero DB migrations).
  - Supports 2-sheet `.xlsx` templates (`البيانات` + `التعليمات`), pre-commit validation (types, duplicates, FKs, `ScopeResolutionService`), paginated filterable preview, downloadable `.xlsx` error reports with formula-injection protection, explicit confirmation (never silently skips invalid rows), atomic commit, `SecurityAuditLog`, and `catalog.excel_import_completed` notification.
  - Covers 10 approved first-wave entities (`contacts`, `products`, `categories`, `areas`, `warehouses`, `planned_visits`, `stock_adjustments`, `collections`, `vendor_payments`, `inventory_stock`); `users` is strictly excluded.
- **Centralized Notifications System (`notifications` App — Capacitor-Ready)**:
  - 61 registered business events across all 11 ERP apps (`notifications/registry.py`), configurable per-role via the 3-tab Role Settings UI (`البيانات والنطاقات` | `الصلاحيات` | `قواعد الإشعارات`).
  - Delivered via `transaction.on_commit()` with strict 4-layer `ScopeResolutionService` + RBAC filtering, actor exclusion, deduplication, 45s visibility-aware polling, 90-day retention (`prune_old_notifications`), and extensible push channel stub + device registration (`NotificationDevice`).
- **4-Category Django Admin Deletion Policy (`master_data/admin_mixins.py`)**:
  - All registered ERP models preserve database `PROTECT` constraints and explicitly inherit one of: Category 1 (`SafeCascadeAdminMixin`), Category 2 (`ProtectedMasterAdminMixin`), Category 3 (`ControlledServiceDeleteAdminMixin`), or Category 4 (`ImmutableAdminMixin` / `SingletonSettingsAdminMixin`).

---

## 15. Account-Level Financial Single Source of Truth, Non-Cash Settlements & Safe Reconstruction

- **Single Source of Truth**:
  - `CustomerAccount` (`current_balance`, `overdue_balance`, `due_this_month_balance`) + `CustomerTransaction` is the sole authoritative source for customer receivables (`Contact.total_outstanding_balance` delegates directly to `CustomerAccount.current_balance`).
  - `VendorAccount` + `VendorTransaction` is the sole authoritative source for vendor payables.
  - Independent per-order debt displays, filters (`remaining_min`/`remaining_max`), PDF order balance-due rows, and per-order collection/payment/payment-request caps have been removed.
- **100% Manual `payment_status`**:
  - `SalesOrder.payment_status` and `PurchaseOrder.payment_status` are strictly manual administrative tags and are never auto-updated by collections, vendor payments, or settlements.
- **Non-Cash Account Settlements & Reversals**:
  - Customer settlements (`CustomerAccountService.record_settlement` / `reverse_settlement`, URLs `accounting_customer_settle` & `customer_settlement_reverse`) and Vendor settlements (`TreasuryService.record_vendor_settlement` / `reverse_vendor_settlement`, URLs `accounting_vendor_settle` & `vendor_settlement_reverse`) post `reason='settlement'` ledger entries with **strictly zero vault, cash, or inventory impact**, full `SecurityAuditLog` entries, and double-reversal protection (`is_reversed`, `reversal_transaction`).
- **Any-Vault Collections**:
  - `CollectionService.record_collection` accepts `cash`, `cheque`, or `bank_transfer` into any active authorized `Vault` chosen by the user.
- **Safe Financial Reconstruction (`reconstruct_wea_financials`) & Unified Reset/Import/Reconcile (`master_data/wea_data/`)**:
  - `wea_reset`, `wea_import`, and `wea_reconcile` (backed by `master_data/wea_data/reset_service.py`, `import_service.py`, and `reconciliation_service.py`) provide modular, local-SQLite-only data reset, streaming Excel re-import from `wea data/`, and three-way financial reconciliation.
  - **Preservation Invariants**: `wea_reset` preserves Contact `#6489` (`شيماء البقشيشى`), `User`, `Role`, `Area`, `Product`, `Warehouse`, `Vault`, settings, and `SecurityAuditLog`, cleans dangling `Notification`s, and writes a `WEA_DATA_RESET_APPLIED` audit entry.
  - **Non-Empty Target Protection**: `wea_import` refuses to import into non-empty transactional/financial tables (no schema migration required for idempotency) and suppresses notification signals during bulk historical inserts.
  - **Accounting Conventions**: Customer accounts are **debit-positive** (`current_balance = Σ debit - Σ credit`); Vendor accounts are **credit-positive** (`current_balance = Σ credit - Σ debit`). `wea_reconcile` compares Bricks Reference vs Excel Source vs Imported DB and exits non-zero on critical mismatches.
  - **Per-Address Contact GPS & PK Preservation**: Every `ContactAddress` independently stores its own `latitude` and `longitude` selected via the shared `location_picker.html` modal on Contact Create/Edit and displayed with its own Google Maps link on Contact Detail. `contact_edit` diffs addresses in place by `address_id[]` (updating existing PKs rather than deleting and recreating) so `Visit.contact_address` and order `delivery_address` foreign keys remain intact.
  - **Duplicate Contact Address Merging (`contacts.services.merge_missing_addresses`)**: When `wea_import --sections contacts` encounters existing contacts (`--on-existing=skip` or `update`) or duplicate serial rows within the same workbook, it compares incoming addresses using Arabic/whitespace-normalized keys `(area_id, brick_id, title, street_address)`, adds only genuinely missing addresses (`is_main=False` when a main address already exists), enriches missing GPS coordinates in place without overwriting valid GPS or breaking existing address PKs, skips Contact `#6489` completely, and logs `CONTACT_ADDRESSES_MERGED` only when changes occur.

---

## 16. Field Performance Analytics, Visit Reporting, Account-Type Groups & Dashboard Statistics

All visit execution and account-coverage metrics are calculated centrally by `reports.visit_analytics.VisitAnalyticsService` and reused across `/performance/overview/`, `/reports/<slug>/`, and `/home/`.

### 16.1 Qualifying Counted Visit Definition & Separate Unsuccessful Finished Visits
- **Qualifying Counted Visit (`COMPLETED_VISIT_Q`)**: `status == 'finished'`, `approval_status != 'disapproved'`, AND `outcome_eligibility != 'unsuccessful'`.
  - Evaluated centrally in `activities/visit_outcome.py` against the template outcome question (`VisitTemplateQuestion.system_key='visit_outcome'`, with structural option-value and Arabic/English text fallbacks).
  - **Explicit successful answer** → `outcome_eligibility='counted'` (**counted**).
  - **Explicit unsuccessful answer** (or historical finished visit with empty `questionnaire_answers` and `is_successful=False`) → `outcome_eligibility='unsuccessful'` (**excluded** from counted totals, working days, averages, and customer coverage).
  - **Missing question, missing answer, invalid/unrecognized answer, unexpected error, or historical `is_successful=True` with empty answers** → `outcome_eligibility='unknown'` (**counted**, preserving existing behavior).
  - Includes finished visits awaiting re-approval (`waiting_for_reapproval=True`, `approval_status='pending'`) or distance-exception review; excludes `cancelled`, `disapproved`, unstarted `planned`, and still-open `started` visits.
- **Unsuccessful Finished Visits (`UNSUCCESSFUL_FINISHED_VISIT_Q`, `الزيارات المنتهية غير الناجحة`)**: Tracked and displayed as a separate statistic (`analytics.unsuccessful_finished_visits`) across Performance Overview, Reports Runner, and exports without inflating counted totals or customer coverage.
- **Operational History & Visit Expenses**: Operational visit lists (`/visits/`), details, agenda, approvals, and **Visit Expenses** continue to include ALL finished non-disapproved visits (including unsuccessful ones, because expenses reflect actual field spend).
- **Planned Completed (`PLANNED_COMPLETED_Q`)**: `is_planned=True`, `status='finished'`, `approval_status!='disapproved'`, `outcome_eligibility!='unsuccessful'`.
- **Planned Not Completed (`PLANNED_INCOMPLETE_Q`)**: `is_planned=True`, `status in ('planned', 'started')`, `approval_status!='disapproved'`, plus legacy unlinked `PlannedVisitItem` rows (`visit__isnull=True`, excluding cancelled/disapproved plans) without double-counting linked items.
- **Total Planned & Plan Completion %**:
  - $\text{Total Planned} = \text{Planned Completed} + \text{Planned Incomplete}$
  - $\text{Plan Completion \%} = \frac{\text{Planned Completed}}{\text{Total Planned}} \times 100$ (0% when denominator is 0).
- **Unplanned Visits**:
  - **Unplanned Completed (`UNPLANNED_COMPLETED_Q`)**: `is_planned=False`, `status='finished'`, `approval_status!='disapproved'`, `outcome_eligibility!='unsuccessful'`.
  - **Unplanned In-Progress (`UNPLANNED_IN_PROGRESS_Q`)**: `is_planned=False`, `status='started'`, `approval_status!='disapproved'` (shown separately, never added to completed totals).
- **Overall Completed Visits**: $\text{Planned Completed} + \text{Unplanned Completed}$.

### 16.2 Working Days & Average Visits Per Day
- **Working Days**: Count of distinct `Visit.date` values within the reporting period that have at least one qualifying completed visit. Multiple visits on the same calendar date count as 1 working day; days containing only planned, started, cancelled, or disapproved visits do not count.
- **Average Visits Per Working Day (Primary)**: $\frac{\text{Completed Visits}}{\text{Working Days}}$ (0.0 when Working Days = 0).
- **Average Visits Per Calendar Day (Secondary)**: $\frac{\text{Completed Visits}}{\text{Calendar Days in Selected Period}}$ (inclusive date count; 0.0 when empty).

### 16.3 Unified Reporting Date Ranges (`master_data/date_filter_utils.py`)
- Timezone: `Africa/Cairo` using `timezone.localdate()`; all boundaries are **inclusive**.
- **This Week (`this_week` / `week`)**: **Saturday → Friday** (`get_week_bounds_sat_to_fri`).
- **This Month (`this_month` / `month`, default)**: **1st day of current month → last day of current month** (`get_month_bounds`), intentionally including the rest of the current month so upcoming scheduled visits appear accurately in Planned Not Completed and Total Planned.
- Supports `today`, `yesterday`, `this_week`, `last_7_days`, `last_30_days`, `this_month`, `last_month`, `quarter`, `year`/`this_year`, `all`, and `custom` (`start_date`..`end_date`). Explicit non-custom presets take precedence over auto-filled client date fields.

### 16.4 Eligible, Visited & Unvisited Accounts
- **Eligible Accounts**: Scoped active customer contacts (`is_customer=True`, `status != 'inactive'`).
  - Default `account_status='customer'` (Customer only); users can switch in 1 click to `'all'` (active `customer` + `lead`) or `'lead'` only.
  - Filtered consistently by selected Governorate (`area`), Brick (`brick`), Account Type (`account_type`), and Representative (`rep`, matching contacts in the rep's brick/territory or visited by the rep).
- **Visited Accounts**: Eligible accounts with ≥1 qualifying completed visit in the selected period.
- **Unvisited Accounts**: Eligible accounts with 0 qualifying completed visits in the selected period.
- **Invariant**: $\text{Visited} + \text{Unvisited} = \text{Eligible}$, and $0\% \le \text{Coverage \%} \le 100\%$.

### 16.5 Configurable Account-Type Report Groups (`master_data.AccountTypeReportGroup`)
- Managed via `/settings/report-groups/` (`settings:reportGroups/manage`) with full `AuditLogService` logging (`REPORT_GROUP_CREATED`, `_UPDATED`, `_TOGGLED`, `_REORDERED`, `_DELETED`).
- Default seeded groups: `الصيدليات` (`['Pharmacy']`) and `المنشآت الطبية` (`['Clinic', 'Polyclinic']`).
- **Strict Exclusivity**: Each active `account_type` may belong to at most one active group (validated in `AccountTypeReportGroup.clean()` and settings views).
- **Automatic Reconciliation Bucket**: Any active account types (or blank `account_type`) not assigned to an active group automatically appear in a trailing `أنواع أخرى غير مصنفة` group whenever unassigned accounts or visits exist, guaranteeing 100% reconciliation with overall totals and zero double-counting.

### 16.6 Selective Multi-Sheet Excel Export & Dashboard Alignment
- `/performance/overview/export/` (`performance:overview/export`) supports selective section checkboxes (`summary`, `groups`, `daily`, `visited`, `unvisited`, `all_eligible`, `visits`), enforces `MAX_EXPORT_RANGE_DAYS = 732`, applies `sanitize_excel_cell()` formula-injection protection across all worksheets, includes company branding + active filter metadata, preserves current/prior/variance columns on the summary sheet, and logs `SecurityAuditLog(action_type='REPORT_EXPORTED')`.
- `/home/` Executive Dashboard uses `COMPLETED_VISIT_Q` for visit KPIs and `visits_by_area`, excludes `status='inactive'` from contact KPIs, aligns `so_proc` to the selected period, and renders distinct normalized 2-ring sunburst charts (`Governorate → Brick` for area/visit charts and `Representative → Area` for rep charts).






---

## 17. Previous Visit Information (Decision D1) & Collection Statement PDFs (Decision D2)

### 17.1 Previous Visit Selection Rules (`activities.services.get_previous_visit_payload`)
- **Eligibility**: Most recent `Visit` for the same `Contact` with `status='finished'` AND `approval_status != 'disapproved'` (excludes `planned`, `started`, `cancelled`, and `disapproved`), excluding `exclude_visit_id` when starting an existing planned visit.
- **Unsuccessful Finished Visits Included**: Finished visits with `outcome_eligibility='unsuccessful'` ARE shown so field reps understand why the prior visit did not succeed, labeled clearly as `زيارة غير ناجحة` (`rose`), alongside `زيارة ناجحة` (`emerald` for `'counted'`) and `مكتملة` (`slate` for `'unknown'`).
- **Ordering & Scope**: Ordered via canonical `apply_visits_ordering` (`-date`, `ended_at DESC NULLS LAST`, `started_at DESC NULLS LAST`, `-id`) and strictly scoped via `ScopeResolutionService.get_scoped_queryset(..., 'visit', 'view')` (Rep `OWN`, Manager `AREA`, SuperAdmin `ALL`).
- **Empty Q&A Handling**: When the eligible previous visit has zero questionnaire answers, the overview card still renders; opening the shared Q&A popup displays `لا توجد إجابات مسجلة في استبيان هذه الزيارة.`. When no eligible previous visit exists, no empty placeholder is displayed.

### 17.2 Collection Statement PDF Formats (`master_data/pdf_service.py`)
- **Single Collection (`GET /sales/collections/<pk>/pdf/`)**:
  - **Simplified (`format=simple`)**: Company header/logo, collection serial/date/status, customer name/area/brick/phone, collected amount, payment method, vault, linked sales order reference (if any), collector, optional signatures (`include_signatures=1`).
  - **Detailed (`format=detailed`)**: All simplified fields plus notes, due date, creation/update timestamps, reversal audit info (when reversed), linked `SalesOrder` commercial/line-item breakdown + sibling collections via `build_order_invoice_context()` (only if caller passes `can_user_access_object(order, 'view')`), linked `VaultTransaction`/`CustomerTransaction` audit references, attachment filenames only (never private R2 URLs), and strictly opt-in customer overall account balance (`include_customer_balance=1`, only when user holds `sales:customers/accounting` + `CustomerAccount` view scope).
- **Filtered Collections List (`GET /sales/collections/pdf/`)**:
  - Reuses `_apply_collections_list_filters(request, scoped_qs)` verbatim — zero separate filter logic.
  - **Active Total Rule**: Active total amount and counts strictly exclude reversed collections (`is_reversed=False`), matching `/sales/collections/` KPIs while reporting reversed counts separately.
  - **Simplified (A4 Portrait)** includes header, period, active filters, 4 KPI cards, collections table, and active grand total.
  - **Detailed (A4 Landscape)** adds area/brick, linked order, collector, due date, notes/reversal reason, plus a second authoritative **Vault × Payment Method** active breakdown table. Respects `DEFAULT_MAX_PDF_ROWS = 2500`.
- **Unchanged Financial Rules**: Existing collection posting, reversal-as-delete (`sales:collections/delete`), vault balance locking, per-order remaining balance caps, and manual `payment_status` rules remain 100% unchanged.


---

## 18. Redesigned Reports System, Separated Customer Reports & Global Report Definitions

- Replaced the 8 legacy standalone reports and `performance/{analysis,daily,detailed}/` with a unified, global, database-driven reporting system (`reports.ReportDefinition`, `reports/engine.py`, `reports/filter_registry.py`, `reports/section_registry.py`) reusing `VisitAnalyticsService` and `ScopeResolutionService`.
- **Strict Separation of Customer Reports**:
  - **Customer Field Activity Report (`customer-field-activity`)**: Customer profile, visit KPIs, planned vs. unplanned, visit history, top detailed products (zero financial sections).
  - **Customer Financial Report (`customer-financial`)**: Customer profile, account balance, credit info, sales & returns, collections (each financial section independently permission-gated).
- **Coverage List Export (Performance Overview & Reports)**:
  - **Excel**: Single `قائمة التغطية` worksheet with `المجموعة` column, sorted by Account Group, top group-summary table, and formula-injection protection.
  - **PDF**: Visually separated group banners with account counts, repeated headers (`repeatRows=1`), and `صفحة X من Y` footer.
- **Global Configuration**: All `ReportDefinition` changes in `/settings/reports/` apply globally to all authorized users (`created_by`/`updated_by` are audit-only). Built-in reports can be renamed, customized, reordered, or disabled, but never permanently deleted.


## Sales/Purchase Editing, Return Pricing Lock & Per-Representative Statistics Rules

- **Locale-Safe Financial Editing (`LANGUAGE_CODE = 'ar'`)**:
  - All Sales/Purchase Order & Return edit/create forms and Collection edit serialize numeric input values and `data-*` attributes with dot decimals (`|unlocalize` / `|stringformat:'.2f'`) and validate POSTed values via `parse_decimal_input()`.
  - Editing orders/returns resets `discount_amount` and `custom_discount_amount` cleanly when discount percentages change (including `>0% -> 0%`).
  - `PurchaseOrderService.update_order` excludes reversed payments (`is_reversed=False`), uses `return_order__in` for active return checks, resolves the posted purchase invoice via `get_posted_invoice_transaction()` / `find_existing_purchase_order_transaction()` (never overwriting payment debit `VendorTransaction`s), syncs `VendorInstallment`, and quantizes WAC (`ROUND_HALF_UP`).
  - `SalesOrderService.update_order` refreshes `CustomerAccount.overdue_balance` / `due_this_month_balance` and updates `CustomerTransaction.due_date`.
- **Return Pricing Policy**:
  - **Linked Returns** (`sales_order` / `purchase_order` set): `unit_price`, `discount_percentage`, and `tax_percentage` are locked server-side to the original order item.
  - **Standalone Returns** (`sales_order=None` / `purchase_order=None`, including historical imported returns): `SalesReturnOrderService.update_return_order` and `PurchaseReturnOrderService.update_return_order` allow editing supported price/discount/tax/expiry fields with full validation and net-delta stock/ledger reconciliation.
- **Per-Representative Report Statistics**:
  - **Zero-activity population rule**: When no explicit `rep` filter is selected, only representatives with activity in the filtered dataset are included. When `rep` IS explicitly selected, all selected representatives (including zero-activity ones) are included.
  - Single-representative reports omit the redundant breakdown table.
  - **Non-additive overall totals**: The `summary_row` displays true deduplicated overall totals (`working_days`, `eligible_accounts`, `visited_accounts`, `coverage_pct`), accompanied by an explicit Arabic footnote explaining why per-rep sums may differ from deduplicated team totals on shared bricks/accounts.
- **ReportDefinition Defaults**: Editing a `ReportDefinition` in `/settings/reports/<pk>/edit/` preserves existing `default_filters` (`period`, `account_status`) unless explicitly changed, and `ReportDefinition.clean()` validates both keys and values.

---

## Authoritative Overdue Debt, Return Valuation, Collection Delete-Only & Vendor Payment Editing

- **Authoritative Customer & Vendor Overdue Balances**:
  - `CustomerAccountService.compute_accounts_due_metrics` / `sync_account_due_balances` and `TreasuryService.compute_vendor_due_metrics` / `sync_vendor_due_balances` calculate `overdue_balance` (`المديونية المتأخرة`) and `due_this_month_balance` using `timezone.localdate()` (`Africa/Cairo`), posted dated orders (`due_date < localdate()` for overdue; `localdate() <= due_date <= month_end` for due-this-month), minus active collections/payments and eligible returns (`SalesOrder.eligible_return_q()` / `PurchaseOrder.eligible_return_q()` including `pending` returns with `financial_posted=True`), with FIFO allocation of unallocated account-level credits/debits.
  - **Legacy Imported Balances (Option C)**: Unbacked opening/imported balances without dated orders preserve their imported `overdue_balance` / `due_this_month_balance` and reduce directly as subsequent returns, collections, payments, or settlements are posted, always bounded by `max(0, effective_balance)`.
  - Computed live in bulk (zero N+1) across customer/vendor account lists, Excel exports, `/home/` KPI cards & rep sunbursts, Reports Engine, contact detail, and balance APIs, and synchronized on every mutation.
- **Discounted Return Valuation & Return Deletion Integrity**:
  - `SalesReturnOrder.recalculate_totals()` and `PurchaseReturnOrder.recalculate_totals()` prorate parent order-level `custom_discount_percentage` / `custom_discount_amount` onto returned items; `PurchaseReturnOrderItem` stores `discount_percentage` and `discount_amount` copied from `PurchaseOrderItem` when linked.
  - `delete_return_order` checks `financial_posted` / `stock_posted` (not only `status == 'settled'`), looks up ledger transactions by FK first, recalculates `VendorTransaction.running_balance` via `TreasuryService.recalculate_vendor_account_ledger`, and syncs overdue metrics after deletion.
- **Collections — Delete-Only (`حذف`)**:
  - `collection_reverse` (`/sales/collections/<pk>/reverse/`) and `sales:collections/reverse` have been removed. Collection removal uses `POST /sales/collections/<pk>/delete/` (`sales:collections/delete`) exclusively, executing an atomic audited financial reversal (`is_reversed=True`, `COLLECTION_DELETED`, reversing vault/customer/order/overdue balances without physical deletion).
- **Vendor Payments — Full Editing (`TreasuryService.update_vendor_payment`), Unlinked Historical Safety & Safe Reconciliation**:
  - Active (non-reversed) `VendorPayment`s can be edited via `/treasury/payments/<pk>/edit/` (perm `treasury:payments/edit`, ERP-UI-only; `supplier` remains locked). Supports modifying `purchase_order` (PO A → PO B, PO → free, free → PO), `vault`, `amount`, `payment_date`, `payment_method`, `reference_number`, `notes`, and attachments.
  - Atomically locks payment, vaults, POs, `VendorAccount`, and `VendorInstallment`s in canonical order, validates PO remaining capacity (excluding current payment), enforces `treasury:payments/allow_vault_balance_exceeding` (`EXPLICIT_ROLE_ONLY_PERMISSIONS`), rolls back & reallocates `Settlement`s, recalculates `VendorTransaction.running_balance`, syncs `VendorAccount.overdue_balance`, and logs `VENDOR_PAYMENT_UPDATED`.
  - **Double-Debit Protection for Unlinked Historical Payments**: Before creating a new `VendorTransaction` when `payment.debit_transaction` is `None`, `TreasuryService.find_matching_unlinked_debit_transaction()` deterministically checks for an existing unlinked `VendorTransaction(reason='purchase_payments', transaction_type='debit', is_reversed=False)` matching `(supplier, exact '#<serial_num>' token, debit == amount)`. Exact 1:1 matches are linked in place; ambiguous matches fail closed with `ValidationError`.
- **Sales Orders Total Discount Percentage Filter (`/sales/` & `/sales/export/`)**:
  - `_apply_sales_orders_list_filters` supports `discount_pct_min` and `discount_pct_max` (`0`–`100%`, English & Arabic-Indic digits via `parse_decimal_input`) using the SQL-annotated combined discount formula `((items_discount_total + custom_discount_amount) / subtotal) * 100` (`0.00%` when `subtotal <= 0`), applied uniformly to the list, KPI cards, pagination, and Excel export within the user's DataScope.

---

## Finance Dashboard Accuracy, Settings-Driven GL P&L & HR History Editing (v6.4)

- **Unified Financial Dashboard (`/finance/dashboard/`)**:
  - **Paid-Vault Expenses KPI (`مصروفات`)**: Strictly counts `ExpenseVoucher(status='posted', payment_mode='paid_vault')` within active filters (excluding accrued vouchers, `activities.VisitExpense`, and manual vault withdrawals). The expense pie chart uses the same `paid_vault` queryset. All sub-lines display `.2f` precision.
  - **Authoritative Balances**: `outstanding_receivables` delegates to `CustomerAccountService.compute_accounts_due_metrics()` (matching `/sales/customers/accounting/`) and `outstanding_payables` delegates to `TreasuryService.compute_vendor_due_metrics()` (matching `/treasury/vendors/accounting/`).
  - **Accruals vs Contractual Separation**: Card 4 (`الاستحقاقات غير النقدية`) equals `non_cash_accrued_expenses + non_cash_payroll_accruals`; `agreements_total` counts `status__in=('approved', 'done')` and is reported separately.
  - **Filter & Export Integrity**: `vault_total_liquidity` respects vault/area/brick/responsible-user/source filters; `cash_in_advance_repayments` enforces `EmployeeAdvance` scope + area/brick filters and appears in `unified_rows`; `expense_type` filters isolate to `'expenses'`; `sources_submitted=1` allows intentional empty source selection; `build_export_payload` summary reports signed `net_cash_flow`.
- **Consolidated Finance Dashboard & GL Backend Services (`/finance/dashboard/`)**: The legacy 6-tab GL Statements web UI (`/finance/statements/`) was removed and converted into an allowlisted HTTP 302 redirect to `/finance/dashboard/`, while preserving backend GL reporting methods (`accounting/reporting_service.py`), `posting_service.py`, `erp_integration.py`, and Supplier Statement (`/finance/suppliers/<pk>/statement/`).
  - `FinancialReportingService.get_monthly_pnl` dynamically generates expense columns strictly from active `master_data.ExpenseType` records in `/settings/accounting/`. `ExpenseVoucher` and `VendorBill` JEs (plus reversals inheriting `reversed_entry` source) attribute by `expense_type_id`; non-voucher GL lines map to an active `ExpenseType` only when linked unambiguously to a single active `ExpenseType`; remaining direct GL expense lines appear in trailing `غير مصنف / قيود أخرى` ONLY when non-zero.
  - When `AccountingSettings.auto_post_operational_entries=False`, an explicit Arabic notice renders across HTML, PDF, and Excel exports without injecting operational sales revenue/returns/COGS into the GL P&L.
  - `ExpenseType` GL account selection restricts to active `account_type='expense', is_control_account=False, allow_manual_posting=True` excluding `5000`, `5100`, and `6000` (with NULL-only legacy backfill in `accounting.0006`).
  - `get_cash_flow` excludes same-period reversed+reversal `JournalEntry` pairs while preserving cross-period reversals so closing cash always reconciles with the Balance Sheet.
  - `get_supplier_statement` preserves all rows for audit visibility while excluding cancelled same-window reversal pairs from active credit/debit totals.
- **Audited HR History Editing & Documents (`hr/services.py`)**:
  - `EmployeeService.change_status` clears `leaving_date` and `leaving_reason` for all non-termination statuses (`active`, `on_leave`).
  - `EmployeeService.update_status_history` and `EmployeeService.update_branch_history` allow atomic, row-locked editing of both latest and historical records, enforcing chronological bounds (`>= hiring_date`, within neighbor effective dates), propagating `next_record.previous_*` on older edits, synchronizing current `Employee` fields (+ primary `EmployeeBranchAssignment`) on latest edits, never altering `User.is_active` or historical attendance/payroll/incentive snapshots, always writing `EMPLOYEE_STATUS_HISTORY_UPDATED`/`EMPLOYEE_BRANCH_HISTORY_UPDATED`, and emitting `hr.employee_status_changed`/`hr.branch_changed` ONLY when editing the latest record actually changes current state/branch.
  - `EmployeeDocument.title` is optional (`blank=True, default=''`, displaying `original_filename` fallback) and `EmployeeDocument.notes` is optional and displayed in UI/Admin.

---

## 19. HR Lifecycle Management, `بدل` (Allowance) Payroll Column E & Default Branch Location

### 19.1 HR Record Lifecycle & Safe Deletion Rules
- **Employees**: Operational lifecycle changes follow `EmployeeService.change_status` and audited history editing; conditional deletion of unreferenced employees without operational/financial records is gated by SuperAdmin-seeded `hr:employees/delete` (`accounts.0025`). `employee_edit` preserves `payout_method`, `payout_bank_name`, and `payout_account_ref` whenever the editor lacks `hr:employees/edit_salary`.
- **Documents & Work Schedules**: `EmployeeService.update_document` updates metadata in place (`EMPLOYEE_DOCUMENT_UPDATED`) or performs versioned replacement (`is_current=False`, `replaced_by=new_doc`) when a new file is uploaded; `EmployeeService.archive_document` soft-archives (`is_archived=True`, `EMPLOYEE_DOCUMENT_ARCHIVED`). `WorkScheduleService.delete_future_assignment` removes only future (`effective_from > today`) schedule rows and reopens the prior open assignment.
- **Leaves & Attendance**: `LeaveService.cancel_request` refunds leave balances, deletes unpunched auto-created `on_leave` `AttendanceRecord`s in `[start_date, end_date]`, and blocks unpaid-leave cancellation when an approved/paid payroll run covers the period. `AttendanceService.mark_absent` (`ATTENDANCE_MARKED_ABSENT`), `correct_attendance`, and `delete_manual_record` (`ATTENDANCE_DELETED`, mandatory reason) enforce `_assert_payroll_not_locked`; `delete_manual_record` strictly blocks records with check-in/out punches, verified GPS, or `on_leave` status.
- **Meetings**: `MeetingService.delete_unused_meeting` (`MEETING_DELETED`) deletes only non-completed meetings with zero checked-in/evaluated `MeetingAttendance` rows; meetings with recorded attendance must use `cancel_meeting`.
- **Employee Advances**: Pending advances are editable via `EmployeeAdvanceService.update_pending_advance` (`ADVANCE_UPDATED`, rebuilding schedule/amounts). Disbursed vault advances support atomic audited reversal via `EmployeeAdvanceService.reverse_advance_disbursement` (`ADVANCE_REVERSED`, reversing vault & GL transactions) **strictly when `repaid_amount == 0`** and zero installments have been deducted/linked to payroll.
- **Targets & Incentive Awards**: Unreferenced `RoleSalesTargetRule` rows hard-delete; rules with existing `EmployeeIncentiveAward`s soft-deactivate (`is_active=False`). `TargetIncentiveService.cancel_award` (`HR_INCENTIVE_CANCELLED`) cancels `confirmed` awards (unlinking and re-syncing any draft payroll run) while blocking `applied` awards.
- **Payroll Runs & Entries**: Draft runs support deletion (`PayrollService.delete_draft_run`, unlinking adjustments and incentive awards, `PAYROLL_DRAFT_DELETED`), notes editing (`update_draft_run_notes`), and single-entry removal (`remove_draft_entry`). Approved/paid runs remain immutable except via audited `reverse_payroll_run` / `reverse_disbursement`.
- **HR Settings & Org Structure**: `Administration`, `Department`, and `JobTitle` CRUD lives under `/settings/hr/?tab=org` (`ORG_STRUCTURE_UPDATED`), hard-deleting unreferenced rows and soft-deactivating referenced rows. `PublicHoliday` edits update in place; `WorkSchedule` preserves `min_half_day_hours`; `hr_settings_item_form` returns HTTP `400` with preserved `form_data` on validation error; HR settings audit actions use `HR_SETTINGS_UPDATED` (distinct from Branding `SETTINGS_UPDATED`).

### 19.2 `بدل` (`allowance`) Adjustment Type & Payroll Column E
- `EmployeeAdjustment.TYPE_CHOICES` includes `('allowance', 'بدل')` alongside `('reward', 'مكافأة')` and `('penalty', 'جزاء / خصم')`, with centralized `POSITIVE_TYPES = ('reward', 'allowance')` and `is_positive`.
- **Payroll Column Separation (`hr.0007`)**:
  - **Column E (`allowances`)** = `fixed_allowances_amount + allowance_adjustments_amount` (approved `allowance` adjustments flow here; existing records backfilled via `fixed_allowances_amount = allowances` so historical and draft totals are preserved).
  - **Column G (`incentives_bonuses`)** = `rewards_amount + target_incentives_amount + manual_bonuses_amount` (rewards stay completely separate from `بدل`).
  - **Column K (`other_deductions`)** = `penalties_amount + absence_unpaid_deduction_amount + manual_deductions_amount`.
- Manual edits to Column E adjust `fixed_allowances_amount` (`max(0, new_allowances - allowance_adjustments_amount)`) so manual adjustments survive subsequent `sync_draft_run`. Cancelling a draft-linked adjustment atomically unlinks and re-syncs the draft run; `applied` adjustments remain immutable, and creating/approving new `بدل` records never alters historical approved/paid payroll runs. GL accrual (`DR 6100 / CR 2200`) remains balanced.

### 19.3 Default Branch Location (`CompanyProfile.default_branch`)
- Stored as a single nullable FK `CompanyProfile.default_branch -> hr.CompanyBranch` (`SET_NULL`, `master_data.0020`) — zero duplicate coordinate/address columns on `CompanyProfile` and no `google_maps_url` DB column.
- Managed inline on `/home/settings/branding/` & `/settings/branding/` via `SettingsService.update_company_profile`, validating active branch status, GPS coordinates (`validate_gps_coordinates`, rejecting Null Island), and tolerance (`10..50000`m), with an optional URL coordinate extraction helper (`master_data.gps_utils.extract_coords_from_google_maps_url`, rejecting shortened URLs with an explicit Arabic message).
- **Preselection Only & Strict Isolation**: Preselects the default branch in `employee_create`, `meeting_create` (`location_mode='branch'`), and `hr_bootstrap_employees`. **Never** acts as an Attendance GPS fallback for employees with `assigned_branch=None`, and **never** alters existing employee branch assignments, `EmployeeBranchHistory`, attendance snapshots, `CompanyProfile.address` (invoices), or Visit `LocationSettings`. The currently selected active default branch cannot be deleted or deactivated in HR Settings or Django Admin until cleared/changed.


### Repairing posted sales orders missing a customer-ledger row

`python manage.py repair_missing_sales_ledger [--customer-id N] [--apply]` (dry-run by default) finds posted, non-cancelled sales orders with no `CustomerTransaction(reason='sales')` (FK or legacy `sales #NNNN` token, via `find_existing_sales_order_transaction`) and creates the missing debit row, recalculates the account ledger/balance, and logs `CUSTOMER_LEDGER_BACKFILLED`. No vault/stock/GL impact. Idempotent.


---

## 20. HR Approved-Record Editing, Finance Dashboard Advances Accuracy & Operational Cash-Basis Statements

### 20.1 HR Approved-Record Editing & Employee Detail
- **Advances (`EmployeeAdvanceService.update_advance` / `can_edit_advance`)**: Authorized editors (`hr:advances/edit` within `manage` scope) may edit advances across all eligible statuses (`pending`, `approved`, `disbursed`, `partially_repaid`, and `repaid` when increasing amount) via net-delta Vault/GL adjustments while preserving settled installments (see §14.2). `start_year`/`start_month` and `advance_date` are exposed on create and edit forms.
- **Adjustments (`AdjustmentService.update_adjustment` / `can_edit_adjustment`)**: Authorized approvers (`hr:adjustments/approve` within `manage` scope) may edit `approved` adjustments when unlinked or linked to a `draft` `PayrollRun`, automatically unlinking and re-syncing old and new affected `draft` runs when `effective_date` changes. `applied` adjustments remain immutable.
- **Approved Leave Editing (`LeaveService.update_request` / `can_edit_request`)**: Authorized approvers (`hr:leaves/approve` within `approve` scope) may atomically edit `approved` leaves (blocked if unpaid & covered by an approved/partially_paid/paid `PayrollRun`): refunds previous `used_days` + ledger, deletes unpunched `on_leave` `AttendanceRecord`s for the old range, re-validates rules/overlaps/balances (rolling back completely on failure), deducts new `used_days` + ledger, and writes `LeaveApprovalLog` + `LEAVE_UPDATED` audit log. Inactive `LeaveType`s are rejected on POST.
- **Employee Detail (`/hr/employees/<id>/`)**: Fixes `partially_repaid` Repay action visibility, replaces `showConfirmDeleteModal` on Reverse Advance and Delete Manual Attendance with dedicated reason-capturing modals, opens Tab 4 (`financials`) whenever the user holds any permitted financial subsection (`view_salary`, `is_self`, `advances`, `adjustments`, `payroll`) while gating each subsection independently, adds allowances to Salary History, "View all" links, and mobile cards (`md:hidden`). Advances & Adjustments lists enforce per-row `manage` DataScope checks.

### 20.2 Finance Dashboard Advances Accuracy & GL 1400 Reconciliation
- **`outstanding_advances` (`/finance/dashboard/`)**: Includes BOTH active `vault_disbursement` (`disbursed`, `partially_repaid`) AND active `payroll_only` (`approved`, `partially_repaid`) advances, displaying separate subtotals (`outstanding_vault_advances` + `outstanding_payroll_only_advances == outstanding_advances`), respecting `responsible_user`, `vault`, `area`, `brick`, and `search` filters, and gated by `'payrolls' in effective_sources and has_advances_perm`.
- **GL `1400` Subledger Reconciliation (`FinancialReportingService.get_subledger_reconciliation`)**: Strictly filters `payout_mode='vault_disbursement', status__in=('disbursed', 'partially_repaid')` so `payroll_only` advances never leak into GL `1400`.
- **`non_cash_payroll_accruals`**: Subtracts deducted `payroll_only` advance installments (`gross_earnings - other_deductions - payroll_only_adv_ded`), reconciling 1:1 with GL `6100 Salaries Expense`.
- **Cash Repayments & Date Anchoring**: `cash_in_advance_repayments` scopes consistently via `employeeadvance` HR scope (with explicit `vault` filter respecting authorized vaults), and backdated `disburse_date`/`payment_date` anchor `disbursed_at`/`VaultTransaction.created_at` without schema migrations.

### 20.3 Consolidated Operational Cash-Basis Finance Dashboard (`/finance/dashboard/`)
- **Primary Default Tab (`?tab=operational` — `قائمة الدخل التشغيلية (النقدية)`)**: Live SQL-aggregated management view via `FinancialReportingService.get_operational_profit_statement(...)`: `Operational Cash Surplus = Customer Collections (+) - Vendor Payments (-) - Paid Operating Expenses (-) - Cash Payroll Disbursements (-)`.
- **Strict Non-Double-Counting**: Customer Collections (`sales.Collection`, `is_reversed=False`) are cash inflows only; HR Rewards (`hr.EmployeeAdjustment(adjustment_type='reward')`) and Target Incentives are NEVER added to Collections and NEVER double-subtracted on top of `PayrollDisbursement` or salary `ExpenseVoucher` (`مرتبات وحوافز`) — unapplied approved rewards appear strictly as a visible accrual memo, and any concurrent `PayrollDisbursement` + salary `ExpenseVoucher` triggers an explicit reconciliation warning.
- **Preserved GL Statements**: `?tab=pnl` (`قائمة الدخل المحاسبية (GL / WAC)`), `annual_summary`, `trial_balance`, `balance_sheet`, `cash_flow`, and `reconciliation` remain strictly double-entry GL. PDF category-filter export summary rows now reconcile accurately with filtered category rows.


---

## 14. HR Payroll Full Deletion, Advances Full Lifecycle & Configurable Vacation Rules

### 14.1 Payroll Full Deletion (`PayrollService.delete_payroll_run`)
- **Draft & Submitted**: Unlinks `EmployeeAdjustment` and `EmployeeIncentiveAward` records without corrupting their statuses, deletes the run and cascading entries atomically, and writes `PAYROLL_RUN_DELETED` audit snapshot.
- **Approved**: Requires mandatory Arabic reason and open `FiscalPeriod`. Atomically restores custody vault offsets, advance installments/balances, adjustment statuses, incentive awards, and reverses accrual journal entries before deleting operational payroll rows while preserving all immutable `VaultTransaction` and `JournalEntry` rows.
- **Partially Paid & Paid**: Reverses every active `PayrollDisbursement` first (preserving immutable vault/GL history and unlinking `vault_transaction`/`journal_entry` references safely), executes the full approved-run restoration, deletes `PayrollDisbursement` and run entries atomically, emits a single `hr.payroll_deleted` notification, and writes a complete financial audit snapshot.
- **Reversed**: Verifies zero active disbursements or unreversed financial effects remain before removing operational rows while keeping immutable financial history intact.

### 14.2 Employee Advances Full Editing & Deletion (`EmployeeAdvanceService`)
- **Full Editing (`update_advance`)**: Supports `pending`, `approved`, `disbursed`, `partially_repaid`, and `repaid` (increasing amount reopens remaining balance & status). Persists `advance_date`, forbids reducing amount below `repaid_amount`, preserves settled installments, rebuilds only eligible unpaid installments, posts net-delta `VaultTransaction` & `JournalEntry` adjustments (never overwriting immutable rows), synchronizes old/new draft payroll runs, emits `hr.advance_updated`, and logs `ADVANCE_UPDATED`.
- **Full Deletion (`delete_advance`)**: Supports all 7 statuses. For advances repaid entirely via cash repayments, executes **one-step atomic deletion** by locking vaults in ascending ID order, reversing the original disbursement **first** (restoring vault balance) and reversing active cash repayments **afterward** (preventing false overdraft failures), reversing posted JEs, syncing draft payroll, emitting `hr.advance_deleted`, and logging `ADVANCE_DELETED`. Strictly **blocks** deletion if any installment is linked to a finalized `PayrollRun` (reporting `run_code`) or if recovered through an `EndOfServiceSettlement`.
- **Treasury Guards**: Manual reversal of `employee_advance_repayment_reversal` and `employee_advance_adjustment` via `/treasury/vault-transactions/` is blocked (`TreasuryService.reverse_vault_transaction`).

### 14.3 Configurable Vacation Rules (`hr.0010`, `/settings/hr/`, `hr/leave_service.py`)
- **Global Policies (`HRSettings`)**: `max_future_booking_days`, `allow_complementary_half_day_overlap`, `lock_paid_leaves_in_finalized_payroll`, `require_rejection_reason`, `require_cancellation_reason`, `apply_rule_changes_to_pending_requests`, plus existing `allow_self_leave_approval`.
- **Per-Leave-Type Restrictions (`LeaveType`)**: `accrual_mode` (`annual_full` / `monthly_prorated`), `allow_half_day`, `min_days_per_request`, `max_consecutive_days`, `min_notice_days`, `allow_backdated_requests`, `max_backdate_days`, `requires_attachment`, `attachment_required_after_days`, `requires_reason`, `allow_negative_balance`, `max_negative_balance_days`, `paid_percentage`, `max_requests_per_year`, `allow_carry_over`, `max_carry_over_days`, `include_weekends`, `include_public_holidays`.
- **Historical Immutability (`LeaveRequest.policy_snapshot`)**: Captures the exact rule snapshot at creation/approval so future settings changes never retroactively alter historical `days_count`, leave balances, or finalized payroll calculations. `PayrollService` computes partial-pay deductions via `LeaveService.get_effective_paid_percentage(lr)`.
- **Soft-Rule Override (`hr:leaves/override_rules`)**: Authorized users may override configurable soft restrictions with a mandatory reason (`override_used=True`, `override_reason`, audited as `LEAVE_RULE_OVERRIDDEN`). Hard guards (finalized payroll locks, overlapping leaves, cross-year spans, inactive leave types, invalid date ranges) can never be bypassed.

---

## 15. Shift & Meeting Attendance Eligibility, GPS Validation & Contact Responsibility

### 15.1 Unified Attendance State & GPS Rules (`hr/attendance_service.py`, `hr/meeting_service.py`)
- **Whole-Duration Shift & Meeting Attendance, Grace Period & Settings Controls (`hr.0012`)**:
  - **Meetings**: `HRSettings.meeting_allow_checkin_full_duration` (default `True`) keeps `MeetingService.get_window_bounds` open until `end_time` throughout the entire meeting even if an early `checkin_close_after_minutes` is present. Disabling it in `/settings/hr/?tab=general` activates per-meeting `checkin_close_after_minutes` or `HRSettings.default_meeting_checkin_close_after_minutes` (always capped at `end_time`).
  - **Shifts**: Shift check-in is always available during the entire shift (including late post-midnight arrivals during active overnight shifts via `AttendanceService.resolve_checkin_work_date`). Optional `HRSettings.shift_enforce_checkin_window` (default `False`) + `shift_checkin_open_before_minutes` (default `0`) restricts check-in to `[start_dt - open_before, end_dt]` when enabled while keeping the full shift open.
  - **Grace-Period Status & Penalties**: Both shifts and meetings share `AttendanceService.compute_late_minutes`: check-ins at `<= grace_dt` record `present` (`late_minutes=0`, no penalty); check-ins after `grace_dt` record `late` with `late_minutes` computed either `'from_start'` (default) or `'after_grace'` per `HRSettings.late_minutes_calculation_mode`, immediately feeding into `PenaltyEvaluationService` (`attendance_late` / `meeting_late`) and live UI previews (`preview_lateness_penalty`).
- **Overnight Shift Checkout**: `AttendanceService.get_active_attendance_record` and `get_shift_attendance_state` resolve yesterday's open overnight shift (within 24h) so `/hr/attendance/` accurately renders `تسجيل انصراف` after midnight.
- **Meeting Check-In State & Half-Day Leaves**: `MeetingService.get_participant_checkin_state` exposes deterministic states (`ready`, `before_window`, `window_closed`, `already_checked_in`, `cancelled`, `excused`, `overridden_absent`, `not_invited`, `no_employee_profile`, `no_permission`) matching `check_in_participant` server guards. Approved half-day leaves (`is_half_day=True`) no longer auto-excuse participants from meetings on that date; full-day approved leaves continue auto-excusing.
- **Meeting GPS Accuracy & Authorized Bypass**: `check_in_participant` enforces `evaluate_gps_accuracy` consistently with shift attendance and supports authorized GPS bypass via `hr:attendance/bypass_gps` (mandatory reason, `gps_verification_status='bypassed'`, `MEETING_GPS_BYPASSED` audit log).

### 15.2 Contact Brick Responsibility & Reports Header Policy (`contacts/responsibility_service.py`)
- **Single Eligibility Source (`Role.is_rep=True`)**: Responsible users are active `User`s holding an active `Role` with `is_rep=True` (zero hardcoded role names). Resolved from `Contact.brick` (falling back ONLY to `ContactAddress(is_main=True).brick` when `Contact.brick` is empty), respecting governorate-only assignments and viewer DataScope.
- **Reports Header Cleanup**: All `reports/` PDF and Excel exports pass `include_company_legal_info=False` to omit commercial registration, tax card, and phone numbers while preserving company logo, name, address, email (PDF), title, period, filters, and metadata—leaving `CompanyProfile` DB values and non-Report invoices/account statements unchanged.

---

## 16. Unified Treasury Vault Transaction Management & HR Payroll Remaining / Posted-Row Editing

### 16.1 Treasury Vault Transactions (`/treasury/vault-transactions/`)
- **Central Guard Hardening**: `TreasuryService.reverse_vault_transaction()` strictly rejects isolated reversal of all linked, adjustment, opening-balance, and reversal `reference_type`s (`vendor_payment*`, `customer_collection`, `collection_adjustment`, `expense_voucher*`, `revenue_voucher`, `payroll_*`, `employee_advance*`, `eos_settlement`, `vault_transfer_*`, `opening_balance`, and all `*_reversal` rows) and protects pre-cutover historical transactions once an opening balance JE is posted.
- **Original VT Status Sync**: `reverse_vendor_payment()`, `CollectionService.reverse_collection()`, and `ExpenseService.reverse_expense()` mark all active original and adjustment `VaultTransaction` rows `is_reversed=True` atomically (attaching the OneToOne `reversal_transaction` pointer strictly to the primary VT).
- **Standalone Manual Editing (`update_manual_vault_transaction`)**: Supports `deposit`, `withdrawal`, and `manual_entry` via immutable reverse-and-repost (updating amount, vault, description, date, reference number, and notes while preserving original ledger rows, reconciling GL `3400`/vault accounts, and auditing `VAULT_TRANSACTION_UPDATED`).
- **Paired Internal Transfers (`VaultTransaction.paired_transaction`, `treasury.0014`)**: `transfer_funds()` pairs outgoing and incoming legs (`outflow_tx.paired_transaction = inflow_tx`). `reverse_vault_transfer()` and `update_vault_transfer()` operate from either leg, lock all affected vaults in ascending PK order, enforce `manage` scope on both vaults, validate destination balance (honoring explicit Role Settings `treasury:payments/allow_vault_balance_exceeding` with overdraft audit metadata when reversing/editing transactions on negative-balance vaults, while defaulting `allow_negative_vault_balance=False`), reconcile GL atomically, and reject ambiguous unpaired legacy records safely. The same explicit overdraft opt-in applies to `reverse_vault_transaction()`, `update_manual_vault_transaction()`, and `CollectionService.reverse_collection()`.
- **Delegated Orchestration (`VaultTransactionOrchestrator`)**: Reverses or safely deletes linked business records strictly through their owning services (`TreasuryService`, `CollectionService`, `ExpenseService`, `RevenueService`, `PayrollService`, `EmployeeAdvanceService`) with owning-module RBAC + `manage` DataScope and explicit Arabic financial-impact confirmation. Posted `VaultTransaction` and `JournalEntry` rows are never physically deleted.
- **Cross-Period Open Posting Dates (Decision 2)**: When reversing or correcting a historical transaction whose original `FiscalPeriod` is closed, compensating entries post in the current open period via `AccountingPostingService.resolve_open_posting_date()`, leaving closed fiscal periods and opening balances untouched.

### 16.2 HR Payroll Remaining Amounts & Posted/Paid Row Editing (`/hr/payroll/`, `/hr/payroll/<ID>/`)
- **Authoritative Remaining Formula (Decision 3)**:
  - Entry level: `0.00` when `payroll_run.status == 'reversed'`; otherwise `max(0, net_salary - paid_amount)`.
  - Run & KPI level: Sum of per-entry remaining amounts (`Case/When` SQL aggregation — never `total_net - total_paid`).
  - `/hr/payroll/` top KPI cards aggregate over the **entire filtered, scoped queryset** across pagination: `إجمالي المتبقي للصرف` includes all non-reversed runs (`draft`, `submitted`, `approved`, `partially_paid`, `paid`) with explicit breakdown into `معتمد مستحق` (`approved`/`partially_paid`) and `مسودات` (`draft`/`submitted`); reversed runs contribute `0.00`.
- **Two-Path Payroll Row Editing**:
  - `draft` / `submitted`: `PayrollService.update_payroll_entry()` (`hr:payroll/prepare`).
  - `approved` / `partially_paid` / `paid` (including fully paid rows): `PayrollService.update_posted_payroll_entry()` (`hr:payroll/edit_posted`, mandatory non-empty Arabic reason, canonical lock order `PayrollRun -> PayrollEntry -> Vault -> EmployeeAdvance/Installment`). Reversed runs remain immutable.
- **Strict Overpayment Safeguard (Decision 1)**: Any posted edit resulting in `new_net_salary < already_paid_amount` is strictly rejected with an Arabic error stating the exact excess amount and directing the user to reverse the excess disbursement on the employee's Payslip first. Historical `PayrollDisbursement` records are never overwritten or deleted during row editing.
- **Full Financial Reconciliation & Run Cascade**:
  - Increasing a fully paid row leaves historical disbursements intact, sets `remaining_to_pay = new_net - paid_amount`, transitions `entry.payment_status = 'partial'` and `run.status = 'partially_paid'` (via per-entry `_recompute_run_status`), and allows follow-up disbursement.
  - Changes to Column L (`collection_custody_deduction`) post immutable `payroll_custody_offset_adjustment` `VaultTransaction`s (enforcing `treasury:payments/allow_vault_balance_exceeding` on overdraft).
  - Changes to Column M (`advance_deduction`) allocate increases FIFO across open advances and roll back decreases LIFO strictly against installments linked to the edited `PayrollEntry` (preserving cash repayments and other runs).
  - Posts a balanced net-delta `JournalEntry` (`6100` / `6200` / `2210` / `1130` / `1400` / `2200`) on `resolve_open_posting_date(run.period_end)` with unique `source_event_key = payroll_entry:edit:<entry_id>:<ts>`.
  - `reverse_payroll_run()` and `delete_payroll_run()` unwind ALL posted `payroll_accrual` JEs (initial + edit deltas) and ALL active `payroll_custody_offset` and `payroll_custody_offset_adjustment` VTs atomically.

---

## 17. Unified Payroll/Payslip PDF Printing & Agreements v2

### 17.1 Unified Payroll Run & Individual Payslip PDFs (`master_data/pdf_service.py`, `hr/views.py`)
- **Payroll Run PDF (`GET /hr/payroll/<pk>/pdf/`)**: Uses ReportLab (`master_data/pdf_core.py` + `pdf_http_response`) with `fmt=detailed` (Landscape A4, 15 columns covering A–N components, paid, and remaining) and `fmt=simple` (Portrait A4, 8 columns). Financial KPI cards and summary rows are computed strictly from the viewer's scoped `PayrollEntry` queryset via `PayrollService._remaining_entry_expr()`, preventing global total leakage to area-scoped managers; reversed payroll runs display `0.00` remaining. Supports inline preview (default), attachment download (`?download=1`), optional signatures/notes, and logs `PDF_GENERATED`.
- **Individual Payslip PDF (`GET /hr/payroll/entry/<entry_id>/payslip/pdf/`)**: Replaces raw `window.print()` with branded Portrait A4 PDFs showing employee metadata, 3 financial KPI cards (net, paid, remaining), earnings (D–H), deductions (I–N), applied adjustments, active disbursements, notes, and signature blocks using existing payroll calculations. Logs `PDF_GENERATED`.

### 17.2 Agreements v2 — Positions, Configurable Fields, Multi-Client, Multi-Product & PDF (`activities/models.py`, `activities/services.py`)
- **Agreement Position (`AgreementPositionOption`)**: Configurable lookup (`موقف الاتفاقية`, seeded with `In advance`, `After 50% ROI`, `After 100% ROI`) linked via `Agreement.position` (`PROTECT`) with historical `position_label_snapshot`. Completely separate from agreement lifecycle `status` (`new` / `done` / `disapproved`). Used positions cannot be deleted (`ProtectedError`), only deactivated while preserving existing agreements.
- **Configurable Fields (`/settings/agreements/?tab=fields`, `AgreementFieldSetting`)**: Controls 8 fields (`related_contacts`, `title`, `type`, `position`, `amount`, `date`, `products`, `description`). Core fields (`title`, `type`, `date`) are non-disableable (`is_core=True`) with customizable Arabic labels. The 4 functional fields (`related_contacts`, `position`, `products`, `description`) and `amount` are enabled and required by default; `Agreement.description` is reused with default label **`المدة والتفاصيل`** (zero duplicate DB column). Disabling any field removes it from create/edit forms and validation while **strictly preserving existing saved values on edit**.
- **Multiple Related Clients (`Agreement.related_contacts`)**: ManyToMany relationship backfilled from legacy `Agreement.customer` (`activities.0034`). `AgreementService.create_agreement` / `update_agreement` keep `Agreement.customer` synchronized to the first selected client inside `@transaction.atomic` for backward compatibility across contact detail, contact timelines, global search, and notifications.
- **Multiple Products & Whole-Number Quantities (`AgreementProductItem`)**: Dedicated through-model with `DecimalField(max_digits=12, decimal_places=2)` validated strictly as positive whole integers `>= 1` (`parse_positive_integer_quantity`), `UniqueConstraint(agreement, product)`, `CheckConstraint(quantity > 0)`, `PROTECT` FK, and immutable `product_name_snapshot`, `product_sku_snapshot`, `product_unit_snapshot` so future catalog edits never mutate historical agreements or PDFs.
- **Agreement PDF (`GET /activities/agreements/<pk>/pdf/`)**: Branded Portrait A4 ReportLab PDF presenting metadata, KPI strip, Q6 privacy-safe contracted clients table, product-quantity snapshot table with totals, split-safe multiline `المدة والتفاصيل` paragraphs (clean multi-page wrapping), optional approval/client signatures, inline preview + `?download=1`, and `PDF_GENERATED` audit logging.

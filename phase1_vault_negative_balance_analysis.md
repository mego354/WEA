# Phase 1 — Analysis Report: Controlled Vault Balance Limit Exceeding for Treasury Payments

**Status:** Analysis Only (No source code, database, template, test, or documentation modifications made)  
**Target Workflow:** `POST /treasury/payments/create/` (and its root alias `POST /vendor-payments/create/` -> `treasury.views.vendor_payment_create`)  
**Prepared For:** Phase 2 Implementation Planning & Review

---

## 1. Executive Summary

### Current Limitation
When creating a vendor disbursement through `/treasury/payments/create/` (`treasury/views.py::vendor_payment_create`), the backend delegates to `TreasuryService.record_vendor_payment()` (`treasury/services.py:268-444`), which unconditionally rejects any payment where `vault_locked.current_balance < amount` (lines 288–289), raising a `ValidationError`. There is currently no permission-controlled override for this check.

### Requested Behavior
Introduce a Role Settings–managed permission that allows authorized users to create vendor payments through `treasury/payments/create/` even when the selected vault's balance is insufficient, allowing `Vault.current_balance` to become negative.
- **Unauthorized users** continue to be blocked with the existing insufficient-balance validation error and zero side effects.
- **Authorized users** can proceed, creating a normal `VendorPayment`, `VaultTransaction(outflow)`, `VendorTransaction(debit)`, `Settlement` allocations, and audit log entry, resulting in a negative `Vault.current_balance` and `VaultTransaction.running_balance`.
- **Strict workflow isolation:** The exception must apply **exclusively** to `treasury/payments/create/` (`vendor_payment_create`). It must **not** weaken `VendorPaymentsExcelImporter`, vault withdrawals, vault transfers, manual vault outflows, inflow reversals, or collection reversals.
- **Explicit configurability for every role, including Superuser/SuperAdmin:** Initially enabled for `accountant` and `superadmin`, disabled for all other roles, and toggleable per role in Role Settings **without** SuperAdmin/Superuser automatic bypass.

### Key Architectural Findings & Recommended Approach
1. **Superuser Bypass Blocker (Critical):** In the current codebase, `accounts.models.User.has_permission()` (line 244), `User.get_effective_permission_codenames()` (line 202), and `accounts.permissions.has_perm_or_admin()` (line 44) unconditionally return `True` for `user.is_superuser` or `user.is_super_admin`. Simply registering a new permission would cause Superusers/SuperAdmins to always bypass Role Settings. **Solution:** Introduce an explicit `EXPLICIT_ROLE_ONLY_PERMISSIONS` set in `accounts/permission_registry.py` enforced centrally in `User.get_effective_permission_codenames()`, `User.has_permission()`, and `has_perm_or_admin()` so the permission is always evaluated strictly against Role Settings—even for `superadmin` and `is_superuser`.
2. **Shared Service Caller Discovered (`master_data/excel_importers.py`):** `TreasuryService.record_vendor_payment()` has **two** production callers: `treasury/views.py::vendor_payment_create` AND `master_data/excel_importers.py::VendorPaymentsExcelImporter.commit_rows()`. **Solution:** Keep `allow_negative_vault_balance: bool = False` as an explicit opt-in keyword parameter on `TreasuryService.record_vendor_payment()` (defaulting to `False`), and additionally re-verify `has_explicit_role_permission(user, PERM)` inside the service whenever `allow_negative_vault_balance=True` (defense-in-depth). Only `vendor_payment_create` passes `allow_negative_vault_balance=True` (when the user holds the permission); Excel imports and all other callers stay strictly blocked.
3. **Database & Model Readiness:** `Vault.current_balance` and `VaultTransaction.running_balance` are signed `DecimalField(max_digits=14, decimal_places=2)` with no non-negative DB constraint or model validator, so negative values persist cleanly with zero schema migration for `treasury`. Only a safe additive data migration in `accounts` is needed to seed the new permission onto `superadmin` and `accountant` without overwriting existing role configurations.
4. **UI/Formatting Gaps for Negative Balances:** Several templates (`vaults_list.html`, `vault_detail.html`, `vault_transactions_list.html`, `vendor_payment_create.html`) and `master_data/views.py::_format_metric_amount` assume positive balances visually or numerically and should be updated for clean negative-balance presentation.

---

## 2. Current Payment Workflow

Tracing `/treasury/payments/create/` (and its URL alias `/vendor-payments/create/` in `config/urls.py:71`) end-to-end:

| Step | Layer & Location | Current Behavior |
|---|---|---|
| 1. Route & Access Gate | `treasury/urls.py:7` (`vendor_payment_create`), `config/urls.py:71` (`vendor_payment_create_alias`), `treasury/views.py:193` | Decorated with `@require_permission('treasury:payments/create')`. |
| 2. GET Form Rendering | `treasury/views.py:256-290` & `templates/treasury/vendor_payment_create.html` | Loads scoped `suppliers`, scoped active `vaults` (`ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury')`), and bounded `orders` if `supplier_id`/`order_id` preselected. |
| 3. Vault Selection & Balance Retrieval | `vendor_payment_create.html:76-87`, `purchases/views.py:1533` (`purchases_vaults_search_api`), `master_data/search_utils.py:256` (`serialize_vault_option`) | Initial `<option>` renders `{{ v.name }} (الرصيد المتاح: {{ v.current_balance|intcomma }} ج.م)` without `data-balance`. Remote search via `purchases_vaults_search_api` returns JSON including `'balance': str(vault.current_balance)`. |
| 4. Frontend Validation | `vendor_payment_create.html:170-189, 230-252` | Validates **only** `amount > 0` (`min="0.01"`) and optional Purchase Order remaining cap (`validateAmountAgainstOrder()` + `max` attribute). **No frontend vault-balance validation currently exists.** No submit-button double-click guard exists on this form. |
| 5. POST Parsing & Scope Guards | `treasury/views.py:195-228` | Validates required fields (`supplier`, `vault`, `amount`), fetches `Contact` and `Vault` (`get_object_or_404`), checks `ScopeResolutionService.can_user_access_supplier()`, active supplier status, `can_user_access_object(request.user, vault, 'withdraw')`, and (if PO selected) `can_user_access_object(request.user, purchase_order, 'manage')` + supplier/PO ownership match. |
| 6. Service Execution & Locking | `treasury/services.py:268-318` (`TreasuryService.record_vendor_payment`) | Wrapped in `@transaction.atomic`. Validates `amount > 0`. Locks `Vault` with `Vault.objects.select_for_update().get(id=vault.id)`. Checks `vault_locked.is_active`. **Enforces `if vault_locked.current_balance < amount: raise ValidationError(...)` (lines 288–289).** If PO linked, locks `PurchaseOrder`, validates status/supplier and authoritative remaining balance cap (`grand_total - paid_so_far - returned_so_far`). Locks `VendorAccount`. |
| 7. Ledger & Balance Mutations | `treasury/services.py:319-422` | 1) Deducts `vault_locked.current_balance -= amount` and saves `update_fields=['current_balance']`.<br>2) Creates `VaultTransaction(transaction_type='outflow', running_balance=vault_locked.current_balance, reference_type='vendor_payment')`.<br>3) Creates `VendorTransaction(transaction_type='debit', reason='purchase_payments', running_balance=new_vendor_balance)`.<br>4) Creates `VendorPayment(status='cleared', debit_transaction=vendor_tx)` and backfills `vault_tx.reference_id = payment.serial_num`.<br>5) Allocates amount against open `VendorInstallment`s (target PO first, then FIFO) and creates `Settlement` rows.<br>6) Updates `VendorAccount.current_balance` and `last_transaction_date`. |
| 8. Audit & Side Effects | `treasury/services.py:424-442`, `notifications/hooks.py:62` | Calls `AuditLogService.log(action_type='VENDOR_PAYMENT_CREATED', module='purchases', ...)` which persists `SecurityAuditLog`. Via `notifications/hooks.py:62`, `VENDOR_PAYMENT_CREATED` automatically triggers `treasury.vendor_payment_recorded` notification on commit. |
| 9. Attachments & Response | `treasury/views.py:246-254` | Stores uploaded attachments (outside the service's atomic block), flashes success message, redirects to `vendor_payments_list`. On `ValidationError`, flashes error and redirects back to `vendor_payment_create` (losing submitted form values). |

### Layers That Can Reject Insufficient Balance
Only **one** layer currently rejects insufficient vault balance on `treasury/payments/create/`:
- **Backend Service:** `treasury/services.py:288-289` inside `TreasuryService.record_vendor_payment()`.
- There is no model `clean()`/`save()` check, no DB `CheckConstraint`, no form class validation, no view pre-check, and no frontend JS block.

*(Note: `VendorPaymentsExcelImporter.validate_row()` in `master_data/excel_importers.py:1054-1057` has a second, separate insufficient-balance check specifically for Excel imports, which must remain intact.)*

---

## 3. Vault Balance Architecture

- **Authoritative Storage Model (`treasury/models.py:9-37`):**
  - `Vault.current_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0.00)` — **stored** mutable running balance, NOT dynamically aggregated per request.
  - `VaultTransaction.running_balance = models.DecimalField(max_digits=14, decimal_places=2)` — **stored** post-transaction balance snapshot on every movement (`inflow` / `outflow`).
  - Neither field has a `MinValueValidator(0)` or database `CheckConstraint`.
- **How Transactions Update Balance:**
  - Every mutation service acquires `Vault.objects.select_for_update().get(...)` inside `@transaction.atomic`, modifies `vault_locked.current_balance` (`+=` for inflow, `-=` for outflow), saves with `update_fields=['current_balance']`, and immediately inserts a `VaultTransaction` recording `running_balance=vault_locked.current_balance`.
  - **No Django signals** modify `Vault.current_balance`.
- **Reversals & Immutability:**
  - `VendorPayment` is immutable (`VendorPaymentAdmin` uses `ImmutableAdminMixin`; no edit route exists).
  - `TreasuryService.reverse_vendor_payment()` (`treasury/services.py:448-551`) locks `VendorPayment`, optional `PurchaseOrder`, `Vault`, `VendorAccount`, and `VendorInstallment`s; adds `payment.amount` back to `vault_locked.current_balance`; posts an `inflow` `VaultTransaction(reference_type='vendor_payment_reversal')`; posts a `credit` `VendorTransaction`; restores `Settlement`/`VendorInstallment`s; and marks `payment.status='reversed'`, `is_reversed=True`.
  - Standalone `VaultTransaction` reversal (`reverse_vault_transaction`, lines 666–669) explicitly **blocks** reversing `vendor_payment`, `customer_collection`, `vault_transfer_out`, and `vault_transfer_in` entries individually to protect double-entry integrity.
- **Reconciliation & Imports:**
  - `reconstruct_wea_financials.py` and `wea_integration_service.py` compute running balances arithmetically (`inflow - outflow`) without clamping to zero.
  - `vault_detail` computes `stats['net_flow'] = total_inflows - total_outflows` alongside `stats['current_balance'] = vault.current_balance`.

---

## 4. Related Workflows & Strict Scope Isolation

Every codebase path that reads or mutates `Vault.current_balance` with an outgoing/balance check:

| Workflow / Caller | File & Function | Balance Check | Must Allow Negative? |
|---|---|---|---|
| **Vendor Payment Creation (Web UI)** | `treasury/views.py::vendor_payment_create` -> `TreasuryService.record_vendor_payment()` | `treasury/services.py:288` | **YES — ONLY when user holds new permission** |
| **Vendor Payment Excel Import** | `master_data/excel_importers.py::VendorPaymentsExcelImporter` -> `validate_row()` (L1056) & `commit_rows()` -> `TreasuryService.record_vendor_payment()` (L1095) | Pre-check L1056 + Service L288 | **NO — Must remain strictly blocked** |
| **Manual Vault Withdrawal** | `treasury/views.py::vault_withdraw` -> `TreasuryService.withdraw_funds()` | `treasury/services.py:860` | **NO** |
| **Manual Vault Outflow (Service)** | `TreasuryService.record_vault_manual_transaction(tx_type='outflow')` | `treasury/services.py:742` | **NO** |
| **Inter-Vault Transfer** | `treasury/views.py::vault_transfer` -> `TreasuryService.transfer_funds()` | `treasury/services.py:587` | **NO** |
| **Reverse Manual Vault Inflow** | `treasury/views.py::vault_transaction_reverse` -> `TreasuryService.reverse_vault_transaction()` | `treasury/services.py:676` | **NO** |
| **Reverse Customer Collection** | `sales/views.py` -> `CollectionService.reverse_collection()` | `sales/services.py:1591` | **NO** |
| **Vault Creation (Opening Balance)** | `treasury/views.py::vault_create` -> `VaultService.create_vault()` | `treasury/services.py:951` (`init_bal < 0`) | **NO** |
| **Customer Collection Creation** | `sales/services.py::CollectionService.record_collection()` | Inflow only (`+=`) | N/A (increases balance) |
| **Manual Vault Deposit** | `treasury/views.py::vault_deposit` -> `TreasuryService.deposit_funds()` | Inflow only (`+=`) | N/A (increases balance) |
| **Reverse Vendor Payment** | `treasury/views.py::vendor_payment_reverse` -> `TreasuryService.reverse_vendor_payment()` | Inflow only (`+=`) | N/A (restores balance) |
| **Vendor Non-Cash Settlement / Zeroing** | `TreasuryService.record_vendor_settlement()`, `zero_vendor_balance()` | Zero vault impact | N/A |

### How to Guarantee Strict Workflow Isolation
1. **Default-Strict Service Signature:** Update `TreasuryService.record_vendor_payment()` to accept `allow_negative_vault_balance: bool = False`. All callers that do not pass `allow_negative_vault_balance=True` (including `VendorPaymentsExcelImporter`, tests, and any future callers) automatically retain strict non-negative enforcement.
2. **Defense-in-Depth Inside the Service:** Even when `allow_negative_vault_balance=True` is passed, `TreasuryService.record_vendor_payment()` must **independently verify** `has_explicit_role_permission(user, PERM_CODENAME)` before allowing `vault_locked.current_balance < amount`. Passing `allow_negative_vault_balance=True` for an unauthorized user must still raise `ValidationError` (or `PermissionDenied`).
3. **Single Approved Entry Point:** Only `treasury/views.py::vendor_payment_create` evaluates the user's explicit permission and passes `allow_negative_vault_balance=can_exceed_vault_balance` to `TreasuryService.record_vendor_payment()`.
4. **Zero Touch to Other Services:** `withdraw_funds`, `transfer_funds`, `record_vault_manual_transaction`, `reverse_vault_transaction`, `CollectionService.reverse_collection`, and `VendorPaymentsExcelImporter` remain completely untouched.

---

## 5. Permission Architecture & Role Settings

### How Role Settings Works Today
1. **Registry (`accounts/permission_registry.py`):** `ERP_PERMISSIONS_CATALOG` defines the 3-level tree `Module -> Page -> Actions` using `<module>:<resource>/<action>` codenames (e.g., `treasury:payments/create`).
2. **Storage (`accounts/models.py`):** Standard Django `auth.Permission` rows linked via `Role.permissions` M2M (`accounts_role_permissions`). Individual per-user permission overrides have been removed; Role Settings is the sole authority.
3. **UI Rendering & Saving (`accounts/views.py:885-941, 1213-1320`, `templates/accounts/role_form.html`):**
   - `get_grouped_permissions()` reads `ERP_PERMISSIONS_CATALOG`, auto-creates missing `auth.Permission` records, and passes `modules_tree` to `role_form.html`.
   - `role_edit` saves `role.permissions.set(perm_ids)` for **every** role—**including `superadmin`**—clears per-user perm caches (`u.clear_perm_cache()`), and writes `SecurityAuditLog(action_type='ROLE_UPDATED')`.
4. **Module-Level Inheritance (`accounts/models.py:215-230`):** A child permission is effective only if its parent module root (`module:treasury`) is also enabled on the role.

### Critical Gap: Automatic Superuser / SuperAdmin Bypass
Currently, three central methods short-circuit and return `True` for `is_super_admin` / `is_superuser`:
- `accounts/models.py:202-206` (`User.get_effective_permission_codenames()`)
- `accounts/models.py:244-245` (`User.has_permission()`)
- `accounts/permissions.py:44-45` (`has_perm_or_admin()`)

Because `master_data/templatetags/erp_tags.py:148-158` (`|has_permission`) delegates to `has_perm_or_admin`, **every** check currently ignores `superadmin.permissions`!

### Recommended Solution: Explicit Non-Bypassable Permissions
1. **Recommended Codename & Label:**
   - **Codename:** `treasury:payments/allow_vault_balance_exceeding` (recommended over flat `allow_vault_balance_exceeding_for_payments` because every permission in `ERP_PERMISSIONS_CATALOG` follows `<module>:<resource>/<action>`, which `get_module_for_permission()` relies on for `module:treasury` inheritance and Role Settings grouping).
   - **Location in Registry:** `ERP_PERMISSIONS_CATALOG['treasury']['pages']['vendor_payments']['actions']` with `action_type='financial'`.
   - **Arabic Label:** `السماح بتجاوز رصيد الخزنة عند إنشاء دفعة`
   - **Preset Safety:** Because `action_type='financial'` is excluded from `'readonly'` and `'default'` presets in `get_preset_codenames()`, clicking "قراءة" or "افتراضي" in Role Settings will never accidentally enable it.
2. **Non-Bypassable Registry Set (`EXPLICIT_ROLE_ONLY_PERMISSIONS`):**
   - Define `EXPLICIT_ROLE_ONLY_PERMISSIONS = frozenset({'treasury:payments/allow_vault_balance_exceeding'})` in `accounts/permission_registry.py`.
   - Add a dedicated helper `has_explicit_role_permission(user, perm_codename: str) -> bool` in `accounts/permissions.py` (and integrate the check into `has_perm_or_admin()`, `User.has_permission()`, and `User.get_effective_permission_codenames()`):
     - If `perm_codename in EXPLICIT_ROLE_ONLY_PERMISSIONS`: **never** bypass via `is_superuser` / `is_super_admin`.
     - Instead, resolve the user's active `Role`:
       - If `user.role` is set and `user.role.is_active`: check that `perm_codename` AND its parent `module:treasury` (or for `is_super` roles, `perm_codename` explicitly) exist in `user.role.permissions`.
       - **Superuser with `role=None` edge case:** If `user.is_superuser` and `user.role is None` (e.g., created via `createsuperuser`), fall back to the active canonical `Role(name='superadmin', is_active=True)` so Role Settings for `superadmin` still controls them (and if no such role exists, fail closed -> `False`).
3. **Role Settings UI Note (`templates/accounts/role_form.html:32-40`):**
   - Update the `role.is_super` info banner to clarify that while SuperAdmin retains system administrative access, explicit sensitive financial permissions (like exceeding vault balance) are governed by their checkboxes in Tab 2.
4. **Safe Seeding Without Overwriting Existing Role Settings:**
   - **Data Migration (`accounts/migrations/0015_seed_vault_balance_exceeding_permission.py`):** Uses `Permission.objects.update_or_create(...)` and `role.permissions.add(perm)` **only** for `Role.objects.filter(name__in=['superadmin', 'SuperAdmin', 'accountant'])`. Never calls `.set()`, so no existing role customizations are overwritten.
   - **Fresh-Install Seeder (`accounts/management/commands/setup_permissions.py`):** Add `'treasury:payments/allow_vault_balance_exceeding'` to `acc_codenames` (and `super_admin` already receives all `perm_map.values()`). Do **not** add it to `manager_codenames` or `rep_codenames`.

---

## 6. Security and Data Scope

### Existing Guards That Must Remain Unchanged
In `treasury/views.py::vendor_payment_create`:
1. **Route Permission:** `@require_permission('treasury:payments/create')` — holding `treasury:payments/allow_vault_balance_exceeding` alone **never** grants access to create payments.
2. **Supplier Scope & Eligibility:** `ScopeResolutionService.can_user_access_supplier(request.user, supplier)` and `supplier.is_supplier and supplier.status != 'inactive'`.
3. **Vault Access & Withdraw Scope:** `can_user_access_object(request.user, vault, 'withdraw')` (`accounts/scope_service.py:976-984`), which verifies the user holds `treasury:payments/create` (or transfer/tx create) AND that `vault` is within the user's `treasury` `manage_scope` (`own` = `assigned_user == user`; `brick`/`area` = assigned areas/subordinates; `all` = all vaults).
4. **Purchase Order Scope & Cap:** `can_user_access_object(request.user, purchase_order, 'manage')`, supplier match, and `amount <= order_remaining`.
5. **Vault Dropdown & AJAX Endpoint:** Both initial `vaults` (`ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury')`) and `purchases_vaults_search_api` (`purchases/views.py:1538`) return only active, scoped vaults. Manipulating `vault` ID in POST is blocked by `can_user_access_object(request.user, vault, 'withdraw')` (HTTP 403) and `vault_locked.is_active` check.

### Subtle Scope Observation (Pre-existing)
`get_scoped_choices(request.user, 'vaults', 'treasury')` filters vaults using `scope_type='view'`, while POST enforces `can_user_access_object(request.user, vault, 'withdraw')` which uses `scope_type='manage'`. If a role has `view_scope='all'` and `manage_scope='own'` for `treasury`, they may see vaults in the dropdown that fail with 403 on POST. This is safe (server fails closed), and the new permission must **not** alter `can_user_access_object(..., 'withdraw')`.

---

## 7. Negative Balance Impact Assessment

Comprehensive audit of every place in the application that reads, aggregates, filters, or displays `Vault.current_balance` or `VaultTransaction.running_balance`:

| Area / File | Current Behavior with Negative Balance | Risk / Needed Adjustment |
|---|---|---|
| `treasury/models.py` (`Vault`, `VaultTransaction`) | Signed `DecimalField(14, 2)`; no DB/model check constraints. | **Safe** — stores negative decimals natively. |
| `VaultService.delete_vault` (`treasury/services.py:1082`) & `VaultAdmin` (`treasury/admin.py:30`) | Checks `current_balance != Decimal('0.00')`. | **Safe** — correctly blocks deletion of negative-balance vaults. |
| `accounts/services.py:365` (`delete_user_safely`) | Checks `custody_vaults.exclude(current_balance=Decimal('0.00')).exists()`. | **Safe** — blocks deleting custodian with negative vault. |
| `treasury/views.py::vaults_list` & `vaults_export` | `Sum('current_balance')` aggregates signed values; `balance_min`/`balance_max` inputs have no `min="0"`. | **Math/Filter Safe** — negative balances reduce total liquidity accurately and can be filtered. |
| `templates/treasury/vaults_list.html:79,91,103,183` | Hardcodes green/teal/blue text (`text-emerald-700`) even when balance `< 0`; no `dir="ltr"` wrapper on negative numbers in RTL. | **UI Fix Recommended** — show `text-rose-700` + compact `عجز` badge when `< 0`, with `dir="ltr"` span for minus sign. |
| `templates/treasury/vault_detail.html:104-108,255` | Current balance card hardcoded `text-emerald-700` with subtitle `"السيولة المتاحة"`; `tx.running_balance` plain `text-slate-900`. | **UI Fix Recommended** — switch card to `text-rose-700` + subtitle `"رصيد مكشوف (سالب)"` when `< 0`; style negative `running_balance` in `text-rose-700` with `dir="ltr"`. |
| `templates/treasury/vault_transactions_list.html:172` | `tx.running_balance` rendered in `text-slate-900`. | **UI Fix Recommended** — highlight negative `running_balance` in `text-rose-700` with `dir="ltr"`. |
| `master_data/views.py:34-44` (`_format_metric_amount`) | Checks `v >= 1_000_000`, `v >= 10_000`, `v >= 1_000` without `abs(v)`. Large negative vault totals on `/home/` skip compact `k`/`M` formatting. | **Bug Found — Fix Recommended** — evaluate magnitude with `abs(v)` and preserve `-` sign. |
| `master_data/templatetags/erp_tags.py:258` | `Sum('current_balance')` for `total_liquidity`. | **Safe** — signed sum. |
| `treasury/views.py::vendor_payment_create` & `vendor_payment_create.html:84` | Option label says `(الرصيد المتاح: -500 ج.م)` even if negative; no balance/overdraft preview panel. | **UI Fix Recommended** — show clear balance preview & overdraft warning (see Section 10). |
| `sales/services.py:1591` (`reverse_collection`) | Rejects reversal if `vault.current_balance < collection.amount`. | **Intentional Edge Case** — reversing an earlier collection on a now-negative vault will be blocked until vault is funded. Documented behavior (no exception here). |
| `reports/` | Only references `c.vault.name` in `section_registry.py`; no vault balance calculations assume `>= 0`. | **Safe**. |
| `master_data/wea_data/reconciliation_service.py` & `reset_service.py` | Uses `exclude(current_balance=Decimal('0.00'))` and signed arithmetic. | **Safe**. |

### Documentation Discrepancies Discovered During Audit
1. `docs/AUTHORIZATION.md:175-177` still lists `Vendor Payment Request Creation / Approval / Execution` in the Permissions Matrix, contradicting `AGENTS.md` (Rule 19) and `docs/BUSINESS_LOGIC.md:295` which state `VendorPaymentRequest` was completely removed.
2. `docs/BUSINESS_LOGIC.md:231` states *"Withdrawals and outgoing transfers cannot exceed current vault balance"* without explicitly listing vendor payments, inflow reversals, and collection reversals.
3. `templates/accounts/role_form.html:37` states SuperAdmin *"يمتلك كافة الصلاحيات بشكل دائم"*, which will need a clarifying note once explicit non-bypassable permissions exist.

---

## 8. Transaction Integrity & Concurrency

- **Atomicity & Locking:** `TreasuryService.record_vendor_payment()` is decorated with `@transaction.atomic` and locks `Vault` (`select_for_update()`), optional `PurchaseOrder` (`select_for_update()`), and `VendorAccount` (`select_for_update()`) **before** any balance check or write.
- **Database Engine Reality (SQLite vs. PostgreSQL):**
  - Local/current DB is SQLite (`db.sqlite3`), where `select_for_update()` is a no-op and concurrency is serialized by SQLite's database-level write lock once a write transaction begins.
  - On PostgreSQL (production-ready), `select_for_update()` acquires genuine row-level locks on `Vault`, preventing stale balance reads between concurrent payments or concurrent payment + reversal.
  - Keeping the permission check + balance check + deduction inside the same `@transaction.atomic` block after `Vault.objects.select_for_update().get(id=vault.id)` guarantees full atomicity on both engines.
- **Pre-Existing Gaps Discovered in `vendor_payment_create` (Worth Tightening in Phase 2):**
  1. **No Duplicate-Submission / Idempotency Protection:** Unlike `inventory_memo_create` (which uses a session-backed `idempotency_token`) and `vault_withdraw.html` (which disables the submit button on submit), `vendor_payment_create.html` has neither a submit-button disable guard nor a server-side `idempotency_token`. Double-clicking submit on a slow connection can create two identical `VendorPayment`s—especially dangerous when overdrafts are permitted!
  2. **Redirect on `ValidationError` Loses Form Input:** `treasury/views.py:252-254` redirects on `ValidationError` instead of re-rendering with HTTP 400 and preserved `submitted_data` (contrary to `docs/BUSINESS_LOGIC.md` Section 11).
  3. **Attachments Stored Outside Service Atomic Block:** `store_attachments_from_request(payment, request)` runs after `record_vendor_payment()` commits (`treasury/views.py:246-248`); acceptable as non-financial metadata, though worth noting.
- **Reversal Integrity:** Reversing a payment that caused a negative balance (`reverse_vendor_payment`) adds `payment.amount` back to `vault_locked.current_balance` (`-500 + 1,500 = +1,000`), posts an `inflow` `VaultTransaction`, restores `VendorAccount` & `VendorInstallment`s, and prevents double reversal via `select_for_update()` + `is_reversed` check.

---

## 9. Recommended Implementation

### 1. Permission Definition & Non-Bypassable Enforcement
- **`accounts/permission_registry.py`:**
  - Add `('treasury:payments/allow_vault_balance_exceeding', 'السماح بتجاوز رصيد الخزنة عند إنشاء دفعة', 'financial')` under `ERP_PERMISSIONS_CATALOG['treasury']['pages']['vendor_payments']['actions']`.
  - Add `EXPLICIT_ROLE_ONLY_PERMISSIONS = frozenset({'treasury:payments/allow_vault_balance_exceeding'})`.
- **`accounts/models.py` (`User`):**
  - Update `get_effective_permission_codenames()` and `has_permission()` so codenames in `EXPLICIT_ROLE_ONLY_PERMISSIONS` are **never** auto-granted by `self.is_super_admin`. Instead, resolve strictly from `self.role.permissions` (with fallback to active `Role(name='superadmin')` if `self.is_superuser and self.role is None`), enforcing `module:treasury` inheritance for non-super roles.
- **`accounts/permissions.py`:**
  - Add `has_explicit_role_permission(user, perm_codename: str) -> bool` and route `EXPLICIT_ROLE_ONLY_PERMISSIONS` through it inside `has_perm_or_admin()` so views, services, and `|has_permission` template filter all behave identically.
- **Data Migration (`accounts/migrations/0015_seed_vault_balance_exceeding_permission.py`):**
  - Create `Permission(codename='treasury:payments/allow_vault_balance_exceeding', ...)` linked to `ContentType(app_label='treasury', model='vault')`.
  - Add it via `.add()` **only** to `Role.objects.filter(name__in=['superadmin', 'SuperAdmin', 'accountant'])`.
- **`accounts/management/commands/setup_permissions.py`:**
  - Add `'treasury:payments/allow_vault_balance_exceeding'` to `acc_codenames` (already included in `super_admin` via `perm_map.values()`).

### 2. Service Layer Isolation (`treasury/services.py`)
- In `TreasuryService.record_vendor_payment(...)`:
  - Add keyword parameter `allow_negative_vault_balance: bool = False`.
  - Capture `previous_vault_balance = vault_locked.current_balance`.
  - Compute `vault_balance_exceeded = previous_vault_balance < amount`.
  - When `vault_balance_exceeded` is `True`:
    - Check `allow_negative_vault_balance and has_explicit_role_permission(user, 'treasury:payments/allow_vault_balance_exceeding')`.
    - If `False`: raise the existing `ValidationError(f"رصيد الخزنة ({vault_locked.name}: {vault_locked.current_balance:,.2f} ج.م) غير كافٍ لسداد {amount:,.2f} ج.م.")`.
    - If `True`: proceed normally inside `@transaction.atomic`.
  - Enrich `AuditLogService.log(...)` with `previous_values` and overdraft metadata (see Section 11).

### 3. View Layer (`treasury/views.py::vendor_payment_create`)
- Evaluate `can_exceed_vault_balance = has_explicit_role_permission(request.user, 'treasury:payments/allow_vault_balance_exceeding')`.
- Pass `can_exceed_vault_balance` to template context (for UX preview only; never relied upon for security).
- On `POST`, pass `allow_negative_vault_balance=can_exceed_vault_balance` to `TreasuryService.record_vendor_payment(...)`.
- Add session-backed `idempotency_token` deduplication (matching `inventory_memo_create` pattern) to prevent accidental duplicate overdraft payments on double-submit.

### 4. Model / Admin Changes
- **No `treasury` model or schema migrations required.**
- `treasury/admin.py`: No functional change required (optional red badge when `current_balance < 0` in `VaultAdmin.current_balance_display`).

---

## 10. UI/UX Proposal

Following `docs/UI_UX_GUIDE.md` (compact, Arabic RTL, `#27bebe` brand, mobile-first, no verbose paragraphs):

1. **`templates/treasury/vendor_payment_create.html`:**
   - Add `id="vaultSelect"` and `data-balance="{{ v.current_balance|stringformat:'.2f' }}"` on each vault `<option>` (and update JS to also read `item.balance` from `purchases_vaults_search_api` when selected via `ERPSmartSelect`).
   - Add a **compact Vault Balance Summary Bar** directly below the vault selector (hidden until a vault is selected, mirroring `#vendorBalanceBanner`):
     - Shows: `الرصيد الحالي` | `الرصيد بعد الصرف` (live-updated as `amount` changes, with `<span dir="ltr">` for negative values).
   - **When `amount > vault_balance`:**
     - **Authorized user (`can_exceed_vault_balance=True`):**
       - Display a compact amber/rose warning strip with `warning` icon:  
         `تنبيه: سيصبح رصيد الخزنة سالباً بعد الصرف (-500.00 ج.م)`
       - Keep the submit button enabled; optionally show a compact confirmation checkbox or reuse the unified confirmation modal before submitting an overdraft (see Question #2 in Section 17).
     - **Unauthorized user (`can_exceed_vault_balance=False`):**
       - Display a compact rose error strip:  
         `رصيد الخزنة الحالي غير كافٍ لتغطية مبلغ السداد.`
       - Do **not** mention any permission name or hint that an override exists.
       - Backend remains authoritative even if JS is bypassed.
   - Disable the submit button on valid submission + include hidden `idempotency_token`.
2. **Negative Balance Display Consistency (Desktop + Mobile RTL):**
   - `vaults_list.html`, `vault_detail.html`, `vault_transactions_list.html`:
     - When `balance < 0`: use `text-rose-700`, wrap numeric value in `<span dir="ltr" class="inline-block">`, and show a compact `عجز` / `رصيد سالب` indicator instead of `السيولة المتاحة` in green.
   - `master_data/views.py::_format_metric_amount`: fix compact formatting for negative totals using `abs(v)`.
3. **Role Settings (`templates/accounts/role_form.html`):**
   - Permission appears automatically under `الخزينة والمالية والمدفوعات -> مدفوعات وسندات صرف الموردين`.
   - Clarify the `role.is_super` top banner so admins know explicit sensitive permissions still honor their checkboxes.

---

## 11. Audit Logging & Financial Traceability

`TreasuryService.record_vendor_payment()` already writes `SecurityAuditLog(action_type='VENDOR_PAYMENT_CREATED', module='purchases', ...)` via `AuditLogService.log()`. **No duplicate audit record or new audit model is needed.**

Recommended enrichment to the existing `AuditLogService.log()` call in `treasury/services.py:424-442`:
- Pass `previous_values`:
  ```python
  previous_values={
      'vault_balance': str(previous_vault_balance),
      'supplier_balance': str(account.current_balance),
  }
  ```
- Extend `new_values`:
  ```python
  new_values={
      ...,  # existing keys preserved unchanged
      'previous_vault_balance': str(previous_vault_balance),
      'new_vault_balance': str(vault_locked.current_balance),
      'vault_balance_exceeded': vault_balance_exceeded,
      'overdraft_amount': str(abs(vault_locked.current_balance)) if vault_locked.current_balance < Decimal('0.00') else '0.00',
      'override_permission_used': 'treasury:payments/allow_vault_balance_exceeding' if vault_balance_exceeded else None,
  }
  ```
- Append a concise tag to `description` when `vault_balance_exceeded` is `True`:  
  `" [تجاوز رصيد الخزنة بصلاحية معتمدة — الرصيد من {prev:,.2f} إلى {new:,.2f} ج.م]"`
- Keep `action_type='VENDOR_PAYMENT_CREATED'` unchanged so `notifications/hooks.py:62` (`treasury.vendor_payment_recorded`) continues firing seamlessly. Optionally, `notifications/formatters.py:445` can append `(رصيد الخزنة أصبح سالباً)` when `new_values.get('vault_balance_exceeded')` is true.

---

## 12. Testing Plan

### Existing Test Coverage Inspected
- `treasury/tests.py` (1,014 lines): covers vault CRUD, transfers, manual tx reversal, `record_vendor_payment` PO cap/free payment/reversal, and `treasury_vendor_balance_api`. **Does not currently test insufficient-balance rejection on `vendor_payment_create` or negative vault balances.**
- `accounts/tests.py` & `accounts/tests_phase2_1_security.py`: cover Role Settings, `has_perm_or_admin`, and scope isolation.

### Proposed Test Cases (to add in `treasury/tests.py` & `accounts/tests.py`)
1. **A. Unauthorized User:**
   - Manager/Rep/Accountant (with permission removed) posting to `/treasury/payments/create/` with `amount > vault.current_balance` -> rejected; 0 `VendorPayment`, 0 `VaultTransaction`, 0 `VendorTransaction`; vault & vendor balances unchanged.
   - User holding ONLY `treasury:payments/allow_vault_balance_exceeding` WITHOUT `treasury:payments/create` -> HTTP 403.
2. **B. Authorized User (Accountant & Superuser):**
   - Accountant with permission pays `1500` from vault with `1000` -> succeeds; `vault.current_balance == -500.00`; `VaultTransaction(outflow, running_balance=-500.00)`; `VendorTransaction(debit)`; `VendorAccount` updated; `SecurityAuditLog` records `vault_balance_exceeded=True`, `previous_vault_balance='1000.00'`, `new_vault_balance='-500.00'`, `override_permission_used`.
   - Superuser with permission enabled on `superadmin` role -> succeeds with `-500.00`.
   - Second payment on already-negative vault (`-500` -> `-700`) by authorized user -> succeeds (or follows chosen cap rule).
3. **C. Normal Payment (Sufficient Balance):**
   - Authorized and unauthorized users (holding `treasury:payments/create`) pay `500` from vault with `1000` -> succeeds identically; `vault_balance_exceeded=False`, `override_permission_used=None`.
4. **D. Role Settings & Superuser Non-Bypass:**
   - Permission appears in `get_grouped_permissions()` and Role Settings page (`/settings/roles/edit/<pk>/`).
   - Data migration grants it ONLY to `superadmin` and `accountant`, preserving all other permissions on all roles.
   - Unchecking the permission on `superadmin` role in Role Settings **immediately blocks** a `superadmin` user (and a `is_superuser=True, role=None` user) from exceeding vault balance on `/treasury/payments/create/`!
   - Re-checking it re-enables the capability.
   - Toggling on `manager` / `rep` independently takes effect.
5. **E. Strict Workflow Isolation:**
   - User WITH the new permission (including Superuser) is STILL blocked from negative balance in:
     - `TreasuryService.withdraw_funds` / `POST /treasury/withdraw/`
     - `TreasuryService.transfer_funds` / `POST /treasury/transfer/`
     - `TreasuryService.record_vault_manual_transaction(..., 'outflow', ...)`
     - `TreasuryService.reverse_vault_transaction` (on an inflow)
     - `CollectionService.reverse_collection`
     - `VendorPaymentsExcelImporter` (both `validate_row` and `commit_rows`)
     - Direct call `TreasuryService.record_vendor_payment(...)` with default `allow_negative_vault_balance=False`
     - Direct call `TreasuryService.record_vendor_payment(..., allow_negative_vault_balance=True)` with an unauthorized user (defense-in-depth).
6. **F. Transaction Integrity & Reversal:**
   - Reversing an overdraft `VendorPayment` (`-500 + 1500 = +1000`) restores exact vault balance, vendor balance, and installments.
   - PO overpayment cap (`amount > order_remaining`) is STILL enforced even when user has vault-exceeding permission -> full atomic rollback (vault untouched).
   - Duplicate POST with same `idempotency_token` does not create a second payment.
7. **G. Scope & Security:**
   - Authorized user with `manage_scope='own'`/`'area'` cannot POST a `vault` ID outside their scope (HTTP 403), cannot pay an out-of-scope supplier (HTTP 403), and cannot see out-of-scope vaults in `purchases_vaults_search_api`.
8. **H. UI & Display:**
   - Negative vault balance renders without template errors on `vaults_list`, `vault_detail`, `vault_transactions_list`, `vendor_payment_create`, and `/home/` (including `_format_metric_amount(-1500000)`).
   - `vendor_payment_create` exposes `can_exceed_vault_balance=True` only to authorized users and does not leak permission internals to unauthorized users.

---

## 13. Documentation Plan

Update existing documentation files during Phase 2 (no new doc files needed):
1. **`AGENTS.md`** (Section C, Rule 19): Document `treasury:payments/allow_vault_balance_exceeding`, its Role Settings–only (non-bypassable even for SuperAdmin) enforcement, initial Accountant/SuperAdmin defaults, and strict isolation to `treasury/payments/create/`.
2. **`docs/AUTHORIZATION.md`**:
   - Add the new permission to the Operational Permissions Matrix (Section 6) and explain explicit non-bypassable Role Settings permissions.
   - Clean up stale `VendorPaymentRequest` rows (lines 175–177) noted in Section 7.
3. **`docs/BUSINESS_LOGIC.md`** (Sections 5 & 9):
   - Document negative vault balance rules (prohibited globally except authorized `treasury/payments/create/`), reversal restoration, and audit metadata (`vault_balance_exceeded`, `previous_vault_balance`, `overdraft_amount`).
4. **`docs/TESTING.md`**: Record the new treasury overdraft & superuser non-bypass test coverage.

---

## 14. File-by-File Implementation Map

| File | Current Responsibility | Proposed Change | Reason |
|---|---|---|---|
| `accounts/permission_registry.py` | Central hierarchical permission catalog | Add `treasury:payments/allow_vault_balance_exceeding` under `treasury -> vendor_payments` (`financial`) and define `EXPLICIT_ROLE_ONLY_PERMISSIONS`. | Register permission in Role Settings with module inheritance and mark non-bypassable. |
| `accounts/models.py` | `User.get_effective_permission_codenames()` and `User.has_permission()` | Respect `EXPLICIT_ROLE_ONLY_PERMISSIONS` without `is_super_admin` auto-bypass (with fallback to active `superadmin` role when `is_superuser` & `role=None`). | Ensure Superuser/SuperAdmin respects Role Settings toggle. |
| `accounts/permissions.py` | `has_perm_or_admin()` and RBAC helpers | Add `has_explicit_role_permission(user, perm)` and route `EXPLICIT_ROLE_ONLY_PERMISSIONS` through it in `has_perm_or_admin()`. | Single authoritative check across views, services, and templates. |
| `accounts/migrations/0015_seed_vault_balance_exceeding_permission.py` | New additive data migration | Create `Permission` and `.add()` it to `superadmin` and `accountant` roles only. | Safe rollout without overwriting existing role configs. |
| `accounts/management/commands/setup_permissions.py` | Fresh-install role/permission seeder | Add new codename to `acc_codenames`. | Keep fresh installs consistent with migration defaults. |
| `treasury/services.py` | `TreasuryService.record_vendor_payment()` | Add `allow_negative_vault_balance: bool = False`, re-verify `has_explicit_role_permission()`, enrich `AuditLogService.log` with `previous_values` & overdraft metadata. | Strictly isolate exception to approved caller with defense-in-depth and full auditability. |
| `treasury/views.py` | `vendor_payment_create()` | Compute `can_exceed_vault_balance`, pass to template and `record_vendor_payment(allow_negative_vault_balance=...)`, add `idempotency_token` check. | Wire permission exclusively to `/treasury/payments/create/` and prevent duplicate overdrafts. |
| `templates/treasury/vendor_payment_create.html` | Vendor payment creation UI | Add `data-balance` on vault options, live Vault Balance / Post-Payment Balance bar, role-appropriate warning/error strip, submit-disable & `idempotency_token`. | Clear UX for authorized overdraft vs. unauthorized block on desktop & mobile. |
| `templates/treasury/vaults_list.html` | Vaults list & KPI cards | Style negative `v.current_balance` and negative KPI totals in `text-rose-700` with `dir="ltr"` and compact `عجز` badge. | Accurate visual representation of negative balances in RTL. |
| `templates/treasury/vault_detail.html` | Vault detail KPIs & recent transactions | Style negative `stats.current_balance` and `tx.running_balance` in `text-rose-700` with `dir="ltr"` and `"رصيد مكشوف (سالب)"` subtitle. | Prevent misleading green "السيولة المتاحة" label on negative vault. |
| `templates/treasury/vault_transactions_list.html` | Vault transactions ledger | Style negative `tx.running_balance` in `text-rose-700` with `dir="ltr"`. | Consistent negative running-balance display. |
| `templates/accounts/role_form.html` | Role Settings 3-tab UI | Clarify `role.is_super` banner regarding explicit toggleable permissions. | Avoid confusing admins when editing `superadmin` role. |
| `master_data/views.py` | Home dashboard `_format_metric_amount()` | Use `abs(v)` for `k`/`M` thresholds while preserving negative sign. | Fix negative compact currency formatting on `/home/`. |
| `treasury/tests.py` & `accounts/tests.py` | Treasury & RBAC test suites | Add comprehensive unit & integration tests (Section 12). | Verify security, isolation, superuser toggle, integrity, and UI. |
| `AGENTS.md`, `docs/AUTHORIZATION.md`, `docs/BUSINESS_LOGIC.md`, `docs/TESTING.md` | Authoritative project docs | Document permission, non-bypass rule, workflow isolation, and tests. | Keep docs synchronized with code. |

---

## 15. Risks and Edge Cases

1. **Superuser Account Without Assigned `Role` (`is_superuser=True, role=None`):** If an admin account was created via `createsuperuser` without linking `role=Role(name='superadmin')`, a naive `user.role.permissions` check would silently deny them even when `superadmin` has the permission enabled. Falling back to the active canonical `superadmin` role resolves this cleanly.
2. **Duplicate Submission Creating Unintended Overdraft:** `vendor_payment_create` currently lacks both button-disable JS and a server-side `idempotency_token`. Adding both in Phase 2 prevents double-click overdrafts.
3. **URL Alias Parity (`/vendor-payments/create/`):** `config/urls.py:71` points directly to `treasury.views.vendor_payment_create`, so both `/treasury/payments/create/` and `/vendor-payments/create/` share the exact same view and permission behavior.
4. **Cascading Effect on Subsequent `CollectionService.reverse_collection()`:** If a vault drops to a negative balance via an authorized vendor payment, reversing an earlier customer collection from that same vault will be blocked by `CollectionService.reverse_collection()` (`vault.current_balance < collection.amount`) until funds are deposited. This is expected and preserves strict workflow isolation.
5. **Reversal of Overdraft Payment After Partial Recovery:** If a vault goes from `1,000` -> `-500` via a `1,500` payment, and later receives a `200` deposit (`-300`), reversing the `1,500` payment restores it to `+1,200` (exact arithmetic conservation).
6. **Multiple Consecutive Overdrafts:** An authorized user can push an already-negative vault further negative (e.g. `-500` -> `-1,200`). Unless a maximum overdraft limit is configured, there is no floor.
7. **RTL Minus-Sign Flipping:** In Arabic RTL layouts, `-500.00 ج.م` inside a `font-mono` element without `dir="ltr"` can visually render as `500.00-` depending on Unicode BiDi rules. Wrapping negative amounts in `<span dir="ltr" class="inline-block">` prevents misreading.

---

## 16. Recommended Implementation Order

1. **Step 1 — Permission Registry & Non-Bypass Engine:** Update `accounts/permission_registry.py`, `accounts/models.py`, and `accounts/permissions.py`.
2. **Step 2 — Safe Permission Seeding:** Create additive data migration `accounts/migrations/0015_seed_vault_balance_exceeding_permission.py` and update `setup_permissions.py`.
3. **Step 3 — Service Layer & Audit Enrichment:** Update `TreasuryService.record_vendor_payment()` in `treasury/services.py` with `allow_negative_vault_balance=False` default, defense-in-depth permission check, and enriched `SecurityAuditLog` payload.
4. **Step 4 — View Layer & Idempotency:** Update `treasury/views.py::vendor_payment_create` to pass `allow_negative_vault_balance` and enforce `idempotency_token`.
5. **Step 5 — UI/UX & Negative Balance Display:** Update `vendor_payment_create.html`, `vaults_list.html`, `vault_detail.html`, `vault_transactions_list.html`, `role_form.html`, and `master_data/views.py::_format_metric_amount`.
6. **Step 6 — Automated Tests:** Add full test coverage in `treasury/tests.py` and `accounts/tests.py`, and run `python manage.py test treasury accounts purchases sales`.
7. **Step 7 — Documentation Updates:** Update `AGENTS.md`, `docs/AUTHORIZATION.md`, `docs/BUSINESS_LOGIC.md`, and `docs/TESTING.md`.

---

## 17. Questions Requiring Your Decision

1. **Permission Codename Format:** The codebase strictly uses `<module>:<resource>/<action>` codenames in `ERP_PERMISSIONS_CATALOG` (needed for `module:treasury` inheritance). Do you approve using **`treasury:payments/allow_vault_balance_exceeding`** (Arabic label: **`السماح بتجاوز رصيد الخزنة عند إنشاء دفعة`**) instead of the flat string `allow_vault_balance_exceeding_for_payments`?
2. **Confirmation Step for Authorized Overdraft:** When an authorized user submits a payment that will make the vault balance negative, should a **clear live warning banner** on the form be sufficient, or would you also like an **explicit confirmation step** (e.g., confirmation modal / checkbox) before submitting?
3. **Django Superuser Without an Assigned Role (`is_superuser=True, role=None`):** Should a superuser with `role=None` inherit this permission's on/off state from the canonical **`superadmin` role in Role Settings** (Recommended, so Role Settings always controls them), or fail closed (`False`) until a role is explicitly assigned?
4. **URL Alias `/vendor-payments/create/`:** `config/urls.py` maps `/vendor-payments/create/` to the same `vendor_payment_create` view as `/treasury/payments/create/`. Confirm that both URLs should share the same behavior (as they are the exact same view).

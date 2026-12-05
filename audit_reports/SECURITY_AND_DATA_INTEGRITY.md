# Security, Permissions, DataScope & Data Integrity Audit

**Project:** WEA Pharma ERP (`c:\D\Cooding\GENERAL\new\WEA`)  
**Audit Mode:** Read-Only Analysis (Zero records modified, zero exploits executed)  
**Audit Date:** 2026-12-05

---

## 1. Executive Summary & Verified Positive Controls

### Positive Controls Confirmed Across All 11 Apps
- **Zero `@csrf_exempt` endpoints** across the entire project.
- **Zero SQL injection vectors** (no `.raw()`, `.extra()`, `RawSQL`, or interpolated SQL; sole `cursor.execute` is `PRAGMA foreign_keys = ON;` in `master_data/apps.py:8`).
- **Zero `mark_safe` / `SafeString`** usages in Python code.
- **Zero unauthenticated business views** (AST scan of all views across all 11 apps confirmed only `login_view` and `logout_view` are unauthenticated).
- **Strong core R2 media & private attachment access controls:** `master_data/media_service.py` validates extensions, size limits, and binary magic bytes (Pillow `verify()`, `%PDF-`); private prefixes always force 300s presigned URLs behind RBAC + `can_user_access_object` views.
- **Strong core treasury & inventory locking:** `TreasuryService.transfer_funds` locks vaults in canonical ascending PK order; `settle_vault_to_zero` enforces explicit role-only permission without superuser bypass; `InventoryMemoService.lock_stocks_canonical` prevents stock deadlocks.

### Actionable Findings Summary
- **3 CRITICAL** (`SEC-01`, `SEC-02`, plus cross-referenced `OPS-01` leaked production credentials in Git)
- **5 HIGH** (`SEC-03` – `SEC-07`)
- **3 MEDIUM** (`SEC-08` – `SEC-10`)
- **2 LOW** (`SEC-11` – `SEC-12`)
- **1 INFORMATIONAL** (`SEC-13`)

---

## 2. CRITICAL Findings

### [SEC-01] `PurchaseOrderService.undo_invoice` Race Condition, Stale `is_reversed=False` & Double-Deduction on Subsequent `delete_order`
- **Severity:** CRITICAL | **Confidence:** CONFIRMED
- **Location:** `purchases/services.py:1081-1134` (`undo_invoice`), `purchases/services.py:590-650` (`delete_order`)
- **Actual Evidence:**
  - `undo_invoice` does not acquire `select_for_update()` on `PurchaseOrder` or `VendorAccount`.
  - It creates a reversing `debit` `VendorTransaction` but **never marks the original `credit` `VendorTransaction` as `is_reversed=True`**, leaving `PurchaseOrder.is_invoice_posted == True`.
  - It checks only `tx.installments.first().closed_amount > 0` and does **not** check `order.vendor_payments.filter(is_reversed=False).exists()`.
  - In `delete_order` (`purchases/services.py:602, 641-649`), `was_invoiced = order.vendor_transactions.exists() or order.status == 'settled'` evaluates to `True` even after `undo_invoice` (because both original credit + undo debit exist), subtracting `order.grand_total` from `VendorAccount.current_balance` a **second time**.
- **Why It Matters:** Concurrent `undo_invoice` calls or executing `invoice_order` → `undo_invoice` → `delete_order` permanently corrupts supplier payables (`VendorAccount.current_balance`).
- **Affected Modules / Workflows:** `purchases`, `treasury` (VendorAccount / VendorTransaction).
- **Expected Impact:** Silent financial balance corruption on supplier ledgers.
- **Recommended Solution:** Lock `PurchaseOrder` and `VendorAccount` with `select_for_update()` at entry to `undo_invoice` and re-check `order.status == 'settled'`; reject if `order.vendor_payments.filter(is_reversed=False).exists()`; mark the original active `credit` `VendorTransaction` with `is_reversed=True`; in `delete_order`, compute net posted invoice balance from active unreversed transactions (or forbid deleting posted orders altogether — see `SEC-07`).
- **Production Access Needed:** No.
- **Verification:** Unit tests for (1) repeated `undo_invoice` raising `ValidationError`, (2) `invoice_order` → `undo_invoice` → `delete_order` returning `VendorAccount.current_balance` to `0.00`, and (3) `undo_invoice` blocked when an active `VendorPayment` is linked.

---

### [SEC-02] Double-Entry Ledger Break via `TreasuryService.reverse_vault_transaction` on `collection_reversal` / `vendor_payment_reversal`
- **Severity:** CRITICAL | **Confidence:** CONFIRMED
- **Location:** `treasury/services.py:797-803`, `sales/services.py:1605-1614`, `treasury/services.py:612-621`
- **Actual Evidence:** `reverse_vault_transaction` blocks `('reversal', 'settlement_reversal', 'vault_transfer_out', 'vault_transfer_in', 'vendor_payment', 'customer_collection')`, but **omits `'collection_reversal'`** (`sales/services.py:1610`) and **`'vendor_payment_reversal'`** (`treasury/services.py:617`).
- **Why It Matters:** Any user authorized to reverse manual vault transactions can reverse a `collection_reversal` or `vendor_payment_reversal` entry in isolation — adding/removing cash in the `Vault` without updating `Collection`/`VendorPayment` or `CustomerAccount`/`VendorAccount`, breaking double-entry reconciliation.
- **Affected Modules / Workflows:** `treasury`, `sales`, `purchases`.
- **Expected Impact:** Unbalanced vault vs customer/vendor ledgers.
- **Recommended Solution:** Add `'collection_reversal'` and `'vendor_payment_reversal'` to the blocked `reference_type` tuple (or switch to an explicit allowlist of reversible manual `reference_type` values plus `'vault_zero_balance'`).
- **Production Access Needed:** No.
- **Verification:** Reverse a `Collection` and a `VendorPayment`, then assert `TreasuryService.reverse_vault_transaction` raises `ValidationError` on both resulting `VaultTransaction`s.

*(Note: See also **`OPS-01` (CRITICAL)** in `DEPLOYMENT_AND_OPERATIONS.md` — live production `DJANGO_SECRET_KEY`, MySQL `DB_PASSWORD`, and Cloudflare R2 keys are tracked in Git inside `.env.production.example` and `.env.local.example`.)*

---

## 3. HIGH Findings

### [SEC-03] Stored XSS in `visit_template_form.html` via Unescaped `q.options|safe` Inside `onclick`
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `templates/activities/visit_template_form.html:421`
- **Actual Evidence:** `onclick="openEditQuestionModal(this, '{{ q.id }}', '{{ q.text_ar|escapejs }}', ..., {{ q.options|safe|default:'[]' }})"` outputs raw Python list syntax with `|safe` inside a double-quoted HTML attribute.
- **Why It Matters:** Quotes/JS delimiters inside `q.options` break out of the `onclick` attribute and execute arbitrary JavaScript in the browser of any user (including SuperAdmin) editing visit templates.
- **Affected Modules / Workflows:** `activities` (Visit Templates).
- **Expected Impact:** Stored XSS / session hijacking.
- **Recommended Solution:** Serialize `q.options` as JSON into a `data-options="..."` attribute (auto-escaped by Django) or `{{ q.options|json_script:... }}` and parse via `JSON.parse()` in JS.
- **Production Access Needed:** No.
- **Verification:** Create a `VisitTemplateQuestion` with option containing `"` and `</script>`, render `visit_template_edit`, and assert safe HTML-attribute escaping.

---

### [SEC-04] Stored XSS via Unescaped `|safe` JSON in `<script>` Tags (7 Templates) & Unescaped `innerHTML` in `agenda.html`
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:**
  - `templates/activities/agenda.html:447` (`agenda_visit_addresses_json|safe`) and `529-549` (unescaped `${a.title}` / `${a.full_text}` in `slot.innerHTML`)
  - `templates/activities/visit_detail.html:1131` (`contact_addresses_json|safe`)
  - `templates/activities/plan_copy.html:195` (`all_eligible_meta_json|safe`)
  - `templates/dashboard/home.html:411` (`charts_json|safe`)
  - `templates/performance/overview.html:696` (`chart_payload_json|safe`)
  - `templates/settings/contact_classifications_settings.html:299-300` (`specialties_json|safe`, `account_types_json|safe`)
  - `templates/settings/report_groups_settings.html:234` (`groups_json|safe`)
- **Actual Evidence:** Python `json.dumps()` does not escape `<`, `>`, or `&`. Any user who can create/edit a `Contact` or `ContactAddress` (e.g., a Representative) can enter `</script>` in a name/address title, breaking out of `<script>` when a Manager or SuperAdmin opens `/agenda/`, `/visits/<id>/`, `/planned-visits/plan/<id>/copy/`, `/home/`, or `/performance/`. Independently, `agenda.html:531-546` writes `a.title` and `a.full_text` directly into `slot.innerHTML` without HTML escaping.
- **Why It Matters:** Cross-role Stored XSS enabling privilege escalation from Representative to SuperAdmin.
- **Affected Modules / Workflows:** `activities`, `contacts`, `master_data`, `reports`.
- **Expected Impact:** Session hijacking and unauthorized SuperAdmin actions.
- **Recommended Solution:** Replace all 7 `{{ *_json|safe }}` injections with Django's `{{ obj|json_script:"id" }}` + `JSON.parse(document.getElementById('id').textContent)`. In `agenda.html:531-546`, escape `a.title` and `a.full_text` via `window.erpEscapeHtml(...)` or use `textContent`.
- **Production Access Needed:** No.
- **Verification:** Save a `ContactAddress` containing `</script><img src=x onerror=alert(1)>`, render `/agenda/` and `/visits/<id>/`, and assert `\u003C/script\u003E` inside `<script type="application/json">` and escaped text in DOM.

---

### [SEC-05] `PurchaseOrderService.split_order` Permits Splitting Already-Stocked (`picked`) Orders (Double Inventory Receipt) & Lacks Row Locking
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `purchases/services.py:1161-1238`
- **Actual Evidence:** `split_order` only rejects `status in ['settled', 'cancelled']`, permitting splits of `picked` orders whose goods were already received into `target_warehouse`. The split quantities move to a new `pending` child order without reducing parent stock; approving and stocking the child order adds the same goods to inventory a second time. `order` is also not locked with `select_for_update()`.
- **Why It Matters:** Double-counts warehouse stock and corrupts Weighted Average Cost (WAC).
- **Affected Modules / Workflows:** `purchases`, `inventory`.
- **Expected Impact:** Phantom inventory and WAC distortion.
- **Recommended Solution:** Acquire `PurchaseOrder.objects.select_for_update().get(pk=order.pk)` and reject splitting when `order.status in ('picked', 'settled', 'cancelled')` or `order.memo_id is not None`.
- **Production Access Needed:** No.
- **Verification:** Unit test asserting `PurchaseOrderService.split_order` raises `ValidationError` on a `picked` order.

---

### [SEC-06] Missing `select_for_update()` Row Locking on Order Cancellation & Rejection Transitions
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `sales/services.py:1100-1125` (`reject_order`), `1331-1348` (`cancel_order`); `purchases/services.py:1138-1146` (`cancel_order`), `2065-2073` (`cancel_return_order`)
- **Actual Evidence:** All four methods check in-memory `order.status` without `select_for_update()` (and `sales/services.py:1341` releases `qty_reserved` without locking `InventoryStock`).
- **Why It Matters:** Concurrent `cancel_order` racing with `deliver_order` / `stock_order` / `invoice_order` can overwrite a `delivered`/`invoiced`/`picked` order to `cancelled` without reversing stock/ledger postings, or double-release `qty_reserved`.
- **Affected Modules / Workflows:** `sales`, `purchases`, `inventory`.
- **Expected Impact:** Silent stock/ledger mismatch under concurrent requests.
- **Recommended Solution:** Lock the order row with `select_for_update()` at entry, re-check `order.status`, and lock `InventoryStock` rows via `InventoryMemoService.lock_stocks_canonical` when releasing reserved stock.
- **Production Access Needed:** No.
- **Verification:** Unit test passing a stale in-memory order object whose DB status was already transitioned to `delivered`/`picked`/`cancelled` and asserting `ValidationError`.

---

### [SEC-07] Destructive Hard-Deletion of Posted Financial Ledger Rows in `delete_order`
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `sales/services.py:1365-1441`; `purchases/services.py:580-670`
- **Actual Evidence:** Both `delete_order` methods physically `.delete()` posted `CustomerTransaction` / `VendorTransaction`, `VendorInstallment`, and `InventoryMemo` rows (and `sales/services.py:1404-1412` matches transactions via regex on `description`).
- **Why It Matters:** Physically deleting historical ledger entries breaks append-only accounting auditability, corrupts `running_balance` on all subsequent transactions for that customer/vendor, and miscalculates balance subtraction when prior net-delta edits or `undo_invoice` occurred.
- **Affected Modules / Workflows:** `sales`, `purchases`, `treasury`, `inventory`.
- **Expected Impact:** Broken ledger `running_balance` continuity and audit trail gaps.
- **Recommended Solution:** Forbid physical deletion of orders that have already been stocked or invoiced (require cancellation/return/reversal instead), or if retained for SuperAdmin, post explicit reversing ledger/memo entries instead of calling `.delete()`.
- **Production Access Needed:** No.
- **Verification:** Test deleting an earlier order when subsequent transactions exist for the same account and verify `running_balance` integrity.

---

## 4. MEDIUM, LOW & INFORMATIONAL Findings

### [SEC-08] Audit Log Detail & Export Endpoints Not SuperAdmin-Gated and Lack DataScope Filtering
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `accounts/views.py:1554-1609` (`audit_logs_export`), `1612-1640` (`audit_log_detail`)
- **Actual Evidence:** Uses `@require_permission` with zero `ScopeResolutionService` filtering, contradicting Contract Rule C.2 ("Role/RBAC screens and audit log UI remain SuperAdmin-gated"). Any non-SuperAdmin role granted `settings:auditLogs/view` or `settings:rbac/view` can enumerate all `SecurityAuditLog` PKs system-wide (exposing cross-area financial data, IPs, User-Agents, SuperAdmin actions).
- **Recommended Solution:** Gate `audit_logs_list`, `audit_logs_export`, and `audit_log_detail` with `@require_super_admin()`.
- **Production Access Needed:** No.
- **Verification:** Test non-SuperAdmin with `settings:auditLogs/view` receiving HTTP 403 on `/auth/audit-logs/<id>/` and `/auth/audit-logs/export/`.

### [SEC-09] Non-Atomic `user_edit` Persists User Changes Before Validating `assigned_areas` & Allows Role Stripping
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `accounts/views.py:616-670`
- **Actual Evidence:** `target_user.save()` runs at line 635 *before* `validate_assigned_areas_for_user()` at line 643 (no `@transaction.atomic`). Submitting empty `role` clears `target_user.role = None` for non-superadmins (lines 631-633). Clearing old warehouse/vault assignments (lines 659-660, 668-669) skips `can_user_access_object(..., 'edit')`.
- **Recommended Solution:** Wrap in `@transaction.atomic`, validate areas before `save()`, forbid non-superadmins from stripping roles, and check object edit scope before clearing warehouse/vault assignments.
- **Production Access Needed:** No.
- **Verification:** POST `user_edit` with out-of-scope area ID and assert `target_user` fields remain unchanged; POST with `role=''` as Manager and assert rejection.

### [SEC-10] Main-Warehouse `operate` Scope Bypass, Residual Hardcoded Role Checks & Swapped `render_forbidden_response` Args
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `accounts/scope_service.py:1054-1055`; `accounts/views.py:297-301, 384-389, 509, 545, 717, 767, 770`; `master_data/excel_views.py:24-28`
- **Actual Evidence:** `scope_service.py:1054-1055` grants `operate` access to *any* `is_main=True` warehouse for any user with `inventory` manage scope `'area'`, regardless of governorate/area. `accounts/views.py:297-301, 384-389` use hardcoded `is_accountant`/`is_representative` checks (contradicting Rule C.1). Multiple `render_forbidden_response` calls swap `message` and `perm_codename`.
- **Recommended Solution:** Enforce area/company-area check on `obj.is_main` when manage scope is `'area'`; replace hardcoded role-name checks in `users_list`/`user_create` with Role Settings permissions + `ScopeResolutionService`; fix swapped `render_forbidden_response` arguments.
- **Production Access Needed:** No.
- **Verification:** Test Giza manager (`inventory` manage=`area`) calling `can_user_access_object(giza_mgr, cairo_main_wh, 'operate')` → `False`.

### [SEC-11] Weak Password Policy & Production `SECURE_SSL_REDIRECT` Default
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `config/settings.py:210-212, 302`; `accounts/views.py:423, 727`
- **Actual Evidence:** `AUTH_PASSWORD_VALIDATORS` only checks `min_length=6`; `user_create`/`user_reset_password` check `len(password) < 6` without calling `validate_password()`; `SECURE_SSL_REDIRECT` defaults to `False` in production.
- **Recommended Solution:** Enable Django's standard password validators (`min_length=8+`, common/numeric/similarity checks), invoke `validate_password()` in views, and default `SECURE_SSL_REDIRECT=True` when `IS_PRODUCTION`.
- **Production Access Needed:** No.

### [SEC-12] Minor Defense-in-Depth Gaps (Raw Exception Strings in JSON, Missing Todo Audit Logs)
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `activities/views.py:5466, 5947, 5974`; `notifications/views.py:390`
- **Actual Evidence:** `activities/views.py:5466` and `notifications/views.py:390` return raw `str(e)`/`str(exc)` in JSON error responses; `agenda_todo_toggle`/`agenda_todo_delete` omit `AuditLogService.log`.
- **Recommended Solution:** Return sanitized error messages while logging full tracebacks server-side; add `AuditLogService.log` on todo mutations.
- **Production Access Needed:** No.

### [SEC-13] `purchase_order_update_status_ajax` Over-Restrictive Object Action Check
- **Severity:** INFORMATIONAL | **Confidence:** CONFIRMED
- **Location:** `purchases/views.py:564-567`
- **Actual Evidence:** Calls `can_user_access_object(request.user, order, 'approve')` unconditionally before checking `new_status` (fail-closed, not a bypass, but blocks users with `stock`/`invoice`/`cancel` without `approve`).
- **Recommended Solution:** Use `'manage'` (or action-specific mode) after checking `needed_perm` per `new_status`.

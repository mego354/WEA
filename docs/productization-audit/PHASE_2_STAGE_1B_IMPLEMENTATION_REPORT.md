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

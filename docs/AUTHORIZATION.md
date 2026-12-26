# Authorization, RBAC & DataScope Reference

Authorization is strictly **server-side**, centralized in `accounts/permissions.py`, `accounts/permission_registry.py`, and `accounts/scope_service.py`. Hiding a navigation link or button in HTML is never treated as authorization.

---

## 1. Enforcement Hierarchy

Every protected HTTP view, AJAX endpoint, export, and action evaluates access in this strict order:

1. **Module Entitlement Gate (`is_module_enabled(module)`):** Evaluated in `ModuleEntitlementMiddleware` (HTTP `404`) AND at the top of both `can_user_access_module()` and `has_perm_or_admin()` **before** any `is_superuser` bypass. A disabled module is unreachable by every user, including SuperAdmin.
2. **Authentication & Active Session:** Authenticated `accounts.User` with `is_active=True`. Password resets and role deactivations revoke all active sessions immediately (`revoke_user_sessions()`).
3. **Permission Check (`@require_permission(...)` / `has_perm_or_admin()`):**
   - Authoritative registry: **276 registered permissions** in `accounts/permission_registry.py`.
   - Synced non-destructively via `python manage.py sync_permissions` (never overwrites existing customer Role Settings).
   - **Explicit Role-Only Permissions (`EXPLICIT_ROLE_ONLY_PERMISSIONS`):** Sensitive financial overrides — such as `treasury:payments/allow_vault_balance_exceeding` and `treasury:vaults/settle` — are **never** auto-bypassed for `is_superuser` / `role.is_super`; they require explicit permission assignment on the user's role.
4. **4-Tier Organizational DataScope (`ScopeResolutionService`):**
   - Stored per `(Role, module)` in `accounts.RoleModuleScope` (`view_scope` and `manage_scope`), managed exclusively through Role Settings.
   - Four canonical scopes:
     - `ALL`: System-wide visibility/management across all territories and users.
     - `AREA`: Records whose canonical root main area (Governorate, `Area.parent is None`) intersects the user's assigned areas (including all child bricks inside those governorates). Users with `AREA` scope and no assigned area fail closed (empty queryset).
     - `BRICK`: Records within the user's assigned sub-areas (`Area.parent is not None`) for visit/customer eligibility, while transactional records remain owner-scoped (`OWN`).
     - `OWN`: Only records created by or assigned to the user; zero peer-user visibility inside the same brick or area.
   - Enforced uniformly via `get_scoped_queryset(qs, user, model_key)` and `can_user_access_object(user, obj, action)` across list, detail, create, edit, delete, approve, reverse, export, and autocomplete APIs.

---

## 2. Canonical Roles (Provisioned on Clean Install)

| Role | Typical Module Scopes | Purpose |
|---|---|---|
| `superadmin` | `ALL` / `ALL` across all enabled modules | Full governance, Role Settings, System Settings, Audit Logs |
| `manager` | `AREA` / `AREA` on commercial, field, treasury, accounting, HR | Territory supervision across assigned Governorates & child Bricks |
| `accountant` | `ALL` / `ALL` on sales, purchases, treasury, accounting; `ALL` / `OWN` on contacts, catalog, HR | Full financial, inventory, GL, and subledger administration |
| `rep` / `medical_rep` | `BRICK` on contacts; `OWN` on activities, sales, treasury, HR | Field operations, own visits, own sales orders/collections, own custody vault & warehouse |
| `rep_bypass_gps` | Same as `rep` + 3 stage-specific visit GPS bypass permissions | Authorized field reps permitted to bypass GPS distance constraints with audited reason |

All roles and scopes are fully customizable per company via `/settings/roles/`. Hardcoded role-name checks are prohibited for data isolation.

---

## 3. Sensitive Governance Controls

- **Auto-Approval for Authorized Approvers:** Any user holding the required `*:approve` permission within DataScope may approve eligible records, and newly created orders, visit plans, agreements, and expenses within scope auto-approve cleanly without sitting in `pending`. Users lacking approval permissions cannot self-approve.
- **Stage-Specific Visit GPS Bypass:** Independently gated by three permissions:
  - `activities:visits/bypass_gps_start_unplanned`
  - `activities:visits/bypass_gps_start_planned`
  - `activities:visits/bypass_gps_end`
- **Accounting General Ledger Granular Permissions (Stage 6B):**
  - `accounting:reports/view`, `accounting:reports/export`, `accounting:cashflow/view` (Cash Flow tab access)
  - `accounting:accounts/view`, `accounting:accounts/manage` (Chart of Accounts)
  - `accounting:journals/list`, `accounting:journals/create`, `accounting:journals/reverse` (Manual Journals)
  - `accounting:periods/view`, `accounting:periods/manage` (Fiscal Years, Periods & Year-End Closing)
- **Vault Overdraft & Zero Settlement:**
  - `treasury:payments/allow_vault_balance_exceeding` (explicit-role-only; governs vendor payments, operating expenses, and HR payroll/advance disbursements)
  - `treasury:vaults/settle` (explicit-role-only; zeros a non-zero vault balance via audited `settlement` transaction without inflating inflows/outflows)
- **Audit Trail:** Every sensitive mutation writes an immutable `accounts.SecurityAuditLog` entry with actor, module, action type, previous/new values, reason, IP address, and user agent.

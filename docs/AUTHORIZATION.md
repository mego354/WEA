# Authorization, Scopes, and Permissions

This document specifies the enterprise authorization model, organizational data scoping architecture, and server-side security enforcement rules for WEA Pharma ERP.

---

## 1. Core Principles

1. **Server-Side Enforcement**: Authorization is strictly enforced in Python backend views and domain services. Hiding a navigation link or disabling an HTML button is only a UX convenience and never an access boundary.
2. **Authoritative Permissions Registry**: Permissions are registered in `accounts/permission_registry.py` under hierarchical codenames (e.g. `module:contacts`, `contacts:contacts/create`). A child permission is ineffective unless its parent module permission is also assigned.
3. **Configurable Module Scopes (`OWN`, `BRICK`, `AREA`, `ALL`)**: All organizational data filtering is executed through `accounts.scope_service.ScopeResolutionService`. Hardcoded role-name checks are prohibited from controlling data access.
4. **Permission-Driven Approval & Auto-Approval**: Anti-self-approval has been removed across all models. Any user who holds the required `*:approve` permission within their authorized `ScopeResolutionService` data scope can approve/reject records (including their own), and records created by an authorized approver are automatically approved upon creation instead of sitting in `pending`. Users who lack the required `*:approve` permission remain strictly blocked from approving any record (including their own) in both `can_user_access_object(..., 'approve')` and domain services.
5. **No Settings Bypasses**: Settings flags (e.g. `allow_all_users_to_create_visits`) expand operational eligibility for authorized users, but never grant permission without explicit permission codenames or bypass geographical data boundaries.

---

## 2. Canonical Roles and Direct User Authority

### The 5 Canonical Roles

| Role Key | Arabic Display Name | Role Flags | Primary Responsibility |
|---|---|---|---|
| `superadmin` | مدير النظام الأعلى | `is_super=True` | System-wide administrative access, unrestricted scoping across all modules. |
| `manager` | مدير منطقة | `is_area_manager=True` | Supervises representatives and manages records across assigned Main Area(s). |
| `accountant` | محاسب | None | Comprehensive view of finance, sales, purchases, and stock; approves inventory transfers. |
| `rep` | مندوب مبيعات | `is_rep=True` | Commercial representative; manages own clients, orders, vault, and assigned warehouse. |
| `medical_rep` | مندوب دعاية طبية | `is_rep=True` | Medical representative; conducts doctor visits within assigned Brick(s). |

### Role-Exclusive Authority (Single Source of Truth)

- **Role Settings (`settings/roles/`)** is the sole UI and authority for managing permissions, `RoleModuleScope` (`view_scope` / `manage_scope`), and `RoleNotificationRule` (3-tab interface).
- Individual per-user permission overrides (`/settings/users/<pk>/effective-permissions/`) have been completely removed. `User.get_effective_permission_codenames()` and `ScopeResolutionService.get_user_scope()` resolve permissions and scopes strictly from the user's assigned `Role` (with SuperAdmin/superuser explicit bypasses for standard permissions).
- **Explicit Role-Only Sensitive Permissions (`EXPLICIT_ROLE_ONLY_PERMISSIONS`)**: High-impact financial exception permissions registered in `EXPLICIT_ROLE_ONLY_PERMISSIONS` (`treasury:payments/allow_vault_balance_exceeding`, `treasury:vaults/settle`) are **never** auto-granted via `is_superuser` or `is_super_admin`. They are evaluated strictly via `accounts.permissions.has_explicit_role_permission()` against the user's active role in Role Settings (and when `is_superuser=True, role=None`, fall back to the active canonical `superadmin` role, failing closed if missing or inactive).
- **SuperAdmin-Only Initial Seeding (Phase 2 Permissions)**: `treasury:vaults/settle`, `contacts:contacts/manage_gold`, and `activities:planned/copy` are seeded exclusively to `superadmin` on migration (`accounts.0016_seed_phase2_new_permissions`) and remain configurable for any role via Role Settings.
- **Direct Planned-Visit & Plan Deletion (`activities:visits/delete`)**: Deleting any planned visit directly from `/planned-visits/` (`planned_visit_item_delete`) or deleting an entire plan (`plan_delete`) strictly requires `activities:visits/delete` + object-level DataScope, regardless of view/edit/approve/copy permissions. The sole narrow exception for removing unstarted visits without `activities:visits/delete` is isolated strictly inside an authorized active controlled plan-editing session on `/planned-visits/plan/<pk>/edit/`.

---

## 3. Configurable Module Scopes Architecture (`ScopeResolutionService`)

Data isolation does not rely on hardcoded role names. It is resolved centrally through `accounts.scope_service.ScopeResolutionService`.

### The 4 Granular Organizational Scopes

1. **`OWN`**:
   - Access is restricted exclusively to records directly owned, created, or assigned to the user:
     - `owner=user`, `created_by=user`, `assignee=user`, or `assigned_user=user`.
2. **`BRICK`**:
   - Access is restricted to records associated with the user's assigned Brick(s) (`Area.parent is not None`).
   - Sibling bricks within the same governorate remain inaccessible.
3. **`AREA`**:
   - Access extends to all records within the user's assigned Main Area(s) (`Area.parent is None`), including all constituent child bricks.
4. **`ALL`**:
   - Unrestricted system-wide access across all governorates, bricks, and users.

### Independent `view_scope` vs. `manage_scope`

Each module has two independently configurable scopes:
- **`view_scope`**: Governs read querysets, lists, detail views, dashboard statistics, and dropdown selectors.
- **`manage_scope`**: Governs mutation operations, creation, edits, deletion, status changes, and approvals.

### Default Canonical Scopes Matrix

| Module | SuperAdmin | Manager | Accountant | Representative |
|---|---|---|---|---|
| `contacts` | ALL / ALL | AREA / AREA | ALL / ALL | BRICK / BRICK |
| `activities` | ALL / ALL | AREA / AREA | OWN / OWN | OWN / OWN |
| `sales` | ALL / ALL | AREA / AREA | ALL / ALL | OWN / OWN |
| `purchases` | ALL / ALL | AREA / AREA | ALL / ALL | OWN / OWN |
| `inventory` | ALL / ALL | AREA / AREA | ALL / ALL | OWN / OWN |
| `treasury` | ALL / ALL | AREA / AREA | ALL / ALL | OWN / OWN |
| `accounts` | ALL / ALL | AREA / OWN | OWN / OWN | OWN / OWN |
| `hr` | ALL / ALL | AREA / AREA | ALL / OWN* | OWN / OWN |
| `accounting` | ALL / ALL | OWN / OWN | ALL / ALL | OWN / OWN |

*Format: `view_scope / manage_scope`. \*Accountant retains `hr` `view_scope='all', manage_scope='own'` while receiving scoped company-wide manage access strictly on financial HR models (`PayrollRun`, `PayrollEntry`, `PayrollDisbursement`, `EmployeeAdvance`, `EndOfServiceSettlement`) when holding `accounting` `manage_scope=='all'` plus the specific HR financial permission; employee administration, documents, attendance, leaves, schedules, meetings, and `RoleSalaryDefault` remain restricted.*

---

## 4. Territorial Hierarchy & Managerial Oversight

```text
Governorate / Main Area (Area.parent IS NULL)
  ├── Brick / Subarea (Area.parent = Governorate)
  │     ├── Representative 1 (Assigned: Brick A)
  │     └── Representative 2 (Assigned: Brick B)
  └── Brick / Subarea (Area.parent = Governorate)
        └── Representative 3 (Assigned: Brick C)
```

### Manager Oversight Rules (`is_manager_eligible_for_user`)

1. **Root Main Area Intersection**:
   - Managerial oversight is calculated by finding the canonical root Main Area (`get_main_area`) of both the manager and the target representative.
   - If the sets of root main areas intersect, the manager is authorized to supervise that representative.
   - *Example*: A manager assigned to Governorate Cairo can manage representatives assigned to Nasr City, Maadi, or Heliopolis.
   - *Cross-Governorate Isolation*: A manager assigned to Giza cannot view or supervise Cairo representatives or records.
2. **Fail Closed**:
   - If a manager or target user has no assigned areas, `is_manager_eligible_for_user` evaluates to `False`.

### Representative Brick Scoping (`get_visit_eligible_contacts_queryset(qs, user)`)

- In visit creation (`/visits/create/`), bulk planning (`/planned-visits/`), and client search API (`customers_search_api`):
  - **SuperAdmin**: Can select active clients across the entire country.
  - **Manager**: Can select clients across their assigned Main Area(s) and all child bricks.
  - **Representative**: Scoped strictly to clients located within their assigned **Brick(s)**. Sibling bricks in the same governorate are rejected.

---

## 5. Server-Side Enforcement Patterns

Every view and AJAX endpoint must enforce authorization using standard patterns:

### 1. View Decorator / Action Permission
```python
@require_permission('activities:visits/create')
def visit_create(request):
    ...
```

### 2. Scoped QuerySets (Lists, Tables, Exports)
```python
queryset = get_scoped_queryset(Visit.objects.all(), request.user, 'visit')
```

### 3. Object-Level Access (Detail, Edit, Status Mutation)
```python
visit = get_object_or_404(get_scoped_queryset(Visit.objects.all(), request.user, 'visit'), pk=pk)
if not can_user_access_object(request.user, visit, 'edit'):
    raise PermissionDenied("غير مصرح لك بتعديل هذه الزيارة")
```

### 4. Fail-Closed Scope Architecture (`ScopeResolutionService`)
- When querying any model that is not explicitly mapped or recognized in `MODEL_MODULE_MAP`, `ScopeResolutionService` fails closed by returning `queryset.none()` for all non-superusers.
- This guarantees zero-trust protection against data leaks for newly introduced models or unmapped tables.

### 5. Assignee Scoping Parity (`get_visible_assignees_queryset`)
- Planned Visits (`/planned-visits/`), Agenda (`/agenda/`), Contacts (`/contacts/`), Visits (`/visits/`), Sales Orders (`/sales/`), Sales Returns (`/sales/returns/`), and Collections (`/sales/collections/`) all resolve selectable users using `get_visible_assignees_queryset(user, module)` (ordered by `('name', 'username')` with `select_related('role')`).
- **SuperAdmin**: Returns all active users in the system.
- **Area Manager**: Returns all active users who share at least one canonical root Main Area (`get_main_area()`) with the manager.
- **Representative**: Returns exclusively `[request.user]`. Representatives cannot see or select peers across any area.

### 6. Two-Layer Scoped User Filters (`master_data/filter_utils.py`)
- Operational list views and Excel exports share centralized helpers: `resolve_scoped_creator_filter` (`المنشئ`) and `resolve_scoped_responsible_filter` (`المسؤول`), plus `scope_customers_for_responsible_users` for dynamic Sales customer dropdowns.
- **Outer Boundary Invariant**: Every query and export applies `ScopeResolutionService.get_scoped_queryset(qs, request.user, model_name, 'view')` first, then intersects with the union of selected users' scopes (`Current User Scope ∩ Union(Selected Users' Scopes)`). Selecting a broader user (e.g., SuperAdmin) can never expand the current user's access, and submitting unauthorized or invalid user IDs fails closed (`qs.none()`).
- **Visits Compatibility**: On `/visits/`, the renamed `المنشئ` multi-select intentionally preserves `?owner=` / `Visit.owner_id__in` filtering, while the new `المسؤول` (`?responsible_user=`) filter applies full `Visit` data-scope intersection.

---

## 6. Operational Permissions Matrix

| Operational Capability | SuperAdmin | Manager | Accountant | Representative |
|---|---|---|---|---|
| User & Role RBAC Management | Yes | Subordinate Reps Only | No | Self Profile Only |
| Audit Log UI | Yes (`settings:auditLogs/view`) | If granted | If granted | No |
| Contact Directory | All Areas | Assigned Main Area | All Areas | Assigned Brick(s) |
| Visit Creation (Unplanned) | Yes | Yes (Auto-approved, Atomic start) | If granted (Auto-approved, Atomic start) | Own (Assigned Brick, Auto-approved, Atomic start) |
| Visit Planning & Bulk Plans | Yes | Subordinates (Auto-approved) | If granted | Own (Assigned Brick, Pending manager approval) |
| Visit & Plan Approval | Yes | Subordinates & Own in Main Area (`activities:visits/approve`) | No | No |
| Visit Deletion (Any Stage) | Yes | If granted (`activities:visits/delete`) | If granted (`activities:visits/delete`) | Own Scoped (If granted `activities:visits/delete`) |
| Visit Questionnaire Answers Edit | Yes | Own Created Only (`activities:visits/edit_answers`) | Own Created Only (`activities:visits/edit_answers`) | Own Created Only (`activities:visits/edit_answers`) |
| GPS Distance Bypass (3 Independent Gates) | Yes (`bypass_gps_start_unplanned`, `bypass_gps_start_planned`, `bypass_gps_end`) | Yes (All 3 seeded; configurable in Role Settings) | No | No (`rep_bypass_gps` custom role has `is_super=False` + medical-rep scope + all 3 GPS bypass permissions) |
| GPS Suspicious / Fake Location Visibility & Filter | Yes (`activities:visits/view_gps_suspicion`) | If granted (`activities:visits/view_gps_suspicion`) | If granted (`activities:visits/view_gps_suspicion`) | No (never exposed to rep without permission) |
| Agreement Creation & Edit | Yes | Subordinates (`activities:agreements/create`, `_edit`) | If granted | Own (Assigned Brick) |
| Agreement Deletion | Yes (`activities:agreements/delete`) | Subordinates | If granted | Own |
| Agreement Completion (`done`) | Yes (`activities:agreements/approve`) | Subordinates & Own in Main Area | No | No |
| Sales Order Creation | Yes | Yes (Immediate stock deduction + customer debit) | If granted | Own Warehouse |
| Sales Order Edit | Yes (`sales:orders/edit`) | Subordinates (All non-cancelled statuses, net-delta editing) | No | Own (All non-cancelled statuses, net-delta editing) |
| Sales Order Deletion | Yes (`sales:orders/delete`) | If granted (Blocked if collections exist) | If granted | No |
| Sales Order Payment Status | Yes (`sales:orders/manage_payment_status`) | If granted (`sales:orders/manage_payment_status`) | If granted (`sales:orders/manage_payment_status`) | No |
| Sales Return Creation | Yes (`sales:returns/create`) | Yes (Immediate restocking + customer credit) | If granted | Own Orders |
| Sales Return Deletion | Yes (`sales:returns/delete`) | If granted | If granted | No |
| Customer Accounts (`/sales/customers/accounts/`) & Export | Yes | Assigned Main Area (`sales:customers/accounting`, `_export`) | All (`sales:customers/accounting`, `_export`) | If granted (Own/Brick scoped via `sales` scope) |
| Customer Transactions (`/sales/customer-transactions/`) & Export | Yes | Assigned Main Area (`sales:customers/transactions`, `_export`) | All (`sales:customers/transactions`, `_export`) | If granted (Own/Brick scoped via `sales` scope) |
| Purchase Order Creation | Yes (`purchases:orders/create`) | Yes (Immediate stock inward + vendor credit) | If granted | No |
| Purchase Order Deletion | Yes (`purchases:orders/delete`) | If granted (Blocked if payments/returns exist) | If granted | No |
| Purchase Order Payment Status | Yes (`purchases:orders/manage_payment_status`) | If granted (`purchases:orders/manage_payment_status`) | If granted (`purchases:orders/manage_payment_status`) | No |
| Purchase Return Creation | Yes (`purchases:returns/create`) | Yes (Immediate stock deduction + vendor debit) | If granted | No |
| Purchase Return Deletion | Yes (`purchases:returns/delete`) | If granted | If granted | No |
| Vendor Payment Creation (`/treasury/payments/create/`, `/vendor-payments/create/`) | Yes (`treasury:payments/create`) | If granted (Scoped) | Yes (`treasury:payments/create`) | No |
| Exceed Vault Balance on Vendor Payment (`treasury:payments/allow_vault_balance_exceeding`) | Explicit Role Settings only (no SuperAdmin bypass; initially enabled) | Disabled by default (configurable in Role Settings) | Initially enabled (configurable in Role Settings) | Disabled by default (configurable in Role Settings) |
| Warehouse Creation & Editing | Yes (`inventory:warehouses/manage`) | If granted (Assigned Main Area / Subareas) | No | No |
| Warehouse Deletion | Yes (`inventory:warehouses/delete`) | If granted (Blocked if stock > 0, memos, or orders exist) | No | No |
| Vault Creation & Editing | Yes (`treasury:vaults/manage`) | If granted (Assigned Main Area / Subareas) | If granted (`treasury:vaults/manage`) | No |
| Vault Deletion | Yes (`treasury:vaults/delete`) | If granted (Blocked if balance != 0, transactions, or payments exist) | No | No |
| User Profile Linked Assets Assignment | Yes (`users:users/edit`) | Subordinate Reps (Scoped warehouses & vaults) | No | No |
| Inventory Stock In / Out (Memos) | Yes | If granted (`inventory:memos/manage`) | Yes (`inventory:memos/manage` + `inventory` scope) | Own Custody Warehouse (`inventory:memos/manage`) |
| Transfer Request | Yes | Yes (`inventory:transfers/create`) | Yes (`inventory:transfers/create` or `approve`) | Own Custody Warehouse (`inventory:transfers/create`) |
| Transfer Approval & Execution | Yes | No | Yes (`inventory:transfers/approve`, `execute` — no hardcoded bypass) | No |
| Vault Deposits & Withdrawals | Yes | Subordinates + Perm | Yes | Own Vault |
| Performance Overview | Yes | Assigned Main Area (`performance:overview/view`) | If granted | Own Performance (`performance:overview/view`) |
| Performance Overview Export (Selective Multi-Sheet) | Yes (`performance:overview/export`) | Assigned Main Area (`performance:overview/export`) | If granted | If granted (Own Scoped) |
| Account-Type Report Groups Settings (`/settings/report-groups/`) | Yes (`settings:reportGroups/manage`) | If granted | If granted | No |
| Contact Classifications Settings — Specialties & Account Types (`/settings/contact-classifications/`) | Yes (`settings:contactClassifications/manage`, seeded to `superadmin` only) | If granted | If granted | No |
| Reports Hub & Composable Reports (`/reports/`) | Yes (`reports:hub/view`, `reports:hub/export`) | Assigned Main Area (Financial sections independently gated) | All Authorized Sections | Own Scoped (Financial sections strictly restricted) |
| Cloudflare R2 Storage Settings (`/settings/storage/`) | Yes (`settings:storage/manage`, SuperAdmin-gated) | No | No | No |
| Transaction Attachments Upload / View / Delete | Yes | Scoped (`can_user_access_object`) | Scoped | Own / Scoped |
| Order / Return PDF Export | Yes | Scoped (`sales:orders/pdf`, `sales:returns/pdf`, `purchases:orders/pdf`, `purchases:returns/pdf`) | Scoped | Own / Scoped |
| Customer & Vendor Account Statement PDF | Yes | Scoped (`sales:statements/pdf`, `purchases:statements/pdf`; corporate suppliers via `can_user_access_supplier`) | Scoped | Own / Scoped (includes all account ledger entries for authorized customers) |

### Phase 2.1 Security & RBAC Hardening Rules
- **Single Authority (`Role Settings`)**: `erp_tags` (`has_permission`, `can_access_module`) delegates directly to `accounts.permissions.has_perm_or_admin` / `can_user_access_module`; warehouse stock memos and transfers enforce `inventory:memos/manage` and `inventory:transfers/*` strictly (no `CompanyProfile.roles_can_*` override or hardcoded `is_accountant` bypass); GPS bypass enforces the 3 independent stage-specific permissions (`activities:visits/bypass_gps_start_unplanned`, `activities:visits/bypass_gps_start_planned`, `activities:visits/bypass_gps_end`) strictly via `LocationSettings.can_user_bypass_gps` and `verify_visit_location`.
- **POST-Only State Mutations**: All state-changing endpoints (`user_toggle_status`, `role_duplicate`, `role_delete`, `area_delete`, `expense_delete`, `ticket_delete`, `request_type_delete`, `agreement_delete`, `plan_action`, `visit_action`, `visit_template_delete`, `visit_template_toggle_status`, `template_question_delete`, `agenda_todo_add/toggle/delete`, `contact_toggle_todo`, `sales_order_action`, `purchase_order_action`) enforce `@require_POST` with CSRF protection.
- **Stock Memo Integrity**: `inventory_memo_create` enforces `@require_permission('inventory:memos/manage')` (matching `inventory_memo_detail`), runs pre-commit `validate_attachments_from_request(request)` before acquiring row-level `select_for_update()` locks inside `@transaction.atomic`, persists attachments post-commit via `store_attachments_from_request_safe`, and enforces session-backed `idempotency_token` deduplication to prevent duplicate stock mutations.

### Performance & Dashboard DataScope Guarantees
- **Filter Hardening (`resolve_performance_filters`)**: Submitted `rep`, `area`, `brick`, and `contact` query parameters on `/performance/*`, `/performance/overview/accounts-api/`, `/performance/overview/contacts-search/`, and `/performance/overview/export/` are strictly intersected against `ScopeResolutionService`-resolved querysets. Out-of-scope IDs cannot leak records or trigger errors; for `OWN`-scoped users, `rep` is pinned to the requesting user.
- **Dashboard Multi-Module Union (`/home/`)**: Geographic filter dropdowns (`areas`, `bricks`) combine authorized scopes across all active modules the user can view (`sales`, `activities`, `contacts`, `purchases`, `inventory`, `treasury`) instead of falling back to a single module. Team rep selector, cross-rep charts, and Leads KPI card are gated by resolved `ScopeResolutionService` scopes and permissions — never hardcoded role names.


---

## Redesigned Reporting & Performance Permissions (Current Authoritative State)

- **Performance Module (2 permissions)**:
  - `performance:overview/view` — View Performance Overview & AJAX drill-down APIs.
  - `performance:overview/export` — Export Performance Overview (Excel & PDF, including grouped Coverage List).
- **Reports Module (2 permissions)**:
  - `reports:hub/view` — Access `/reports/` Hub and run active reports within DataScope.
  - `reports:hub/export` — Export active reports to PDF and Excel.
- **Settings Module (Reports Configuration)**:
  - `settings:reports/manage` — Manage global `ReportDefinition`s under `/settings/reports/`.
  - `settings:reportGroups/manage` — Manage `AccountTypeReportGroup`s under `/settings/report-groups/`.
- **Section-Level Defense-in-Depth**: Holding `reports:hub/view` or `reports:hub/export` NEVER grants access to financial data. Financial sections (`sales_and_returns`, `collections_summary`, `account_balance`, `credit_info`) independently enforce `sales:orders/list`, `sales:collections/list`, and `sales:customers/accounting` on HTML, PDF, and Excel; unauthorized sections render as `restricted` (HTML/PDF) and are omitted from Excel. Disabled reports (`is_active=False`) return HTTP 404 on direct URLs.

---

## Permission Registry Audit & Lifecycle Controls

- **Authoritative Catalog (`accounts/permission_registry.py`)**: All permission codenames and alias normalizations (`normalize_permission_codename`) live in a single authoritative catalog (**272 synchronized permissions** across all **14** catalog modules, including HR & Accounting seeded via `accounts.0023`–`0028`, Collection Statement PDFs via `accounts.0029`, Posted Payroll Editing via `accounts.0030`, and Agreement PDFs via `accounts.0031`). Misleading/unused codenames (`system:rbac/manage`, `settings:rbac/view`, `settings:rbac/export`, `notifications:rules/manage`, `notifications:devices/manage`, `settings:contactsUdf/manage`, `treasury:reports/view`) have been pruned via migration `accounts.0020_audit_permissions_and_seed_notifications`, and `contacts:contacts/delete_address` (`حذف عناوين جهات الاتصال`, standard permission seeded strictly to `superadmin`, with main-address deletion blocked across all app and Django Admin paths) was added via additive migration `accounts.0021_add_contact_delete_address_permission`.
- **Role Settings (`/auth/roles/*`)**: Remains strictly SuperAdmin-gated.
- **Notifications View Gating (`notifications:notifications/view`)**: Seeded to all 5 canonical roles (`superadmin`, `manager`, `accountant`, `rep`, `medical_rep`) and enforced on `/notifications/`, `/notifications/<id>/open/`, all `/api/v1/notifications/*` JSON endpoints, header bell UI, and `NotificationService.resolve_recipients()`.
- **SuperAdmin-Seeded Financial & Warehouse Memo Lifecycle Permissions**:
  - `sales:collections/edit` — تعديل سند تحصيل عميل (`financial`)
  - `sales:collections/delete` — حذف سند تحصيل عميل وعكس أثره (`delete`, performs audited financial reversal without physical deletion)
  - `inventory:memos/edit` — تعديل إذن مخزني يدوي (`workflow`, manual standalone memos only)
  - `inventory:memos/reverse` — عكس وإلغاء إذن مخزني يدوي (`workflow`, manual standalone memos only)
  - `inventory:memos/delete` — حذف إذن مخزني يدوي وعكس أثره (`delete`, manual standalone memos only)
- **Additional Scope Models**: `ScopeResolutionService` explicitly handles `contactaddress`, `contactactivity`, `stocklot`, `productlot`, `vendoraccount`, `vendorpayment`, and `vendortransaction` (preserving corporate supplier visibility where `area.is_company_area=True` across `BRICK` and `AREA` scopes while keeping `OWN` scope strictly `created_by=user`). Legacy `RoleTag` `customers:customers/bypassLocation` bypass has been removed in favor of the 3 stage-specific GPS bypass permissions.


## Authorization & Data-Scope Updates (Manage Scope, Contact Links, Financial Split & Admin Protection)

- **Write-Path `manage` Scope in `ScopeResolutionService.get_scoped_choices`**:
  - `ScopeResolutionService.get_scoped_choices(user, target_choice_type, context_module=None, scope_type='view')` now accepts explicit `scope_type='manage'` for mutation/write validation (preserving `'view'` default for read filters) and fails closed on invalid `scope_type` or inactive/unauthenticated users.
  - `_resolve_and_validate_address_location(..., scope_type='manage')`, `contact_create`, `contact_edit`, `get_subareas?mode=manage`, and `contacts_search_areas_api`/`contacts_search_bricks_api?mode=manage` enforce `manage` scope.
- **Contacts Search APIs**: `contacts_search_areas_api` and `contacts_search_bricks_api` accept `contacts:contacts/edit` in addition to `list`/`view`/`create`.
- **Visit Detail Customer Navigation**: `visit_detail` computes `can_view_contact = has_perm_or_admin(user, 'contacts:contacts/view') and can_user_access_object(user, visit.contact, 'view')`. Unauthorized or out-of-scope users see plain text (never a link).
- **Reports Financial Permission Split & Fail-Closed Filters**:
  - Performance Overview and financial per-rep breakdowns gate orders (`sales:orders/list` or `sales:orders/view`) and collections (`sales:collections/list`) independently.
- **Representative Eligibility (`Role.is_rep=True`) & Brick-Based Contact Responsibility (`contacts/responsibility_service.py`)**:
  - Active users holding an active `Role` with `is_rep=True` are the single authoritative source of truth for the `مسؤول` column (Reports, Performance Overview, `/contacts/`, `/contacts/export/`) and decoupled `المسؤول` (`responsible_user`) filters (`master_data/filter_utils.py::get_visible_responsible_user_filter_data` across Contacts, Visits, Sales Orders/Returns/Collections, Customer Accounts, Customer Transactions, and `/sales/api/search/customers/`).
  - Never hardcode role names (`rep`, `medical_rep`, `rep_bypass_gps`). Creator (`المنشئ`/`created_by`), Visit Owner (`owner`), Planned Visit/Agenda `assignee`, Reports/Performance `rep` selector, Warehouse/Vault/Expense custodians, Finance Dashboard `responsible_user`, HR employees, and Audit actors remain completely decoupled and unrestricted by `Role.is_rep`.
  - Contact responsibility resolves from `Contact.brick` (falling back ONLY to `ContactAddress(is_main=True).brick` when `Contact.brick` is empty; never unioning secondary addresses) and enforces viewer DataScope so `OWN`/`BRICK`-scoped representatives never see peer representatives.
  - `_handle_credit_info` requires an explicit scoped `contact_id` (never falls back to an arbitrary first customer).
  - Mixed authorized + unauthorized filter IDs (`area`, `brick`, `export_groups`, `rep`) set `unauthorized_filter=True` and fail closed.
- **Django Admin Order/Return Protection**: `SalesOrderAdmin`, `PurchaseOrderAdmin`, `SalesReturnOrderAdmin`, and `PurchaseReturnOrderAdmin` enforce read-only financial/stock fields and read-only item inlines (`has_add_permission=False`) so Admin cannot bypass domain services. `PurchaseOrderAdmin.mark_as_hold` writes `SecurityAuditLog`.
- **Collection Delete-Only & Vendor Payment Editing Permissions (`accounts.0022`)**:
  - Removed obsolete `sales:collections/reverse` from the active permission registry; collection removal is governed solely by `sales:collections/delete` (`superadmin`-seeded, configurable in Role Settings → Sales).
  - Added `treasury:payments/edit` (`تعديل سند صرف مورد`, `superadmin`-seeded, configurable in Role Settings → Treasury) enforced on `vendor_payment_edit`, `purchases_orders_search_api`, `purchases_vaults_search_api`, and `treasury_vendor_balance_api`.
  - `VaultAdmin` locks `current_balance` as `readonly_fields` so Django Admin cannot bypass `VaultTransaction`; `VendorPaymentAdmin` remains `ImmutableAdminMixin`.
- **Phase 2 v6.4 Finance & HR Hardening**:
  - `accounting_statements_export` (`/finance/statements/export/`) enforces BOTH `accounting:reports/view` AND `accounting:reports/export` before issuing an allowlisted HTTP 302 redirect to `/finance/dashboard/export/`.
  - `/finance/api/areas/` (`accounting_search_areas_api`) and `/finance/api/bricks/` (`accounting_search_bricks_api`) are gated by `['accounting:dashboard/view', 'accounting:expenses/list', 'accounting:reports/view']` and return union-scoped geographic choices across the user's authorized financial modules (so accountants without `contacts:contacts/list` can filter Finance views without cross-area leaks).
  - `FinancialDashboardService` scopes `cash_in_advance_repayments` (`VaultTransaction(reference_type='employee_advance_repayment')`) through scoped `EmployeeAdvance` records (`employeeadvance` view scope + `area_ids`/`brick_ids`), preventing cross-area leakage via shared central vaults.
  - Audited HR history editing endpoints (`POST /hr/employees/<pk>/status-history/<hist_id>/edit/` and `POST /hr/employees/<pk>/branch-history/<hist_id>/edit/`) reuse existing `hr:employees/change_status` and `hr:employees/change_branch` (zero duplicate permissions), enforce `manage` DataScope on `Employee`, verify `employee=emp` ownership to block cross-employee IDOR, and keep `EmployeeStatusHistoryAdmin` / `EmployeeBranchHistoryAdmin` read-only (`ImmutableAdminMixin`).
- **HR & Accounting Scope Hardening & User–Employee Profile Integration**:
  - `RoleSalaryDefault` and HR configuration permission guards in `ScopeResolutionService.get_scoped_queryset` execute **before** `scope == 'all'` short-circuiting so read-only/accountant roles with `hr` `view_scope='all'` cannot view salary defaults without explicit permission.
  - `accounts/views.py::user_detail` surfaces an optional `hr.Employee` summary card (non-sensitive fields only: name, code, job title, department, status) and a link to `hr_employee_detail` strictly when the viewer holds `hr:employees/view` (or `hr:employees/list`) AND passes `can_user_access_object(viewer, employee, 'view')`. Unauthorized or out-of-scope viewers receive a neutral locked state with zero sensitive-field disclosure; unlinked active users expose a create/link CTA (`hr_employee_create?user=<pk>`) strictly to holders of `hr:employees/create`.
  - All HR exports (`employees_export`, `attendance_export`, `leaves_export`, `payroll_export`, `advances_export`, `adjustments_export`, `targets_export`, `meetings_export`) and Accounting `expenses_export` emit `REPORT_EXPORTED` entries in `SecurityAuditLog`.
  - `PayrollService.generate_payroll_run` requires `hr` `manage_scope == 'all'` (or Accountant financial-HR `all` manage scope) to prevent area-scoped managers from generating company-wide payroll runs.
- **HR Lifecycle, Payroll Entry/Disbursement DataScope & Default Branch Permissions (Zero New Permissions)**:
  - **Direct Entry & Disbursement Scope**: `payroll_entry_update`, `payroll_entry_remove`, `payroll_disburse_entry`, and `payroll_disbursement_reverse` — plus `PayrollService` (`approve_payroll_run`, `disburse_entry`, `reverse_disbursement`, `reverse_payroll_run`, `delete_draft_run`, `update_draft_run_notes`, `remove_draft_entry`) — enforce direct `manage` DataScope on both `PayrollRun` and the target `PayrollEntry`/`PayrollDisbursement`, closing cross-area IDOR vectors.
  - **Advances Permissions Alignment**: Sidebar Advances link uses `hr:advances/list` (aligned with `advances_list`, removing the dead `hr:self_service/view` link). `advances_list` gates `can_disburse` strictly on `hr:advances/disburse`. Reversing an eligible disbursed advance (`POST /hr/advances/<pk>/reverse/`) requires **both** `hr:advances/disburse` AND `hr:payroll/reverse` plus `employeeadvance` `manage` DataScope (no new permission).
  - **Employee Documents & Schedules**: `employee_document_edit` and `employee_document_archive` enforce `hr:documents/manage`, `employee` `manage` DataScope (both view and service layer), and `employee=emp` ownership checks. `employee_schedule_history_delete` enforces `hr:employees/edit` + `employee` `manage` DataScope + `employee=emp`. Conditional unused-employee hard delete is governed by `hr:employees/delete` (`accounts.0025`, seeded to `superadmin` only).
  - **Visit-Start Contact Address Creation (`contacts:contacts/add_address`)**: Seeded to `superadmin`, `manager`, `rep`, `medical_rep`, and roles holding `contacts:contacts/edit` (`accounts.0026`). Allows adding a `ContactAddress` (with geolocation via shared `contact_add_address_modal.html`) during planned/unplanned visit start without granting full contact/credit-limit edit (`contacts:contacts/edit`), while strictly enforcing `contacts` `manage` DataScope and AGENTS.md Rule 16 (no silent GPS auto-save).
  - **Default Branch Location (`settings:branding/edit`)**: Selecting `CompanyProfile.default_branch` and editing its address, coordinates, and GPS tolerance on Branding Settings reuses the existing `settings:branding/edit` permission (SuperAdmin-seeded by default) with dual `SETTINGS_UPDATED` + `BRANCH_UPDATED` audit trails.
  - **Django Admin Service-Layer Enforcement**: `PayrollRunAdmin` routes draft deletion through `PayrollService.delete_draft_run` (blocking approved/paid); `EmployeeDocumentAdmin` archives via `EmployeeService.archive_document`; `EmployeeAdjustmentAdmin` locks fields when `status != 'pending'`; `EmployeeIncentiveAwardAdmin` cancels via `TargetIncentiveService.cancel_award`; `CompanyBranchAdmin` blocks deactivating or deleting the active `CompanyProfile.default_branch`.


---

## HR Payroll Deletion, Posted Payroll Editing, Advances Full Lifecycle, Vacation Overrides, Collection PDFs & Multi-Select DataScope (`accounts.0030` — 271 Permissions across 14 Modules)

| Permission Codename | Arabic Label | Default Seeding (`accounts.0028`–`0030`) | Enforcement & DataScope |
|---|---|---|---|
| `hr:payroll/edit_posted` | تعديل قسائم الرواتب المعتمدة والمصروفة | **SuperAdmin only** (`accounts.0030`, additive & idempotent; configurable in Role Settings) | `PayrollService.update_posted_payroll_entry` + `payroll_entry_update`; enforces `manage` DataScope on both `PayrollRun` & `PayrollEntry` (integrated into Accountant financial-HR `manage` scope when granted), mandatory Arabic reason, strict overpayment safeguard, and explicit `treasury:payments/allow_vault_balance_exceeding` on custody vault overdraft. |
| `sales:collections/pdf` | إصدار وطباعة بيان / سند التحصيل PDF | `superadmin` + active roles holding `sales:orders/pdf` or `sales:collections/export` (`accounts.0029`, additive & idempotent) | `collection_pdf` (`/sales/collections/<pk>/pdf/`) & `collections_list_pdf` (`/sales/collections/pdf/`); enforces `collection` view DataScope, object-level `can_user_access_object` on both `Collection` and linked `SalesOrder`, fail-closed `_apply_collections_list_filters`, opt-in customer balance gated on `sales:customers/accounting` + `CustomerAccount` view scope, filename-only attachments, and `PDF_GENERATED` audit logging. |
| `hr:payroll/delete` | حذف كشف مرتبات | **SuperAdmin only** (configurable in Role Settings) | `PayrollService.delete_payroll_run` + `payroll_run_delete` + `PayrollRunAdmin`; enforces `manage` DataScope, open `FiscalPeriod`, and mandatory Arabic reason on non-draft runs. |
| `hr:advances/edit` | تعديل السلف والقروض | **SuperAdmin only** (configurable in Role Settings) | `EmployeeAdvanceService.update_advance` + `advance_edit`; enforces `manage` DataScope and vault authorization on old/new vaults. |
| `hr:advances/delete` | حذف السلف والقروض | **SuperAdmin only** (configurable in Role Settings) | `EmployeeAdvanceService.delete_advance` + `advance_delete` + `EmployeeAdvanceAdmin`; enforces `manage` DataScope and vault authorization across all affected vaults. |
| `hr:leaves/override_rules` | تجاوز قيود الإجازات | **SuperAdmin only** (configurable in Role Settings) | `LeaveService` + `leave_request_create`/`edit`/`action`; permits overriding **soft** per-type/global vacation rules only with mandatory reason + `LEAVE_RULE_OVERRIDDEN` audit log. Never bypasses hard financial/finalized-payroll/overlap/cross-year guards. |

- **Unified Treasury Vault Transaction Authorization (`treasury/transaction_orchestrator.py`, `accounts/scope_service.py`)**:
  - `ScopeResolutionService.can_user_access_object` supports dedicated `'reverse'` and `'edit_tx'` actions on `vault` (fixing the defect where `vault_transaction_reverse` required unrelated `'withdraw'` permission).
  - Holding `treasury:transactions/reverse` alone NEVER authorizes reversing linked Sales (`sales:collections/delete`), Accounting (`accounting:expenses/reverse`, `accounting:journals/reverse`), Vendor Payment (`treasury:payments/reverse`), or HR (`hr:payroll/reverse`, `hr:advances/disburse`) operations; every delegated action enforces the owning domain's permission and object-level `manage` DataScope. Paired transfer reversal/editing requires `manage` scope on **both** source and destination vaults (`treasury:vaults/transfer` + `treasury:transactions/reverse` or `treasury:transactions/edit`).
  - Zero-balance settlement reversal continues enforcing `has_explicit_role_permission(user, 'treasury:vaults/settle')` with no SuperAdmin auto-bypass.

- **Previous Visit Information API (`GET /visits/api/previous-visit/`)**: Reuses existing visit permissions (`activities:visits/create|view|list`, `activities:planned/list` — no new permission). Enforces **two independent layers**: (1) contact access (`can_user_access_contact_for_visit` or `can_user_access_object(contact, 'view')`) returning non-disclosing `{'has_previous': False, 'visit': None}` on unauthorized/missing contacts, and (2) `ScopeResolutionService.get_scoped_queryset(..., 'visit', 'view')` so OWN-scoped reps never see peer reps' visits and AREA-scoped managers never see outside governorates. `detail_url` is returned only when the caller also passes `activities:visits/view` + `can_user_access_object(prev, 'view')`.

- **Explicit-Role-Only Permissions Preserved**: `treasury:payments/allow_vault_balance_exceeding` and `treasury:vaults/settle` remain in `EXPLICIT_ROLE_ONLY_PERMISSIONS` with **zero** SuperAdmin/superuser auto-bypass.
- **Multi-Select Fail-Closed DataScope**: Every multi-select filter across all apps intersects submitted IDs against `ScopeResolutionService.get_scoped_choices(...)` or `get_scoped_queryset(...)`. Unauthorized ID combinations fail closed (`qs.none()` or HTTP 403 on explicit assignee views) and never expose cross-area records.
- **Accounts Geographic Autocomplete (`accounts_search_areas_api`, `accounts_search_bricks_api`)**: Authorized strictly by `users:users/list` (decoupled from `contacts:contacts/list`) and scoped to the caller's `accounts` DataScope.

---

## Payroll/Payslip PDFs, Agreement PDF & Multi-Client Agreement DataScope (`accounts.0031` — 272 Permissions across 14 Modules)

- **Payroll & Payslip PDF Permissions (Reused — Zero New HR Permissions, Decision Q1-B)**:
  - **Payroll Run PDF (`GET /hr/payroll/<pk>/pdf/`)**: Requires `hr:payroll/export` + `payrollrun` view DataScope. Entries and financial totals are strictly filtered via `ScopeResolutionService.get_scoped_queryset(..., 'payrollentry', 'view')`.
  - **Individual Payslip PDF (`GET /hr/payroll/entry/<entry_id>/payslip/pdf/`)**: Dual authorization matching `payroll_entry_payslip`: (1) Employee self-service (`hr:self_service/view`) strictly for own `approved`/`partially_paid`/`paid` entries (403 on draft/submitted/reversed or other employees' entries), OR (2) HR/Finance (`hr:payroll/view`) + object-level `can_user_access_object(user, entry, 'view')`.
- **Agreement PDF Permission (`activities:agreements/pdf`, `accounts.0031`)**:
  - Label: `إصدار وطباعة الاتفاقية PDF` (`export`). Additive, idempotent seeding grants it to `superadmin` and active roles already holding `activities:agreements/export` or `activities:agreements/view` without overwriting production role configurations.
  - Enforced on `GET /activities/agreements/<pk>/pdf/` alongside object-level `can_user_access_object(user, agreement, 'view')`.
- **Agreement Settings (`/settings/agreements/`)**: Reuses `settings:agreements/manage` across all 3 tabs (`types`, `positions`, `fields`) with `SETTINGS_UPDATED` audit logging.
- **Multi-Client Agreement DataScope & Q6 Privacy Safeguard**:
  - `ScopeResolutionService` (`agreement` `brick` and `area` scopes) checks `Q(customer__...) | Q(related_contacts__...)` with `.distinct()` so an authorized user sees any agreement where they have access to its creator OR at least one linked client.
  - Contact selection during create/edit (`AgreementService.get_eligible_contacts_qs` & `customers_search_api?is_customer=1`, which also accepts `activities:agreements/edit`) remains strictly restricted to the acting user's permitted DataScope. HTTP 400 form reconstruction scopes POSTed IDs to prevent IDOR contact enumeration, and `/agreements/?customer=` fails closed on unauthorized contact IDs.
  - On Agreement Detail, Finance Dashboard Unified Stream, and Agreement PDF, `AgreementService.build_privacy_safe_contacts` preserves the full official list of contracted clients while redacting phone/mobile, address, area, and brick for out-of-scope co-clients (exposing only legal-party name and code) and gating contact detail hyperlinks on `contacts:contacts/view`.
- **Reusable Catalog Product Search API (`GET /catalog/api/search/`)**: Requires any of `catalog:products/list`, `catalog:products/view`, `activities:agreements/create`, `activities:agreements/edit`, `activities:agreements/list`, `sales:orders/create`, `purchases:orders/create`, or `inventory:memos/manage`; returns only active products and excludes `default_purchase_cost`.

# HTTP API & JSON Endpoints Reference

All API endpoints require an authenticated session (`@login_required`), pass through `ModuleEntitlementMiddleware` (returning JSON `404` when the owning module is disabled), enforce `@require_permission(...)` (HTTP `403`), and filter data strictly through `ScopeResolutionService` (4-tier DataScope).

---

## 1. Notifications & Push API (`/api/v1/notifications/`)

| Method | Path | Module | Permission | Purpose |
|---|---|---|---|---|
| `GET` | `/api/v1/notifications/` | `core` | `notifications:notifications/view` | Paginated in-app notifications inbox |
| `GET` | `/api/v1/notifications/unread-count/` | `core` | `notifications:notifications/view` | Unread badge counter |
| `POST` | `/api/v1/notifications/<id>/read/` | `core` | `notifications:notifications/view` | Mark single notification read |
| `POST` | `/api/v1/notifications/read-all/` | `core` | `notifications:notifications/view` | Mark all unread notifications read |
| `POST` | `/api/v1/notifications/devices/register/` | `push_notifications` | `notifications:notifications/view` | Register Capacitor/Web FCM push token |
| `POST` | `/api/v1/notifications/devices/unregister/` | `push_notifications` | `notifications:notifications/view` | Deactivate FCM token on logout |
| `POST` | `/api/v1/notifications/push/test/` | `push_notifications` | `notifications:push/test` | Send test push to caller's registered devices |

---

## 2. Core Master Data, Geocoding & Attachments (`master_data`)

| Method | Path | Module | Permission | Purpose |
|---|---|---|---|---|
| `GET` | `/api/v1/geofence/settings` | `core` | Authenticated | Active geofence tolerance & GPS verification flags |
| `GET` | `/api/geocoding/search/` | `core` | Authenticated | Country-scoped Nominatim address search proxy (`CompanyProfile.country_code`) |
| `GET` | `/api/geocoding/reverse/` | `core` | Authenticated | Reverse geocoding proxy |
| `GET` | `/api/list-suggestions/` | `core` | Authenticated | Scoped smart-search suggestions across list modules |
| `GET` | `/api/dashboard/search-areas/` | `core` | Authenticated | Union-scoped Governorate autocomplete for Home Dashboard |
| `GET` | `/api/dashboard/search-bricks/` | `core` | Authenticated | Union-scoped Brick autocomplete for Home Dashboard |
| `POST` | `/attachments/<model_key>/<object_id>/upload/` | `core` | Model manage perm | Upload protected `ERPAttachment` (`local_protected` or R2) |
| `GET` | `/attachments/<model_key>/<object_id>/list/` | `core` | Model view perm | List attachments for an authorized record |
| `GET` | `/attachments/<attachment_id>/view/` | `core` | Model view perm | Stream attachment inline (authenticated & scope-checked) |
| `GET` | `/attachments/<attachment_id>/download/` | `core` | Model view perm | Download attachment with safe `Content-Disposition` |
| `POST` | `/attachments/<attachment_id>/delete/` | `core` | Model manage perm | Delete attachment and enqueue storage cleanup |
| `GET` | `/settings/backups/` (alias `/home/settings/backups/`) | `core` | `settings:backups/view` | Database backup console, run history (`BackupRunLog`), and local backup file listing |
| `POST` | `/settings/backups/create/` | `core` | `settings:backups/create` | Trigger synchronous logged database backup (`run_logged_backup`) |
| `GET` | `/settings/backups/download/<filename>/` | `core` | `settings:backups/download` (explicit-role-only) | Path-safe authenticated download of a backup artifact from `DB_BACKUP_DIR` |

---

## 3. Contacts & Field Activities (`contacts`, `activities`)

| Method | Path | Module | Permission | Purpose |
|---|---|---|---|---|
| `GET` | `/contacts/api/search/` | `contacts` | `contacts:contacts/list` / `activities:visits/create` | Scoped contact autocomplete (`?customers_only=1` enforces `status='customer'`) |
| `GET` | `/contacts/api/areas/` | `contacts` | `contacts:contacts/list` | Scoped governorates autocomplete |
| `GET` | `/contacts/api/bricks/` | `contacts` | `contacts:contacts/list` | Scoped bricks autocomplete |
| `POST` | `/contacts/<pk>/toggle-gold/` | `contacts` | `contacts:contacts/manage_gold` | Toggle `Contact.is_gold` within manage scope |
| `GET` | `/visits/api/templates/` | `activities` | `activities:visits/create` | Eligible visit templates + effective GPS tolerance for a contact |
| `GET` | `/visits/api/check-duplicate/` | `activities` | `activities:visits/create` | Check recent finished visit duplicates within configured window |
| `POST` | `/planned-visits/bulk-add/` | `activities` | `activities:planned/create` | Atomically add multi-client planned visits with per-type templates |

---

## 4. Commercial, Inventory & Treasury (`sales`, `purchases`, `inventory`, `treasury`)

| Method | Path | Module | Permission | Purpose |
|---|---|---|---|---|
| `GET` | `/sales/api/customers/search/` | `sales` | `sales:orders/create` / `sales:orders/list` | Customer-only (`status='customer'`) autocomplete |
| `GET` | `/sales/api/search/orders/` | `sales` | `sales:orders/list` / `sales:collections/create` | Scoped sales order search (`?unpaid_only=1` filters authoritative `_annotated_remaining > 0` and surfaces remaining balance first) |
| `GET` | `/sales/api/customer-balance/<pk>/` | `sales` | `sales:customers/accounting` / `sales:orders/create` | Live `CustomerAccount` balance, credit limit & open orders |
| `GET` | `/inventory/api/warehouse-stock/` | `inventory` | `inventory:stocks/view` / `sales:orders/create` | Order-aware warehouse stock availability (`?edit_sales_order_id=...`) |
| `GET` | `/treasury/api/vendors/<pk>/balance/` | `treasury` | `treasury:vendors/accounting` / `treasury:payments/create` | Live `VendorAccount` balance & unpaid purchase orders |
| `POST` | `/treasury/vaults/<pk>/settle/` | `treasury` | `treasury:vaults/settle` (explicit-role-only) | Zero non-zero vault balance via audited `settlement` transaction |

---

## 5. Accounting & HR (`accounting`, `hr`)

| Method | Path | Module | Permission | Purpose |
|---|---|---|---|---|
| `GET` | `/finance/api/areas/` | `accounting` | `accounting:dashboard/view` / `accounting:expenses/list` / `accounting:reports/view` | Union-scoped governorate autocomplete for Finance Dashboard & Expenses |
| `GET` | `/finance/api/bricks/` | `accounting` | `accounting:dashboard/view` / `accounting:expenses/list` / `accounting:reports/view` | Union-scoped brick autocomplete |
| `GET` | `/finance/api/customers/search/` | `accounting` | `accounting:expenses/create` / `accounting:expenses/list` | Scoped customer autocomplete for expense vouchers |
| `GET` | `/finance/statements/` & `/finance/statements/export/` | `accounting` | `accounting:reports/view` (`accounting:cashflow/view` for `tab=cash_flow`) + `accounting:reports/export` | 6 GL Financial Statements (HTML / PDF / Excel) |
| `GET` / `POST` | `/finance/accounts/*`, `/finance/journals/*`, `/finance/periods/*` | `accounting` | `accounting:accounts/*`, `accounting:journals/*`, `accounting:periods/*` | COA CRUD, Manual Journal Entries, Fiscal Periods & Year-End Closing |
| `GET` | `/hr/api/leaves/preview/` | `hr` | `hr:leaves/create` | Leave days & remaining balance preview |
| `GET` | `/hr/attendance/gps-preview/` | `hr` | `hr:attendance/checkin` | Live distance check against assigned branch geofence |
| `GET` | `/hr/meetings/<pk>/gps-preview/` | `hr` | `hr:meetings/checkin` | Live distance check against meeting geofence |
| `GET` | `/hr/company-lists/items/<pk>/revisions/` | `hr` | `hr:company_lists/view` | Policy revision history JSON |

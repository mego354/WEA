# System Architecture

## 1. Architectural Pattern: Configurable Modular Monolith

This platform is engineered as a **single-company, independently deployed Django 4.2 modular monolith** designed for one-time commercial licensing (either vendor-hosted or customer-deployed). Every installation owns:

- An isolated relational database (**MySQL 8.0+ or MariaDB 10.6+** in production; in-memory SQLite for fast isolated test runs)
- An isolated media store (`local_protected` filesystem served through authenticated Django views, or S3-compatible Cloudflare R2)
- Independent white-label identity (`master_data.CompanyProfile`: name, logo, currency code/symbol, hex brand theme color, export prefix, country/phone defaults, optional login domain suffix)
- Server-side **Module Entitlements** (`master_data.ModuleEntitlement`, optionally locked by `.env` `ENABLED_MODULES` or an offline Ed25519-signed license manifest)
- Data-driven **Industry Presets** (`general_trading`, `fmcg_distribution`, `pharma_medical`, `services_b2b`)

---

## 2. Application Inventory (13 Domain Apps)

| App | Module Key | Core Responsibilities |
|---|---|---|
| `accounts` | `core` | Custom `User`, `Role`, 276 registered permissions, `RoleModuleScope` (4-tier DataScope), `ScopeResolutionService`, `SecurityAuditLog`, session revocation |
| `master_data` | `core` | `CompanyProfile`, `ModuleEntitlement`, `DocumentSequence`, `Area` (Governorate -> Brick), `ERPAttachment`, `AccountTypeReportGroup`, classifications, global Excel import engine, PDF/Excel builders, `bootstrap_company`, `db_deploy_check` |
| `notifications` | `core` / `push_notifications` | Event registry (117 events across 12 modules), Role Settings rules, 4-layer DataScope dispatch, in-app inbox & `/api/v1/notifications/`, optional FCM HTTP v1 push |
| `contacts` | `contacts` | Customers/suppliers, canonical statuses (`customer`, `lead`, `inactive`), multi-address per-address GPS, Gold VIP flag, UDF custom fields (`ContactFieldSetting`), unified 360° detail & timeline |
| `activities` | `activities` | Planned & unplanned visits, atomic single-open-visit sentinel (`active_open_owner_id`), stage-specific GPS verification, visit templates/Q&A, visit plans with controlled edit & copy, agreements, agenda |
| `catalog` | `catalog` | Products, categories, volume discount tiers, price lists, Excel import/export |
| `inventory` | `inventory` | Multi-warehouse stock, Weighted Average Cost (WAC), `InventoryLot` FEFO allocation & restoration, inward/outward memos with audited reversal, atomic inter-warehouse transfers |
| `treasury` | `treasury` | Cash, bank, e-wallet, and rep custody vaults; deposits, withdrawals, transfers, zero-balance settlements, vendor accounts/transactions, vendor payments with order caps & immutable reversals |
| `sales` | `sales` | Sales orders, sales returns, FEFO lot deduction, configurable customer credit limit enforcement (`off`/`warn`/`block`), collections, customer accounts/transactions, non-cash settlements |
| `purchases` | `purchases` | Purchase orders/returns, stock receiving with batch/expiry lot creation, supplier invoice posting/undo, vendor installment schedules |
| `accounting` | `accounting` | Chart of Accounts, fiscal years/periods & year-end closing wizard, immutable double-entry General Ledger, ERP-to-GL bridge, unified 7-source Financial Dashboard, operating expenses, 6 GL Financial Statements (HTML/PDF/Excel) |
| `hr` | `hr` | Employees, branches & geofenced schedules, GPS attendance & exception workflow, leave balances & requests, payroll runs/disbursements, advances, adjustments, sales targets & incentives, meetings, company policies |
| `reports` | `reports` | Field Performance Overview (`/performance/overview/`) and DB-driven composable Reports Engine (`/reports/<slug>/`) with 9 built-in reports (4 field/account + 5 commercial ERP) and HTML/PDF/Excel parity |

---

## 3. Request Lifecycle & Defense-in-Depth

```text
HTTP Request
  -> ModuleEntitlementMiddleware (Choke Point 1: HTTP 404 if module disabled, even for SuperAdmin)
  -> config/urls.py -> app/urls.py
  -> @require_permission (Choke Point 2: enforces is_module_enabled() BEFORE is_superuser short-circuit)
  -> ScopeResolutionService / get_scoped_queryset / can_user_access_object (4-tier DataScope)
  -> Service Layer (*/services.py, @transaction.atomic + select_for_update() in canonical lock order)
  -> Model persistence + AuditLogService (SecurityAuditLog) + NotificationService.emit()
  -> HTML Template / PDF (ReportLab + bundled Cairo TTF) / Excel (OpenPyXL) / JSON response
```

### Module Entitlements (6 Defense-in-Depth Choke Points)
1. **HTTP Middleware** (`master_data/middleware.py`): Maps URL prefixes to owning modules and returns HTTP `404` when disabled.
2. **Permission Core** (`accounts/permissions.py`): `can_user_access_module()` and `has_perm_or_admin()` check `is_module_enabled()` before `is_superuser`.
3. **Executive Home Dashboard** (`master_data/views.py`): Skips KPI queries and charts for disabled modules.
4. **Role Settings & Notifications** (`accounts/views.py`, `notifications/services.py`): Hides disabled-module permissions/rules and no-ops notifications.
5. **Cross-App Hooks** (`hr`, `contacts`, `catalog`, `reports`, `accounting`, `accounts/signals.py`): Safely short-circuit cross-module queries and auto-provisioning.
6. **Django Admin** (`master_data/admin_entitlements.py`): Hides disabled-module models from Django Admin.

---

## 4. Concurrency, Sequences & Storage Architecture

- **Document Numbering (`master_data.DocumentSequence`):** All business document serials (`SalesOrder`, `PurchaseOrder`, `Collection`, `VendorPayment`, `JournalEntry`, `ExpenseVoucher`, `TransferRequest`, `Contact`, `Agreement`) allocate collision-free numbers under row-level `select_for_update()` locking (`DocumentSequenceService`), configurable per installation.
- **MySQL 8.0+ / MariaDB 10.6+ Compatibility:** Zero PostgreSQL/SQLite-only partial unique constraints; single-open-visit uniqueness uses nullable `Visit.active_open_owner_id`, and `VendorPayment` / `Vault` / `PurchaseOrder` / `VendorInstallment` follow a strict canonical lock ordering to eliminate InnoDB deadlocks.
- **Zero-CDN Frontend Pipeline:** Local Tailwind CSS (`static/css/app.min.css`), self-hosted Cairo & Material Symbols fonts, bundled Leaflet JS/CSS, and bundled Cairo TTF fonts for ReportLab PDFs (`static/fonts/`).
- **Protected Media Storage (`STORAGE_BACKEND`):**
  - `local_protected`: Stores uploaded attachments outside public web roots and streams them exclusively via authenticated, permission- and scope-checked Django views.
  - `r2`: S3-compatible Cloudflare R2 / S3 storage with presigned/streamed access and `PendingStorageDeletion` orphan cleanup.

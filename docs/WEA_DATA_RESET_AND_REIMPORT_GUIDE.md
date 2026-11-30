# WEA Pharma ERP — Data Reset, Excel Re-import & Reconciliation Runbook

This guide provides the exact step-by-step commands to **safely remove (reset)** business data sections, **re-import** them from `wea data/*.xlsx`, and **reconcile** financial totals on your local SQLite database.

---

## 1. Before You Start (Safety Checklist)

1. **Stop the Django dev server** (`Ctrl+C`) so SQLite is not locked during reset/import.
2. **Local SQLite only**: `wea_reset` and `wea_import --apply` verify that the active database is local SQLite (`DEBUG=True`) and refuse to run against production or non-SQLite databases.
3. **Automatic backups**: Every `wea_reset --apply` automatically creates an integrity-verified SQLite backup (`PRAGMA integrity_check` + SHA-256) inside `backups/`.
4. **What is ALWAYS preserved**:
   - **Contact `#6489`** (`شيماء البقشيشى`, code `W0749`) and its addresses.
   - All master data: `User`, `Role`, `RoleModuleScope`, `Area`, `Product`, `ProductCategory`, `Warehouse`, `Vault`, `CompanyProfile`, `LocationSettings`, `SalesSettings`, `PurchaseSettings`, `VisitTemplate`, `AgreementType`, and `SecurityAuditLog`.
5. **Source files directory**: All 16 updated Bricks-Rep Excel exports are in `wea data/` (default `--data-dir`):
   - `contacts.xlsx`
   - `visits1.xlsx`, `visits2.xlsx`, `visits3.xlsx` (6,888 visits)
   - `agreements.xlsx` (220 agreements)
   - `sales-orders.xlsx`, `sales-orders-return.xlsx` (293 returns with 471 inline item rows)
   - `collections.xlsx`, `customers-accounts.xlsx`, `customers-transactions1.xlsx`, `customers-transactions2.xlsx`
   - `purchase-orders.xlsx`, `purchase-orders-return.xlsx`
   - `vendor-accounts.xlsx`, `vendor-transactions.xlsx`, `vendor-payments.xlsx`

---

## 2. Available Sections

| Section | `wea_reset` deletes | `wea_import` imports | Notes |
|---|---|---|---|
| `contacts` | All `Contact` & addresses **except `#6489`** | `contacts.xlsx` | Blocked by PROTECT FKs unless orders/accounting are also empty or included (`--with-dependents`). |
| `visits` | `Visit`, `VisitPlan`, `PlannedVisitItem`, `PlannedVisitDay`, samples, expenses, visit audit logs | `visits1.xlsx`, `visits2.xlsx`, `visits3.xlsx` | Imports 6,888 visits (planned/unplanned, GPS, detailed products). |
| `agreements` | `Agreement`, agreement audit logs | `agreements.xlsx` | Imports 220 agreements matched to existing `AgreementType`s. |
| `sales` | `SalesReturnOrderItem`, `SalesReturnOrder`, `SalesOrderItem`, `SalesOrder`, sales audit logs | `sales-orders.xlsx`, `sales-orders-return.xlsx` | Imports all 471 return line items directly from Excel. Pair with `customer_accounting`. |
| `customer_accounting` | `Collection`, `CustomerTransaction`, `CustomerAccount` | `customers-accounts.xlsx`, `customers-transactions1/2.xlsx`, `collections.xlsx` | Owns `Collection`. Pair with `sales`. |
| `purchases` | `PurchaseReturnOrderItem`, `PurchaseReturnOrder`, `PurchaseOrderItem`, `PurchaseOrder`, purchase audit logs | `purchase-orders.xlsx`, `purchase-orders-return.xlsx` | Pair with `vendor_accounting`. |
| `vendor_accounting` | `Settlement`, `VendorInstallment`, `VendorPayment`, `VendorTransaction`, `VendorAccount` | `vendor-accounts.xlsx`, `vendor-transactions.xlsx`, `vendor-payments.xlsx` | Owns `VendorPayment`. Pair with `purchases`. |
| `stock` | `InventoryLot`, `InventoryStock`, `InventoryMemo(+Item)`, `ProductTransferRequest(+Item)` | *(Not refilled from Excel)* | Preserves `Warehouse` & `Product`. |
| `vaults` | `VaultTransaction`; sets `Vault.current_balance = 0.00` | *(Not refilled from Excel)* | Preserves `Vault` master records. |

---

## 3. Full Reset & Refill Workflow (Recommended Order)

### Option A — Reset & Refill All Available Datasets (Keeping Existing Visits & Agreements)

Use this if you have **not** yet exported `visits*.xlsx` and `agreements.xlsx` from Bricks-Rep:

```powershell
# Step 1: Dry-run reset (inspect exact counts and warnings — zero DB changes)
python manage.py wea_reset --sections sales,customer_accounting,purchases,vendor_accounting,stock,vaults

# Step 2: Apply reset with automatic SQLite backup + return-items JSON snapshot
python manage.py wea_reset --sections sales,customer_accounting,purchases,vendor_accounting,stock,vaults --apply --confirm "RESET sales,customer_accounting,purchases,vendor_accounting,stock,vaults" --snapshot-dir backups/snapshots

# Step 3: Validate Excel files before writing (zero DB changes)
python manage.py wea_import --sections purchases,vendor_accounting,sales,customer_accounting --validate-only --report-dir reports/wea

# Step 4: Dry-run import (runs full import inside transaction, then rolls back)
python manage.py wea_import --sections purchases,vendor_accounting,sales,customer_accounting --dry-run

# Step 5: Apply import (automatically restores 467 SalesReturnOrderItems from latest backups/ snapshot)
python manage.py wea_import --sections purchases,vendor_accounting,sales,customer_accounting --apply --report-dir reports/wea

# Step 6: Reconcile Imported DB vs Excel Source vs Bricks Reference
python manage.py wea_reconcile --side all --report-dir reports/wea
```

---

### Option B — Full Reset & Refill of ALL Sections (Including Contacts, Visits & Agreements)

> Only run this if you have placed `visits*.xlsx` and `agreements.xlsx` in `wea data/` (or intentionally want visits and agreements cleared).

```powershell
# Step 1: Dry-run full reset
python manage.py wea_reset --sections all

# Step 2: Apply full reset (preserves Contact #6489 and all master data, saves snapshots)
python manage.py wea_reset --sections all --apply --confirm "RESET all" --snapshot-dir backups/snapshots

# Step 3: Validate all Excel datasets (zero DB writes)
python manage.py wea_import --sections all --validate-only --report-dir reports/wea

# Step 4: Dry-run full import (atomic rollback)
python manage.py wea_import --sections all --dry-run

# Step 5: Apply full import in dependency order
# (contacts -> agreements -> visits -> purchases -> vendor_accounting -> sales -> customer_accounting)
python manage.py wea_import --sections all --apply --report-dir reports/wea

# Step 6: Run financial reconciliation
python manage.py wea_reconcile --side all --report-dir reports/wea
```

*(If `visits*.xlsx` and `agreements.xlsx` are not in `wea data/`, replace `--sections all` in Steps 3–5 with `--sections contacts,purchases,vendor_accounting,sales,customer_accounting`.)*

---

## 4. Selective Section Workflows

### A. Reset & Refill Sales + Customer Accounting Only
```powershell
python manage.py wea_reset --sections sales,customer_accounting
python manage.py wea_reset --sections sales,customer_accounting --apply --confirm "RESET sales,customer_accounting" --snapshot-dir backups/snapshots
python manage.py wea_import --sections sales,customer_accounting --apply --report-dir reports/wea
python manage.py wea_reconcile --side customers --report-dir reports/wea
```

### B. Reset & Refill Purchases + Vendor Accounting Only
```powershell
python manage.py wea_reset --sections purchases,vendor_accounting
python manage.py wea_reset --sections purchases,vendor_accounting --apply --confirm "RESET purchases,vendor_accounting"
python manage.py wea_import --sections purchases,vendor_accounting --apply --report-dir reports/wea
python manage.py wea_reconcile --side vendors --report-dir reports/wea
```

### C. Clear Warehouse Stock & Vault Balances Only (No Refill)
```powershell
# Dry-run
python manage.py wea_reset --sections stock,vaults

# Apply (requires --allow-inconsistent if sales/collections/payments remain in DB)
python manage.py wea_reset --sections stock,vaults --apply --confirm "RESET stock,vaults" --allow-inconsistent
```

### D. Refresh / Update Contacts Only (Without Deleting Orders)
```powershell
# Dry-run contacts import (skip existing contacts, preserve #6489)
python manage.py wea_import --sections contacts --dry-run --on-existing skip

# Apply contacts import (use --on-existing update to update existing contacts; #6489 is still preserved untouched)
python manage.py wea_import --sections contacts --apply --on-existing skip --report-dir reports/wea
```

### E. Reset & Refill Visits / Agreements Only (Once Exported to `wea data/`)
```powershell
python manage.py wea_reset --sections visits,agreements --apply --confirm "RESET visits,agreements" --snapshot-dir backups/snapshots
python manage.py wea_import --sections agreements,visits --apply --report-dir reports/wea
```

---

## 5. Useful Options & Flags

### `wea_reset`
- `--sections <csv|all>`: Required. Sections to delete.
- `--apply`: Actually execute deletion (default is dry-run).
- `--confirm "RESET <sections>"`: Required with `--apply`. Must match the canonical section list printed by dry-run (e.g., `"RESET all"` or `"RESET sales,customer_accounting"`).
- `--with-dependents`: Automatically adds dependent sections required by `PROTECT` foreign keys (e.g., when resetting `contacts`).
- `--allow-inconsistent`: Explicitly acknowledges cross-section consistency warnings (e.g., clearing `vaults` without `customer_accounting`).
- `--snapshot-dir <path>`: Saves pre-reset JSON snapshots (`SalesReturnOrderItem`, `Visit`, `Agreement`).
- `--backup-dir <path>`: Custom directory for the automatic SQLite backup (default: `backups/`).

### `wea_import`
- `--sections <csv|all>`: Required.
- `--data-dir <path>`: Source Excel directory (default: `wea data/`).
- `--validate-only`: Streams & validates Excel files with zero DB writes.
- `--dry-run`: Runs full import inside a transaction and rolls back (default).
- `--apply`: Commits atomically to local SQLite. Refuses to run if any target financial/transactional table is non-empty.
- `--on-existing skip|update|fail`: Behavior for existing `Contact` records (default: `skip`; Contact `#6489` is always preserved).
- `--return-items-snapshot <file.json>`: Explicit path to `sales_return_items_snapshot_*.json` (auto-discovers latest in `backups/` if omitted).
- `--no-approved-overrides`: Disable documented balance overrides (`W0047 = 1,988.20 EGP`) and use pure ledger net.
- `--report-dir <path>`: Writes `summary.json`, `skipped.csv`, `invalid.csv`, and `unmatched.csv`.

### `wea_reconcile`
- `--side customers|vendors|all`: Accounting side to reconcile (default: `all`).
- `--data-dir <path>`: Source Excel directory (default: `wea data/`).
- `--expected <file.json>`: Optional JSON file with Bricks reference totals.
- `--report-dir <path>`: Writes `reconciliation.json`, `reconciliation.csv`, and `account_discrepancies.csv`.
- `--strict-expected`: Also fail with non-zero exit code if Imported DB differs from Bricks reference totals.

---

## 6. Inspecting Reports & Restoring From Backup

### Inspecting Reports
When `--report-dir reports/wea` is passed, timestamped subfolders are created:
- `reports/wea/import_apply_<timestamp>/summary.json` — created/updated counts, preserved contacts, incomplete returns, orphan payments.
- `reports/wea/import_apply_<timestamp>/skipped.csv`, `invalid.csv`, `unmatched.csv` — exact Excel row numbers and reasons (safe to open in Excel).
- `reports/wea/reconcile_all_<timestamp>/reconciliation.csv` — 3-way financial comparison table.

### Restoring From an Automatic Backup
If anything goes wrong or you want to revert:
```powershell
# 1. Stop the Django dev server
# 2. Copy the verified pre-reset backup back over db.sqlite3
Copy-Item "backups\db_pre_wea_reset_YYYYMMDD_HHMMSS.sqlite3" "db.sqlite3" -Force
```

# Demo Environment Preparation & Data Privacy Specification (Phase 3 Blueprint)

> **Companion to:** [`PRODUCTIZATION_AUDIT_REPORT.md`](PRODUCTIZATION_AUDIT_REPORT.md) (§22 & §23)
> **Phase Rule:** This document is a **Phase 1 planning specification only**. No production/local database records, files, or media were modified during Phase 1. Phase 3 implementation agents must follow this blueprint strictly on a **completely isolated database, media bucket, and environment**.

---

## 1. Golden Privacy Principle: Build Fresh, NEVER "Rename-in-Place"

> [!CAUTION]
> **Do NOT clone WEA's production or local `db.sqlite3` database and attempt to find-and-replace names!**
> Real company, customer, employee, and financial data is deeply embedded across **35+ tables** including JSON snapshots (`SecurityAuditLog.previous_values/new_values`, `ApprovalAuditLog.changes`, `Notification.title/body/metadata`, `PushDeliveryAttempt.payload_snapshot`, `Visit.questionnaire_answers`, `Visit.contact_address_text`), historical GPS tracks, uploaded PDFs/JPGs (`ERPAttachment`, `EmployeeDocument`, `Visit.photo`, `PurchaseOrderAttachment`, `ContactAttachment`), Django `LogEntry`, and logs. Renaming primary records leaves massive residual PII leakage in audit logs, notifications, timelines, and file attachments.

**Mandatory Phase 3 Strategy:** Provision a **100% clean, empty database + empty local/R2 media folder** and run a deterministic, idempotent **`seed_demo_company`** management command that creates a rich, realistic, 100% fictional company dataset from scratch!

---

## 2. Complete Sensitive Data Surface Classification (Zero Real Values Listed)

Every table, media prefix, and filesystem artifact below MUST be excluded from any demo environment, screenshot, video, or source export:

### 2.1 High-Sensitivity Database Surfaces (Must Be 100% Fictional in Demo)

| Category | Models / Tables | Sensitive Fields / Residual Leakage Vectors |
|---|---|---|
| **Company Identity & Infra** | `master_data.CompanyProfile`, `DataSyncConfig`, `R2StorageConfig` | Legal name, logo (`branding/`), commercial registry, tax ID, phones, address, email, Google Sheets/service-account URLs, R2 bucket config. *(Also scrub hardcoded model defaults in `master_data/models.py:48-54` & print template fallbacks before taking screenshots!)* |
| **Authentication & Devices** | `accounts.User`, `django_session`, `notifications.NotificationDevice`, `PushDeliveryAttempt` | Usernames, emails, phones, password hashes, avatars, active sessions, **live FCM device tokens** (CRITICAL: demo must NEVER contain real FCM tokens or real Firebase credentials so zero push notifications can ever reach real staff phones!). |
| **HR & Employee PII** | `hr.Employee`, `EmployeeDocument`, `EmployeeSalaryHistory`, `RoleSalaryDefault`, `PayrollRun`, `PayrollEntry`, `PayrollDisbursement`, `EndOfServiceSettlement`, `EmployeeAdvance`, `EmployeeAdvanceInstallment`, `EmployeeAdjustment`, `EmployeeIncentiveAward`, `AttendanceRecord`, `AttendanceCorrectionLog`, `AttendanceExceptionRequest`, `LeaveRequest`, `LeaveApprovalLog`, `Meeting`, `MeetingAttendance`, `CompanyBranch` | Full names, 14-digit national IDs, mobiles, birthdates, addresses, photos, scanned IDs/contracts, bank/InstaPay references, actual salaries/advances/payslips, real employee GPS check-in coordinates, real branch coordinates, leave medical attachments. |
| **CRM Customers & Suppliers** | `contacts.Contact`, `ContactAddress`, `ContactComment`, `ContactAttachment`, `ContactTodo`, `ContactActivity`, `ContactCommunicationMethod` | Real customer/doctor/pharmacy/supplier names, mobiles, emails, tax cards, commercial registries, street addresses, GPS pins, comments, uploaded PDFs/invoices, credit limits, free-text notes. |
| **Commercial & Financial Ledgers** | `sales.*`, `purchases.*`, `treasury.*`, `accounting.*`, `catalog.Product`, `inventory.*` | Real customer AR balances/overdue debts, vendor AP payables, invoice amounts/discounts, vault bank names/account numbers/IBANs/cash balances, GL journal entries, operating expense descriptions, real product costs/retail prices/stock valuations/lot numbers, uploaded order attachments. |
| **Field Operations & Reports** | `activities.Visit`, `VisitPlan`, `VisitPlanEditRequest`, `PlannedVisitItem`, `VisitSampleItem`, `VisitExpense`, `Agreement`, `AgendaTodo`, `reports.{SalesTarget,CustomerCall,CoachingEvaluation}` | Real GPS tracks, address snapshots, Q&A answers, agreement values/notes, coaching notes, visit evidence photos (`visits/evidence/`). |
| **Hidden Leakage Tables (Audit & Comms)** | `accounts.SecurityAuditLog`, `activities.ApprovalAuditLog`, `notifications.Notification`, `master_data.ERPAttachment`, `PendingStorageDeletion`, `ClassificationMigrationBackup`, `django_admin_log` | JSON snapshots (`previous_values`, `new_values`, `changes`, `metadata`), IP addresses, notification titles/bodies mentioning customer/employee names & EGP amounts, generic attachments across all 9 models. |

### 2.2 Filesystem & Git Artifacts Strictly Excluded from Demo Builds
- `db.sqlite3` (local DB), `backups/db/*`, `logs/django.log`, `.env`, `secrets/*.json`
- `__حسابات WEA 2027_.xlsx` and all 86 currently Git-tracked files under `media/`
- `media/` folders: `avatars/`, `branding/`, `attachments/`, `contacts/attachments/`, `products/thumbnails/`, `purchase_orders/attachments/`, `visits/evidence/`, `hr/photos/`, `hr/documents/`, `hr/documents/leaves/`, `media/tmp_imports/`.

---

## 3. Demo Environment Architecture & Fictional Persona Specification

### 3.1 Technical Isolation Requirements
1. **Separate Database:** Dedicated `erp_demo` MySQL database (or isolated SQLite for local demo recording) initialized via `migrate` on the productized codebase (after P0-01 & P1-01 white-labeling).
2. **Separate Media Storage:** Dedicated local/R2 demo folder (`demo_media/`) with vector/generated placeholder logo, synthetic product illustrations, and clean PDF/image sample attachments.
3. **External Integrations Disabled:**
   - `FIREBASE_SERVICE_ACCOUNT_PATH=""` and `FIREBASE_SERVICE_ACCOUNT_JSON=""` (zero outbound FCM push risk).
   - `EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'` (zero outbound email risk).
   - `DJANGO_ENV=demo` / dedicated demo domain (e.g., `demo.example-erp.com`) with optional nightly auto-reset cron so prospective buyers testing live demos always see fresh data.
4. **Demo Credentials:** Use non-production, clearly labeled demo accounts (e.g., `admin@demo.local`, `manager@demo.local`, `accountant@demo.local`, `rep1@demo.local`) with demo-only passwords shown on a demo helper banner (never reused from production).

### 3.2 Recommended Fictional Company Identity (Two-Mode Option)
Depending on the primary marketing pitch, Phase 3 should support seeding a **General Distribution / Trading & Medical Supplies Demo Company** (broadest appeal in Egypt while showcasing all field-ops capabilities):

- **Company Name (Arabic):** `شركة النخبة للتجارة والتوزيع` *(or Pharma/Medical edition: `ميديكال بلس للتوزيع والمستلزمات الطبية`)*
- **Short Name / Brand Mark:** Clean modern geometric SVG logo (no `W` / `WEA`), primary color configurable (e.g., default Teal `#0d9488` or Royal Navy `#1d4ed8` to demonstrate white-labeling!).
- **Legal Placeholders:** Commercial Registry `سجل تجاري 000000`, Tax ID `000-000-000`, Fictional Phone `01000000000`, Fictional Address `القاهرة الجديدة — التجمع الخامس (بيانات تجريبية)`, Email `info@nokhba-demo.example`.
- **Branches (3):**
  1. `HQ-DEMO`: المقر الرئيسي — القاهرة الجديدة (synthetic public-landmark coordinates, 250m geofence)
  2. `ALEX-01`: فرع الإسكندرية — سموحة
  3. `DELTA-01`: فرع الدلتا — المنصورة
- **Geographic Areas (3 Governorates -> 9 Bricks):** القاهرة (مدينة نصر، المعادي، التجمع الخامس)، الجيزة (الدقي، المهندسين، الشيخ زايد)، الإسكندرية (سموحة، سيدي جابر، محطة الرمل).
- **Org Structure:** 3 Administrations (الإدارة التجارية، الإدارة المالية والمخازن، الموارد البشرية والعمليات), 6 Departments, 8 Job Titles.
- **Demo Users & Employees (12 Fictional Accounts — 4 Roles):**
  - 1 SuperAdmin (المدير العام — أحمد المنصور)
  - 2 Area Managers (مدير مبيعات القاهرة — سارة عبد الرحمن؛ مدير مبيعات الجيزة والدلتا — كريم حسن)
  - 2 Accountants (رئيس الحسابات — طارق محمود؛ محاسب خزينة وموردين — ندى سمير)
  - 5 Field Representatives (each with auto-provisioned Rep Warehouse + Rep Custody Vault)
  - 2 Warehouse / Operations Staff (أمين مخزن رئيسي، أخصائي موارد بشرية)

### 3.3 Realistic Transactional Dataset Volume (Spans Last 90 Days for Rich Charts!)

| Module | Fictional Records to Seed | Purpose in Demo |
|---|---|---|
| **Catalog** | 4 Categories, 20 Products (clean synthetic thumbnails, SKUs `SKU-101..120`, realistic prices & costs) | Demonstrates clean product cards, categories, margins, and order pickers. |
| **Contacts** | 45 Customers (`customer`: 32 incl. 8 Gold VIP, `lead`: 10, `inactive`: 3) + 8 Suppliers, each with 1–2 addresses + synthetic Cairo/Alex GPS coordinates, todos, comments | Populates Contacts table, Kanban, Gold filter, Map pins, Contact 360° Detail & Timeline. |
| **Inventory** | 1 Main Warehouse + 2 Branch Warehouses + 5 Rep Warehouses; realistic stock quantities, WAC costs, 8 manual memos, 6 inter-warehouse transfers, 2 low-stock alerts (`<=5`) | Demonstrates multi-warehouse stock valuation, transfers, and low-stock notifications. |
| **Purchases** | 14 Purchase Orders across 90 days (settled, picked, pending), 2 Purchase Returns, 10 Vendor Payments (including 1 controlled vault overdraft example if desired, and 1 partial payment showing remaining balance) | Demonstrates Procure-to-Pay, per-order remaining balance, supplier statements, and AP aging. |
| **Sales** | 65 Sales Orders across 90 days (`invoiced`, `delivered`, `pending` approval, `rejected`), 5 Sales Returns (resalable & damaged), 42 Collections (order-linked & free, across cash/bank/rep vaults), 2 non-cash settlements | Populates Executive Dashboard KPIs, Sunburst charts, Revenue/Cashflow trends, Customer Accounts & Overdue metrics, PDF invoices. |
| **Treasury** | 1 Central Cash Vault, 2 Bank Vaults, 5 Rep Custody Vaults, 2 Vault Transfers, 4 Deposits/Withdrawals, 1 Zero-Balance Settlement | Demonstrates cash liquidity, rep custody tracking, vault ledger, and deficit `عجز` badge if showcased. |
| **Field Activities** | 2 Visit Templates (General Sales Visit & Medical/Key-Account Visit with 6 rich Q&A questions + outcome question), 18 Visit Plans (approved, pending, editing), 120 Visits over 90 days (95 counted successful, 12 unsuccessful finished, 8 planned today, 3 started/active, 2 GPS-bypassed for audit demo), 8 Agreements | Populates Agenda, Planned Visits Bulk Planner + Unvisited filter, GPS Visit execution, Performance Overview, and Composable Reports! |
| **Accounting** | Clean seeded COA, current fiscal year + open periods, `auto_post_operational_entries=True` with clean opening balance entry, 28 Operating Expenses across 6 active `ExpenseType` categories (2 pending approval, 26 posted) | Populates 8-source Financial Dashboard ECharts (Cashflow bar/line + Expense Category Donut), Monthly Operational Breakdown, GL Statements (once restored in P1-03). |
| **HR & Payroll** | 12 Employees linked to users, 2 Work Schedules (Standard & Shift), 60 days of Attendance Records (present, late, absent, 2 pending GPS exceptions, 1 auto-penalty), 14 Leave Requests (annual/casual/sick/half-day), 4 Advances (3 vault disbursed, 1 payroll-only), 8 Adjustments (`reward`, `allowance`/`بدل`, `penalty`), 2 Meetings (1 completed, 1 today), 2 finalized Payroll Runs + 1 Draft Payroll Run, 2 Sales Target Rules + confirmed Incentive Awards, 3 Company Policies | Populates HR Dashboard, GPS Attendance + Map Preview modal, Leaves calendar/balances, Advances, Payroll Columns D–Q + Payslip print, Targets & Incentives. |
| **Reports & Notifications** | 4 Built-in Reports + 1 Custom Report; 25 realistic in-app Notifications across modules (unread & read) | Demonstrates Reports Hub, PDF/Excel export parity, and Notification Bell + deep links. |

---

## 4. Recommended Product Demonstration Sequence (Screenshots & Videos)

### 4.1 High-Conversion Screenshot Shot List (12 Core Screens)

| # | Screen / Route | Role Logged In | What Viewer Must See | Commercial Value Highlighted | Hide / Verify Before Capture |
|---|---|---|---|---|---|
| 1 | **Executive Home Dashboard** (`/home/`) | General Manager | KPI cards (Sales, Collections, Receivables/Overdue, Visits, Stock), Governorate->Brick & Rep->Area ECharts Sunbursts, clean Arabic RTL chrome with fictional logo | Instant executive visibility across sales, cash, and territory performance | Verify fictional company name/logo, zero `WEA`, zero real balances |
| 2 | **Contact 360° Profile & Unified Timeline** (`/contacts/<pk>/`) | Manager | Gold VIP badge, multi-address GPS card, tabs (Visits, Sales, Purchases, Agreements, Unified Timeline, Todos), live AR balance | Full customer history in one screen — not just a phonebook | Fictional customer name, address, phone, tax card |
| 3 | **Sales Orders List & Create/PDF Invoice** (`/sales/`, `/sales/<pk>/`, PDF) | Sales Manager | Clean order table with per-order remaining balance badges, approval status pills, smart product picker showing warehouse stock, crisp RTL Arabic PDF invoice | Fast error-free invoicing, live stock visibility, professional printable invoices | Verify print template has zero hardcoded WEA legal footer! |
| 4 | **Customer Accounts & Collections** (`/sales/customers/accounts/`, `/sales/collections/`) | Accountant | Live `المديونية الكلية`, `المديونية المتأخرة`, `مستحق هذا الشهر`, order-linked collection cap, vault selection | Eliminates lost receivables and manual Excel debt tracking | Fictional balances only |
| 5 | **Multi-Warehouse Stock & Transfers** (`/inventory/stock/`, `/inventory/transfers/`) | Warehouse Manager | Central + Branch + Rep warehouses, WAC stock valuation, atomic transfer detail with paired outward/inward memos | Real-time inventory control across branches and field vans/reps | Fictional SKUs & costs |
| 6 | **Purchases, Suppliers & Treasury Vaults** (`/purchases/`, `/treasury/vaults/`) | Accountant | Central cash, bank vaults, and rep custody vaults with real-time balances & ledger; PO remaining balance & vendor payment allocation | Complete Procure-to-Pay and cash custody accountability | Fictional bank names / zero real IBANs |
| 7 | **Unified Financial Dashboard** (`/finance/dashboard/`) | General Manager / Accountant | 8-source KPI cards, ECharts Cashflow Bar+Net Line chart, clickable Expense Category Donut, Monthly Operational Breakdown, Operating Expenses list | One financial command center replacing 10 scattered spreadsheets | Verify clean numbers & positive margin |
| 8 | **Field Operations: Agenda & GPS Visit Execution** (`/agenda/`, `/visits/<pk>/`) | Field Rep (Mobile 390px + Desktop!) | Today's visits vs Actual visits, Leaflet map geofence radius check, dynamic Q&A questionnaire, product detailing tags | Proven field-force accountability with anti-spoofing GPS verification | Use synthetic public landmark GPS (no real clinic/home addresses!) |
| 9 | **Bulk Visit Planning & Unvisited Filter** (`/planned-visits/`) | Sales Manager / Rep | Smart filter drawer (`لم يُزر هذا الشهر`), multi-select customer selection, plan approval & controlled edit/copy icons | Eliminates forgotten customers and doubles rep territory coverage | Fictional customer & rep names |
| 10 | **HR: GPS Attendance, Leaves & Org Profile** (`/hr/attendance/`, `/hr/employees/<pk>/`) | HR Manager | Daily attendance KPIs, GPS Location Details Leaflet modal, half-day/annual leave balances, employee document camera uploader | Modern branch & remote-team attendance without expensive biometric hardware | Fictional NID, phone, branch coords |
| 11 | **HR: Automated Payroll Run & Payslip** (`/hr/payroll/<pk>/`, Payslip) | HR / Accountant | Structured payroll sheet combining basic salary, allowances (`بدل`), rewards, sales incentives, auto-penalties, advances, rep custody offset, and bulk vault disbursement | Cuts monthly payroll prep from days to minutes with zero double-entry | Fictional employee names & salaries |
| 12 | **Performance Analytics, Reports Hub & Role Permissions** (`/performance/overview/`, `/reports/`, `/settings/roles/<pk>/edit/`) | General Manager | Per-representative comparison table, PDF/Excel export parity buttons, 4-tier DataScope (`OWN`/`BRICK`/`AREA`/`ALL`) & 269-permission matrix | Enterprise-grade governance, territory isolation, and one-click board reports | Verify no `WEA_*` filenames in downloads |

### 4.2 Recommended Demo Videos (4 Focused 60–120 Second Scenarios)
1. **Video 1 — "نظرة شاملة على النظام" (90s Hero Overview):** Login (white-labeled) -> Executive Dashboard Sunbursts -> Switch to Mobile View -> Notification Bell deep link -> Role & Territory DataScope screen.
2. **Video 2 — "دورة المبيعات والتحصيل والمخازن في دقيقتين" (120s Commercial ERP Flow):** Create Sales Order (auto stock check + discount) -> Auto-approve & inspect Inventory deduction -> Record Collection into Rep Vault -> View Customer Account live balance -> Export Arabic PDF Invoice.
3. **Video 3 — "إدارة المناديب الميدانيين بالـ GPS" (90s Field CRM Differentiator — Mobile-First!):** Bulk Plan using `Unvisited this month` filter -> Open Agenda on mobile -> Start Visit with GPS check -> Fill dynamic Q&A -> End Visit -> View updated Performance Overview & Excel/PDF report.
4. **Video 4 — "الموارد البشرية والمرتبات واللوحة المالية" (120s HR + Finance Flow):** Mobile GPS Attendance check-in -> Approve Leave & Advance -> Generate Monthly Payroll Run (auto-pulling attendance penalties, advances & sales incentives) -> Disburse from Vault -> See live impact on Unified Financial Dashboard ECharts!

### 4.3 Pre-Recording Privacy Verification Checklist (Mandatory Sign-Off in Phase 3)
- [ ] Run automated scan on demo DB verifying 0 matches for WEA company name, real phone patterns, real tax/CR numbers, real emails, and `#6489`.
- [ ] Verify `NotificationDevice.objects.count() == 0` and `FIREBASE_SERVICE_ACCOUNT_PATH == ""`.
- [ ] Verify `SecurityAuditLog`, `ApprovalAuditLog`, and `Notification` contain ONLY synthetic demo descriptions generated during seeding.
- [ ] Download 1 PDF invoice and 1 Excel report from demo environment and visually inspect header, footer, filename, and metadata for zero WEA leakage.
- [ ] Record browser in clean Guest/Incognito profile (no bookmarks bar, no real tabs, no local `localhost:8000` dev warnings — use clean demo hostname).
